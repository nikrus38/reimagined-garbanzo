"""Авто-миграция однопользовательской БД -> мульти-пользовательской.

Старая схема (до белого списка): settings(key PK), messages/usage без user_id,
ключи лежали в settings под префиксом provider_key:.
Миграция привязывает всё существующее к владельцу и переносит ключи
в отдельную таблицу. Запускается на старте, идемпотентна.
"""
import json
import logging

from sqlalchemy import text

from .base import Base
from .models import UserRow

log = logging.getLogger(__name__)


def _columns(sync_conn, table: str) -> list[str]:
    rows = sync_conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
    return [r[1] for r in rows]


async def migrate(engine, owner_id: int) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.run_sync(_migrate_sync, owner_id)


def _migrate_sync(sync_conn, owner_id: int) -> None:
    # 1. владелец всегда в белом списке
    sync_conn.execute(text(
        "INSERT OR IGNORE INTO users (user_id, created_at, invited_by, active) "
        "VALUES (:u, CURRENT_TIMESTAMP, NULL, 1)"
    ), {"u": owner_id})

    # 2. settings: однопользовательская (key PK) -> (user_id, key) PK
    cols = _columns(sync_conn, "settings")
    if cols and "user_id" not in cols:
        log.info("миграция: settings -> мульти-пользовательская схема")
        sync_conn.execute(text(
            "CREATE TABLE settings_new ("
            " user_id INTEGER NOT NULL,"
            " key TEXT NOT NULL,"
            " value TEXT NOT NULL,"
            " PRIMARY KEY (user_id, key))"
        ))
        sync_conn.execute(text(
            "INSERT INTO settings_new (user_id, key, value) "
            "SELECT :u, key, value FROM settings"
        ), {"u": owner_id})
        sync_conn.execute(text("DROP TABLE settings"))
        sync_conn.execute(text("ALTER TABLE settings_new RENAME TO settings"))

    # 3. ключи провайдеров из settings -> provider_keys (владелец), с шифрованием
    moved = sync_conn.execute(text(
        "INSERT OR IGNORE INTO provider_keys (user_id, provider, token, updated_at) "
        "SELECT :u, substr(key, 14), value, CURRENT_TIMESTAMP "
        "FROM settings WHERE key LIKE 'provider\\_key:%' ESCAPE '\\'"
    ), {"u": owner_id}).rowcount
    if moved:
        # расшифровываем старые plaintext-значения и шифруем Fernet (audit finding 17)
        from ..services.secrets import decrypt, encrypt
        rows = sync_conn.execute(text(
            "SELECT provider, token FROM provider_keys WHERE user_id = :u"
        ), {"u": owner_id}).fetchall()
        for provider, token in rows:
            plain = decrypt(token)
            if plain is None:
                # plaintext-ключ (не Fernet-шифртекст) — шифруем заново
                sync_conn.execute(
                    text("UPDATE provider_keys SET token = :t WHERE user_id = :u AND provider = :p"),
                    {"t": encrypt(token), "u": owner_id, "p": provider},
                )
        sync_conn.execute(text("DELETE FROM settings WHERE key LIKE 'provider\\_key:%' ESCAPE '\\'"))
        log.info("миграция: %d ключ(ей) провайдеров перенесено и зашифровано владельцу", moved)

    # 4. messages/usage: колонка user_id
    for table in ("messages", "usage"):
        cols = _columns(sync_conn, table)
        if cols and "user_id" not in cols:
            log.info("миграция: %s += user_id (владелец)", table)
            sync_conn.execute(text(f"ALTER TABLE {table} ADD COLUMN user_id INTEGER"))
            sync_conn.execute(text(
                f"UPDATE {table} SET user_id = :u WHERE user_id IS NULL"
            ), {"u": owner_id})
            sync_conn.execute(text(f"CREATE INDEX IF NOT EXISTS ix_{table}_user ON {table} (user_id)"))

    # 5. диалоги: сообщения -> dialog_id, старое резюме -> dialogs.summary
    _migrate_dialogs_sync(sync_conn, owner_id)


def _migrate_dialogs_sync(sync_conn, owner_id: int) -> None:
    """Идемпотентно раскладывает старую однопоточную историю по диалогам."""
    has_messages = sync_conn.execute(text(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
    )).fetchone()
    if not has_messages:
        return
    cols = _columns(sync_conn, "messages")
    if "dialog_id" not in cols:
        log.info("миграция: messages += dialog_id")
        sync_conn.execute(text("ALTER TABLE messages ADD COLUMN dialog_id INTEGER"))
    sync_conn.execute(text(
        "CREATE INDEX IF NOT EXISTS ix_messages_dialog_id ON messages (dialog_id)"
    ))

    legacy = sync_conn.execute(text(
        "SELECT DISTINCT user_id, chat_id FROM messages "
        "WHERE dialog_id IS NULL ORDER BY user_id, chat_id"
    )).fetchall()
    for raw_uid, chat_id in legacy:
        uid = raw_uid if raw_uid is not None else owner_id
        # старое резюме было одно на пользователя — переносим его в первый диалог
        hs = sync_conn.execute(text(
            "SELECT value FROM settings WHERE user_id=:u AND key='history_summary'"
        ), {"u": uid}).fetchone()
        summary = ""
        if hs and hs[0]:
            try:
                value = json.loads(hs[0])
            except (ValueError, TypeError):
                value = hs[0]
            if isinstance(value, str):
                summary = value
        res = sync_conn.execute(text(
            "INSERT INTO dialogs (user_id, title, summary, created_at, updated_at) "
            "VALUES (:u, :t, :s, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
        ), {"u": uid, "t": "Основной", "s": summary})
        dialog_id = res.lastrowid
        sync_conn.execute(text(
            "UPDATE messages SET dialog_id=:d "
            "WHERE dialog_id IS NULL AND user_id=:u AND chat_id=:c"
        ), {"d": dialog_id, "u": uid, "c": chat_id})
        if hs:
            sync_conn.execute(text(
                "DELETE FROM settings WHERE user_id=:u AND key='history_summary'"
            ), {"u": uid})
        active_key = f"active_dialog:{chat_id}"
        exists = sync_conn.execute(text(
            "SELECT 1 FROM settings WHERE user_id=:u AND key=:k"
        ), {"u": uid, "k": active_key}).fetchone()
        if not exists:
            sync_conn.execute(text(
                "INSERT OR REPLACE INTO settings (user_id, key, value) VALUES (:u, :k, :v)"
            ), {"u": uid, "k": active_key, "v": json.dumps(dialog_id)})
        log.info("миграция: %d старых сообщений -> диалог %s (user %s)",
                 sync_conn.execute(text(
                     "SELECT COUNT(*) FROM messages WHERE dialog_id=:d"
                 ), {"d": dialog_id}).scalar(), dialog_id, uid)

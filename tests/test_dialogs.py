"""Шов: несколько чатов в Telegram — активный диалог, изоляция истории и резюме."""
import sqlite3
from types import SimpleNamespace

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import bot.services.chat_service as cs
from bot.catalog.capabilities import Capability, ModelInfo
from bot.catalog.store import CatalogStore
from bot.config import Settings
from bot.db import repo
from bot.db.migrate import migrate
from bot.handlers.chat import _resolve_cb_dialog
from bot.handlers.commands import _chats_payload
from bot.providers.base import ChatResult

OWNER, ALICE = 1, 2


# --- диалоги: активный, список, переключение ---

async def test_ensure_creates_first_dialog_and_is_stable(session):
    d = await repo.ensure_active_dialog(session, ALICE, 100)
    assert d.title == repo.DIALOG_DEFAULT_TITLE
    assert await repo.count_dialogs(session, ALICE) == 1
    same = await repo.ensure_active_dialog(session, ALICE, 100)
    assert same.id == d.id
    assert await repo.count_dialogs(session, ALICE) == 1


async def test_active_dialog_per_chat_and_user(session):
    d1 = await repo.create_dialog(session, ALICE, "Работа")
    d2 = await repo.create_dialog(session, ALICE, "Отдых")
    assert await repo.set_active_dialog(session, ALICE, 100, d1.id)
    assert await repo.set_active_dialog(session, ALICE, 200, d2.id)
    assert (await repo.ensure_active_dialog(session, ALICE, 100)).id == d1.id
    assert (await repo.ensure_active_dialog(session, ALICE, 200)).id == d2.id
    # чужой диалог активировать нельзя
    assert await repo.set_active_dialog(session, OWNER, 100, d1.id) is False
    assert await repo.get_dialog(session, OWNER, d1.id) is None


async def test_rename_and_auto_title(session):
    d = await repo.create_dialog(session, ALICE)
    assert await repo.auto_title_dialog(session, ALICE, d.id, "  Поездка\nв   Порту  ") == "Поездка в Порту"
    assert await repo.auto_title_dialog(session, ALICE, d.id, "другое") is None
    assert await repo.rename_dialog(session, ALICE, d.id, "  Новое   имя ") is True
    assert (await repo.get_dialog(session, ALICE, d.id)).title == "Новое имя"
    assert await repo.rename_dialog(session, OWNER, d.id, "чужое") is False


async def test_delete_dialog_removes_only_it(session):
    d1 = await repo.create_dialog(session, ALICE, "Первый")
    d2 = await repo.create_dialog(session, ALICE, "Второй")
    await repo.add_message(session, ALICE, d1.id, "user", "живёт")
    await repo.add_message(session, ALICE, d2.id, "user", "удалится")
    await repo.set_active_dialog(session, ALICE, 100, d2.id)
    assert await repo.delete_dialog(session, ALICE, d2.id, chat_id=100) is True
    assert await repo.get_dialog(session, ALICE, d2.id) is None
    assert await repo.get_history(session, d2.id, 10) == []
    assert [r.content for r in await repo.get_history(session, d1.id, 10)] == ["живёт"]
    assert (await repo.ensure_active_dialog(session, ALICE, 100)).id == d1.id
    # удалили последний — создаётся новый пустой
    await repo.delete_dialog(session, ALICE, d1.id, chat_id=100)
    fresh = await repo.ensure_active_dialog(session, ALICE, 100)
    assert fresh.id not in (d1.id, d2.id)
    assert await repo.get_history(session, fresh.id, 10) == []


# --- история и резюме изолированы по диалогу ---

async def test_history_summary_and_clear_are_isolated(session):
    d1 = await repo.create_dialog(session, ALICE, "Работа")
    d2 = await repo.create_dialog(session, ALICE, "Отдых")
    await repo.add_message(session, ALICE, d1.id, "user", "секрет работы")
    await repo.add_message(session, ALICE, d1.id, "assistant", "ответ")
    await repo.add_message(session, ALICE, d2.id, "user", "пляж")
    await repo.set_dialog_summary(session, ALICE, d1.id, "сводка работы")
    await repo.set_dialog_summary(session, ALICE, d2.id, "сводка отдыха")

    assert [r.content for r in await repo.get_history(session, d1.id, 10)] == ["секрет работы", "ответ"]
    assert [r.content for r in await repo.get_history(session, d2.id, 10)] == ["пляж"]

    await repo.clear_dialog(session, ALICE, d1.id)
    assert await repo.get_history(session, d1.id, 10) == []
    assert (await repo.get_dialog(session, ALICE, d1.id)).summary == ""
    assert [r.content for r in await repo.get_history(session, d2.id, 10)] == ["пляж"]
    assert (await repo.get_dialog(session, ALICE, d2.id)).summary == "сводка отдыха"


async def test_chats_payload_marks_active_and_builds_buttons(session):
    d1 = await repo.create_dialog(session, ALICE, "Работа над ботом")
    d2 = await repo.create_dialog(session, ALICE, "Отдых")
    await repo.add_message(session, ALICE, d2.id, "user", "раз")
    await repo.add_message(session, ALICE, d2.id, "assistant", "два")
    await repo.set_active_dialog(session, ALICE, 100, d2.id)
    text, kb = await _chats_payload(session, ALICE, 100)
    assert "✓ Отдых · 2 сообщения" in text
    assert "Работа над ботом · 0 сообщений" in text
    callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
    assert f"dlg:open:{d1.id}" in callbacks and f"dlg:open:{d2.id}" in callbacks
    assert "dlg:new" in callbacks
    assert f"dlg:ren:{d2.id}" in callbacks and f"dlg:del:{d2.id}" in callbacks


# --- сервис ответа: активный диалог / явный dialog_id ---

class FakeProvider:
    name = "openai"
    supports_stream = False

    def __init__(self):
        self.requests = []

    async def chat(self, req):
        self.requests.append(req)
        return ChatResult(text="ответ модели", input_tokens=5, output_tokens=3)


class FakeStatus:
    async def edit_text(self, *args, **kwargs):
        return None

    async def delete(self, *args, **kwargs):
        return None


class FakeMessage:
    def __init__(self, chat_id: int):
        self.chat = SimpleNamespace(id=chat_id)
        self.bot = None
        self.answers = []

    async def answer(self, text, **kwargs):
        self.answers.append((text, kwargs))
        return FakeStatus()


async def _answer_kwargs(monkeypatch, provider):
    sent = []

    async def fake_send_long(*args, **kwargs):
        sent.append((args, kwargs))

    monkeypatch.setattr(cs, "send_long", fake_send_long)
    model = ModelInfo(slug="openai/gpt-4o", name="GPT-4o", capabilities={Capability.TEXT})
    return dict(
        catalog=CatalogStore([model], []),
        providers={"openai": provider},
        cfg=Settings(bot_token="t", owner_id=OWNER),
        sent=sent,
    )


async def test_answer_uses_active_dialog_and_explicit_dialog_id(monkeypatch, session):
    d1 = await repo.create_dialog(session, OWNER, "Работа")
    d2 = await repo.create_dialog(session, OWNER)  # «Новый чат» -> авто-название
    await repo.add_message(session, OWNER, d1.id, "user", "секрет из работы")
    await repo.set_active_dialog(session, OWNER, 100, d2.id)

    provider = FakeProvider()
    kw = await _answer_kwargs(monkeypatch, provider)
    sent = kw.pop("sent")
    msg = FakeMessage(100)
    await cs.answer(msg, text="привет", uid=OWNER, session=session, **kw)

    # активный d2: в запрос не попала история d1
    first_msgs = provider.requests[0].messages
    assert [m.role for m in first_msgs] == ["user"]
    assert first_msgs[0].parts[0].text == "привет"
    assert [r.content for r in await repo.get_history(session, d2.id, 10)] == ["привет", "ответ модели"]
    assert (await repo.get_dialog(session, OWNER, d2.id)).title == "привет"
    assert [r.content for r in await repo.get_history(session, d1.id, 10)] == ["секрет из работы"]
    # кнопки ответа привязаны к d2
    reply_markup = sent[-1][1]["reply_markup"]
    assert reply_markup.inline_keyboard[0][0].callback_data == f"rg:{d2.id}"
    assert reply_markup.inline_keyboard[0][1].callback_data == f"cont:{d2.id}"
    assert cs.STOP_EVENTS == {}

    # явный dialog_id (кнопка под старым ответом) — контекст d1, не активного d2
    msg2 = FakeMessage(100)
    await cs.answer(msg2, text="продолжи", uid=OWNER, session=session, dialog_id=d1.id, **kw)
    second_msgs = provider.requests[1].messages
    assert [m.parts[0].text for m in second_msgs] == ["секрет из работы", "продолжи"]
    assert [r.content for r in await repo.get_history(session, d2.id, 10)] == ["привет", "ответ модели"]
    assert [r.content for r in await repo.get_history(session, d1.id, 10)] == [
        "секрет из работы", "продолжи", "ответ модели",
    ]


async def test_answer_rejects_foreign_explicit_dialog(monkeypatch, session):
    d = await repo.create_dialog(session, OWNER, "Чужой")
    provider = FakeProvider()
    kw = await _answer_kwargs(monkeypatch, provider)
    kw.pop("sent")
    msg = FakeMessage(100)
    await cs.answer(msg, text="привет", uid=ALICE, session=session, dialog_id=d.id, **kw)
    assert provider.requests == []
    assert msg.answers and "Чат не найден" in msg.answers[0][0]


async def test_compact_saves_summary_to_its_dialog_only(session):
    d1 = await repo.create_dialog(session, OWNER, "Работа")
    d2 = await repo.create_dialog(session, OWNER, "Отдых")
    for i in range(10):
        await repo.add_message(session, OWNER, d1.id, "user", f"m{i}")
    rows = await repo.get_history(session, d1.id, 20)
    provider = FakeProvider()
    model = ModelInfo(slug="openai/gpt-4o", name="GPT-4o", capabilities={Capability.TEXT})
    kept, summary = await cs._compact(
        session, OWNER, provider, "gpt-4o", model, d1.id, rows, "",
    )
    assert summary == "ответ модели"
    assert len(kept) == cs.COMPACT_KEEP
    assert [r.content for r in await repo.get_history(session, d1.id, 50)] == [
        f"m{i}" for i in range(10 - cs.COMPACT_KEEP, 10)
    ]
    assert (await repo.get_dialog(session, OWNER, d1.id)).summary == "ответ модели"
    assert (await repo.get_dialog(session, OWNER, d2.id)).summary == ""


async def test_callback_dialog_resolution_checks_owner(session):
    d = await repo.create_dialog(session, OWNER, "Мой")
    cb_owner = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=100)), data=f"rg:{d.id}")
    cb_alice = SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=100)), data=f"rg:{d.id}")
    assert (await _resolve_cb_dialog(cb_owner, session, OWNER, str(d.id))).id == d.id
    assert await _resolve_cb_dialog(cb_alice, session, ALICE, str(d.id)) is None


# --- миграция старой истории в диалог ---

async def test_migration_moves_legacy_history_into_dialog(tmp_path):
    db = tmp_path / "legacy.db"
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE settings (
            user_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY (user_id, key)
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, chat_id INTEGER,
            role TEXT, content TEXT, created_at DATETIME
        );
        INSERT INTO settings VALUES (1, 'history_summary', '"старое резюме"');
        INSERT INTO messages (user_id, chat_id, role, content)
            VALUES (1, 100, 'user', 'старое'), (1, 100, 'assistant', 'ответ');
    """)
    con.commit()
    con.close()

    engine = create_async_engine(f"sqlite+aiosqlite:///{db}")
    await migrate(engine, OWNER)
    await migrate(engine, OWNER)  # идемпотентно
    pool = async_sessionmaker(engine, expire_on_commit=False)
    async with pool() as s:
        dialogs = await repo.list_dialogs(s, OWNER)
        assert len(dialogs) == 1
        assert dialogs[0].title == "Основной"
        assert dialogs[0].summary == "старое резюме"
        assert [r.content for r in await repo.get_history(s, dialogs[0].id, 10)] == ["старое", "ответ"]
        assert await repo.get_setting(s, OWNER, "active_dialog:100") == dialogs[0].id
        assert await repo.get_setting(s, OWNER, "history_summary") is None
        assert (await repo.ensure_active_dialog(s, OWNER, 100)).id == dialogs[0].id
    await engine.dispose()

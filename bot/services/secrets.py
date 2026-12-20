"""API-ключи, добавленные через чат: шифрование, маскировка, удаление.

Мастер-ключ Fernet генерируется в data/secret.key при первом использовании
и лежит рядом с базой (попадает в тот же том). Сами ключи провайдеров
шифруются им и хранятся в таблице settings под префиксом provider_key:.
"""
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db.models import SettingRow

log = logging.getLogger(__name__)

KEY_PREFIX = "provider_key:"
# Провайдеры с фиксированными эндпоинтами — им /addkey принимает ключ.
# Ollama/compat/opencode требуют URL или CLI — остаются в .env.
CHAT_KEY_PROVIDERS = ("openai", "openrouter", "anthropic", "gemini")


def _master_key_path() -> Path:
    db_dir = os.path.dirname(get_settings().db_path) or "."
    Path(db_dir).mkdir(parents=True, exist_ok=True)
    return Path(db_dir) / "secret.key"


def _fernet() -> Fernet:
    path = _master_key_path()
    if not path.exists():
        path.write_bytes(Fernet.generate_key())
        try:
            path.chmod(0o600)
        except OSError:
            pass  # Windows — права файлов не в POSIX-смысле
    return Fernet(path.read_bytes())


def mask(key: str) -> str:
    """Маска для отображения: никогда не показываем ключ целиком."""
    if not key:
        return "—"
    if len(key) <= 12:
        return "…" + key[-2:]
    return f"{key[:6]}…{key[-4:]}"


async def store_key(s: AsyncSession, provider: str, api_key: str) -> None:
    token = _fernet().encrypt(api_key.encode()).decode()
    await s.merge(SettingRow(key=KEY_PREFIX + provider, value=token))
    await s.commit()


async def delete_key(s: AsyncSession, provider: str) -> None:
    row = await s.get(SettingRow, KEY_PREFIX + provider)
    if row:
        await s.delete(row)
        await s.commit()


async def load_keys(s: AsyncSession) -> dict[str, str]:
    """{name: расшифрованный ключ} — только добавленные через чат."""
    out: dict[str, str] = {}
    f = _fernet()
    rows = await s.execute(select(SettingRow).where(SettingRow.key.like(KEY_PREFIX + "%")))
    for row in rows.scalars():
        name = row.key.removeprefix(KEY_PREFIX)
        try:
            out[name] = f.decrypt(row.value.encode()).decode()
        except InvalidToken:
            log.error("ключ %s не расшифровывается (мастер-ключ сменился?) — удалите и добавьте заново: /delkey %s", name, name)
    return out

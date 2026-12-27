"""Ключи и агрегаторы per-user: шифрование, маскировка, хранение.

Мастер-ключ Fernet генерируется в data/secret.key при первом использовании
и лежит рядом с базой. Сами ключи шифруются им и хранятся в таблицах
provider_keys / aggregators.
"""
import logging
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..db import repo

log = logging.getLogger(__name__)

# Провайдеры с фиксированными эндпоинтами — им /addkey принимает ключ.
CHAT_KEY_PROVIDERS = ("openai", "openrouter", "anthropic", "gemini", "groq")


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


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str | None:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        log.error("не расшифровывается (мастер-ключ сменился?) — удалите и добавьте заново")
        return None


def mask(key: str) -> str:
    """Маска для отображения: никогда не показываем ключ целиком."""
    if not key:
        return "—"
    if len(key) <= 12:
        return "…" + key[-2:]
    return f"{key[:6]}…{key[-4:]}"


# --- ключи провайдеров ---

async def store_key(s: AsyncSession, user_id: int, provider: str, api_key: str) -> None:
    await repo.store_key_row(s, user_id, provider, encrypt(api_key))


async def delete_key(s: AsyncSession, user_id: int, provider: str) -> None:
    await repo.delete_key_row(s, user_id, provider)


async def load_keys(s: AsyncSession, user_id: int) -> dict[str, str]:
    """{provider: расшифрованный ключ} — только добавленные пользователем."""
    out: dict[str, str] = {}
    for provider, token in (await repo.load_key_rows(s, user_id)).items():
        plain = decrypt(token)
        if plain:
            out[provider] = plain
    return out


# --- свои агрегаторы (OpenAI-совместимые endpoint'ы) ---

async def add_agg(s: AsyncSession, user_id: int, name: str, base_url: str, api_key: str) -> None:
    await repo.add_aggregator(s, user_id, name, base_url, encrypt(api_key))


async def delete_agg(s: AsyncSession, user_id: int, name: str) -> None:
    await repo.delete_aggregator(s, user_id, name)


async def load_aggs(s: AsyncSession, user_id: int) -> list[dict]:
    """[{name, base_url, api_key(plain)}] — расшифрованные агрегаторы пользователя."""
    out = []
    for row in await repo.list_aggregator_rows(s, user_id):
        plain = decrypt(row.api_key)
        if plain:
            out.append({"name": row.name, "base_url": row.base_url, "api_key": plain})
    return out

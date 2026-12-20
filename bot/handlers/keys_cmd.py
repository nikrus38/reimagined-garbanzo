"""Приём API-ключей через чат: /addkey, /delkey, /keys.

Безопасность:
- сообщение с ключом бот удаляет сразу (Bot API: боты могут удалять
  сообщения пользователя в приватном чате, до 48ч);
- подтверждение показывает только маску ключа и само удаляется через минуту;
- ключ шифруется (services.secrets, Fernet) и в логи не попадает.
"""
import asyncio
import contextlib

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.loader import load_catalog
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import LLMProvider
from ..providers.registry import make_provider
from ..services.secrets import CHAT_KEY_PROVIDERS, delete_key, load_keys, mask, store_key
from ..utils.tasks import spawn

router = Router(name="keys")

CONFIRM_TTL_S = 60

USAGE = (
    "Формат: /addkey <openai|openrouter|anthropic|gemini> <ключ>\n"
    "Сообщение с ключом я удалю сразу, подтверждение — через минуту.\n"
    "Ollama/compat/opencode настраиваются через .env (им нужен URL или CLI)."
)


async def _delete_later(msg: Message, delay: float) -> None:
    await asyncio.sleep(delay)
    with contextlib.suppress(Exception):
        await msg.delete()


def _env_map(cfg: Settings) -> dict[str, str]:
    return {
        "openai": cfg.openai_api_key,
        "openrouter": cfg.openrouter_api_key,
        "anthropic": cfg.anthropic_api_key,
        "gemini": cfg.gemini_api_key,
    }


async def keys_report(session: AsyncSession, providers: dict, cfg: Settings) -> tuple[str, dict]:
    """(текст списка ключей, chat_keys) — один источник для /keys и панели."""
    chat_keys = await load_keys(session)
    env_map = _env_map(cfg)
    lines = ["🔑 API-ключи", ""]
    for name in CHAT_KEY_PROVIDERS:
        if chat_keys.get(name):
            lines.append(f"✅ {name} — {mask(chat_keys[name])} (зашифрован)")
        elif env_map[name]:
            lines.append(f"✅ {name} — из .env")
        else:
            lines.append(f"⬜ {name} — нет")
    for name in sorted(providers):
        if name not in CHAT_KEY_PROVIDERS:
            lines.append(f"✅ {name} — из .env (URL/CLI)")
    lines += ["", "Сообщение с ключом я удаляю сразу после отправки."]
    return "\n".join(lines), chat_keys


async def _rebuild(session, catalog: CatalogStore, providers: dict, cfg: Settings) -> None:
    """Провайдеры пересобираются из env + чат-ключей (чат-ключи главнее), каталог обновляется."""
    chat_keys = await load_keys(session)
    env_map = _env_map(cfg)
    for name in CHAT_KEY_PROVIDERS:
        if chat_keys.get(name):
            providers[name] = make_provider(name, chat_keys[name])
        elif env_map[name]:
            providers[name] = make_provider(name, env_map[name])
        else:
            providers.pop(name, None)
    models, warnings = await load_catalog(providers)
    catalog.replace(models, warnings)


@router.message(Command("addkey"))
async def cmd_addkey(
    message: Message, command: CommandObject, session: AsyncSession,
    catalog: CatalogStore, providers: dict, cfg: Settings,
):
    args = (command.args or "").split()
    # Сообщение удаляем в любом случае: даже при ошибке формата в нём может быть ключ.
    with contextlib.suppress(Exception):
        await message.delete()

    if len(args) != 2 or args[0].lower() not in CHAT_KEY_PROVIDERS or len(args[1]) < 8:
        await message.answer(USAGE)
        return

    provider_name, key = args[0].lower(), args[1].strip()
    await store_key(session, provider_name, key)
    await _rebuild(session, catalog, providers, cfg)

    ok = await message.answer(
        f"🔐 Ключ {provider_name} сохранён ({mask(key)}).\n"
        "Хранится зашифрованным. Проверить: /keys"
    )
    spawn(_delete_later(ok, CONFIRM_TTL_S))


@router.message(Command("keys"))
async def cmd_keys(message: Message, session: AsyncSession, providers: dict, cfg: Settings):
    text, _ = await keys_report(session, providers, cfg)
    await message.answer(
        text + "\n\nДобавить: /addkey <провайдер> <ключ> · Удалить: /delkey <провайдер>"
    )


@router.message(Command("delkey"))
async def cmd_delkey(
    message: Message, command: CommandObject, session: AsyncSession,
    catalog: CatalogStore, providers: dict, cfg: Settings,
):
    name = (command.args or "").strip().lower()
    if name not in CHAT_KEY_PROVIDERS:
        await message.answer("Формат: /delkey <openai|openrouter|anthropic|gemini>")
        return
    await delete_key(session, name)
    await _rebuild(session, catalog, providers, cfg)
    env_map = _env_map(cfg)
    where = "остался из .env" if env_map[name] else "удалён полностью"
    await message.answer(f"🗑 Ключ {name}: {where}. Каталог обновлён.")

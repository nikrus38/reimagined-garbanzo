"""Свои ключи и агрегаторы через чат: /addkey, /keys, /delkey, /addagg, /listagg, /delagg.

Безопасность:
- сообщение с ключом бот удаляет сразу (до 48ч — Bot API позволяет в приватных чатах);
- подтверждение показывает только маску и само удаляется через минуту;
- ключ шифруется (services.secrets, Fernet) и в логи не попадает.
"""
import contextlib

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.registry import make_provider
from ..services import secrets as sec
from ..services import usercontext
from ..utils.tasks import spawn

router = Router(name="keys")

CONFIRM_TTL_S = 60

# зарезервированные имена — нельзя для своих агрегаторов (audit finding 7)
RESERVED_PROVIDER_NAMES = frozenset(
    {"openai", "openrouter", "anthropic", "gemini", "groq", "ollama", "opencode", "compat"}
)

USAGE = (
    "Формат: /addkey <openai|openrouter|anthropic|gemini|groq> <ключ>\n"
    "Сообщение с ключом я удалю сразу, подтверждение — через минуту."
)
AGG_USAGE = (
    "Формат: /addagg <имя> <base_url> <ключ>\n"
    "Любой OpenAI-совместимый API (DeepSeek, свой прокси, LM Studio…).\n"
    "Пример: /addagg deepseek https://api.deepseek.com/v1 sk-...\n"
    "Сообщение с ключом я удалю сразу."
)


async def _delete_later(msg: Message, delay: float) -> None:
    import asyncio
    await asyncio.sleep(delay)
    with contextlib.suppress(Exception):
        await msg.delete()


def _env_map(cfg: Settings) -> dict[str, str]:
    """env-ключи — только владелец их видит и использует."""
    return {
        "openai": cfg.openai_api_key,
        "openrouter": cfg.openrouter_api_key,
        "anthropic": cfg.anthropic_api_key,
        "gemini": cfg.gemini_api_key,
        "groq": cfg.groq_api_key,
    }


async def keys_report(session: AsyncSession, uid: int, cfg: Settings, providers: dict) -> tuple[str, dict]:
    """(текст списка ключей, chat_keys) — один источник для /keys и панели."""
    chat_keys = await sec.load_keys(session, uid)
    is_owner = uid == cfg.owner_id
    env_map = _env_map(cfg) if is_owner else {}
    lines = ["🔑 API-ключи", ""]
    for name in sec.CHAT_KEY_PROVIDERS:
        if chat_keys.get(name):
            lines.append(f"✅ {name} — {sec.mask(chat_keys[name])} (зашифрован)")
        elif is_owner and env_map[name]:
            lines.append(f"✅ {name} — из .env")
        else:
            lines.append(f"⬜ {name} — нет")
    aggs = await sec.load_aggs(session, uid)
    for a in aggs:
        lines.append(f"✅ {a['name']} — {a['base_url']} (агрегатор, {sec.mask(a['api_key'])})")
    lines += ["", "Сообщение с ключом я удаляю сразу после отправки."]
    return "\n".join(lines), chat_keys


async def _rebuild(session: AsyncSession, uid: int, catalog: CatalogStore,
                   cfg: Settings, providers: dict) -> None:
    """Пересобрать каталог пользователя после смены ключей/агрегаторов."""
    usercontext.invalidate_catalogs()
    fresh = await usercontext.get_catalog(session, cfg, uid, providers)
    catalog.replace(fresh.models, fresh.warnings)


@router.message(Command("addkey"))
async def cmd_addkey(message: Message, command: CommandObject, session: AsyncSession,
                     catalog: CatalogStore, providers: dict, cfg: Settings, uid: int):
    # audit finding 15: ключевые команды — только в приватных чатах
    if message.chat.type != "private":
        await message.answer("⚠️ Ключи добавляйте только в приватном чате с ботом — в группе сообщение не удаляется.")
        return
    args = (command.args or "").split()
    # Сообщение удаляем в любом случае: даже при ошибке формата в нём может быть ключ.
    with contextlib.suppress(Exception):
        await message.delete()

    if len(args) != 2 or args[0].lower() not in sec.CHAT_KEY_PROVIDERS or len(args[1]) < 8:
        await message.answer(USAGE)
        return

    provider_name, key = args[0].lower(), args[1].strip()
    await sec.store_key(session, uid, provider_name, key)
    providers[provider_name] = make_provider(provider_name, key)
    await _rebuild(session, uid, catalog, cfg, providers)

    ok = await message.answer(
        f"🔐 Ключ {provider_name} сохранён ({sec.mask(key)}).\n"
        "Хранится зашифрованным. Проверить: /keys"
    )
    spawn(_delete_later(ok, CONFIRM_TTL_S))


@router.message(Command("keys"))
async def cmd_keys(message: Message, session: AsyncSession, providers: dict,
                   cfg: Settings, uid: int):
    text, _ = await keys_report(session, uid, cfg, providers)
    await message.answer(
        text + "\n\nДобавить: /addkey <провайдер> <ключ> · Удалить: /delkey <провайдер>"
    )


@router.message(Command("delkey"))
async def cmd_delkey(message: Message, command: CommandObject, session: AsyncSession,
                     catalog: CatalogStore, providers: dict, cfg: Settings, uid: int):
    name = (command.args or "").strip().lower()
    if name not in sec.CHAT_KEY_PROVIDERS:
        await message.answer(f"Формат: /delkey <{'|'.join(sec.CHAT_KEY_PROVIDERS)}>")
        return
    await sec.delete_key(session, uid, name)
    providers.pop(name, None)
    if uid == cfg.owner_id:
        # у владельца env-ключ мог быть резервом — восстанавливаем
        env_map = _env_map(cfg)
        if env_map.get(name):
            providers[name] = make_provider(name, env_map[name])
    await _rebuild(session, uid, catalog, cfg, providers)
    await message.answer(f"🗑 Ключ {name} удалён. Каталог обновлён.")


# --- свои агрегаторы ---

@router.message(Command("addagg"))
async def cmd_addagg(message: Message, command: CommandObject, session: AsyncSession,
                     catalog: CatalogStore, providers: dict, cfg: Settings, uid: int):
    # audit finding 15: ключевые команды — только в приватных чатах
    if message.chat.type != "private":
        await message.answer("⚠️ Агрегаторы добавляйте только в приватном чате с ботом.")
        return
    args = (command.args or "").split(maxsplit=2)
    with contextlib.suppress(Exception):
        await message.delete()  # в сообщении ключ

    if len(args) != 3 or not args[1].startswith(("http://", "https://")) or len(args[2]) < 8:
        await message.answer(AGG_USAGE)
        return

    name, base_url, key = args[0].lower().strip(), args[1].strip(), args[2].strip()
    # SSRF fix (finding 7): запрет зарезервированных имён + приватных хостов
    from ..utils.urlguard import is_private_target
    if name in RESERVED_PROVIDER_NAMES:
        await message.answer(f"«{name}» — зарезервированное имя провайдера, выберите другое.")
        return
    if is_private_target(base_url):
        await message.answer("⚠️ base_url указывает на приватный/внутренний адрес — запрещено.")
        return
    await sec.add_agg(session, uid, name, base_url, key)
    from ..providers.openai_compat import OpenAICompatProvider
    providers[name] = OpenAICompatProvider(name, key, base_url=base_url)
    await _rebuild(session, uid, catalog, cfg, providers)

    ok = await message.answer(
        f"🔐 Агрегатор «{name}» сохранён ({base_url}, {sec.mask(key)}).\n"
        "Модели подтянутся в каталог автоматически (/refresh)."
    )
    spawn(_delete_later(ok, CONFIRM_TTL_S))


@router.message(Command("listagg"))
async def cmd_listagg(message: Message, session: AsyncSession, uid: int):
    aggs = await sec.load_aggs(session, uid)
    if not aggs:
        await message.answer("Агрегаторов нет. Добавить: /addagg <имя> <base_url> <ключ>")
        return
    lines = ["🔌 Ваши агрегаторы:", ""]
    for a in aggs:
        lines.append(f"· {a['name']} — {a['base_url']} ({sec.mask(a['api_key'])})")
    lines.append("\nУдалить: /delagg <имя>")
    await message.answer("\n".join(lines))


@router.message(Command("delagg"))
async def cmd_delagg(message: Message, command: CommandObject, session: AsyncSession,
                     catalog: CatalogStore, providers: dict, cfg: Settings, uid: int):
    name = (command.args or "").strip().lower()
    if not name:
        await message.answer("Формат: /delagg <имя>")
        return
    await sec.delete_agg(session, uid, name)
    providers.pop(name, None)
    await _rebuild(session, uid, catalog, cfg, providers)
    await message.answer(f"🗑 Агрегатор «{name}» удалён. Каталог обновлён.")

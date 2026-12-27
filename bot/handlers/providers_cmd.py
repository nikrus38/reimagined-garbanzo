"""Статус интеграций: свои ключи, свои агрегаторы, env-ключи (владелец)."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..services import secrets as sec

router = Router(name="providers")

TITLE = {
    "openai": "OpenAI (GPT, Whisper, картинки)",
    "openrouter": "OpenRouter — сотни моделей одним ключом",
    "anthropic": "Anthropic (Claude)",
    "gemini": "Google Gemini",
    "groq": "Groq (быстрые модели + бесплатный Whisper)",
}


@router.message(Command("providers"))
async def cmd_providers(message: Message, session: AsyncSession, cfg: Settings,
                        providers: dict, uid: int):
    keys = await sec.load_keys(session, uid)
    aggs = await sec.load_aggs(session, uid)
    lines = ["🔌 Ваши интеграции:"]
    for name, title in TITLE.items():
        if name in keys:
            lines.append(f"✅ {title} — свой ключ ({sec.mask(keys[name])})")
        elif name in providers and uid == cfg.owner_id:
            lines.append(f"✅ {title} — из .env (только ваш, владелец)")
        else:
            lines.append(f"⬜ {title}")
    if providers.get("ollama") and uid == cfg.owner_id:
        lines.append("✅ Ollama (локально) — из .env, только владелец")
    for a in aggs:
        lines.append(f"✅ {a['name']} — {a['base_url']} (свой агрегатор)")
    if not keys and not aggs and not (uid == cfg.owner_id and providers):
        lines.append("\nНичего не подключено — добавьте ключ: /panel → 🔑 Ключи → ➕")
    else:
        catalog_hint = "\nКаталог моделей построен из ваших ключей. Выбор: /model"
        lines.append(catalog_hint)
    await message.answer("\n".join(lines))

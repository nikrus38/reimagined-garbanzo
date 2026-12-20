"""Статус интеграций: какие провайдеры подключены и как добавить остальные."""
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from ..catalog.store import CatalogStore
from ..providers.base import LLMProvider

router = Router(name="providers")

# (имя в реестре, человекочитаемо, переменная .env)
KNOWN: list[tuple[str, str, str]] = [
    ("openai", "OpenAI (GPT, Whisper, картинки)", "OPENAI_API_KEY"),
    ("openrouter", "OpenRouter — сотни моделей одним ключом", "OPENROUTER_API_KEY"),
    ("anthropic", "Anthropic (Claude)", "ANTHROPIC_API_KEY"),
    ("gemini", "Google Gemini", "GEMINI_API_KEY"),
    ("ollama", "Ollama (локально, бесплатно)", "OLLAMA_BASE_URL"),
    ("opencode", "opencode (агент для кодинга)", "OPENCODE_ENABLED=1"),
]


@router.message(Command("providers"))
async def cmd_providers(message: Message, catalog: CatalogStore, providers: dict[str, LLMProvider]):
    lines = ["🔌 Интеграции:"]
    compat = [n for n in providers if n not in {k[0] for k in KNOWN}]
    for name, title, env in KNOWN:
        if name in providers:
            lines.append(f"✅ {title}")
        else:
            lines.append(f"⬜ {title} — добавьте {env} в .env и перезапустите")
    for name in compat:
        lines.append(f"✅ {name} (OpenAI-совместимый, COMPAT_BASE_URL)")
    if not providers:
        lines.append("\nНи один провайдер не настроен — бот не сможет отвечать.")
    else:
        lines.append(f"\nВсего моделей в каталоге: {len(catalog)} (обновить: /refresh)")
    for w in catalog.warnings:
        lines.append(f"⚠️ {w}")
    await message.answer("\n".join(lines))

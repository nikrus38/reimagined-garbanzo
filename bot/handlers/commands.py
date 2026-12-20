"""Базовые команды: /start, /help, /new, /refresh."""
from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.loader import load_catalog
from ..catalog.store import CatalogStore
from ..db import repo
from ..providers.base import LLMProvider

router = Router(name="commands")

HELP = "\n".join([
    "🤖 Личный ИИ-бот — справка",
    "",
    "Просто пишите сообщением — бот отвечает текущей моделью.",
    "Фото можно прислать прямо в чат (модель должна уметь 👁) или прочитать с него текст: /ocr.",
    "Голосовые распознаются автоматически (нужен OpenAI ключ).",
    "",
    "Модели:",
    "/model — выбрать модель (с бейджами возможностей)",
    "/models vision — каталог; фильтры: vision, ocr, image, tools, free, local",
    "/refresh — обновить каталог моделей",
    "",
    "Настройки:",
    "/panel — панель управления (мини-апп)",
    "/settings — переключатели (фото, голос, стриминг, память…)",
    "/system — системный промпт",
    "/temp 0.3 — температура",
    "/tokens 2048 — максимум токенов ответа",
    "/budget 5 — месячный лимит трат ($)",
    "",
    "Ключи провайдеров:",
    "/addkey openrouter <ключ> — добавить (сообщение с ключом удалю)",
    "/keys — список (маскированный), /delkey <провайдер> — удалить",
    "",
    "Прочее:",
    "/new — начать диалог заново (очистить память)",
    "/image — нарисовать картинку",
    "/usage, /balance — расходы",
    "/providers — статус интеграций",
])


@router.message(CommandStart())
async def cmd_start(message: Message, session: AsyncSession, catalog: CatalogStore, providers: dict[str, LLMProvider]):
    s = await repo.load_settings(session)
    model = catalog.find(s.get("current_model"))
    lines = [
        "🤖 Привет! Я твой личный ИИ-бот.",
    ]
    if model:
        lines.append(f"Модель: {model.name} {model.badges()}")
    if providers:
        lines.append(f"Провайдеры: {', '.join(providers)}")
    else:
        lines.append("⚠️ Ни один провайдер не настроен — заполните .env (см. /providers) и перезапустите.")
    lines += ["Память диалога: " + ("вкл" if s["memory"] else "выкл"), "", "Справка: /help"]
    await message.answer("\n".join(lines))


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("new"))
async def cmd_new(message: Message, session: AsyncSession):
    await repo.clear_history(session, message.chat.id)
    await message.answer("🧹 Память диалога очищена. Начинаем заново.")


@router.message(Command("panel"))
async def cmd_panel(message: Message, session: AsyncSession):
    """Мини-апп «Панель»: кнопка с web_app открывает её внутри Telegram."""
    url = await repo.get_setting(session, "panel_url")
    if url:
        await message.answer(
            "⚙️ Панель управления:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Открыть панель", web_app=WebAppInfo(url=url))],
            ]),
        )
    else:
        await message.answer(
            "Панель ещё не опубликована.\n"
            "На сервере запустите туннель: systemctl status telegram-ai-bot-tunnel\n"
            "(или задайте PANEL_PUBLIC_URL в .env, если есть домен)."
        )


@router.message(Command("refresh"))
async def cmd_refresh(message: Message, catalog: CatalogStore, providers: dict[str, LLMProvider]):
    status = await message.answer("🔄 Обновляю каталог…")
    models, warnings = await load_catalog(providers)
    catalog.replace(models, warnings)
    lines = [f"✅ Каталог обновлён: {len(models)} моделей."]
    lines += [f"⚠️ {w}" for w in warnings]
    await status.edit_text("\n".join(lines))

"""Базовые команды: /start, /help, /new, /refresh."""
from aiogram import Router
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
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
    "Фото — прямо в чат (модель должна уметь 👁) или прочитать текст: /ocr.",
    "Голосовые распознаются автоматически (нужен OpenAI ключ).",
    "",
    "Главное — панель кнопками: /panel (всё настраивается без команд)",
    "· 🧠 модель · 🔑 ключи · ⚙️ функции · 🎛 параметры · 🎭 стиль · 🧠 факты",
    "",
    "Контекст:",
    "пришли файл (PDF/TXT/MD/код) — разберу; /url <ссылка> — перескажу страницу;",
    "/web <запрос> — поиск (нужен TAVILY_API_KEY); /remember <факт> — долговременная память",
    "",
    "Модели:",
    "/model — выбрать (или из панели) · /models vision — каталог",
    "/refresh — обновить каталог",
    "",
    "Ключи (проще из панели, но можно командой):",
    "/addkey openrouter <ключ> — добавить, сообщение удалю",
    "/keys — маскированный список · /delkey <имя> — удалить",
    "",
    "Прочее:",
    "/new — очистить память · /image — картинка",
    "/usage — расходы · /balance — баланс и «на сколько хватит»",
    "/providers — интеграции",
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
    # Онбординг: главная кнопка — панель; без ключей — сразу добавление ключа
    if not providers:
        lines.append("\n⚠️ Пока ни один ИИ-провайдер не подключён.")
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🔑 Добавить API-ключ", callback_data="pnl:keys")],
            [InlineKeyboardButton(text="⚙️ Открыть панель", callback_data="pnl:main")],
        ])
    else:
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="⚙️ Панель управления", callback_data="pnl:main")],
        ])
    await message.answer("\n".join(lines), reply_markup=kb)


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("new"))
async def cmd_new(message: Message, session: AsyncSession):
    await repo.clear_history(session, message.chat.id)
    await message.answer("🧹 Память диалога очищена. Начинаем заново.")


@router.message(Command("refresh"))
async def cmd_refresh(message: Message, catalog: CatalogStore, providers: dict[str, LLMProvider]):
    status = await message.answer("🔄 Обновляю каталог…")
    models, warnings = await load_catalog(providers)
    catalog.replace(models, warnings)
    lines = [f"✅ Каталог обновлён: {len(models)} моделей."]
    lines += [f"⚠️ {w}" for w in warnings]
    await status.edit_text("\n".join(lines))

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
    "/web <запрос> — поиск без ключей; автопоиск — модель сама решает, когда искать",
    "(тумблер в Функциях); /remember <факт> — долговременная память",
    "при переполнении памяти старая часть сворачивается в резюме — ничего не теряется",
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
    "/history — показать историю · /new — очистить память",
    "/image — картинка · ответы можно 🔄 регенерировать и ▶️ продолжать",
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


@router.message(Command("new", "reset"))
async def cmd_new(message: Message, session: AsyncSession):
    await repo.clear_history(session, message.chat.id)
    await message.answer("🧹 Память диалога очищена. Начинаем заново.")


@router.message(Command("history"))
async def cmd_history(message: Message, session: AsyncSession):
    """Последние сообщения диалога + лимит памяти."""
    s = await repo.load_settings(session)
    rows = await repo.get_history(session, message.chat.id, 12)
    if not rows:
        await message.answer("История пуста. Лимит памяти: /panel → 🎛 Параметры.")
        return
    lines = [f"📜 Последние {len(rows)} сообщений (помню последние {s['history_limit']}):", ""]
    for r in rows:
        who = "🧑" if r.role == "user" else "🤖"
        text = r.content.replace("\n", " ")
        lines.append(f"{who} {text[:80]}{'…' if len(text) > 80 else ''}")
    lines.append("\n🧹 Очистить: /new")
    await message.answer("\n".join(lines))


@router.message(Command("refresh"))
async def cmd_refresh(message: Message, catalog: CatalogStore, providers: dict[str, LLMProvider]):
    status = await message.answer("🔄 Обновляю каталог…")
    models, warnings = await load_catalog(providers)
    catalog.replace(models, warnings)
    lines = [f"✅ Каталог обновлён: {len(models)} моделей."]
    lines += [f"⚠️ {w}" for w in warnings]
    await status.edit_text("\n".join(lines))

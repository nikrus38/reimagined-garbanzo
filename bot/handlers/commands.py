"""Базовые команды: /start (в т.ч. инвайт), /help, /new, /history, /refresh."""
import contextlib

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import first_usable
from ..config import Settings
from ..db import repo
from ..services import usercontext

router = Router(name="commands")

HELP = "\n".join([
    "🤖 Личный ИИ-бот — справка",
    "",
    "Просто пишите сообщением — бот отвечает текущей моделью.",
    "Фото — прямо в чат (модель должна уметь 👁) или /ocr — текст с фото.",
    "Голосовые распознаются автоматически (свой Groq-ключ или локально, 0₽).",
    "Файлы (PDF/TXT/MD/код) — кидайте в чат, разберу.",
    "",
    "Главное — панель: /panel или кнопка меню (мини-апп).",
    "· 🧑 Профиль (промпт, стили, факты) · ⚙️ Функции · 🔑 Ключи",
    "· 🧠 Модели (выбор и сравнение) · 💰 Баланс",
    "",
    "Модели: /model — выбрать · /models vision — каталог · /refresh — обновить",
    "",
    "Ключи (свои, шифруются):",
    "/addkey <openai|openrouter|anthropic|gemini|groq> <ключ> — добавить",
    "/keys — маскированный список · /delkey <имя> — удалить",
    "Свой агрегатор (OpenAI-совместимый):",
    "/addagg <имя> <base_url> <ключ> · /listagg · /delagg <имя>",
    "",
    "Контекст: /history — история · /new — очистить память",
    "/remember <факт> — долговременная память (переживает /new)",
    "",
    "Прочее: /image · /url <ссылка> · /web <запрос> (без ключей)",
    "/usage — расходы · /balance — баланс и «на сколько хватит»",
    "/providers — мои интеграции",
])


@router.message(CommandStart())
async def cmd_start(message: Message, command: CommandObject, session: AsyncSession,
                    cfg: Settings, uid: int):
    """Вход: владелец и белый список — статус; чужие — только с инвайт-кодом."""
    if uid != cfg.owner_id and not await repo.is_whitelisted(session, uid):
        code = (command.args or "").strip()
        if code and await repo.use_invite(session, code, uid):
            await message.answer(
                "🎉 Добро пожаловать! Вы в белом списке.\n\n"
                "Первый шаг — добавить свой API-ключ: панель → 🔑 Ключи → ➕\n"
                "(или командой: /addkey openrouter <ключ>). Настройте профиль — и бот ваш.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="⚙️ Открыть панель", callback_data="pnl:main")],
                ]),
            )
        else:
            await message.answer("🔒 Доступ по приглашению. Попросите инвайт-код у владельца бота.")
        return

    providers = await usercontext.get_providers(session, cfg, uid)
    catalog = await usercontext.get_catalog(session, cfg, uid, providers)
    s = await repo.load_settings(session, uid)
    model = catalog.find(s.get("current_model"))
    lines = ["🤖 Привет! Я твой ИИ-бот."]
    if model:
        lines.append(f"Модель: {model.name} {model.badges()}")
    kb_rows = [[InlineKeyboardButton(text="⚙️ Панель управления", callback_data="pnl:main")]]
    if not providers:
        lines.append("\n⚠️ Ни один провайдер не подключён — добавьте свой ключ.")
        kb_rows.insert(0, [InlineKeyboardButton(text="🔑 Добавить API-ключ", callback_data="pnl:keys")])
    await message.answer("\n".join(lines),
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("new", "reset"))
async def cmd_new(message: Message, session: AsyncSession, uid: int):
    await repo.clear_history(session, message.chat.id)
    await message.answer("🧹 Память диалога очищена. Начинаем заново.")


@router.message(Command("history"))
async def cmd_history(message: Message, session: AsyncSession, uid: int):
    """Последние сообщения диалога + лимит памяти."""
    s = await repo.load_settings(session, uid)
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
async def cmd_refresh(message: Message, session: AsyncSession, cfg: Settings, uid: int):
    usercontext.invalidate_catalogs()
    status = await message.answer("🔄 Обновляю каталог моделей…")
    providers = await usercontext.get_providers(session, cfg, uid)
    catalog = await usercontext.get_catalog(session, cfg, uid, providers)
    lines = [f"✅ Каталог обновлён: {len(catalog)} моделей."]
    lines += [f"⚠️ {w}" for w in catalog.warnings]
    with contextlib.suppress(Exception):
        await status.edit_text("\n".join(lines))

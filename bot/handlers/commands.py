"""Базовые команды и чаты Telegram: /start, /help, /chats, /new, /reset, /rename, /history, /refresh."""
import contextlib

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import first_usable
from ..config import Settings
from ..db import repo
from ..services import chat_service, usercontext

router = Router(name="commands")

CHAT_LIST_LIMIT = 20


class DialogStates(StatesGroup):
    wait_title = State()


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
    "Чаты и контекст:",
    "/chats — список чатов и переключение контекста",
    "/new [название] — новый чат · /reset — очистить память текущего",
    "/rename [название] — переименовать текущий чат",
    "/history — история текущего чата",
    "/remember <факт> — долговременная память (общая для всех чатов)",
    "",
    "Прочее: /image · /url <ссылка> · /web <запрос> (без ключей)",
    "/usage — расходы · /balance — баланс и «на сколько хватит»",
    "/providers — мои интеграции",
])


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _plural_messages(n: int) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return "сообщение"
    if n10 in (2, 3, 4) and n100 not in (12, 13, 14):
        return "сообщения"
    return "сообщений"


def _short(title: str, limit: int = 26) -> str:
    title = title or repo.DIALOG_DEFAULT_TITLE
    return title if len(title) <= limit else title[:limit - 1] + "…"


def _clean_title(text: str) -> str:
    return repo.clean_dialog_title(text)


async def _chats_payload(session: AsyncSession, uid: int, chat_id: int):
    active = await repo.ensure_active_dialog(session, uid, chat_id)
    dialogs = await repo.list_dialogs(session, uid, limit=CHAT_LIST_LIMIT)
    if all(d.id != active.id for d in dialogs):
        dialogs = [active, *dialogs[:CHAT_LIST_LIMIT - 1]]
    total = await repo.count_dialogs(session, uid)
    counts = await repo.dialog_counts(session, [d.id for d in dialogs])

    lines = ["💬 Ваши чаты", ""]
    for d in dialogs:
        mark = "✓" if d.id == active.id else " "
        n = counts.get(d.id, 0)
        lines.append(f"{mark} {d.title} · {n} {_plural_messages(n)}")
    if total > len(dialogs):
        lines.append(f"\nПоказаны последние {len(dialogs)} из {total}.")
    lines += ["", "Нажмите на чат, чтобы переключиться. У каждого чата свои история и контекст."]

    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(dialogs), 2):
        row = []
        for d in dialogs[i:i + 2]:
            mark = "✓ " if d.id == active.id else ""
            row.append(_btn(mark + _short(d.title, 24), f"dlg:open:{d.id}"))
        rows.append(row)
    rows.append([_btn("➕ Новый чат", "dlg:new")])
    rows.append([
        _btn("✏️ Переименовать", f"dlg:ren:{active.id}"),
        _btn("🗑 Удалить текущий", f"dlg:del:{active.id}"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


async def _render_chats(cb: CallbackQuery, session: AsyncSession, uid: int) -> None:
    if not cb.message:
        return
    text, kb = await _chats_payload(session, uid, cb.message.chat.id)
    with contextlib.suppress(Exception):
        await cb.message.edit_text(text, reply_markup=kb)


@router.message(StateFilter(DialogStates.wait_title), F.text)
async def on_dialog_title(message: Message, state: FSMContext, session: AsyncSession, uid: int):
    text = (message.text or "").strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer("Переименование отменено.")
        return
    data = await state.get_data()
    await state.clear()
    try:
        did = int(data.get("dialog_id"))
    except (TypeError, ValueError):
        await message.answer("Чат не найден. Откройте /chats.")
        return
    title = _clean_title(text)
    if not await repo.rename_dialog(session, uid, did, title):
        await message.answer("Чат не найден. Откройте /chats.")
        return
    await message.answer(f"✏️ Чат переименован: «{title}»")


# --- чаты: команды и inline-кнопки ---

@router.message(Command("chats"))
async def cmd_chats(message: Message, session: AsyncSession, uid: int):
    text, kb = await _chats_payload(session, uid, message.chat.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "dlg:list")
async def cb_chats_list(cb: CallbackQuery, state: FSMContext, session: AsyncSession, uid: int):
    await state.clear()
    await cb.answer()
    await _render_chats(cb, session, uid)


@router.callback_query(F.data == "dlg:cancel")
async def cb_chats_cancel(cb: CallbackQuery, state: FSMContext, session: AsyncSession, uid: int):
    await state.clear()
    await cb.answer("Отменено")
    await _render_chats(cb, session, uid)


@router.callback_query(F.data == "dlg:new")
async def cb_dialog_new(cb: CallbackQuery, session: AsyncSession, uid: int):
    if not cb.message:
        await cb.answer("Откройте /chats", show_alert=True)
        return
    dialog = await repo.create_dialog(session, uid)
    await repo.set_active_dialog(session, uid, cb.message.chat.id, dialog.id)
    await cb.answer("Новый чат создан")
    await _render_chats(cb, session, uid)


@router.callback_query(F.data.startswith("dlg:open:"))
async def cb_dialog_open(cb: CallbackQuery, session: AsyncSession, uid: int):
    if not cb.message:
        await cb.answer("Откройте /chats", show_alert=True)
        return
    try:
        did = int((cb.data or "").removeprefix("dlg:open:"))
    except ValueError:
        await cb.answer("Неверный чат", show_alert=True)
        return
    dialog = await repo.get_dialog(session, uid, did)
    if dialog is None or not await repo.set_active_dialog(session, uid, cb.message.chat.id, did):
        await cb.answer("Чат не найден", show_alert=True)
        return
    await cb.answer(f"Активный чат: {dialog.title}"[:190])
    await _render_chats(cb, session, uid)


@router.callback_query(F.data.startswith("dlg:ren:"))
async def cb_dialog_rename(cb: CallbackQuery, state: FSMContext, session: AsyncSession, uid: int):
    try:
        did = int((cb.data or "").removeprefix("dlg:ren:"))
    except ValueError:
        await cb.answer("Неверный чат", show_alert=True)
        return
    dialog = await repo.get_dialog(session, uid, did)
    if dialog is None:
        await cb.answer("Чат не найден", show_alert=True)
        return
    await state.set_state(DialogStates.wait_title)
    await state.update_data(dialog_id=dialog.id)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(
                f"✏️ Новое название для чата «{dialog.title}»:\n"
                "Отправьте название одним сообщением. Любая /команда — отмена.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_btn("Отмена", "dlg:cancel")]]),
            )


@router.callback_query(F.data.startswith("dlg:del:"))
async def cb_dialog_delete(cb: CallbackQuery, session: AsyncSession, uid: int):
    try:
        did = int((cb.data or "").removeprefix("dlg:del:"))
    except ValueError:
        await cb.answer("Неверный чат", show_alert=True)
        return
    if not cb.message:
        await cb.answer("Откройте /chats", show_alert=True)
        return
    dialog = await repo.get_dialog(session, uid, did)
    if dialog is None:
        await cb.answer("Чат не найден", show_alert=True)
        return
    if (cb.message.chat.id, dialog.id) in chat_service.STOP_EVENTS:
        await cb.answer("Сначала дождитесь ответа или нажмите Стоп", show_alert=True)
        return
    await cb.answer()
    with contextlib.suppress(Exception):
        await cb.message.edit_text(
            f"🗑 Удалить чат «{dialog.title}»?\n"
            "История и резюме этого чата будут потеряны. Остальные чаты останутся.",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [_btn("🗑 Да, удалить", f"dlg:delok:{dialog.id}")],
                [_btn("Отмена", "dlg:cancel")],
            ]),
        )


@router.callback_query(F.data.startswith("dlg:delok:"))
async def cb_dialog_delete_ok(cb: CallbackQuery, session: AsyncSession, uid: int):
    try:
        did = int((cb.data or "").removeprefix("dlg:delok:"))
    except ValueError:
        await cb.answer("Неверный чат", show_alert=True)
        return
    if not cb.message:
        await cb.answer("Откройте /chats", show_alert=True)
        return
    chat_id = cb.message.chat.id
    dialog = await repo.get_dialog(session, uid, did)
    if dialog is None:
        await cb.answer("Чат не найден", show_alert=True)
        return
    if (chat_id, dialog.id) in chat_service.STOP_EVENTS:
        await cb.answer("Сначала дождитесь ответа или нажмите Стоп", show_alert=True)
        return
    title = dialog.title
    await repo.delete_dialog(session, uid, did, chat_id=chat_id)
    await repo.ensure_active_dialog(session, uid, chat_id)
    await cb.answer(f"Чат «{title}» удалён"[:190])
    await _render_chats(cb, session, uid)


# --- базовые команды ---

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
    active = await repo.ensure_active_dialog(session, uid, message.chat.id)
    model = catalog.find(s.get("current_model"))
    lines = ["🤖 Привет! Я твой ИИ-бот."]
    if model:
        lines.append(f"Модель: {model.name} {model.badges()}")
    lines.append(f"Активный чат: «{active.title}» (/chats)")
    kb_rows = [
        [InlineKeyboardButton(text="⚙️ Панель управления", callback_data="pnl:main")],
        [InlineKeyboardButton(text="💬 Мои чаты", callback_data="dlg:list")],
    ]
    if not providers:
        lines.append("\n⚠️ Ни один провайдер не подключён — добавьте свой ключ.")
        kb_rows.insert(0, [InlineKeyboardButton(text="🔑 Добавить API-ключ", callback_data="pnl:keys")])
    await message.answer("\n".join(lines),
                         reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))


@router.message(Command("help"))
async def cmd_help(message: Message):
    await message.answer(HELP)


@router.message(Command("new"))
async def cmd_new(message: Message, command: CommandObject, session: AsyncSession, uid: int):
    title = _clean_title(command.args or "")
    dialog = await repo.create_dialog(session, uid, title=title)
    await repo.set_active_dialog(session, uid, message.chat.id, dialog.id)
    await message.answer(
        f"🆕 Новый чат: «{dialog.title}».\n"
        "Контекст переключён. Список чатов: /chats"
    )


@router.message(Command("reset", "clear"))
async def cmd_reset(message: Message, session: AsyncSession, uid: int):
    dialog = await repo.ensure_active_dialog(session, uid, message.chat.id)
    await repo.clear_dialog(session, uid, dialog.id)
    await message.answer(f"🧹 Память чата «{dialog.title}» очищена. Начинаем заново.")


@router.message(Command("rename"))
async def cmd_rename(message: Message, command: CommandObject, state: FSMContext,
                     session: AsyncSession, uid: int):
    dialog = await repo.ensure_active_dialog(session, uid, message.chat.id)
    title = _clean_title(command.args or "")
    if (command.args or "").strip():
        await repo.rename_dialog(session, uid, dialog.id, title)
        await message.answer(f"✏️ Чат переименован: «{title}»")
        return
    await state.set_state(DialogStates.wait_title)
    await state.update_data(dialog_id=dialog.id)
    await message.answer(
        f"✏️ Отправьте новое название для чата «{dialog.title}» одним сообщением.\n"
        "Любая /команда — отмена."
    )


@router.message(Command("history"))
async def cmd_history(message: Message, session: AsyncSession, uid: int):
    """Последние сообщения активного чата + лимит памяти."""
    s = await repo.load_settings(session, uid)
    dialog = await repo.ensure_active_dialog(session, uid, message.chat.id)
    rows = await repo.get_history(session, dialog.id, 12)
    if not rows:
        await message.answer(
            f"История чата «{dialog.title}» пуста. Лимит памяти: /panel → 🎛 Параметры."
        )
        return
    lines = [f"📜 Чат «{dialog.title}»: последние {len(rows)} сообщений "
             f"(помню последние {s['history_limit']}):", ""]
    for r in rows:
        who = "🧑" if r.role == "user" else "🤖"
        text = r.content.replace("\n", " ")
        lines.append(f"{who} {text[:80]}{'…' if len(text) > 80 else ''}")
    lines.append("\n💬 Другой чат: /chats · 🆕 Новый: /new · 🧹 Очистить: /reset")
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

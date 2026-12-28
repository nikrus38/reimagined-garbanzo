"""Панель управления в чате: одно сообщение с кнопками — все настройки per-user.

Дублирует TMA: здесь то же самое без мини-аппа.
Разделы: главное, функции, параметры (temp/top_p/токены/бюджет/промпт/стиль),
факты, ключи (+баланс), расходы, модель.
"""
import contextlib

from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import route, usable_models
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..keyboards import SETTINGS_META, models_kb
from ..services.secrets import CHAT_KEY_PROVIDERS, delete_key, load_keys, mask, store_key
from ..utils.tasks import spawn
from .keys_cmd import _delete_later, keys_report, _rebuild

router = Router(name="panel")

TEMP_STEP = 0.1


class PanelStates(StatesGroup):
    wait_system = State()
    wait_key = State()
    wait_fact = State()


# Пресеты системного промпта («стили»)
STYLES: dict[str, str] = {
    "Ассистент": "Ты — дружелюбный и полезный ассистент. Отвечай ясно, по делу, без воды.",
    "Программист": "Ты — опытный программист. Давай рабочий код с краткими пояснениями, "
                   "упоминай подводные камни и альтернативы.",
    "Переводчик": "Ты — переводчик. Переводи текст пользователя на русский, точно сохраняя "
                  "смысл и тон. Пиши только перевод, без комментариев.",
    "Критик": "Ты — строгий редактор. Разбирай текст пользователя: слабые места, логические "
              "ошибки, непонятные места — и предлагай, как улучшить.",
    "Учитель": "Ты — терпеливый преподаватель. Объясняй от простого к сложному, с примерами "
               "и короткими вопросами для проверки понимания.",
}


def _b(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _fmt_bool(v: bool) -> str:
    return "✅" if v else "❌"


def _back_kb(to: str = "pnl:main") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_b("◀️ Панель", to)]])


def _money(v: float) -> str:
    return "выключен" if not v else f"${v:.2f}"


# --- главное ---

def _main_text(s: dict, catalog: CatalogStore, providers: dict, spent: float) -> str:
    model = catalog.find(s.get("current_model"))
    if model is None:
        model_line = "не выбрана (бот возьмёт первую доступную)"
    else:
        mark = "" if route(model.slug, providers) else " ⚠️ нет ключа"
        model_line = f"{model.name} {model.badges()}{mark}"
    funcs = " · ".join(f"{_fmt_bool(s[k])} {label}" for k, label in SETTINGS_META)
    style = s.get("style_name") or ("свой" if s["system_prompt"] else "не задан")
    facts_n = len(s.get("memory_facts") or [])
    budget = "нет" if not s["budget_usd"] else f"${s['budget_usd']:.2f}"
    return "\n".join([
        "🤖 Панель управления",
        "",
        f"🧠 Модель: {model_line}",
        f"🔑 Провайдеры: {', '.join(sorted(providers)) or 'нет — добавьте ключ ниже'}",
        f"⚙️ {funcs}",
        f"🌡 Температура: {s['temperature']} · 🎯 Токены: {s['max_tokens'] or 'авто'}",
        f"🎭 Стиль: {style} · 🧠 Факты: {facts_n or '—'}",
        f"💵 Бюджет: {budget} · Потрачено за месяц: ${spent:.2f}",
        "",
        "Нажимайте кнопки — всё применяется сразу.",
    ])


def _main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [_b("🧠 Модель", "pnl:model"), _b("🔑 Ключи", "pnl:keys")],
        [_b("⚙️ Функции", "pnl:funcs"), _b("🎛 Параметры", "pnl:params")],
        [_b("🎭 Стиль", "pnl:style"), _b("🧠 Факты", "pnl:facts")],
        [_b("📊 Расходы", "pnl:usage"), _b("🧹 Очистить память", "pnl:clear")],
        [_b("💬 Мои чаты", "dlg:list"), _b("✖ Закрыть", "pnl:close")],
    ])


@router.message(Command("settings"))
@router.message(Command("panel"))
async def cmd_panel(message: Message, session: AsyncSession, catalog: CatalogStore,
                    providers: dict, uid: int):
    s = await repo.load_settings(session, uid)
    spent = await repo.month_cost(session, uid)
    await message.answer(_main_text(s, catalog, providers, spent), reply_markup=_main_kb())


async def _edit_main(cb: CallbackQuery, session: AsyncSession, uid: int,
                     catalog: CatalogStore, providers: dict):
    s = await repo.load_settings(session, uid)
    spent = await repo.month_cost(session, uid)
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(_main_text(s, catalog, providers, spent),
                                       reply_markup=_main_kb())


@router.callback_query(F.data == "pnl:main")
async def cb_main(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore,
                  providers: dict, uid: int):
    await cb.answer()
    await _edit_main(cb, session, uid, catalog, providers)


@router.callback_query(F.data == "pnl:close")
async def cb_close(cb: CallbackQuery):
    await cb.answer("Панель закрыта")
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.delete()


@router.callback_query(F.data == "pnl:model")
async def cb_model(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore,
                   providers: dict, uid: int):
    s = await repo.load_settings(session, uid)
    models = usable_models(catalog.models, providers)
    if not models:
        await cb.answer("Нет моделей — сначала добавьте ключ 🔑", show_alert=True)
        return
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(
                "🧠 Выбор модели:", reply_markup=models_kb(models, 0, s.get("current_model"), back=True)
            )


# --- функции (тумблеры) ---

def _funcs_kb(s: dict) -> InlineKeyboardMarkup:
    rows = [[_b(f"{_fmt_bool(s[k])} {label}", f"st:{k}")] for k, label in SETTINGS_META]
    rows.append([_b("◀️ Панель", "pnl:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "pnl:funcs")
async def cb_funcs(cb: CallbackQuery, session: AsyncSession, uid: int):
    s = await repo.load_settings(session, uid)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text("⚙️ Функции — нажмите, чтобы переключить:",
                                      reply_markup=_funcs_kb(s))


@router.callback_query(F.data.startswith("st:"))
async def cb_toggle(cb: CallbackQuery, session: AsyncSession, uid: int):
    key = cb.data.removeprefix("st:")
    if key not in dict(SETTINGS_META):
        await cb.answer("Неизвестная настройка", show_alert=True)
        return
    s = await repo.load_settings(session, uid)
    s[key] = not s[key]
    await repo.set_setting(session, uid, key, s[key])
    await cb.answer("Включено ✅" if s[key] else "Выключено ❌")
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_reply_markup(reply_markup=_funcs_kb(s))


# --- параметры ---

def _params_text(s: dict) -> str:
    sys_line = (s["system_prompt"][:60] + "…") if len(s["system_prompt"]) > 60 else s["system_prompt"]
    budget = "нет" if not s["budget_usd"] else f"${s['budget_usd']:.2f}"
    top_p = s.get("top_p") or 1.0
    return "\n".join([
        "🎛 Параметры",
        "",
        f"🌡 Температура: {s['temperature']}",
        f"🎯 top_p: {top_p if top_p != 1.0 else 'не задан'}",
        f"📏 Максимум токенов ответа: {s['max_tokens'] or 'авто'}",
        f"📝 Системный промпт: {sys_line or 'не задан'}",
        f"💵 Месячный бюджет: {budget} (кнопка ниже)",
    ])


def _params_kb(s: dict) -> InlineKeyboardMarkup:
    tok = s["max_tokens"] or 0
    top_p = s.get("top_p") or 1.0
    rows = [
        [_b("➖ холоднее", "tmp:-"), _b(f"{s['temperature']:.1f}", "noop"), _b("➕ горячее", "tmp:+")],
        [_b("0.9" if top_p != 0.9 else "0.9 ✅", "tp:0.9"),
         _b("0.95" if top_p != 0.95 else "0.95 ✅", "tp:0.95"),
         _b("Авто" if top_p == 1.0 else "Авто ✅", "tp:1.0")],
        [_b("512 ✅" if tok == 512 else "512", "tok:512"),
         _b("1024 ✅" if tok == 1024 else "1024", "tok:1024")],
        [_b("2048 ✅" if tok == 2048 else "2048", "tok:2048"),
         _b("4096 ✅" if tok == 4096 else "4096", "tok:4096")],
        [_b("Авто ✅" if not tok else "Авто", "tok:0")],
        [_b("📝 Задать промпт", "sys:set"), _b("🗑 Убрать промпт", "sys:off")],
        [_b("🎭 Стиль", "pnl:style")],
        [_b("💵 Бюджет", "bud:0")],
        [_b("◀️ Панель", "pnl:main")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_params(cb: CallbackQuery, session: AsyncSession, uid: int):
    s = await repo.load_settings(session, uid)
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(_params_text(s), reply_markup=_params_kb(s))


@router.callback_query(F.data == "pnl:params")
async def cb_params(cb: CallbackQuery, session: AsyncSession, uid: int):
    await cb.answer()
    await _edit_params(cb, session, uid)


@router.callback_query(F.data.startswith("tmp:"))
async def cb_temp(cb: CallbackQuery, session: AsyncSession, uid: int):
    s = await repo.load_settings(session, uid)
    delta = TEMP_STEP if cb.data == "tmp:+" else -TEMP_STEP
    value = max(0.0, min(2.0, round(s["temperature"] + delta, 1)))
    await repo.set_setting(session, uid, "temperature", value)
    await cb.answer(f"Температура: {value}")
    await _edit_params(cb, session, uid)


@router.callback_query(F.data.startswith("tp:"))
async def cb_top_p(cb: CallbackQuery, session: AsyncSession, uid: int):
    value = float(cb.data.removeprefix("tp:"))
    await repo.set_setting(session, uid, "top_p", value)
    await cb.answer(f"top_p: {value if value != 1.0 else 'не задан'}")
    await _edit_params(cb, session, uid)


@router.callback_query(F.data.startswith("tok:"))
async def cb_tokens(cb: CallbackQuery, session: AsyncSession, uid: int):
    value = int(cb.data.removeprefix("tok:"))
    await repo.set_setting(session, uid, "max_tokens", value)
    await cb.answer(f"Токены: {value or 'авто'}")
    await _edit_params(cb, session, uid)


@router.callback_query(F.data.startswith("bud:"))
async def cb_budget(cb: CallbackQuery, session: AsyncSession, uid: int):
    raw = cb.data.removeprefix("bud:")
    if raw == "0":
        s = await repo.load_settings(session, uid)
        cur = s["budget_usd"]
        await cb.answer()
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [_b("1$" if cur != 1 else "1$ ✅", "bud:1"),
             _b("5$" if cur != 5 else "5$ ✅", "bud:5"),
             _b("10$" if cur != 10 else "10$ ✅", "bud:10")],
            [_b("Выкл ✅" if not cur else "Выкл", "bud:off")],
            [_b("◀️ Параметры", "pnl:params")],
        ])
        if cb.message:
            with contextlib.suppress(Exception):
                await cb.message.edit_text(
                    f"💵 Месячный бюджет: {_money(cur)} — бот остановится при превышении",
                    reply_markup=kb,
                )
        return
    if raw == "off":
        await repo.set_setting(session, uid, "budget_usd", 0.0)
        await cb.answer("Бюджет выключен")
        return
    value = float(raw)
    await repo.set_setting(session, uid, "budget_usd", value)
    await cb.answer(f"Бюджет: {_money(value)}")


# --- системный промпт ---

@router.callback_query(F.data == "sys:set")
async def cb_sys_set(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.wait_system)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(
                "📝 Отправьте системный промпт одним сообщением.\n"
                "Любая /команда — отмена.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_b("Отмена", "sys:cancel")]]),
            )


@router.callback_query(F.data == "sys:cancel")
async def cb_sys_cancel(cb: CallbackQuery, state: FSMContext, session: AsyncSession, uid: int):
    await state.clear()
    await cb.answer("Отменено")
    await _edit_params(cb, session, uid)


@router.callback_query(F.data == "sys:off")
async def cb_sys_off(cb: CallbackQuery, session: AsyncSession, uid: int):
    await repo.set_setting(session, uid, "system_prompt", "")
    await repo.set_setting(session, uid, "style_name", "")
    await cb.answer("Промпт убран")
    await _edit_params(cb, session, uid)


@router.message(StateFilter(PanelStates.wait_system), F.text)
async def on_system_text(message: Message, state: FSMContext, session: AsyncSession, uid: int):
    text = (message.text or "").strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer("Отменено.")
        return
    await repo.set_setting(session, uid, "system_prompt", text)
    await repo.set_setting(session, uid, "style_name", "")
    await state.clear()
    await message.answer("📝 Системный промпт сохранён ✅\nНастройки: /panel")


# --- стили (пресеты промпта) ---

async def _edit_style(cb: CallbackQuery, session: AsyncSession, uid: int):
    s = await repo.load_settings(session, uid)
    cur = s.get("style_name") or ("(свой промпт)" if s["system_prompt"] else "—")
    lines = ["🎭 Стиль — пресет системного промпта:", "", f"Текущий: {cur}", ""]
    for name, prompt in STYLES.items():
        lines.append(f"· {name}: {prompt[:70]}…")
    rows = [[_b(f"{'✅ ' if name == cur else ''}{name}", f"stl:{name}")]
             for name in STYLES]
    rows.append([_b("📝 Свой", "sys:set")])
    rows.append([_b("◀️ Параметры", "pnl:params")])
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text("\n".join(lines),
                                       reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data == "pnl:style")
async def cb_style_view(cb: CallbackQuery, session: AsyncSession, uid: int):
    await cb.answer()
    await _edit_style(cb, session, uid)


@router.callback_query(F.data.startswith("stl:"))
async def cb_style(cb: CallbackQuery, session: AsyncSession, uid: int):
    name = cb.data.removeprefix("stl:")
    if name not in STYLES:
        await cb.answer("Неизвестный стиль", show_alert=True)
        return
    await repo.set_setting(session, uid, "system_prompt", STYLES[name])
    await repo.set_setting(session, uid, "style_name", name)
    await cb.answer(f"Стиль: {name}")
    await _edit_style(cb, session, uid)


# --- долговременная память (факты) ---

def _facts_kb(facts: list) -> InlineKeyboardMarkup:
    rows = [[_b(f"🗑 {i + 1}", f"ft:del:{i}")] for i in range(len(facts))]
    rows.append([_b("➕ Запомнить", "ft:add")])
    if facts:
        rows.append([_b("🗑🗑 Очистить всё", "ft:clear")])
    rows.append([_b("◀️ Панель", "pnl:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_facts(cb: CallbackQuery, session: AsyncSession, uid: int):
    s = await repo.load_settings(session, uid)
    facts = s.get("memory_facts") or []
    lines = ["🧠 Долговременная память — бот учитывает это в каждом ответе:", ""]
    if facts:
        lines += [f"{i + 1}. {f}" for i, f in enumerate(facts)]
    else:
        lines.append("пока пусто — нажмите «➕ Запомнить» или /remember <факт>")
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text("\n".join(lines), reply_markup=_facts_kb(facts))


@router.callback_query(F.data == "pnl:facts")
async def cb_facts_view(cb: CallbackQuery, session: AsyncSession, uid: int):
    await cb.answer()
    await _edit_facts(cb, session, uid)


@router.callback_query(F.data.startswith("ft:del:"))
async def cb_fact_del(cb: CallbackQuery, session: AsyncSession, uid: int):
    try:
        idx = int(cb.data.removeprefix("ft:del:"))
    except ValueError:
        await cb.answer("Плохой индекс", show_alert=True)
        return
    s = await repo.load_settings(session, uid)
    facts = list(s.get("memory_facts") or [])
    if 0 <= idx < len(facts):
        facts.pop(idx)
        await repo.set_setting(session, uid, "memory_facts", facts)
    await cb.answer("Убрано")
    await _edit_facts(cb, session, uid)


@router.callback_query(F.data == "ft:clear")
async def cb_facts_clear(cb: CallbackQuery, session: AsyncSession, uid: int):
    await repo.set_setting(session, uid, "memory_facts", [])
    await cb.answer("Память очищена")
    await _edit_facts(cb, session, uid)


@router.callback_query(F.data == "ft:add")
async def cb_fact_add(cb: CallbackQuery, state: FSMContext):
    await state.set_state(PanelStates.wait_fact)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(
                "🧠 Отправьте факт сообщением — бот будет учитывать его всегда.\n"
                "Например: «живу в Хельсинки, работаю бэкендером».",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_b("Отмена", "ft:cancel")]]),
            )


@router.callback_query(F.data == "ft:cancel")
async def cb_fact_cancel(cb: CallbackQuery, state: FSMContext, session: AsyncSession, uid: int):
    await state.clear()
    await cb.answer("Отменено")
    await _edit_facts(cb, session, uid)


@router.message(StateFilter(PanelStates.wait_fact), F.text)
async def on_fact_text(message: Message, state: FSMContext, session: AsyncSession, uid: int):
    text = (message.text or "").strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer("Отменено.")
        return
    s = await repo.load_settings(session, uid)
    facts = list(s.get("memory_facts") or [])
    facts.append(text[:500])
    await repo.set_setting(session, uid, "memory_facts", facts)
    await state.clear()
    await message.answer(f"🧠 Запомнил: «{text[:100]}»\nСписок и удаление: /panel → 🧠 Факты")


@router.message(Command("remember"))
async def cmd_remember(message: Message, command: CommandObject, session: AsyncSession, uid: int):
    fact = (command.args or "").strip()
    if not fact:
        await message.answer("Использование: /remember <факт>\nНапример: /remember живу в Хельсинки")
        return
    s = await repo.load_settings(session, uid)
    facts = list(s.get("memory_facts") or [])
    facts.append(fact[:500])
    await repo.set_setting(session, uid, "memory_facts", facts)
    await message.answer(f"🧠 Запомнил: «{fact[:100]}»")


# --- ключи ---

def _keys_kb(chat_keys: dict) -> InlineKeyboardMarkup:
    rows = []
    add = []
    for name, title in (("openai", "OpenAI"), ("openrouter", "OpenRouter"),
                        ("anthropic", "Anthropic"), ("gemini", "Gemini"), ("groq", "Groq")):
        add.append(_b(("🔁 " if name in chat_keys else "➕ ") + title, f"ky:add:{name}"))
        if len(add) == 2:
            rows.append(add)
            add = []
    if add:
        rows.append(add)
    rows.append([_b("💰 Баланс и запас хода", "pnl:balance")])
    if chat_keys:
        rows.append([_b("🗑 Удалить…", "ky:delview")])
    rows.append([_b("◀️ Панель", "pnl:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_keys(cb: CallbackQuery, session: AsyncSession, uid: int,
                     providers: dict, cfg: Settings):
    text, chat_keys = await keys_report(session, uid, cfg, providers)
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(text, reply_markup=_keys_kb(chat_keys))


@router.callback_query(F.data == "pnl:keys")
async def cb_keys(cb: CallbackQuery, session: AsyncSession, providers: dict, cfg: Settings,
                  uid: int):
    await cb.answer()
    await _edit_keys(cb, session, uid, providers, cfg)


@router.callback_query(F.data.startswith("ky:add:"))
async def cb_add_key(cb: CallbackQuery, state: FSMContext):
    name = cb.data.removeprefix("ky:add:")
    if name not in CHAT_KEY_PROVIDERS:
        await cb.answer("Неизвестный провайдер", show_alert=True)
        return
    await state.set_state(PanelStates.wait_key)
    await state.update_data(provider=name)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(
                f"🔑 Отправьте ключ {name} одним сообщением.\n"
                "Я сразу удалю его из чата и сохраню зашифрованным.",
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[_b("Отмена", "ky:cancel")]]),
            )


@router.callback_query(F.data == "ky:cancel")
async def cb_key_cancel(cb: CallbackQuery, state: FSMContext, session: AsyncSession,
                        providers: dict, cfg: Settings, uid: int):
    await state.clear()
    await cb.answer("Отменено")
    await _edit_keys(cb, session, uid, providers, cfg)


@router.message(StateFilter(PanelStates.wait_key), F.text)
async def on_key_text(message: Message, state: FSMContext, session: AsyncSession,
                      catalog: CatalogStore, providers: dict, cfg: Settings, uid: int):
    # удаляем сообщение всегда — в нём может быть ключ
    with contextlib.suppress(Exception):
        await message.delete()
    text = (message.text or "").strip()
    data = await state.get_data()
    name = data.get("provider")
    if not name or text.startswith("/"):
        await state.clear()
        if name:
            await message.answer("Отменено.")
        return
    if len(text) < 8:
        await message.answer("Похоже, это не ключ (слишком короткий). Отправьте ключ ещё раз или «Отмена».")
        return  # остаёмся в режиме ввода
    await store_key(session, uid, name, text)
    await _rebuild(session, uid, catalog, cfg, providers)
    await state.clear()
    ok = await message.answer(f"🔐 Ключ {name} сохранён ({mask(text)}). Хранится зашифрованным. ✅")
    spawn(_delete_later(ok, 60))


# нетекст во время ввода ключа/промпта/факта — отменяем состояние,
# НО удаляем сообщение (в нём может быть ключ на скриншоте — audit finding 18)
@router.message(StateFilter(PanelStates.wait_key))
@router.message(StateFilter(PanelStates.wait_system))
@router.message(StateFilter(PanelStates.wait_fact))
async def on_state_non_text(message: Message, state: FSMContext):
    with contextlib.suppress(Exception):
        await message.delete()  # finding 18: ключ не-текстом тоже удаляем
    await state.clear()
    await message.answer("Ввод отменён. Откройте панель заново: /panel")


@router.callback_query(F.data == "ky:delview")
async def cb_keys_del_view(cb: CallbackQuery, session: AsyncSession, uid: int):
    chat_keys = await load_keys(session, uid)
    if not chat_keys:
        await cb.answer("Добавленных через чат ключей нет", show_alert=True)
        return
    await cb.answer()
    rows = [[_b(f"🗑 {name}", f"ky:del:{name}")] for name in chat_keys]
    rows.append([_b("◀️ Ключи", "pnl:keys")])
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text("🔑 Удалить ключ (вернуть можно в любой момент):",
                                       reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.callback_query(F.data.startswith("ky:del:"))
async def cb_del_key(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore,
                     providers: dict, cfg: Settings, uid: int):
    name = cb.data.removeprefix("ky:del:")
    if name not in CHAT_KEY_PROVIDERS:
        await cb.answer("Неизвестный провайдер", show_alert=True)
        return
    await cb.answer(f"Ключ {name} удалён")  # ack сразу: rebuild ходит в сеть и долог
    await delete_key(session, uid, name)
    providers.pop(name, None)
    await _rebuild(session, uid, catalog, cfg, providers)
    await _edit_keys(cb, session, uid, providers, cfg)


@router.callback_query(F.data == "pnl:balance")
async def cb_balance_view(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore,
                          providers: dict, cfg: Settings, uid: int):
    from ..services.balance import render_report
    await cb.answer("Считаю…")
    text = await render_report(session, catalog, providers, cfg, uid)
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(text, reply_markup=_back_kb("pnl:keys"))


# --- память и расходы ---

@router.callback_query(F.data == "pnl:clear")
async def cb_clear(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore,
                   providers: dict, uid: int):
    title = ""
    if cb.message:
        dialog = await repo.ensure_active_dialog(session, uid, cb.message.chat.id)
        title = dialog.title
        await repo.clear_dialog(session, uid, dialog.id)
    await cb.answer(f"🧹 Память чата «{title}» очищена" if title else "🧹 Память диалога очищена")
    await _edit_main(cb, session, uid, catalog, providers)


@router.callback_query(F.data == "pnl:usage")
async def cb_usage(cb: CallbackQuery, session: AsyncSession, uid: int):
    from ..services.balance import usage_month_text
    rows = await repo.usage_month(session, uid)
    await cb.answer()
    if cb.message:
        with contextlib.suppress(Exception):
            await cb.message.edit_text(usage_month_text(rows), reply_markup=_back_kb())


# --- текстовые шорткаты ---

@router.message(Command("temp"))
async def cmd_temp(message: Message, command: CommandObject, session: AsyncSession, uid: int):
    args = (command.args or "").strip()
    if not args:
        await message.answer("Температура меняется кнопками: /panel → 🎛 Параметры")
        return
    try:
        value = float(args.replace(",", "."))
        if not 0 <= value <= 2:
            raise ValueError
    except ValueError:
        await message.answer("Нужно число от 0 до 2. Проще кнопками: /panel → 🎛 Параметры")
        return
    await repo.set_setting(session, uid, "temperature", value)
    await message.answer(f"Температура: {value} ✅")


@router.message(Command("tokens"))
async def cmd_tokens(message: Message, command: CommandObject, session: AsyncSession, uid: int):
    args = (command.args or "").strip()
    if not args:
        await message.answer("Лимит токенов меняется кнопками: /panel → 🎛 Параметры")
        return
    try:
        value = int(args)
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Нужно целое число. Проще кнопками: /panel → 🎛 Параметры")
        return
    await repo.set_setting(session, uid, "max_tokens", value)
    await message.answer(f"Максимум токенов: {value or 'по умолчанию'} ✅")


@router.message(Command("budget"))
async def cmd_budget(message: Message, command: CommandObject, session: AsyncSession, uid: int):
    args = (command.args or "").strip()
    if not args:
        await message.answer("Бюджет меняется кнопками: /panel → 🎛 Параметры → 💵 Бюджет")
        return
    try:
        value = float(args.replace(",", "."))
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Нужно число, например 5. Проще кнопками: /panel → 💵 Бюджет")
        return
    await repo.set_setting(session, uid, "budget_usd", value)
    await message.answer(f"Месячный лимит: {_money(value)} ✅")


@router.message(Command("system"))
async def cmd_system(message: Message, command: CommandObject, state: FSMContext,
                     session: AsyncSession, uid: int):
    args = (command.args or "").strip()
    if args.lower() in ("off", "нет", "убрать", "сброс"):
        await repo.set_setting(session, uid, "system_prompt", "")
        await repo.set_setting(session, uid, "style_name", "")
        await message.answer("Системный промпт убран.")
        return
    if args:
        await repo.set_setting(session, uid, "system_prompt", args)
        await repo.set_setting(session, uid, "style_name", "")
        await message.answer("Системный промпт сохранён ✅")
        return
    await state.set_state(PanelStates.wait_system)
    await message.answer("Отправьте системный промпт одним сообщением.\n/system off — убрать, /команда — отмена.")

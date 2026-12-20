"""Настройки: /settings (переключатели), /system, /temp, /tokens, /budget."""
from aiogram import F, Router
from aiogram.filters import Command, CommandObject, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.store import CatalogStore
from ..db import repo
from ..keyboards import SETTINGS_META, settings_kb

router = Router(name="settings")


class PromptStates(StatesGroup):
    wait_system = State()


async def _settings_text(s: dict, catalog: CatalogStore, providers: dict) -> str:
    model = catalog.find(s.get("current_model"))
    model_line = model.name if model else "первая доступная"
    sys_line = (s["system_prompt"][:80] + "…") if len(s["system_prompt"]) > 80 else s["system_prompt"]
    budget = "нет" if not s["budget_usd"] else f"${s['budget_usd']:.2f}"
    return "\n".join([
        "⚙️ Настройки",
        f"Модель: {model_line}",
        f"Системный промпт: {sys_line or '—'} (/system)",
        f"Температура: {s['temperature']} (/temp 0-2)",
        f"Макс. токенов: {s['max_tokens'] or 'по умолчанию'} (/tokens N)",
        f"Память: {s['history_limit']} сообщений",
        f"Бюджет месяца: {budget} (/budget N)",
        "",
        "Переключатели:",
    ])


@router.message(Command("settings"))
async def cmd_settings(message: Message, session: AsyncSession, catalog: CatalogStore, providers: dict):
    s = await repo.load_settings(session)
    await message.answer(await _settings_text(s, catalog, providers), reply_markup=settings_kb(s))


@router.callback_query(F.data.startswith("st:"))
async def cb_toggle(cb: CallbackQuery, session: AsyncSession):
    key = cb.data.removeprefix("st:")
    if key not in dict(SETTINGS_META):
        await cb.answer("Неизвестная настройка", show_alert=True)
        return
    s = await repo.load_settings(session)
    s[key] = not s[key]
    await repo.set_setting(session, key, s[key])
    await cb.answer("Включено ✅" if s[key] else "Выключено ❌")
    if cb.message:
        await cb.message.edit_reply_markup(reply_markup=settings_kb(s))


@router.message(Command("system"))
async def cmd_system(message: Message, command: CommandObject, state: FSMContext, session: AsyncSession):
    args = (command.args or "").strip()
    if args.lower() in ("off", "нет", "убрать", "сброс"):
        await repo.set_setting(session, "system_prompt", "")
        await message.answer("Системный промпт убран.")
        return
    if args:
        await repo.set_setting(session, "system_prompt", args)
        await message.answer("Системный промпт сохранён ✅")
        return
    await state.set_state(PromptStates.wait_system)
    await message.answer("Отправьте системный промпт одним сообщением.\n/system off — убрать, любая /команда — отмена.")


@router.message(StateFilter(PromptStates.wait_system), F.text)
async def on_system_text(message: Message, state: FSMContext, session: AsyncSession):
    text = (message.text or "").strip()
    if text.startswith("/"):
        await state.clear()
        await message.answer("Отменено.")
        return
    await repo.set_setting(session, "system_prompt", text)
    await state.clear()
    await message.answer("Системный промпт сохранён ✅")


@router.message(Command("temp"))
async def cmd_temp(message: Message, command: CommandObject, session: AsyncSession):
    args = (command.args or "").strip()
    if not args:
        s = await repo.load_settings(session)
        await message.answer(f"Температура: {s['temperature']}. Изменить: /temp 0-2")
        return
    try:
        value = float(args.replace(",", "."))
        if not 0 <= value <= 2:
            raise ValueError
    except ValueError:
        await message.answer("Нужно число от 0 до 2, например: /temp 0.3")
        return
    await repo.set_setting(session, "temperature", value)
    await message.answer(f"Температура: {value} ✅")


@router.message(Command("tokens"))
async def cmd_tokens(message: Message, command: CommandObject, session: AsyncSession):
    args = (command.args or "").strip()
    if not args:
        s = await repo.load_settings(session)
        cur = s["max_tokens"] or "по умолчанию"
        await message.answer(f"Максимум токенов ответа: {cur}. Изменить: /tokens 2048, /tokens 0 — сброс")
        return
    try:
        value = int(args)
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Нужно целое число, например: /tokens 2048")
        return
    await repo.set_setting(session, "max_tokens", value)
    await message.answer(f"Максимум токенов: {value or 'по умолчанию'} ✅")


@router.message(Command("budget"))
async def cmd_budget(message: Message, command: CommandObject, session: AsyncSession):
    args = (command.args or "").strip()
    if not args:
        s = await repo.load_settings(session)
        spent = await repo.month_cost(session)
        limit = "нет" if not s["budget_usd"] else f"${s['budget_usd']:.2f}"
        await message.answer(f"Бюджет: {limit}. Потрачено за месяц: ${spent:.2f}.\nЛимит: /budget 5 (доллары), /budget 0 — выключить")
        return
    try:
        value = float(args.replace(",", "."))
        if value < 0:
            raise ValueError
    except ValueError:
        await message.answer("Нужно число, например: /budget 5")
        return
    await repo.set_setting(session, "budget_usd", value)
    await message.answer(f"Месячный лимит: {'выключен' if not value else f'${value:.2f}'} ✅")

"""Каталог и выбор модели: /model, /models, колбэки выбора и страниц."""
from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.capabilities import Capability, ModelInfo
from ..catalog.router import usable_models
from ..catalog.store import CatalogStore
from ..db import repo
from ..keyboards import PAGE_SIZE, models_kb
from ..providers.base import LLMProvider

router = Router(name="models")

# Фильтры для /models <arg>
CAP_FILTERS: dict[str, Capability] = {
    "vision": Capability.VISION,
    "photo": Capability.VISION,
    "ocr": Capability.OCR,
    "image": Capability.IMAGE_GEN,
    "imagegen": Capability.IMAGE_GEN,
    "draw": Capability.IMAGE_GEN,
    "tools": Capability.TOOLS,
    "audio": Capability.AUDIO_INPUT,
    "voice": Capability.AUDIO_INPUT,
    "reasoning": Capability.REASONING,
    "think": Capability.REASONING,
}


def _cost_line(m: ModelInfo) -> str:
    if m.vendor == "ollama":
        return "бесплатно (локально)"
    if not m.input_cost and not m.output_cost:
        return "цена неизвестна"
    return f"${m.input_cost:.2f}/${m.output_cost:.2f} за 1M"


@router.message(Command("model"))
async def cmd_model(message: Message, session: AsyncSession, catalog: CatalogStore, providers: dict[str, LLMProvider], uid: int):
    s = await repo.load_settings(session, uid)
    models = usable_models(catalog.models, providers)
    if not models:
        await message.answer(
            "Нет доступных моделей: ни один провайдер не настроен.\n"
            "Добавьте ключ в .env (какой именно — подскажет /providers) и перезапустите бота."
        )
        return
    cur = catalog.find(s.get("current_model"))
    cur_line = cur.name if cur else "не выбрана (первая доступная)"
    pages = max(1, -(-len(models) // PAGE_SIZE))
    await message.answer(
        f"Текущая модель: {cur_line}\nКаталог: {len(models)} моделей · страницы 1–{pages}\n\nВыберите модель:",
        reply_markup=models_kb(models, 0, s.get("current_model"), back=True),
    )


@router.callback_query(F.data.startswith("mp:"))
async def cb_page(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore, providers: dict, uid: int):
    models = usable_models(catalog.models, providers)
    if not models:
        await cb.answer("Каталог пуст", show_alert=True)
        return
    page = int(cb.data.removeprefix("mp:"))
    s = await repo.load_settings(session, uid)
    if cb.message:
        await cb.message.edit_reply_markup(
            reply_markup=models_kb(models, page, s.get("current_model"), back=True)
        )
    await cb.answer()


@router.callback_query(F.data.startswith("ms:"))
async def cb_select(cb: CallbackQuery, session: AsyncSession, catalog: CatalogStore, providers: dict, uid: int):
    model = catalog.by_hash(cb.data.removeprefix("ms:"))
    if model is None:
        await cb.answer("Каталог обновился — откройте /model заново", show_alert=True)
        return
    if model.slug not in {m.slug for m in usable_models(catalog.models, providers)}:
        await cb.answer("Модель больше недоступна (нет ключа провайдера)", show_alert=True)
        return
    await repo.set_setting(session, uid, "current_model", model.slug)
    await cb.answer(f"Выбрано: {model.name}")
    if cb.message:
        await cb.message.edit_text(
            f"✅ Модель выбрана:\n\n{model.card()}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="◀️ Панель", callback_data="pnl:main")],
            ]),
        )


@router.message(Command("models"))
async def cmd_models(message: Message, command: CommandObject, catalog: CatalogStore, providers: dict):
    arg = (command.args or "").strip().lower()
    models = catalog.models
    header = f"📚 Каталог: {len(models)} моделей"

    if arg == "free":
        models = [m for m in models if not m.input_cost and not m.output_cost]
        header = f"📚 Бесплатные модели: {len(models)}"
    elif arg == "local":
        models = [m for m in models if m.vendor == "ollama"]
        header = f"📚 Локальные (Ollama): {len(models)}"
    elif arg in CAP_FILTERS:
        cap = CAP_FILTERS[arg]
        models = [m for m in models if cap in m.capabilities]
        header = f"📚 Модели с «{cap.value}»: {len(models)}"

    usable = {m.slug for m in usable_models(catalog.models, providers)}
    lines = [header]
    for m in models[:40]:
        mark = "" if m.slug in usable else "  (нет ключа)"
        lines.append(f"{'·' if m.slug in usable else '✗'} {m.badges()} {m.name}{mark} — {_cost_line(m)}")
    if len(models) > 40:
        lines.append(f"… и ещё {len(models) - 40}. Фильтр: /models vision | ocr | image | tools | free | local")
    lines.append("\nВыбрать: /model")
    await message.answer("\n".join(lines))


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()

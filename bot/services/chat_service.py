"""Оркестрация ответа: выбор модели, авто-маршрутизация, стриминг, история, расходы."""
import asyncio
import logging
import time

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..catalog.capabilities import Capability
from ..catalog.router import first_usable, route
from ..catalog.store import CatalogStore
from ..db import repo
from ..providers.base import ChatMessage, ChatRequest, LLMProvider, Part, ProviderError
from ..utils.telegram import send_long
from .cost import cost_usd

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 3800  # запас до жёсткого лимита 4096
ANSWER_TIMEOUT_S = 300


def _footer(model, in_tok: int, out_tok: int, cost: float) -> str:
    parts = [f"— {model.name}"]
    if in_tok or out_tok:
        parts.append(f"{in_tok}+{out_tok} ткн")
        if cost:
            parts.append(f"${cost:.4f}")
    return "  ·  ".join(parts)


def _regen_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Регенерировать", callback_data="rg")],
    ])


async def answer(
    message: Message,
    *,
    text: str,
    image_b64: str | None = None,
    mime: str = "image/jpeg",
    catalog: CatalogStore,
    providers: dict[str, LLMProvider],
    session,
    extra_note: str | None = None,
    save_user: bool = True,
) -> None:
    """Полный цикл: настройки -> модель -> запрос -> ответ + история + расходы."""
    s = await repo.load_settings(session)

    # --- выбор модели ---
    model = catalog.find(s.get("current_model")) or first_usable(catalog.models, providers)
    if model is None:
        await message.answer("Нет доступных моделей. Добавьте ключ в .env (см. /providers) и перезапустите бота.")
        return

    # --- фото: проверка возможности и авто-маршрутизация ---
    if image_b64 is not None:
        if not s["vision"]:
            await message.answer("📷 Обработка фото выключена. Включить: /settings")
            return
        if Capability.VISION not in model.capabilities:
            note = f"«{model.name}» не видит картинки"
            if not s["auto_route"]:
                await message.answer(f"{note}. Выберите vision-модель: /model")
                return
            alt = first_usable(catalog.models, providers, Capability.VISION)
            if alt is None:
                await message.answer(f"{note}, и vision-моделей среди подключённых нет (см. /models).")
                return
            model = alt
            extra_note = f"👁 авто-выбрана {alt.name}"

    # --- бюджет ---
    if s["budget_usd"] > 0:
        spent = await repo.month_cost(session)
        if spent >= s["budget_usd"]:
            await message.answer(
                f"💸 Месячный бюджет исчерпан: потрачено ${spent:.2f} из ${s['budget_usd']:.2f}. "
                f"Поднять лимит: /budget <сумма>"
            )
            return

    routed = route(model.slug, providers)
    if routed is None:
        await message.answer(f"«{model.name}» недоступна: нет провайдера с ключом. Другая модель: /model")
        return
    provider, api_model = routed

    # --- сборка сообщений ---
    msgs: list[ChatMessage] = []
    if s["system_prompt"]:
        msgs.append(ChatMessage("system", [Part(text=s["system_prompt"])]))
    if s["memory"]:
        for row in await repo.get_history(session, message.chat.id, s["history_limit"]):
            msgs.append(ChatMessage(row.role, [Part(text=row.content)]))
    parts = [Part(text=text)]
    if image_b64:
        parts.append(Part(kind="image", image_b64=image_b64, mime=mime))
    msgs.append(ChatMessage("user", parts))

    req = ChatRequest(
        model=api_model, messages=msgs,
        temperature=s["temperature"], max_tokens=s["max_tokens"] or None,
    )

    # --- запрос ---
    status = await message.answer(f"⏳ {extra_note}" if extra_note else "⏳ …")
    want_stream = s["streaming"] and provider.supports_stream
    try:
        async with asyncio.timeout(ANSWER_TIMEOUT_S):
            if want_stream:
                buf, in_tok, out_tok = await _stream(status, provider, req)
            else:
                result = await provider.chat(req)
                buf, in_tok, out_tok = result.text, result.input_tokens, result.output_tokens
    except (ProviderError, TimeoutError, asyncio.TimeoutError) as e:
        await status.edit_text(f"⚠️ {e}" if str(e) else "⚠️ Ошибка провайдера, попробуйте ещё раз.")
        return
    except Exception as e:  # noqa: BLE001 - незнакомая ошибка тоже должна доходить до юзера
        log.exception("provider call failed")
        await status.edit_text(f"⚠️ {e.__class__.__name__}: {e}")
        return

    if not buf.strip():
        await status.edit_text("⚠️ Пустой ответ модели. Попробуйте другую: /model")
        return

    # --- расходы и история ---
    cost = cost_usd(model, in_tok, out_tok)
    await repo.add_usage(session, model.slug, in_tok, out_tok, cost)
    if save_user:
        await repo.add_message(session, message.chat.id, "user", text + (" [фото]" if image_b64 else ""))
    await repo.add_message(session, message.chat.id, "assistant", buf)

    # --- финальный ответ ---
    full = buf + ("\n\n" + _footer(model, in_tok, out_tok, cost) if in_tok or out_tok else "")
    try:
        await send_long(status, full, parse_mode="Markdown" if s["markdown"] else None,
                        reply_markup=_regen_kb())
    except TelegramBadRequest:
        pass  # например, юзер удалил статус-сообщение; ответ уже потерян локально


async def _stream(status: Message, provider, req) -> tuple[str, int, int]:
    buf = ""
    in_tok = out_tok = 0
    last_edit = 0.0
    async for chunk in provider.chat_stream(req):
        if chunk.delta:
            buf += chunk.delta
            now = time.monotonic()
            if now - last_edit >= 2.0 and buf:
                try:
                    await status.edit_text(buf[:TELEGRAM_LIMIT])
                except TelegramBadRequest:
                    pass  # «message is not modified» и прочее — не критично
                last_edit = now
        if chunk.input_tokens or chunk.output_tokens:
            in_tok, out_tok = chunk.input_tokens, chunk.output_tokens
    return buf, in_tok, out_tok

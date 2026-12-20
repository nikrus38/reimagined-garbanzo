"""Оркестрация ответа: выбор модели, fallback, стриминг, история, расходы.

- «Бот думает»: пока модель молчит, статус живёт анимацией; дальше статус
  «превращается» в ответ (стриминг) или удаляется и ответ приходит новым
  сообщением (без стриминга).
- ⏹ Стоп: кнопка на статус-сообщении отменяет генерацию.
- Fallback: при ошибке модели бот пробует другие доступные (если включён
  автовыбор), максимум 3 кандидата.
- Файлы и страницы: context_extra попадает в запрос, но не в историю.
- Факты о пользователе: инжектятся системным сообщением при каждом запросе.
"""
import asyncio
import contextlib
import logging
import time

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..catalog.capabilities import Capability, ModelInfo
from ..catalog.router import first_usable, route, usable_models
from ..catalog.store import CatalogStore
from ..db import repo
from ..providers.base import ChatMessage, ChatRequest, LLMProvider, Part, ProviderError
from ..utils.telegram import send_long
from .cost import cost_usd

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 3800  # запас до жёсткого лимита 4096
ANSWER_TIMEOUT_S = 300
THINK_FRAMES = ("⏳ Думаю", "⏳ Думаю.", "⏳ Думаю..", "⏳ Думаю…")

# активные генерации по chat_id — для кнопки «Стоп»
STOP_EVENTS: dict[int, asyncio.Event] = {}


class GenerationStopped(Exception):
    """Пользователь нажал «Стоп»."""


def _footer(model, in_tok: int, out_tok: int, cost: float) -> str:
    parts = [f"— {model.name}"]
    if in_tok or out_tok:
        parts.append(f"{in_tok}+{out_tok} ткн")
        if cost:
            parts.append(f"${cost:.4f}")
    return "  ·  ".join(parts)


def _regen_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Регенерировать", callback_data="rg"),
         InlineKeyboardButton(text="▶️ Продолжить", callback_data="cont")],
    ])


def _stop_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏹ Стоп", callback_data="stopgen")],
    ])


def _candidates(
    catalog: CatalogStore, providers: dict[str, LLMProvider],
    current: ModelInfo, need: Capability | None, limit: int = 3,
) -> list[ModelInfo]:
    """Текущая модель + запасные с нужной возможностью (чистая функция).

    Текущая попадает первой только если сама умеет то, что нужно (need).
    """
    out: list[ModelInfo] = []
    seen: set[str] = set()
    if route(current.slug, providers) and (need is None or need in current.capabilities):
        out.append(current)
        seen.add(current.slug)
    for m in usable_models(catalog.models, providers):
        if len(out) >= max(1, limit):
            break
        if m.slug in seen:
            continue
        if need is not None and need not in m.capabilities:
            continue
        out.append(m)
        seen.add(m.slug)
    return out


def _build_messages(
    s: dict, history_rows, text: str, image_b64: str | None = None,
    mime: str = "image/jpeg", context_extra: str | None = None,
) -> list[ChatMessage]:
    """Контекст запроса: промпт/факты + история + текущее сообщение.

    context_extra (файл, страница, результаты поиска) уходит в запрос,
    но НЕ в историю — диалог не распухает.
    """
    msgs: list[ChatMessage] = []
    if s["system_prompt"]:
        msgs.append(ChatMessage("system", [Part(text=s["system_prompt"])]))
    facts = s.get("memory_facts") or []
    if facts:
        msgs.append(ChatMessage("system", [Part(
            text="Факты о пользователе (учитывай всегда):\n— " + "\n— ".join(facts)
        )]))
    if s["memory"]:
        for row in history_rows:
            msgs.append(ChatMessage(row.role, [Part(text=row.content)]))
    parts = [Part(text=text)]
    if context_extra:
        parts.append(Part(text=context_extra))
    if image_b64:
        parts.append(Part(kind="image", image_b64=image_b64, mime=mime))
    msgs.append(ChatMessage("user", parts))
    return msgs


def _start_thinking(status: Message, prefix: str):
    """Анимация ожидания, пока модель не сказала первого слова."""
    stop = asyncio.Event()

    async def animate():
        i = 0
        while not stop.is_set():
            with contextlib.suppress(TelegramBadRequest):
                await status.edit_text(
                    prefix + THINK_FRAMES[i % len(THINK_FRAMES)], reply_markup=_stop_kb()
                )
            i += 1
            with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=3.0)

    return stop, asyncio.create_task(animate())


async def _stop_thinking(stop: asyncio.Event, anim: asyncio.Task) -> None:
    stop.set()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(anim, timeout=5)


async def answer(
    message: Message,
    *,
    text: str,
    image_b64: str | None = None,
    mime: str = "image/jpeg",
    context_extra: str | None = None,
    catalog: CatalogStore,
    providers: dict[str, LLMProvider],
    session,
    extra_note: str | None = None,
    save_user: bool = True,
    save_label: str | None = None,
) -> None:
    """Полный цикл: настройки -> модель -> запрос -> ответ + история + расходы.

    save_label — что записать в историю вместо служебного text
    (например, «🔍 извлечение текста с фото» вместо самого промпта).
    """
    s = await repo.load_settings(session)
    chat_id = message.chat.id

    # --- выбор модели ---
    model = catalog.find(s.get("current_model")) or first_usable(catalog.models, providers)
    if model is None:
        await message.answer("Нет доступных моделей. Панель → 🔑 Ключи → ➕ (или .env, см. /providers).")
        return

    # --- фото: проверка возможности и авто-маршрутизация ---
    need: Capability | None = None
    if image_b64 is not None:
        if not s["vision"]:
            await message.answer("📷 Обработка фото выключена. Панель → ⚙️ Функции")
            return
        need = Capability.VISION
        if need not in model.capabilities:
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
                f"Поднять лимит: панель → 🎛 Параметры → 💵 Бюджет"
            )
            return

    # --- кандидаты: текущая + fallback (только при автовыборе) ---
    limit = 3 if s["auto_route"] else 1
    candidates = _candidates(catalog, providers, model, need, limit=limit)

    # --- сборка контекста ---
    history_rows = (
        await repo.get_history(session, chat_id, s["history_limit"]) if s["memory"] else []
    )
    msgs = _build_messages(s, history_rows, text, image_b64, mime, context_extra=context_extra)

    # --- генерация (анимация + кнопка «Стоп») ---
    prefix = f"{extra_note} " if extra_note else ""
    status = await message.answer(prefix + THINK_FRAMES[3], reply_markup=_stop_kb())
    stop_gen = asyncio.Event()
    STOP_EVENTS[chat_id] = stop_gen
    # shortcut: при двух одновременных генерациях в одном чате кнопка «Стоп»
    # отменяет последнюю; для личного бота не усложняем.
    stop_anim, anim = _start_thinking(status, prefix)

    buf = ""
    in_tok = out_tok = 0
    tried: list[str] = []
    last_err: Exception | None = None
    try:
        for cand in candidates:
            routed = route(cand.slug, providers)
            if routed is None:
                continue
            provider, api_model = routed
            req = ChatRequest(
                model=api_model, messages=msgs,
                temperature=s["temperature"],
                top_p=(s["top_p"] if s.get("top_p") and s["top_p"] != 1.0 else None),
                max_tokens=s["max_tokens"] or None,
            )
            want_stream = s["streaming"] and provider.supports_stream
            try:
                async with asyncio.timeout(ANSWER_TIMEOUT_S):
                    if want_stream:
                        buf, in_tok, out_tok = await _stream(
                            status, provider, req, stop_anim, anim, stop_gen
                        )
                    else:
                        result = await provider.chat(req)
                        if stop_gen.is_set():
                            raise GenerationStopped
                        buf, in_tok, out_tok = result.text, result.input_tokens, result.output_tokens
                model = cand
                break
            except GenerationStopped:
                raise
            except Exception as e:  # noqa: BLE001 - пробуем следующего кандидата
                tried.append(cand.name)
                last_err = e
                log.warning("модель %s не ответила: %s: %s", cand.slug, e.__class__.__name__, e)
                continue
        else:
            # все кандидаты упали
            await _stop_thinking(stop_anim, anim)
            names = ", ".join(tried) or "провайдер"
            detail = f": {last_err}" if last_err else ""
            await status.edit_text(f"⚠️ Не вышло ({names}){detail}. Попробуйте ещё раз или /model")
            return
    except GenerationStopped:
        await _stop_thinking(stop_anim, anim)
        with contextlib.suppress(TelegramBadRequest):
            await status.edit_text("⏹ Остановлено")
        return
    finally:
        # снимаем только СВОЙ event, чтобы не стереть более новую генерацию
        if STOP_EVENTS.get(chat_id) is stop_gen:
            STOP_EVENTS.pop(chat_id, None)

    await _stop_thinking(stop_anim, anim)

    if not buf.strip():
        with contextlib.suppress(TelegramBadRequest):
            await status.edit_text("⚠️ Пустой ответ модели. Другая модель: /model")
        return

    # --- расходы и история (context_extra не сохраняем) ---
    cost = cost_usd(model, in_tok, out_tok)
    await repo.add_usage(session, model.slug, in_tok, out_tok, cost)
    if save_user:
        await repo.add_message(session, chat_id, "user", save_label or (text + (" [фото]" if image_b64 else "")))
    await repo.add_message(session, chat_id, "assistant", buf)

    # --- финальный ответ ---
    full = buf + ("\n\n" + _footer(model, in_tok, out_tok, cost) if in_tok or out_tok else "")
    parse_mode = "Markdown" if s["markdown"] else None
    if want_stream:
        # статус «превращается» в ответ ИИ
        try:
            await send_long(status, full, parse_mode=parse_mode, reply_markup=_regen_kb())
        except TelegramBadRequest:
            pass  # например, юзер удалил статус-сообщение
    else:
        # «думает» удаляется — ответ приходит новым сообщением
        with contextlib.suppress(TelegramBadRequest):
            await status.delete()
        await send_long(None, full, parse_mode=parse_mode, reply_markup=_regen_kb(),
                        bot=message.bot, chat_id=chat_id)


async def _stream(
    status: Message, provider, req, stop_anim: asyncio.Event, anim: asyncio.Task,
    stop_gen: asyncio.Event,
):
    buf = ""
    in_tok = out_tok = 0
    last_edit = 0.0
    async for chunk in provider.chat_stream(req):
        if stop_gen.is_set():
            raise GenerationStopped
        if chunk.delta:
            buf += chunk.delta
            if not stop_anim.is_set():
                await _stop_thinking(stop_anim, anim)  # первое слово — гасим анимацию
            now = time.monotonic()
            if now - last_edit >= 2.0 and buf:
                try:
                    await status.edit_text(buf[:TELEGRAM_LIMIT], reply_markup=_stop_kb())
                except TelegramBadRequest:
                    pass  # «message is not modified» и прочее — не критично
                last_edit = now
        if chunk.input_tokens or chunk.output_tokens:
            in_tok, out_tok = chunk.input_tokens, chunk.output_tokens
    await _stop_thinking(stop_anim, anim)
    return buf, in_tok, out_tok

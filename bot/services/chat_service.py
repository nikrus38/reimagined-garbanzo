"""Оркестрация ответа: выбор модели, retry, компакция контекста, автопоиск,
стриминг, история, расходы.

Поток одного ответа:
1. настройки -> модель (+кандидаты fallback);
2. если история упёрлась в лимит — старая часть сворачивается в резюме
   (текущей моделью), вербbatim остаются последние COMPACT_KEEP сообщений;
3. если включён автопоиск — модели даётся инструмент web_search (встроенный,
   как MCP-tool): она сама решает, когда искать (до SEARCH_BUDGET раз);
4. запрос: retry на retriable-ошибки (429/5xx/timeout) той же моделью,
   затем fallback на следующего кандидата;
5. «думает»-анимация; статус превращается в ответ (стриминг) или удаляется;
6. финал рендерится в MarkdownV2 (telegramify-markdown) с fallback на plain.
"""
import asyncio
import contextlib
import json
import logging
import time

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from ..catalog.capabilities import Capability, ModelInfo
from ..catalog.router import first_usable, route, usable_models
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import (
    FETCH_URL_TOOL, WEB_SEARCH_TOOL, ChatMessage, ChatRequest, LLMProvider, Part, ProviderError,
)
from ..utils.telegram import send_long
from .cost import cost_usd
from .textimage import render_answer
from .urlfetch import fetch_page
from .websearch import format_results, web_search

log = logging.getLogger(__name__)

TELEGRAM_LIMIT = 3800  # запас до жёсткого лимита 4096
ANSWER_TIMEOUT_S = 300
THINK_FRAMES = ("⏳ Думаю", "⏳ Думаю.", "⏳ Думаю..", "⏳ Думаю…")
RETRY_PAUSE_S = 3
COMPACT_KEEP = 8      # сколько последних сообщений остаются вербbatim
SEARCH_BUDGET = 2     # максимум поисков на один ответ
FETCH_BUDGET = 2      # максимум открытий страниц на один ответ

RETRIABLE_MARKERS = (
    "429", "rate limit", "rate_limit", "ratelimit", "overloaded",
    "resource exhausted", "resource_exhausted", "502", "503", "504",
    "timeout", "timed out", "connection", "temporarily", "server_error",
)

# активные генерации по (telegram chat_id, dialog_id) — для кнопки «Стоп»
STOP_EVENTS: dict[tuple[int, int], asyncio.Event] = {}


class GenerationStopped(Exception):
    """Пользователь нажал «Стоп»."""


def _is_retriable(e: Exception) -> bool:
    """Временная ли ошибка (стоит повторить ту же модель). Чистая функция."""
    msg = str(e).lower()
    return any(k in msg for k in RETRIABLE_MARKERS)


def _footer(model, in_tok: int, out_tok: int, cost: float) -> str:
    parts = [f"— {model.name}"]
    if in_tok or out_tok:
        parts.append(f"{in_tok}+{out_tok} ткн")
        if cost:
            parts.append(f"${cost:.4f}")
    return "  ·  ".join(parts)


def _regen_kb(dialog_id: int | None = None) -> InlineKeyboardMarkup:
    suffix = f":{dialog_id}" if dialog_id is not None else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔄 Регенерировать", callback_data=f"rg{suffix}"),
         InlineKeyboardButton(text="▶️ Продолжить", callback_data=f"cont{suffix}")],
    ])


def _stop_kb(dialog_id: int | None = None) -> InlineKeyboardMarkup:
    suffix = f":{dialog_id}" if dialog_id is not None else ""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏹ Стоп", callback_data=f"stopgen{suffix}")],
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
    mime: str = "image/jpeg", context_extra: str | None = None, summary: str = "",
) -> list[ChatMessage]:
    """Контекст запроса: промпт/факты/резюме + история + текущее сообщение.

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
    if s["memory"] and summary:
        msgs.append(ChatMessage("system", [Part(
            text="Сводка более старой части диалога (актуальный контекст выше):\n" + summary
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


def _start_thinking(status: Message, prefix: str, dialog_id: int | None = None):
    """Анимация ожидания, пока модель не сказала первого слова."""
    stop = asyncio.Event()

    async def animate():
        i = 0
        while not stop.is_set():
            with contextlib.suppress(TelegramBadRequest):
                await status.edit_text(
                    prefix + THINK_FRAMES[i % len(THINK_FRAMES)], reply_markup=_stop_kb(dialog_id)
                )
            i += 1
            with contextlib.suppress(TimeoutError, asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=3.0)

    return stop, asyncio.create_task(animate())


async def _stop_thinking(stop: asyncio.Event, anim: asyncio.Task) -> None:
    stop.set()
    with contextlib.suppress(Exception):
        await asyncio.wait_for(anim, timeout=5)


async def _compact(
    session, uid: int, provider: LLMProvider, api_model: str, model: ModelInfo,
    dialog_id: int, rows, old_summary: str,
):
    """Свёртка: всё кроме последних COMPACT_KEEP сообщений -> резюме.

    Возвращает (укороченные rows, актуальное резюме). Резюме обновляется
    инкрементально (текущая сводка + новые сообщения). Ошибка свёртки
    не роняет ответ: продолжаем со старым контекстом.
    """
    transcript = "\n".join(f"{r.role}: {r.content}" for r in rows[:-COMPACT_KEEP])
    prompt = (
        "Обнови сводку диалога: сохрани важные факты, решения, имена, числа "
        "и открытые вопросы. Ответь только обновлённой сводкой, без вступлений.\n\n"
        f"Текущая сводка:\n{old_summary or '(пусто)'}\n\nНовые сообщения:\n{transcript}"
    )
    try:
        result = await provider.chat(ChatRequest(
            model=api_model, temperature=0.3, max_tokens=600,
            messages=[ChatMessage("user", [Part(text=prompt)])],
        ))
    except Exception as e:  # noqa: BLE001
        log.warning("компакция не удалась: %s: %s", e.__class__.__name__, e)
        return rows, old_summary
    if not result.text.strip():
        return rows, old_summary
    summary = result.text.strip()
    await repo.set_dialog_summary(session, uid, dialog_id, summary)
    await repo.add_usage(session, uid, model.slug, result.input_tokens, result.output_tokens,
                         cost_usd(model, result.input_tokens, result.output_tokens))
    await repo.keep_last_messages(session, dialog_id, COMPACT_KEEP)
    log.info("компакция диалога %s: %d -> %d сообщений", dialog_id, len(rows), COMPACT_KEEP)
    return rows[-COMPACT_KEEP:], summary


async def answer(
    message: Message,
    *,
    text: str,
    uid: int,
    image_b64: str | None = None,
    mime: str = "image/jpeg",
    context_extra: str | None = None,
    catalog: CatalogStore,
    providers: dict[str, LLMProvider],
    session,
    cfg: Settings,
    extra_note: str | None = None,
    save_user: bool = True,
    save_label: str | None = None,
    dialog_id: int | None = None,
) -> None:
    """Полный цикл: настройки -> модель -> запрос -> ответ + история + расходы.

    save_label — что записать в историю вместо служебного text
    (например, «🔍 извлечение текста с фото» вместо самого промпта).
    dialog_id — явный чат (кнопки под старыми ответами); иначе активный чат.
    """
    s = await repo.load_settings(session, uid)
    chat_id = message.chat.id
    if dialog_id is not None:
        dialog = await repo.get_dialog(session, uid, dialog_id)
    else:
        dialog = await repo.ensure_active_dialog(session, uid, chat_id)
    if dialog is None:
        await message.answer("Чат не найден. Откройте /chats и выберите другой.")
        return
    did = dialog.id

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
        spent = await repo.month_cost(session, uid)
        if spent >= s["budget_usd"]:
            await message.answer(
                f"💸 Месячный бюджет исчерпан: потрачено ${spent:.2f} из ${s['budget_usd']:.2f}. "
                f"Поднять лимит: панель → 🎛 Параметры → 💵 Бюджет"
            )
            return

    # --- кандидаты: текущая + fallback (только при автовыборе) ---
    limit = 3 if s["auto_route"] else 1
    candidates = _candidates(catalog, providers, model, need, limit=limit)

    # --- история + компакция (только активного диалога) ---
    history_rows = (
        await repo.get_history(session, did, s["history_limit"]) if s["memory"] else []
    )
    summary = dialog.summary or ""
    first_route = route(candidates[0].slug, providers) if candidates else None
    if (
        s["memory"] and len(history_rows) >= s["history_limit"]
        and first_route is not None
    ):
        history_rows, summary = await _compact(
            session, uid, first_route[0], first_route[1], candidates[0],
            did, history_rows, summary,
        )

    # --- сборка контекста ---
    msgs = _build_messages(s, history_rows, text, image_b64, mime, context_extra, summary)

    tools = [WEB_SEARCH_TOOL, FETCH_URL_TOOL] if s["web_auto"] else None
    search_budget = SEARCH_BUDGET
    fetch_budget = FETCH_BUDGET

    # --- генерация (анимация + кнопка «Стоп») ---
    prefix = f"{extra_note} " if extra_note else ""
    status = await message.answer(prefix + THINK_FRAMES[3], reply_markup=_stop_kb(did))
    stop_gen = asyncio.Event()
    stop_key = (chat_id, did)
    STOP_EVENTS[stop_key] = stop_gen
    # две генерации в одном диалоге: кнопка «Стоп» отменяет последнюю
    stop_anim, anim = _start_thinking(status, prefix, did)

    buf = ""
    in_tok = out_tok = 0
    tried: list[str] = []
    last_err: Exception | None = None
    # провайдеры, чей стрим не разбирает tool-call дельты: авто-инструмент -> нестрим
    tool_no_stream = ("anthropic", "gemini")
    want_stream = False
    try:
        answered = False
        for cand in candidates:
            routed = route(cand.slug, providers)
            if routed is None:
                continue
            provider, api_model = routed
            current_msgs = msgs
            for attempt in (1, 2):  # retry той же модели на временной ошибке
                req = ChatRequest(
                    model=api_model, messages=current_msgs,
                    temperature=s["temperature"],
                    top_p=(s["top_p"] if s.get("top_p") and s["top_p"] != 1.0 else None),
                    max_tokens=s["max_tokens"] or None,
                    tools=tools if (search_budget > 0 or fetch_budget > 0) else None,
                )
                want_stream = (
                    s["streaming"] and provider.supports_stream
                    and not (tools and provider.name in tool_no_stream)
                )
                try:
                    while True:  # цикл инструмента: модель зовёт web_search
                        if want_stream:
                            part_buf, call_in, call_out, tcs = await _stream(
                                status, provider, req, stop_anim, anim, stop_gen, did
                            )
                            # с tool-call'ом buf — преамбула, ответ придёт следующим вызовом
                            buf = (buf if tcs else "") + part_buf
                        else:
                            result = await provider.chat(req)
                            call_in, call_out = result.input_tokens, result.output_tokens
                            buf, tcs = result.text, result.tool_calls
                        in_tok += call_in
                        out_tok += call_out
                        if not (tools and tcs and (search_budget > 0 or fetch_budget > 0)):
                            break
                        tc = tcs[0]
                        result_text = ""
                        if tc.name == "fetch_url":
                            if fetch_budget <= 0:
                                break
                            url = str(tc.args.get("url", "")).strip()
                            if not url:
                                break
                            await _stop_thinking(stop_anim, anim)
                            with contextlib.suppress(TelegramBadRequest):
                                await status.edit_text(
                                    f"🔗 Открываю: {url[:60]}…", reply_markup=_stop_kb(did)
                                )
                            try:
                                content = await fetch_page(url, limit=40_000)
                                result_text = content or "(на странице нет текста)"
                            except Exception as e:  # noqa: BLE001
                                log.warning("fetch_url упал: %s", e.__class__.__name__)
                                result_text = f"не удалось открыть: {e.__class__.__name__}"
                            fetch_budget -= 1
                            call_id = tc.id or f"fetch_url:{fetch_budget}"
                        else:
                            if search_budget <= 0:
                                break
                            query = str(tc.args.get("query", "")).strip()
                            if not query:
                                break
                            await _stop_thinking(stop_anim, anim)
                            with contextlib.suppress(TelegramBadRequest):
                                await status.edit_text(
                                    f"🔍 Ищу: {query[:60]}…", reply_markup=_stop_kb(did)
                                )
                            try:
                                results = await web_search(cfg, query, 5, owner=uid == cfg.owner_id)
                            except Exception as e:  # noqa: BLE001
                                log.warning("web_search упал: %s", e.__class__.__name__)
                                results = []
                            result_text = format_results(results) or "(поиск не дал результатов)"
                            search_budget -= 1
                            call_id = tc.id or f"{tc.name}:{search_budget}"
                        current_msgs = current_msgs + [
                            ChatMessage("tool_call", [], tool_id=call_id, tool_name=tc.name,
                                        tool_args=json.dumps(tc.args, ensure_ascii=False)),
                            ChatMessage("tool_result", [Part(text=result_text)], tool_id=call_id,
                                        tool_name=tc.name),
                        ]
                        req = ChatRequest(
                            model=api_model, messages=current_msgs,
                            temperature=s["temperature"],
                            top_p=(s["top_p"] if s.get("top_p") and s["top_p"] != 1.0 else None),
                            max_tokens=s["max_tokens"] or None,
                            tools=tools if (search_budget > 0 or fetch_budget > 0) else None,
                        )
                    answered = True
                    model = cand
                    break
                except GenerationStopped:
                    raise
                except Exception as e:  # noqa: BLE001
                    if attempt == 1 and _is_retriable(e):
                        log.warning("временная ошибка (%s), повтор через %ss",
                                    e.__class__.__name__, RETRY_PAUSE_S)
                        with contextlib.suppress(TelegramBadRequest):
                            await status.edit_text("⏳ Повторяю…", reply_markup=_stop_kb(did))
                        await asyncio.sleep(RETRY_PAUSE_S)
                        continue
                    tried.append(cand.name)
                    last_err = e
                    # лог: только класс и модель, НЕ тело ошибки (audit finding 23)
                    log.warning("модель %s не ответила: %s", cand.slug, e.__class__.__name__)
                    break  # к следующему кандидату
            if answered:
                break
        if not answered:
            # все кандидаты упали
            await _stop_thinking(stop_anim, anim)
            names = ", ".join(tried) or "провайдер"
            detail = f": {last_err}" if last_err else ""
            with contextlib.suppress(TelegramBadRequest):
                await status.edit_text(f"⚠️ Не вышло ({names}){detail}. Попробуйте ещё раз или /model")
            return
    except GenerationStopped:
        await _stop_thinking(stop_anim, anim)
        with contextlib.suppress(TelegramBadRequest):
            await status.edit_text("⏹ Остановлено")
        return
    finally:
        # снимаем только СВОЙ event, чтобы не стереть более новую генерацию
        if STOP_EVENTS.get(stop_key) is stop_gen:
            STOP_EVENTS.pop(stop_key, None)

    await _stop_thinking(stop_anim, anim)

    if not buf.strip():
        with contextlib.suppress(TelegramBadRequest):
            await status.edit_text("⚠️ Пустой ответ модели. Другая модель: /model")
        return

    # --- расходы и история (context_extra не сохраняем) ---
    cost = cost_usd(model, in_tok, out_tok)
    await repo.add_usage(session, uid, model.slug, in_tok, out_tok, cost)
    alive = await repo.get_dialog(session, uid, did) is not None
    if alive:
        if save_user:
            await repo.add_message(
                session, uid, did, "user",
                save_label or (text + (" [фото]" if image_b64 else "")),
                chat_id=chat_id,
            )
        await repo.add_message(session, uid, did, "assistant", buf, chat_id=chat_id)
        if save_user:
            await repo.auto_title_dialog(session, uid, did, save_label or text)

    # --- финальный ответ (MarkdownV2 с fallback на plain) ---
    full = buf + ("\n\n" + _footer(model, in_tok, out_tok, cost) if in_tok or out_tok else "")
    parse_mode = "MarkdownV2" if s["markdown"] else None
    if want_stream:
        # статус «превращается» в ответ ИИ
        try:
            await send_long(status, full, parse_mode=parse_mode, reply_markup=_regen_kb(did))
        except TelegramBadRequest:
            pass  # например, юзер удалил статус-сообщение
    else:
        # «думает» удаляется — ответ приходит новым сообщением
        with contextlib.suppress(TelegramBadRequest):
            await status.delete()
        await send_long(None, full, parse_mode=parse_mode, reply_markup=_regen_kb(did),
                        bot=message.bot, chat_id=chat_id)

    # --- по желанию: тот же ответ картинкой/PDF (без нейросети) ---
    if s.get("render_image"):
        await _send_answer_image(
            message, buf, s.get("image_format") or "jpeg", light=(s.get("theme") == "light")
        )


async def _send_answer_image(message: Message, text: str, fmt: str, light: bool) -> None:
    """Рендер текста ответа в картинку/PDF и отправка следом. Ошибки не ломают ответ."""
    try:
        data = await asyncio.to_thread(render_answer, text, fmt, light)
    except Exception as e:  # noqa: BLE001
        log.warning("render answer image failed: %s", e.__class__.__name__)
        return
    try:
        if fmt == "pdf":
            await message.answer_document(BufferedInputFile(data, filename="answer.pdf"))
        else:
            ext = "png" if fmt == "png" else "jpg"
            await message.answer_photo(BufferedInputFile(data, filename=f"answer.{ext}"))
    except Exception as e:  # noqa: BLE001
        log.warning("send answer image failed: %s", e.__class__.__name__)


async def _stream(
    status: Message, provider, req, stop_anim: asyncio.Event, anim: asyncio.Task,
    stop_gen: asyncio.Event, dialog_id: int | None = None,
):
    buf = ""
    in_tok = out_tok = 0
    tool_calls = []
    last_edit = 0.0
    async for chunk in provider.chat_stream(req):
        if stop_gen.is_set():
            raise GenerationStopped
        if chunk.tool_calls:
            tool_calls = chunk.tool_calls
        if chunk.delta:
            buf += chunk.delta
            if not stop_anim.is_set():
                await _stop_thinking(stop_anim, anim)  # первое слово — гасим анимацию
            now = time.monotonic()
            if now - last_edit >= 2.0 and buf:
                try:
                    await status.edit_text(buf[:TELEGRAM_LIMIT], reply_markup=_stop_kb(dialog_id))
                except TelegramBadRequest:
                    pass  # «message is not modified» и прочее — не критично
                last_edit = now
        if chunk.input_tokens or chunk.output_tokens:
            in_tok, out_tok = chunk.input_tokens, chunk.output_tokens
    await _stop_thinking(stop_anim, anim)
    return buf, in_tok, out_tok, tool_calls

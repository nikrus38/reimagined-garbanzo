"""Веб-чат из панели: тот же контекст (промпт, факты, история), без стрима.

Отдельные диалоги (web_chats) — не смешиваются с Telegram-историей.
Поддерживает инструменты web_search / fetch_url, если включён автопоиск.
"""
import json
import logging

from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import first_usable, route
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo
from ..providers.base import (
    FETCH_URL_TOOL, WEB_SEARCH_TOOL, ChatMessage, ChatRequest, Part,
)
from .chat_service import FETCH_BUDGET, SEARCH_BUDGET, _build_messages, _candidates
from .cost import cost_usd
from .urlfetch import fetch_page
from .websearch import format_results, web_search

log = logging.getLogger(__name__)


async def send_message(
    session: AsyncSession, cfg: Settings, uid: int, chat, text: str,
    providers: dict, catalog: CatalogStore,
) -> dict:
    """Отправить сообщение в веб-чат. Возвращает dict с reply или error."""
    s = await repo.load_settings(session, uid)
    model = catalog.find(s.get("current_model")) or first_usable(catalog.models, providers)
    if model is None:
        return {"error": "Нет доступных моделей — добавьте ключ на вкладке «Ключи»."}

    if s["budget_usd"] > 0:
        spent = await repo.month_cost(session, uid)
        if spent >= s["budget_usd"]:
            return {"error": f"Месячный бюджет исчерпан (${spent:.2f} из ${s['budget_usd']:.2f})."}

    limit = 3 if s["auto_route"] else 1
    candidates = _candidates(catalog, providers, model, None, limit=limit)
    if not candidates:
        return {"error": "Модель недоступна — проверьте ключи на вкладке «Ключи»."}

    history = await repo.get_web_messages(session, chat.id, s["history_limit"])
    msgs = _build_messages(s, history, text, summary="")

    tools = [WEB_SEARCH_TOOL, FETCH_URL_TOOL] if s["web_auto"] else None
    search_budget, fetch_budget = SEARCH_BUDGET, FETCH_BUDGET

    buf = ""
    in_tok = out_tok = 0
    used = None
    last_err: Exception | None = None
    for cand in candidates:
        routed = route(cand.slug, providers)
        if routed is None:
            continue
        provider, api_model = routed
        current_msgs = msgs
        try:
            while True:
                req = ChatRequest(
                    model=api_model, messages=current_msgs,
                    temperature=s["temperature"],
                    top_p=(s["top_p"] if s.get("top_p") and s["top_p"] != 1.0 else None),
                    max_tokens=s["max_tokens"] or None,
                    tools=tools if (search_budget > 0 or fetch_budget > 0) else None,
                )
                res = await provider.chat(req)
                in_tok += res.input_tokens
                out_tok += res.output_tokens
                buf, tcs = res.text, res.tool_calls
                if not (tools and tcs and (search_budget > 0 or fetch_budget > 0)):
                    break
                tc = tcs[0]
                if tc.name == "fetch_url":
                    if fetch_budget <= 0:
                        break
                    url = str(tc.args.get("url", "")).strip()
                    if not url:
                        break
                    try:
                        content = await fetch_page(url, limit=40_000) or "(на странице нет текста)"
                    except Exception as e:  # noqa: BLE001
                        content = f"не удалось открыть: {e.__class__.__name__}"
                    fetch_budget -= 1
                    call_id = tc.id or f"fetch_url:{fetch_budget}"
                else:
                    if search_budget <= 0:
                        break
                    query = str(tc.args.get("query", "")).strip()
                    if not query:
                        break
                    try:
                        results = await web_search(cfg, query, 5, owner=uid == cfg.owner_id)
                    except Exception:  # noqa: BLE001
                        results = []
                    content = format_results(results) or "(поиск не дал результатов)"
                    search_budget -= 1
                    call_id = tc.id or f"{tc.name}:{search_budget}"
                current_msgs = current_msgs + [
                    ChatMessage("tool_call", [], tool_id=call_id, tool_name=tc.name,
                                tool_args=json.dumps(tc.args, ensure_ascii=False)),
                    ChatMessage("tool_result", [Part(text=content)], tool_id=call_id,
                                tool_name=tc.name),
                ]
            used = cand
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            log.warning("webchat: модель %s не ответила: %s", cand.slug, e.__class__.__name__)

    if used is None:
        detail = f": {last_err.__class__.__name__}" if last_err else ""
        return {"error": f"Модель не ответила{detail}. Попробуйте ещё раз."}
    if not buf.strip():
        return {"error": "Пустой ответ модели."}

    cost = cost_usd(used, in_tok, out_tok)
    await repo.add_usage(session, uid, used.slug, in_tok, out_tok, cost)
    await repo.add_web_message(session, chat.id, "user", text)
    await repo.add_web_message(session, chat.id, "assistant", buf)

    title = chat.title
    if title in ("", "Новый чат"):
        title = text.strip().replace("\n", " ")[:40] or "Новый чат"
        await repo.rename_web_chat(session, chat.id, title)

    return {"reply": buf, "model": used.name, "cost": round(cost, 6), "title": title}

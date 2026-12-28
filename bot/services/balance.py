"""Баланс ключей и «запас хода»: на сколько хватит выбранной модели.

Формула (цены в ModelInfo — $ за 1M токенов):
    cost_per_request = avg_in/1e6 * P_in + avg_out/1e6 * P_out
    requests_left    = balance / cost_per_request
    full_ctx_cost    = context_window/1e6 * P_in + avg_out/1e6 * P_out
    full_ctx_left    = balance / full_ctx_cost

Средний запрос берётся из реальной истории (repo.usage_avg);
если истории нет — прикидка DEFAULT_AVG_*.

Баланс через API отдаёт только OpenRouter (/credits). OpenAI/Anthropic/Gemini
ключи баланса не показывают — для них считаем локальный расход по журналу.
"""
import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.capabilities import ModelInfo
from ..catalog.router import first_usable
from ..catalog.store import CatalogStore
from ..config import Settings
from ..db import repo

OPENROUTER_CREDITS_URL = "https://openrouter.ai/api/v1/credits"

# прикидка «типового» запроса, пока истории нет
DEFAULT_AVG_IN = 1500
DEFAULT_AVG_OUT = 600


async def openrouter_credits(api_key: str) -> dict | None:
    """Остаток OpenRouter или None (ключ плохой / API недоступен)."""
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            resp = await http.get(
                OPENROUTER_CREDITS_URL, headers={"Authorization": f"Bearer {api_key}"}
            )
            resp.raise_for_status()
            data = resp.json().get("data", {})
    except Exception:  # noqa: BLE001
        return None
    if data.get("total_credits") is None:
        return None
    return {"total": float(data["total_credits"]), "used": float(data.get("total_usage") or 0)}


def estimate(balance: float, model: ModelInfo, avg_in: int, avg_out: int) -> dict:
    """Сколько запросов/полных контекстов хватит на баланс. Чистая функция."""
    cost_per_request = avg_in / 1e6 * model.input_cost + avg_out / 1e6 * model.output_cost
    full_cost = None
    if model.context_window:
        full_cost = model.context_window / 1e6 * model.input_cost + avg_out / 1e6 * model.output_cost
    return {
        "free": not model.input_cost and not model.output_cost,
        "cost_per_request": cost_per_request,
        "requests_left": (balance / cost_per_request) if cost_per_request > 0 else None,
        "full_context_cost": full_cost,
        "full_contexts_left": (balance / full_cost) if full_cost and full_cost > 0 else None,
    }


def usage_month_text(rows: list) -> str:
    """Текст отчёта «расходы за месяц» — один на /usage и панель."""
    if not rows:
        return "За этот месяц расходов ещё нет."
    lines = ["💸 Расходы за месяц:"]
    total = 0.0
    for model, in_tok, out_tok, cost in sorted(rows, key=lambda r: -r[3]):
        lines.append(f"· {model}: {in_tok}+{out_tok} ткн — ${cost:.4f}")
        total += cost
    lines.append(f"\nИтого: ${total:.4f}")
    return "\n".join(lines)


async def balance_data(
    session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings, uid: int
) -> dict:
    """Структурированные данные баланса и запаса хода (для панели и текста)."""
    s = await repo.load_settings(session, uid)
    out: dict = {"openrouter": None, "vendors": [], "local": "ollama" in providers, "model": None}

    left: float | None = None
    if "openrouter" in providers:
        creds = await openrouter_credits(providers["openrouter"].client.api_key)
        if creds:
            left = creds["total"] - creds["used"]
            out["openrouter"] = {"total": creds["total"], "used": creds["used"], "left": left}
        else:
            out["openrouter"] = {"error": True}

    # траты группируются по vendor-префиксу slug'а: у Gemini это "google"
    spend = await repo.spend_by_vendor_month(session, uid)
    vendor_spend = {"openai": spend.get("openai", 0), "anthropic": spend.get("anthropic", 0),
                    "gemini": spend.get("google", 0)}
    for vendor, title in (("openai", "OpenAI"), ("anthropic", "Anthropic"), ("gemini", "Google Gemini")):
        if vendor in providers:
            out["vendors"].append({"vendor": vendor, "title": title, "month": vendor_spend[vendor]})

    model = catalog.find(s.get("current_model")) or first_usable(catalog.models, providers)
    if model is not None:
        info: dict = {"name": model.name, "in": model.input_cost, "out": model.output_cost,
                      "context": model.context_window,
                      "free": not model.input_cost and not model.output_cost}
        if info["free"]:
            info["free_reason"] = "локальная" if model.vendor == "ollama" else "цены нет в каталоге"
        else:
            avg_in, avg_out, n = await repo.usage_avg(session, uid, model.slug)
            if not n:
                avg_in, avg_out = DEFAULT_AVG_IN, DEFAULT_AVG_OUT
                info["basis"] = "прикидка по типовому запросу, истории ещё нет"
            else:
                info["basis"] = f"по вашему среднему за {n} запросов"
            est = estimate(left if left is not None else 0.0, model, avg_in, avg_out)
            info.update({
                "avg_in": avg_in, "avg_out": avg_out,
                "cost_per_request": est["cost_per_request"],
                "requests_left": est["requests_left"],
                "full_context_cost": est["full_context_cost"],
                "full_contexts_left": est["full_contexts_left"],
            })
        out["model"] = info
    return out


def format_report(data: dict) -> str:
    """Текст для /balance из структурированных данных."""
    lines = ["💰 Баланс и запас хода", ""]
    orr = data.get("openrouter")
    if orr is not None:
        if orr.get("error"):
            lines.append("OpenRouter: баланс недоступен (проверьте ключ: /keys)")
        else:
            lines.append(
                f"OpenRouter: куплено ${orr['total']:.2f} · потрачено ${orr['used']:.2f} · "
                f"остаток ≈ ${orr['left']:.2f}"
            )
    for v in data["vendors"]:
        lines.append(f"{v['title']}: баланс API не отдаёт · через бота за месяц ${v['month']:.2f}")
    if data["local"]:
        lines.append("Ollama: локально, бесплатно")

    lines.append("")
    m = data.get("model")
    if m is None:
        lines.append("Модель не выбрана — выберите: /panel → Модель")
        return "\n".join(lines)
    if m["free"]:
        lines.append(f"🧠 {m['name']}: баланс не расходует ({m['free_reason']}).")
        return "\n".join(lines)
    left = orr.get("left") if orr and not orr.get("error") else None
    lines.append(f"🧠 {m['name']}: ${m['in']:.2f}/${m['out']:.2f} за 1M ткн (вх/вых)")
    lines.append(f"Средний запрос ≈ {m['avg_in']}+{m['avg_out']} ткн → ${m['cost_per_request']:.4f}/запрос ({m['basis']})")
    if m["context"] and m["full_context_cost"]:
        ctx_str = f"{m['context']:,}".replace(",", " ")
        lines.append(f"Полный контекст ({ctx_str} ткн) ≈ ${m['full_context_cost']:.2f}/запрос")
    if left is not None:
        if m["requests_left"] is not None:
            lines.append(f"📉 Остатка ${left:.2f} хватит примерно на {int(m['requests_left'])} запросов")
        if m["full_contexts_left"] is not None:
            lines.append(f"…или на {int(m['full_contexts_left'])} максимально плотных (полный контекст)")
    else:
        lines.append(
            "«На сколько хватит» посчитаю, когда известен баланс: "
            "пока его отдаёт только OpenRouter."
        )
    return "\n".join(lines)


async def render_report(
    session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings, uid: int
) -> str:
    """Текст для /balance и раздела панели: балансы + запас хода текущей модели."""
    return format_report(await balance_data(session, catalog, providers, cfg, uid))

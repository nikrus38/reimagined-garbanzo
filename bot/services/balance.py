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


async def render_report(
    session: AsyncSession, catalog: CatalogStore, providers: dict, cfg: Settings, uid: int
) -> str:
    """Текст для /balance и раздела панели: балансы + запас хода текущей модели."""
    s = await repo.load_settings(session, uid)
    lines = ["💰 Баланс и запас хода", ""]

    or_left: float | None = None
    if "openrouter" in providers:
        creds = await openrouter_credits(providers["openrouter"].client.api_key)
        if creds:
            or_left = creds["total"] - creds["used"]
            lines.append(
                f"OpenRouter: куплено ${creds['total']:.2f} · потрачено ${creds['used']:.2f} · "
                f"остаток ≈ ${or_left:.2f}"
            )
        else:
            lines.append("OpenRouter: баланс недоступен (проверьте ключ: /keys)")

    # траты группируются по vendor-префиксу slug'а: у Gemini это "google"
    spend = await repo.spend_by_vendor_month(session, uid)
    vendor_spend = {"openai": spend.get("openai", 0), "anthropic": spend.get("anthropic", 0),
                    "gemini": spend.get("google", 0)}
    for vendor, title in (("openai", "OpenAI"), ("anthropic", "Anthropic"), ("gemini", "Google Gemini")):
        if vendor in providers:
            lines.append(f"{title}: баланс API не отдаёт · через бота за месяц ${vendor_spend[vendor]:.2f}")
    if "ollama" in providers:
        lines.append("Ollama: локально, бесплатно")

    # --- запас хода текущей модели ---
    model = catalog.find(s.get("current_model")) or first_usable(catalog.models, providers)
    lines.append("")
    if model is None:
        lines.append("Модель не выбрана — выберите: /panel → 🧠 Модель")
        return "\n".join(lines)

    if not model.input_cost and not model.output_cost:
        why = "локальная" if model.vendor == "ollama" else "цены нет в каталоге"
        lines.append(f"🧠 {model.name}: баланс не расходует ({why}).")
        return "\n".join(lines)

    avg_in, avg_out, n = await repo.usage_avg(session, uid, model.slug)
    if not n:
        avg_in, avg_out = DEFAULT_AVG_IN, DEFAULT_AVG_OUT
        basis = "прикидка по типовому запросу, истории ещё нет"
    else:
        basis = f"по вашему среднему за {n} запросов"

    est = estimate(or_left if or_left is not None else 0.0, model, avg_in, avg_out)
    lines.append(f"🧠 {model.name}: ${model.input_cost:.2f}/${model.output_cost:.2f} за 1M ткн (вх/вых)")
    lines.append(f"Средний запрос ≈ {avg_in}+{avg_out} ткн → ${est['cost_per_request']:.4f}/запрос ({basis})")
    if model.context_window and est["full_context_cost"]:
        ctx_str = f"{model.context_window:,}".replace(",", " ")
        lines.append(f"Полный контекст ({ctx_str} ткн) ≈ ${est['full_context_cost']:.2f}/запрос")
    if or_left is not None:
        if est["requests_left"] is not None:
            lines.append(f"📉 Остатка ${or_left:.2f} хватит примерно на {int(est['requests_left'])} запросов")
        if est["full_contexts_left"] is not None:
            lines.append(f"…или на {int(est['full_contexts_left'])} максимально плотных (полный контекст)")
    else:
        lines.append(
            "«На сколько хватит» посчитаю, когда известен баланс: "
            "пока его отдаёт только OpenRouter."
        )
    return "\n".join(lines)

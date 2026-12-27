"""Швы: формула запаса хода + локальный учёт по вендорам."""
from bot.catalog.capabilities import ModelInfo
from bot.db import repo
from bot.services.balance import DEFAULT_AVG_IN, DEFAULT_AVG_OUT, estimate

GPT = ModelInfo(slug="openai/gpt-4o", name="GPT-4o",
                input_cost=2.5, output_cost=10.0, context_window=128_000)


# --- формула ---

def test_estimate_math():
    # 1000 вх * $2.5/1M + 500 вых * $10/1M = $0.0025 + $0.005 = $0.0075/запрос
    est = estimate(10.0, GPT, avg_in=1000, avg_out=500)
    assert abs(est["cost_per_request"] - 0.0075) < 1e-9
    assert abs(est["requests_left"] - 10.0 / 0.0075) < 1e-6  # ~1333 запроса
    # полный контекст: 128000 * $2.5/1M + 500 * $10/1M = $0.32 + $0.005
    assert abs(est["full_context_cost"] - 0.325) < 1e-9
    assert abs(est["full_contexts_left"] - 10.0 / 0.325) < 1e-6


def test_estimate_free_model():
    local = ModelInfo(slug="ollama/llama3.1:8b", name="Llama")
    est = estimate(5.0, local, avg_in=1000, avg_out=500)
    assert est["free"] is True
    assert est["cost_per_request"] == 0.0
    assert est["requests_left"] is None  # делить не на что — и не нужно


def test_estimate_zero_balance():
    est = estimate(0.0, GPT, avg_in=1000, avg_out=500)
    assert est["requests_left"] == 0.0


def test_defaults_reasonable():
    # прикидка должна давать вменяемую цену запроса для средней модели
    est = estimate(10.0, GPT, avg_in=DEFAULT_AVG_IN, avg_out=DEFAULT_AVG_OUT)
    assert 0.001 < est["cost_per_request"] < 0.05


def test_estimate_without_context_window():
    no_ctx = ModelInfo(slug="x/y", name="Y", input_cost=1.0, output_cost=2.0, context_window=0)
    est = estimate(10.0, no_ctx, avg_in=1000, avg_out=500)
    assert est["full_context_cost"] is None
    assert est["full_contexts_left"] is None
    assert est["requests_left"] is not None


# --- локальный учёт (repo) ---

async def test_usage_avg(session):
    assert await repo.usage_avg(session, 7, "openai/gpt-4o") == (0, 0, 0)
    await repo.add_usage(session, 7, "openai/gpt-4o", 1000, 500, 0.0075)
    await repo.add_usage(session, 7, "openai/gpt-4o", 2000, 1000, 0.015)
    await repo.add_usage(session, 7, "openai/gpt-4o", 3000, 1500, 0.0225)
    avg_in, avg_out, n = await repo.usage_avg(session, 7, "openai/gpt-4o")
    assert n == 3
    assert avg_in == 2000 and avg_out == 1000


async def test_spend_by_vendor_month(session):
    await repo.add_usage(session, 7, "openai/gpt-4o", 100, 50, 0.01)
    await repo.add_usage(session, 7, "openai/o3", 100, 50, 0.02)
    await repo.add_usage(session, 7, "anthropic/claude-x", 10, 10, 1.0)
    spend = await repo.spend_by_vendor_month(session, 7)
    assert spend["openai"] == 0.03
    assert spend["anthropic"] == 1.0
    assert "google" not in spend

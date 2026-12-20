"""Шов 4: стоимость запроса."""
from bot.catalog.capabilities import ModelInfo
from bot.services.cost import cost_usd


def test_cost_math():
    m = ModelInfo(slug="openai/gpt-4o", name="GPT-4o", input_cost=2.5, output_cost=10.0)
    # 1000 входных + 1000 выходных: 2.5/1e6*1000 + 10/1e6*1000
    assert abs(cost_usd(m, 1000, 1000) - 0.0125) < 1e-9


def test_zero_for_free_models():
    m = ModelInfo(slug="ollama/llama3.1:8b", name="Llama")
    assert cost_usd(m, 5000, 5000) == 0.0


def test_zero_tokens_zero_cost():
    m = ModelInfo(slug="x", name="X", input_cost=15.0, output_cost=75.0)
    assert cost_usd(m, 0, 0) == 0.0

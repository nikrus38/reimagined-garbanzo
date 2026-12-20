"""Стоимость запроса и бюджет."""


def cost_usd(model, input_tokens: int, output_tokens: int) -> float:
    """$ за запрос: цены в ModelInfo — $ за 1M токенов."""
    return input_tokens / 1e6 * model.input_cost + output_tokens / 1e6 * model.output_cost

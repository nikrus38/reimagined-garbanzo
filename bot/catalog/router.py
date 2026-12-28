"""Маршрутизация: канонический slug модели -> провайдер, который её обслужит.

Одна и та же модель часто доступна через несколько провайдеров
(gpt-4o — напрямую OpenAI или через OpenRouter). Выбираем нативного, если ключ есть,
иначе агрегатор.
"""
from .capabilities import Capability, ModelInfo
from ..providers.base import LLMProvider

# Приоритет провайдеров для каждого vendor-префикса slug'а.
NATIVE_PRIORITY: dict[str, tuple[str, ...]] = {
    "openai": ("openai", "openrouter"),
    "anthropic": ("anthropic", "openrouter"),
    "google": ("gemini", "openrouter"),
    "ollama": ("ollama",),
    "opencode": ("opencode",),
}
# Вендоры без нативного провайдера (meta-llama, deepseek, qwen, ...) — через OpenRouter.
FALLBACK: tuple[str, ...] = ("openrouter",)


def route(slug: str, providers: dict[str, LLMProvider]) -> tuple[LLMProvider, str] | None:
    """-> (провайдер, id модели в его API) или None, если никто не настроен."""
    vendor, _, model_id = slug.partition("/")
    chain = NATIVE_PRIORITY.get(vendor)
    if chain is None:
        # свой агрегатор или провайдер с именем = vendor (deepseek/…, groq/…)
        own = providers.get(vendor)
        if own is not None and vendor != "openrouter":
            return own, model_id
        chain = FALLBACK
    for pname in chain:
        provider = providers.get(pname)
        if provider is None:
            continue
        # OpenRouter принимает слаг целиком ("openai/gpt-4o"), нативные API — без префикса.
        return provider, (slug if pname == "openrouter" else model_id)
    return None


def usable_models(models: list[ModelInfo], providers: dict[str, LLMProvider]) -> list[ModelInfo]:
    """Модели, до которых есть настроенный путь."""
    return [m for m in models if route(m.slug, providers) is not None]


def first_usable(
    models: list[ModelInfo],
    providers: dict[str, LLMProvider],
    need: Capability | None = None,
) -> ModelInfo | None:
    """Первая доступная модель (опционально — с нужной возможностью)."""
    for m in usable_models(models, providers):
        if need is None or need in m.capabilities:
            return m
    return None

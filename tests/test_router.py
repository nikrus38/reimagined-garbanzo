"""Шов 2: slug модели -> провайдер, который её обслужит."""
from bot.catalog.capabilities import Capability, ModelInfo
from bot.catalog.router import first_usable, route, usable_models


class FakeProvider:
    def __init__(self, name: str):
        self.name = name


def _providers(**flags) -> dict:
    return {k: FakeProvider(k) for k, v in flags.items() if v}


def _m(slug, caps=None) -> ModelInfo:
    return ModelInfo(slug=slug, name=slug, capabilities=set(caps or []))


def test_native_openai_preferred():
    p = _providers(openai=True, openrouter=True)
    provider, api_id = route("openai/gpt-4o", p)
    assert provider.name == "openai"
    assert api_id == "gpt-4o"  # без vendor-префикса


def test_openrouter_fallback_gets_full_slug():
    p = _providers(openrouter=True)
    provider, api_id = route("openai/gpt-4o", p)
    assert provider.name == "openrouter"
    assert api_id == "openai/gpt-4o"


def test_anthropic_native_preferred():
    p = _providers(openrouter=True, anthropic=True)
    provider, api_id = route("anthropic/claude-sonnet-4", p)
    assert provider.name == "anthropic"
    assert api_id == "claude-sonnet-4"


def test_gemini_native_then_openrouter():
    p = _providers(gemini=True, openrouter=True)
    provider, api_id = route("google/gemini-2.5-flash", p)
    assert provider.name == "gemini"
    assert api_id == "gemini-2.5-flash"

    p2 = _providers(openrouter=True)
    _, api_id2 = route("google/gemini-2.5-flash", p2)
    assert api_id2 == "google/gemini-2.5-flash"


def test_unknown_vendor_goes_to_openrouter():
    p = _providers(openrouter=True)
    provider, api_id = route("deepseek/deepseek-chat", p)
    assert provider.name == "openrouter"
    assert api_id == "deepseek/deepseek-chat"


def test_own_aggregator_routed_by_vendor_name():
    # свой агрегатор с именем = vendor: deepseek/… идёт в него, а не в OpenRouter
    p = _providers(deepseek=True)
    provider, api_id = route("deepseek/deepseek-chat", p)
    assert provider.name == "deepseek"
    assert api_id == "deepseek-chat"


def test_own_aggregator_preferred_over_openrouter():
    p = _providers(openrouter=True, deepseek=True)
    provider, api_id = route("deepseek/deepseek-chat", p)
    assert provider.name == "deepseek"


def test_groq_models_route_to_groq_provider():
    p = _providers(groq=True, openrouter=True)
    provider, api_id = route("groq/llama-3.3-70b", p)
    assert provider.name == "groq"
    assert api_id == "llama-3.3-70b"


def test_ollama_never_routed_to_openrouter():
    # ollama не настроен — локальной модели нет пути, даже с ключом OpenRouter
    assert route("ollama/llama3.1:8b", _providers(openrouter=True)) is None


def test_no_providers_returns_none():
    assert route("openai/gpt-4o", {}) is None


def test_usable_models_filtered():
    p = _providers(openai=True)
    models = [
        _m("openai/gpt-4o", [Capability.TEXT, Capability.VISION]),
        _m("anthropic/claude-sonnet-4"),  # нет ключа anthropic
        _m("google/gemini-2.5-flash"),    # нет ключа gemini
    ]
    usable = usable_models(models, p)
    assert [m.slug for m in usable] == ["openai/gpt-4o"]


def test_first_usable_with_capability():
    p = _providers(openai=True)
    models = [
        _m("openai/o3", [Capability.TEXT]),
        _m("openai/gpt-4o", [Capability.TEXT, Capability.VISION]),
    ]
    m = first_usable(models, p, Capability.VISION)
    assert m is not None and m.slug == "openai/gpt-4o"
    assert first_usable(models, p, Capability.AUDIO_INPUT) is None

"""Реестр провайдеров: строится из .env при старте.

Новый провайдер = класс в этом пакете + строка здесь.
"""
from ..config import Settings
from .anthropic_provider import AnthropicProvider
from .base import LLMProvider
from .gemini_provider import GeminiProvider
from .opencode_provider import OpencodeProvider
from .openai_compat import OpenAICompatProvider

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
GROQ_BASE_URL = "https://api.groq.com/openai/v1"


def build_providers(cfg: Settings) -> dict[str, LLMProvider]:
    """env-провайдеры (только для владельца)."""
    providers: dict[str, LLMProvider] = {}
    if cfg.openai_api_key:
        providers["openai"] = OpenAICompatProvider("openai", cfg.openai_api_key)
    if cfg.openrouter_api_key:
        providers["openrouter"] = OpenAICompatProvider(
            "openrouter", cfg.openrouter_api_key, base_url=OPENROUTER_BASE_URL
        )
    if cfg.anthropic_api_key:
        providers["anthropic"] = AnthropicProvider(cfg.anthropic_api_key)
    if cfg.gemini_api_key:
        providers["gemini"] = GeminiProvider(cfg.gemini_api_key)
    if cfg.groq_api_key:
        providers["groq"] = OpenAICompatProvider("groq", cfg.groq_api_key, base_url=GROQ_BASE_URL)
    if cfg.ollama_base_url:
        providers["ollama"] = OpenAICompatProvider("ollama", "ollama", base_url=cfg.ollama_base_url)
    if cfg.compat_base_url and cfg.compat_api_key:
        name = (cfg.compat_name or "compat").lower()
        providers[name] = OpenAICompatProvider(name, cfg.compat_api_key, base_url=cfg.compat_base_url)
    if cfg.opencode_enabled:
        providers["opencode"] = OpencodeProvider()
    return providers


def make_provider(name: str, api_key: str) -> LLMProvider:
    """Провайдер по имени + ключу (для /addkey: у этих вендоров фиксированный эндпоинт)."""
    if name == "openai":
        return OpenAICompatProvider("openai", api_key)
    if name == "openrouter":
        return OpenAICompatProvider("openrouter", api_key, base_url=OPENROUTER_BASE_URL)
    if name == "anthropic":
        return AnthropicProvider(api_key)
    if name == "gemini":
        return GeminiProvider(api_key)
    if name == "groq":
        return OpenAICompatProvider("groq", api_key, base_url=GROQ_BASE_URL)
    raise ValueError(f"ключ через чат не поддерживается для: {name}")

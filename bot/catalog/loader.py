"""Каталог моделей: живые данные OpenRouter + нативные списки + models.json.

Порядок доверия (перезаписывает предыдущее):
1. models.json — офлайн-пол (бот работает даже без сети);
2. OpenRouter /api/v1/models — самый богатый источник (возможности, цены, контекст);
3. нативные list_model_ids() провайдеров — добавляют модели, которых нет у OpenRouter
   (свежие релизы, локальные модели Ollama, compat-провайдер).
"""
import json
import logging
import re
from pathlib import Path

import httpx

from ..providers.base import LLMProvider
from ..providers.opencode_provider import PSEUDO_MODEL
from .capabilities import Capability, ModelInfo

log = logging.getLogger(__name__)

OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"

# Какой vendor-префикс даёт каждый нативный провайдер.
VENDOR_BY_PROVIDER = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google",
    "ollama": "ollama",
}

# Модели, которые не являются чат-моделями (embeddings, tts, moderation).
_NATIVE_FILTERS = {
    "openai": lambda mid: mid.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")),
    "anthropic": lambda mid: True,
    "gemini": lambda mid: True,  # уже отфильтровано в провайдере
    "ollama": lambda mid: True,
}

MODELS_JSON = Path(__file__).resolve().parent.parent.parent / "models.json"


def from_openrouter(entry: dict) -> ModelInfo:
    """Запись OpenRouter /api/v1/models -> ModelInfo. Чистая функция."""
    slug = entry["id"]
    caps = {Capability.TEXT, Capability.STREAMING}
    arch = entry.get("architecture") or {}
    in_mods = arch.get("input_modalities") or []
    out_mods = arch.get("output_modalities") or []
    if "image" in in_mods:
        caps |= {Capability.VISION, Capability.OCR}
    if "audio" in in_mods:
        caps.add(Capability.AUDIO_INPUT)
    if "image" in out_mods:
        caps.add(Capability.IMAGE_GEN)
    if "audio" in out_mods:
        caps.add(Capability.AUDIO_OUTPUT)
    params = entry.get("supported_parameters") or []
    if "tools" in params:
        caps.add(Capability.TOOLS)
    if "reasoning" in params:
        caps.add(Capability.REASONING)
    pricing = entry.get("pricing") or {}
    # OpenRouter отдаёт цену в $ за токен; храним $ за 1M токенов.
    in_cost = float(pricing.get("prompt") or 0) * 1_000_000
    out_cost = float(pricing.get("completion") or 0) * 1_000_000
    return ModelInfo(
        slug=slug,
        name=entry.get("name") or slug,
        capabilities=caps,
        context_window=int(entry.get("context_length") or 0),
        input_cost=in_cost,
        output_cost=out_cost,
    )


def from_curated(d: dict) -> ModelInfo:
    """Запись из models.json -> ModelInfo."""
    caps = {Capability(c) for c in d.get("capabilities", ["text", "streaming"])}
    caps.add(Capability.TEXT)
    return ModelInfo(
        slug=d["slug"],
        name=d.get("name") or d["slug"],
        capabilities=caps,
        context_window=int(d.get("context_window") or 0),
        input_cost=float(d.get("input_cost") or 0),
        output_cost=float(d.get("output_cost") or 0),
    )


# --- определение «видит ли модель картинки» для нативных списков ---

# Современные флагманские модели вендоров мультимодальны по умолчанию:
# если модель пришла из нативного списка (её нет в OpenRouter-каталоге),
# размечаем возможности по имени. models.json defaults переопределяют.
# Точность важнее полноты: завышение отправит фото «слепой» модели.
VENDOR_CAP_PATTERNS: dict[str, list] = {
    "openai": [
        (re.compile(r"^(gpt-4o|gpt-4\.1|gpt-5|gpt-6|chatgpt-4o)"), {"vision", "ocr", "tools"}),
        # o-серия: базовые видят картинки и рассуждают…
        (re.compile(r"^o[1-9](?!-?(mini|preview))"), {"vision", "ocr", "tools", "reasoning"}),
        # …а -mini/-preview — только рассуждают, картинок не принимают
        (re.compile(r"^o[1-9]-?(mini|preview)"), {"reasoning"}),
    ],
    "anthropic": [
        # claude-3 и новее (включая именные серии sonnet/opus/haiku ≥3.5);
        # claude-2 / claude-instant картинок не видят
        (re.compile(r"^claude-([3-9]|sonnet|opus|haiku|fable)"), {"vision", "ocr", "tools"}),
    ],
    "google": [
        (re.compile(r"^gemini"), {"vision", "ocr", "tools", "audio_input"}),
        # gemma-3 мультимодальна; gemma/gemma-2 — только текст
        (re.compile(r"^gemma-?3"), {"vision", "ocr"}),
    ],
}


def _native_caps(vendor: str, model_id: str) -> list[str]:
    """Эвристика возможностей для модели из нативного списка (чистая функция)."""
    caps = {"text", "streaming"}
    for pattern, extra in VENDOR_CAP_PATTERNS.get(vendor, []):
        if pattern.match(model_id):
            caps |= extra
    return sorted(caps)


def _vision_names_from_tags(data: dict) -> set[str]:
    """Ollama /api/tags -> имена vision-моделей.

    Ollama сообщает модальности: capabilities=["vision"] (новые версии)
    или семейство "clip" в details.families (старые).
    """
    out: set[str] = set()
    for m in data.get("models", []):
        name = m.get("name", "")
        caps = m.get("capabilities") or []
        families = (m.get("details") or {}).get("families") or []
        if "vision" in caps or "clip" in families:
            out.add(name)
            out.add(name.split(":")[0])
    return out


async def _ollama_vision_ids(provider) -> set[str]:
    """Спрашивает нативный Ollama API, какие локальные модели видят картинки
    (OpenAI-совместимый /v1/models модальности не отдаёт)."""
    base = str(provider.client.base_url).rstrip("/")
    root = base.removesuffix("/v1")
    try:
        async with httpx.AsyncClient(timeout=10) as http:
            resp = await http.get(f"{root}/api/tags")
            resp.raise_for_status()
            return _vision_names_from_tags(resp.json())
    except Exception:  # noqa: BLE001 - нет ответа = считаем модели текстовыми
        return set()


def load_curated() -> tuple[list[ModelInfo], dict[str, dict]]:
    """(модели-пол, словарь-оверрайды для нативных добавлений)."""
    if not MODELS_JSON.exists():
        return [], {}
    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    models = [from_curated(d) for d in data.get("models", [])]
    return models, data.get("defaults", {})


async def load_catalog(providers: dict[str, LLMProvider]) -> tuple[list[ModelInfo], list[str]]:
    """Собирает каталог. Никогда не падает: любой источник может быть недоступен."""
    warnings: list[str] = []
    models: dict[str, ModelInfo] = {}

    curated, defaults = load_curated()
    for m in curated:
        models[m.slug] = m

    # OpenRouter — основной живой источник.
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            resp = await http.get(OPENROUTER_MODELS_URL)
            resp.raise_for_status()
            for entry in resp.json().get("data", []):
                m = from_openrouter(entry)
                models[m.slug] = m
    except Exception as e:  # noqa: BLE001
        warnings.append(f"OpenRouter каталог недоступен ({e.__class__.__name__}); использую models.json")
        log.warning("openrouter catalog fetch failed: %s", e)

    # Нативные списки: добавляют то, чего нет в OpenRouter-каталоге.
    # Узнаём у Ollama, какие локальные модели видят картинки.
    ollama_vision: set[str] = set()
    if providers.get("ollama"):
        ollama_vision = await _ollama_vision_ids(providers["ollama"])

    for pname, vendor in VENDOR_BY_PROVIDER.items():
        provider = providers.get(pname)
        if provider is None:
            continue
        try:
            ids = await provider.list_model_ids()
        except Exception as e:  # noqa: BLE001
            warnings.append(f"{pname}: список моделей не получен ({e.__class__.__name__})")
            continue
        keep = _NATIVE_FILTERS.get(pname, lambda mid: True)
        for mid in ids:
            if not keep(mid):
                continue
            slug = f"{vendor}/{mid}"
            if slug in models:
                continue
            d = {"slug": slug, "name": mid, **defaults.get(slug, {})}
            if "capabilities" not in d:
                base_name = mid.split(":")[0]
                if vendor == "ollama" and (mid in ollama_vision or base_name in ollama_vision):
                    # локальная vision-модель (llava и т.п.)
                    d["capabilities"] = ["vision", "ocr", "streaming"]
                else:
                    d["capabilities"] = _native_caps(vendor, mid)
            models[slug] = from_curated(d)

    # Compat-провайдер: свой префикс.
    compat = [p for n, p in providers.items() if n not in VENDOR_BY_PROVIDER and n != "opencode" and n != "openrouter"]
    for provider in compat:
        try:
            ids = await provider.list_model_ids()
        except Exception:  # noqa: BLE001
            continue
        for mid in ids:
            slug = f"{provider.name}/{mid}"
            if slug not in models:
                models[slug] = from_curated({"slug": slug, "name": mid})

    # opencode-агент: одна псевдомодель.
    if providers.get("opencode"):
        models[PSEUDO_MODEL] = from_curated({
            "slug": PSEUDO_MODEL,
            "name": "opencode (агент для кодинга)",
            "capabilities": ["text", "streaming"],
        })

    return sorted(models.values(), key=lambda m: m.name.lower()), warnings


def hash_slug(slug: str) -> str:
    import hashlib
    return hashlib.sha1(slug.encode()).hexdigest()[:12]

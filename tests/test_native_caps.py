"""Шов: «видит ли модель картинки» — эвристики для нативных списков и Ollama."""
from bot.catalog.capabilities import Capability
from bot.catalog.loader import _native_caps, _vision_names_from_tags

OLLAMA_TAGS = {
    "models": [
        {"name": "llava:13b", "capabilities": ["completion", "vision"],
         "details": {"families": ["llama", "clip"]}},
        {"name": "llama3.2-vision:11b", "capabilities": ["completion", "tools", "vision"],
         "details": {"families": []}},
        {"name": "llama3.1:8b", "capabilities": ["completion"],
         "details": {"families": ["llama"]}},
        {"name": "qwen2.5:7b", "details": {"families": ["qwen2.5"]}},  # старый формат без capabilities
    ]
}


# --- эвристика вендоров ---

def test_openai_native_caps():
    caps = set(_native_caps("openai", "gpt-4o-mini-2024-07-18"))
    assert Capability.VISION in caps and Capability.OCR in caps and Capability.TOOLS in caps
    assert Capability.REASONING not in caps


def test_openai_reasoning_series():
    caps = set(_native_caps("openai", "o3-mini"))
    assert Capability.REASONING in caps and Capability.VISION in caps


def test_anthropic_native_caps():
    caps = set(_native_caps("anthropic", "claude-sonnet-4-5"))
    assert Capability.VISION in caps and Capability.TOOLS in caps


def test_google_native_caps():
    caps = set(_native_caps("google", "gemini-2.5-flash"))
    assert Capability.VISION in caps and Capability.AUDIO_INPUT in caps


def test_unknown_vendor_plain_text():
    caps = set(_native_caps("ollama", "some-unknown-model"))
    assert caps == {Capability.TEXT, Capability.STREAMING}


# --- Ollama /api/tags ---

def test_ollama_tags_vision_detection():
    names = _vision_names_from_tags(OLLAMA_TAGS)
    # llava и llama3.2-vision видят картинки; llama3.1 и qwen2.5 — нет
    assert "llava:13b" in names and "llava" in names
    assert "llama3.2-vision:11b" in names
    assert "llama3.1:8b" not in names and "llama3.1" not in names
    assert "qwen2.5:7b" not in names


def test_ollama_tags_old_format_clip_family():
    # старые версии Ollama не имеют capabilities, но кладут clip в families
    old = {"models": [{"name": "bakllava:7b", "details": {"families": ["llama", "clip"]}}]}
    assert "bakllava" in _vision_names_from_tags(old)


def test_empty_tags():
    assert _vision_names_from_tags({}) == set()
    assert _vision_names_from_tags({"models": []}) == set()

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
    assert Capability.REASONING in caps
    assert Capability.VISION not in caps  # o3-mini рассуждает, но картинок не видит
    base = set(_native_caps("openai", "o3"))
    assert Capability.REASONING in base and Capability.VISION in base


def test_anthropic_native_caps():
    caps = set(_native_caps("anthropic", "claude-sonnet-4-5"))
    assert Capability.VISION in caps and Capability.TOOLS in caps


def test_google_native_caps():
    caps = set(_native_caps("google", "gemini-2.5-flash"))
    assert Capability.VISION in caps and Capability.AUDIO_INPUT in caps


def test_unknown_vendor_plain_text():
    caps = set(_native_caps("ollama", "some-unknown-model"))
    assert caps == {Capability.TEXT, Capability.STREAMING}


def test_anthropic_old_claude_is_not_vision():
    # claude-2 и claude-instant картинок не видят — эвристика не должна их размечать
    assert Capability.VISION not in set(_native_caps("anthropic", "claude-2-1"))
    assert Capability.VISION not in set(_native_caps("anthropic", "claude-instant-1"))
    assert Capability.VISION not in set(_native_caps("anthropic", "claude-2.1"))


def test_anthropic_modern_claude_is_vision():
    assert Capability.VISION in set(_native_caps("anthropic", "claude-3-haiku"))
    assert Capability.VISION in set(_native_caps("anthropic", "claude-sonnet-4-5"))


def test_openai_mini_and_preview_not_vision():
    assert Capability.VISION not in set(_native_caps("openai", "o1-mini"))
    assert Capability.VISION not in set(_native_caps("openai", "o1-preview"))
    assert Capability.VISION not in set(_native_caps("openai", "o3-mini"))
    assert Capability.VISION in set(_native_caps("openai", "o3"))


def test_gemma_old_is_text_only():
    assert Capability.VISION not in set(_native_caps("google", "gemma-2-2b"))
    assert Capability.VISION not in set(_native_caps("google", "gemma-7b"))
    assert Capability.VISION in set(_native_caps("google", "gemma-3-4b"))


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

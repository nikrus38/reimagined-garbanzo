"""Шов 1: OpenRouter JSON -> ModelInfo (возможности, цены, контекст)."""
from bot.catalog.capabilities import Capability
from bot.catalog.loader import from_curated, from_openrouter

ENTRY = {
    "id": "openai/gpt-4o",
    "name": "GPT-4o",
    "context_length": 128000,
    "architecture": {
        "input_modalities": ["text", "image"],
        "output_modalities": ["text"],
    },
    "supported_parameters": ["tools", "streaming"],
    "pricing": {"prompt": "0.0000025", "completion": "0.00001"},
}


def test_vision_implies_ocr():
    m = from_openrouter(ENTRY)
    assert Capability.VISION in m.capabilities
    assert Capability.OCR in m.capabilities


def test_tools_param_mapped():
    m = from_openrouter(ENTRY)
    assert Capability.TOOLS in m.capabilities


def test_no_false_capabilities():
    m = from_openrouter(ENTRY)
    assert Capability.AUDIO_INPUT not in m.capabilities
    assert Capability.IMAGE_GEN not in m.capabilities
    assert Capability.REASONING not in m.capabilities


def test_pricing_converted_to_millions():
    m = from_openrouter(ENTRY)
    assert m.input_cost == 2.5    # 0.0000025 $/токен -> $2.5 за 1M
    assert m.output_cost == 10.0


def test_context_and_vendor():
    m = from_openrouter(ENTRY)
    assert m.context_window == 128000
    assert m.vendor == "openai"
    assert m.slug == "openai/gpt-4o"


def test_audio_and_image_gen_mapping():
    entry = {
        "id": "google/gemini-2.5-flash",
        "name": "Gemini 2.5 Flash",
        "context_length": 1000000,
        "architecture": {
            "input_modalities": ["text", "image", "audio"],
            "output_modalities": ["text", "image"],
        },
        "supported_parameters": ["tools", "reasoning"],
        "pricing": {"prompt": "0.0000003", "completion": "0.0000025"},
    }
    m = from_openrouter(entry)
    assert Capability.AUDIO_INPUT in m.capabilities
    assert Capability.IMAGE_GEN in m.capabilities
    assert Capability.REASONING in m.capabilities


def test_curated_entry():
    m = from_curated({
        "slug": "ollama/llama3.1:8b",
        "name": "Llama 3.1 8B",
        "capabilities": ["streaming"],
        "context_window": 128000,
    })
    assert Capability.TEXT in m.capabilities  # добавляется всегда
    assert Capability.VISION not in m.capabilities
    assert m.vendor == "ollama"

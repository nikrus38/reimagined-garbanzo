"""Возможности моделей и карточка модели (главная фича каталога)."""
from dataclasses import dataclass, field
from enum import Enum


class Capability(str, Enum):
    TEXT = "text"
    VISION = "vision"        # понимает изображения
    OCR = "ocr"              # читает текст с фото (vision + промпт-извлечение)
    IMAGE_GEN = "image_gen"  # генерирует картинки
    AUDIO_INPUT = "audio_input"
    AUDIO_OUTPUT = "audio_output"
    TOOLS = "tools"
    REASONING = "reasoning"
    STREAMING = "streaming"


CAP_BADGES: dict[Capability, str] = {
    Capability.TEXT: "💬",
    Capability.VISION: "👁",
    Capability.OCR: "🔍",
    Capability.IMAGE_GEN: "🎨",
    Capability.AUDIO_INPUT: "🎙",
    Capability.AUDIO_OUTPUT: "🔊",
    Capability.TOOLS: "🔧",
    Capability.REASONING: "🧠",
    Capability.STREAMING: "⚡",
}

CAP_NAMES_RU: dict[Capability, str] = {
    Capability.TEXT: "текст",
    Capability.VISION: "видит картинки",
    Capability.OCR: "читает текст с фото",
    Capability.IMAGE_GEN: "рисует картинки",
    Capability.AUDIO_INPUT: "понимает аудио",
    Capability.AUDIO_OUTPUT: "озвучивает",
    Capability.TOOLS: "инструменты",
    Capability.REASONING: "рассуждает",
    Capability.STREAMING: "стриминг",
}


@dataclass
class ModelInfo:
    slug: str  # канонический id вида "openai/gpt-4o"
    name: str
    capabilities: set[Capability] = field(
        default_factory=lambda: {Capability.TEXT, Capability.STREAMING}
    )
    context_window: int = 0
    input_cost: float = 0.0   # $ за 1M входных токенов
    output_cost: float = 0.0  # $ за 1M выходных токенов

    @property
    def vendor(self) -> str:
        return self.slug.split("/", 1)[0]

    def badges(self) -> str:
        """Короткая строка бейджей для кнопок и списков."""
        order = [
            Capability.VISION, Capability.OCR, Capability.IMAGE_GEN,
            Capability.AUDIO_INPUT, Capability.TOOLS, Capability.REASONING,
        ]
        return "".join(CAP_BADGES[c] for c in order if c in self.capabilities)

    def card(self) -> str:
        """Полная карточка: /model и /models."""
        caps = " · ".join(CAP_NAMES_RU[c] for c in Capability if c in self.capabilities)
        lines = [f"{self.name}", f"Ключ: {self.slug}", f"Возможности: {caps}"]
        if self.context_window:
            lines.append(f"Контекст: {self.context_window:,} токенов".replace(",", " "))
        if self.input_cost or self.output_cost:
            lines.append(f"Цена: ${self.input_cost:.2f} / ${self.output_cost:.2f} за 1M ткн (вх/вых)")
        elif self.vendor == "ollama":
            lines.append("Цена: бесплатно (локально)")
        return "\n".join(lines)

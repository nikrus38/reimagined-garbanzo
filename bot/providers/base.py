"""Универсальный формат сообщений и интерфейс провайдера.

Все хендлеры и сервисы работают только с этими структурами;
каждый вендорский адаптер конвертирует их в свой формат API.
"""
from dataclasses import dataclass, field
from typing import AsyncIterator


@dataclass
class Part:
    """Часть сообщения: текст или картинка (base64)."""
    kind: str = "text"  # "text" | "image"
    text: str = ""
    image_b64: str = ""
    mime: str = "image/jpeg"


@dataclass
class ChatMessage:
    role: str  # "system" | "user" | "assistant"
    parts: list[Part] = field(default_factory=list)


@dataclass
class ChatRequest:
    model: str  # id модели в терминах провайдера
    messages: list[ChatMessage]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None


@dataclass
class ChatResult:
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class StreamChunk:
    """Дельта стрима; в последнем чанке приходят только токены."""
    delta: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


class ProviderError(Exception):
    """Ошибка обращения к провайдеру (показывается пользователю как есть)."""


class LLMProvider:
    """Базовый класс провайдера. Наследники: OpenAICompat, Anthropic, Gemini, Opencode."""

    name: str = ""
    supports_stream: bool = True

    async def chat(self, req: ChatRequest) -> ChatResult:
        raise NotImplementedError

    def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamChunk]:
        raise NotImplementedError

    async def list_model_ids(self) -> list[str]:
        """Живой список id моделей у вендора (для каталога)."""
        return []

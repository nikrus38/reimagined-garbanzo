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
    role: str  # "system" | "user" | "assistant" | "tool_call" | "tool_result"
    parts: list[Part] = field(default_factory=list)
    # для role="tool_call": id и имя вызванного инструмента, аргументы
    # для role="tool_result": id вызова, текст результата в parts[0].text
    tool_id: str = ""
    tool_name: str = ""
    tool_args: str = ""  # JSON-encoded


@dataclass
class ToolCall:
    id: str = ""
    name: str = ""
    args: dict = field(default_factory=dict)


# канонический (внутренний) формат инструмента; вендоры конвертируют сами
WEB_SEARCH_TOOL = {
    "name": "web_search",
    "description": (
        "Поиск в интернете. Вызывай, когда ответ зависит от свежих данных "
        "(новости, курсы, события, факты после твоей отсечки знаний), которых нет в диалоге."
    ),
    "parameters": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "поисковый запрос"}},
        "required": ["query"],
    },
}

FETCH_URL_TOOL = {
    "name": "fetch_url",
    "description": (
        "Открыть страницу по URL и вернуть её текст. Вызывай, когда пользователь дал ссылку "
        "или нужно прочитать страницу по адресу из результатов поиска."
    ),
    "parameters": {
        "type": "object",
        "properties": {"url": {"type": "string", "description": "URL страницы"}},
        "required": ["url"],
    },
}


@dataclass
class ChatRequest:
    model: str  # id модели в терминах провайдера
    messages: list[ChatMessage]
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    tools: list[dict] | None = None  # канонический формат: WEB_SEARCH_TOOL и т.п.


@dataclass
class ChatResult:
    text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class StreamChunk:
    """Дельта стрима; в последнем чанке приходят токены и/или вызовы инструментов."""
    delta: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: list["ToolCall"] = field(default_factory=list)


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

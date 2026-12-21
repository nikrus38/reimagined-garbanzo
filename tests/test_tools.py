"""Шов: tool-обмен в формат каждого вендора + retry-маркеры."""
from bot.providers.anthropic_provider import to_anthropic_payload, to_anthropic_tools
from bot.providers.base import WEB_SEARCH_TOOL, ChatMessage, Part
from bot.providers.gemini_provider import to_gemini_payload, to_gemini_tools
from bot.providers.openai_compat import to_openai_messages, to_openai_tools
from bot.services.chat_service import _is_retriable


def _tool_exchange() -> list[ChatMessage]:
    return [
        ChatMessage("user", [Part(text="что в новостях?")]),
        ChatMessage("tool_call", [], tool_id="call_1", tool_name="web_search",
                    tool_args='{"query": "новости"}'),
        ChatMessage("tool_result", [Part(text="результаты поиска")],
                    tool_id="call_1", tool_name="web_search"),
    ]


# --- форматы инструментов ---

def test_openai_tools_shape():
    tools = to_openai_tools([WEB_SEARCH_TOOL])
    assert tools[0]["type"] == "function"
    f = tools[0]["function"]
    assert f["name"] == "web_search" and "query" in f["parameters"]["properties"]


def test_openai_tool_roles():
    out = to_openai_messages(_tool_exchange())
    assert out[1]["role"] == "assistant"
    assert out[1]["tool_calls"][0]["id"] == "call_1"          # точный id от модели
    assert out[1]["tool_calls"][0]["function"]["name"] == "web_search"
    assert out[2] == {"role": "tool", "tool_call_id": "call_1", "content": "результаты поиска"}


def test_anthropic_tools_and_roles():
    tools = to_anthropic_tools([WEB_SEARCH_TOOL])
    assert tools[0]["input_schema"]["required"] == ["query"]
    system, messages = to_anthropic_payload(_tool_exchange())
    assert messages[1]["content"][0]["type"] == "tool_use"
    assert messages[1]["content"][0]["id"] == "call_1"
    assert messages[2]["role"] == "user"
    assert messages[2]["content"][0]["type"] == "tool_result"
    assert messages[2]["content"][0]["tool_use_id"] == "call_1"


def test_gemini_tools_and_roles():
    tools = to_gemini_tools([WEB_SEARCH_TOOL])
    fd = tools[0]["function_declarations"][0]
    assert fd["name"] == "web_search" and fd["parameters"]["required"] == ["query"]
    _, contents = to_gemini_payload(_tool_exchange())
    assert contents[1]["role"] == "model"
    assert contents[1]["parts"][0]["functionCall"]["name"] == "web_search"
    assert contents[2]["parts"][0]["functionResponse"]["name"] == "web_search"
    assert contents[2]["parts"][0]["functionResponse"]["response"]["result"] == "результаты поиска"


def test_none_tools_stay_none():
    assert to_openai_tools(None) is None
    assert to_anthropic_tools(None) is None
    assert to_gemini_tools(None) is None


# --- retry ---

def test_retriable_errors():
    assert _is_retriable(Exception("openai: 429 rate limit exceeded"))
    assert _is_retriable(ProviderError := Exception("anthropic: 529 overloaded_error"))
    assert _is_retriable(Exception("x: Read timeout timed out"))
    assert _is_retriable(Exception("gemini: 502 bad gateway"))


def test_non_retriable_errors():
    assert not _is_retriable(Exception("openai: 401 invalid api key"))
    assert not _is_retriable(Exception("anthropic: 400 max_tokens must be > 0"))
    assert not _is_retriable(Exception("model not found: 404"))

"""Anthropic (Claude)."""
from typing import AsyncIterator

from anthropic import AsyncAnthropic

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk, ToolCall


def to_anthropic_payload(messages) -> tuple[str, list[dict]]:
    """Единый формат -> (system, messages) для Messages API."""
    system = "\n".join(
        p.text for m in messages if m.role == "system" for p in m.parts if p.kind == "text"
    )
    out = []
    for m in messages:
        if m.role == "system":
            continue
        if m.role == "tool_call":
            out.append({
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": m.tool_id,
                    "name": m.tool_name,
                    "input": _safe_json(m.tool_args),
                }],
            })
            continue
        if m.role == "tool_result":
            text = "\n".join(p.text for p in m.parts if p.kind == "text")
            out.append({
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": m.tool_id, "content": text}],
            })
            continue
        content = []
        for p in m.parts:
            if p.kind == "text" and p.text:
                content.append({"type": "text", "text": p.text})
            elif p.kind == "image":
                content.append({
                    "type": "image",
                    "source": {"type": "base64", "media_type": p.mime, "data": p.image_b64},
                })
        out.append({
            "role": "assistant" if m.role == "assistant" else "user",
            "content": content or [{"type": "text", "text": ""}],
        })
    return system, out


def _safe_json(raw: str) -> dict:
    import json
    try:
        return json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}


def to_anthropic_tools(tools: list[dict] | None) -> list[dict] | None:
    if not tools:
        return None
    return [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in tools]


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, api_key: str):
        self.client = AsyncAnthropic(api_key=api_key)

    def _params(self, req: ChatRequest) -> dict:
        system, messages = to_anthropic_payload(req.messages)
        kw: dict = {
            "model": req.model,
            "max_tokens": req.max_tokens or 4096,
            "messages": messages,
        }
        if system:
            kw["system"] = system
        if req.temperature is not None:
            kw["temperature"] = req.temperature
        if req.top_p is not None:
            kw["top_p"] = req.top_p
        tools = to_anthropic_tools(req.tools)
        if tools:
            kw["tools"] = tools
        return kw

    async def chat(self, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.messages.create(stream=False, **self._params(req))
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"anthropic: {e}") from e
        text = "".join(getattr(b, "text", "") for b in resp.content if b.type == "text")
        tool_calls = [
            ToolCall(id=b.id, name=b.name, args=dict(b.input or {}))
            for b in resp.content if b.type == "tool_use"
        ]
        return ChatResult(text=text, input_tokens=resp.usage.input_tokens,
                          output_tokens=resp.usage.output_tokens, tool_calls=tool_calls)

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamChunk]:
        in_tok = out_tok = 0
        try:
            async with self.client.messages.stream(**self._params(req)) as stream:
                async for text in stream.text_stream:
                    yield StreamChunk(delta=text)
                final = await stream.get_final_message()
                in_tok, out_tok = final.usage.input_tokens, final.usage.output_tokens
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"anthropic: {e}") from e
        yield StreamChunk(input_tokens=in_tok, output_tokens=out_tok)

    async def list_model_ids(self) -> list[str]:
        try:
            return [m.id async for m in self.client.models.list()]
        except Exception:  # noqa: BLE001
            return []

"""Google Gemini (google-genai SDK)."""
from typing import AsyncIterator

from google import genai

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk, ToolCall


def to_gemini_payload(messages) -> tuple[str, list[dict]]:
    """Единый формат -> (system_instruction, contents), включая tool-обмен."""
    system = "\n".join(
        p.text for m in messages if m.role == "system" for p in m.parts if p.kind == "text"
    )
    contents = []
    for m in messages:
        if m.role == "system":
            continue
        if m.role == "tool_call":
            contents.append({
                "role": "model",
                "parts": [{"functionCall": {"name": m.tool_name, "args": _safe_json(m.tool_args)}}],
            })
            continue
        if m.role == "tool_result":
            text = "\n".join(p.text for p in m.parts if p.kind == "text")
            contents.append({
                "role": "user",
                "parts": [{"functionResponse": {"name": m.tool_name,
                                                "response": {"result": text}}}],
            })
            continue
        parts = []
        for p in m.parts:
            if p.kind == "text" and p.text:
                parts.append({"text": p.text})
            elif p.kind == "image":
                parts.append({"inline_data": {"mime_type": p.mime, "data": p.image_b64}})
        if parts:
            contents.append({"role": "model" if m.role == "assistant" else "user", "parts": parts})
    return system, contents


def _safe_json(raw: str) -> dict:
    import json
    try:
        return json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}


def to_gemini_tools(tools: list[dict] | None) -> list[dict] | None:
    if not tools:
        return None
    return [{"function_declarations": [
        {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}
        for t in tools
    ]}]


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self, api_key: str):
        self.client = genai.Client(api_key=api_key)

    def _params(self, req: ChatRequest) -> dict:
        system, contents = to_gemini_payload(req.messages)
        config: dict = {}
        if system:
            config["system_instruction"] = system
        if req.temperature is not None:
            config["temperature"] = req.temperature
        if req.top_p is not None:
            config["top_p"] = req.top_p
        if req.max_tokens:
            config["max_output_tokens"] = req.max_tokens
        tools = to_gemini_tools(req.tools)
        if tools:
            config["tools"] = tools
        return {"model": req.model, "contents": contents, "config": config or None}

    async def chat(self, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.aio.models.generate_content(**self._params(req))
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"gemini: {e}") from e
        usage = getattr(resp, "usage_metadata", None)
        tool_calls = []
        for cand in (getattr(resp, "candidates", None) or []):
            for part in (getattr(cand, "content", None) and cand.content.parts or []):
                fc = getattr(part, "function_call", None)
                if fc and fc.name:
                    tool_calls.append(ToolCall(id=f"{fc.name}:1", name=fc.name,
                                                args=dict(getattr(fc, "args", None) or {})))
        return ChatResult(
            text=resp.text or "",
            input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage, "candidates_token_count", 0) or 0,
            tool_calls=tool_calls,
        )

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamChunk]:
        in_tok = out_tok = 0
        try:
            stream = await self.client.aio.models.generate_content_stream(**self._params(req))
            async for chunk in stream:
                if chunk.usage_metadata:
                    in_tok = chunk.usage_metadata.prompt_token_count or in_tok
                    out_tok = chunk.usage_metadata.candidates_token_count or out_tok
                if chunk.text:
                    yield StreamChunk(delta=chunk.text)
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"gemini: {e}") from e
        yield StreamChunk(input_tokens=in_tok, output_tokens=out_tok)

    async def list_model_ids(self) -> list[str]:
        """Только генеративные модели (без embedding/tts)."""
        try:
            ids = []
            async for m in self.client.aio.models.list():
                mid = (m.name or "").removeprefix("models/")
                if mid.startswith(("gemini", "gemma")):
                    ids.append(mid)
            return ids
        except Exception:  # noqa: BLE001
            return []

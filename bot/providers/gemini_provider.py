"""Google Gemini (google-genai SDK)."""
from typing import AsyncIterator

from google import genai

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk


def to_gemini_payload(messages) -> tuple[str, list[dict]]:
    """Единый формат -> (system_instruction, contents)."""
    system = "\n".join(
        p.text for m in messages if m.role == "system" for p in m.parts if p.kind == "text"
    )
    contents = []
    for m in messages:
        if m.role == "system":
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
        return {"model": req.model, "contents": contents, "config": config or None}

    async def chat(self, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.aio.models.generate_content(**self._params(req))
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"gemini: {e}") from e
        usage = getattr(resp, "usage_metadata", None)
        return ChatResult(
            text=resp.text or "",
            input_tokens=getattr(usage, "prompt_token_count", 0) or 0,
            output_tokens=getattr(usage, "candidates_token_count", 0) or 0,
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

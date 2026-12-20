"""OpenAI-совместимый провайдер: OpenAI, OpenRouter, Ollama, любые compat-endpoint'ы.

Ollama и большинство сторонних провайдеров (DeepSeek, Groq, Together, ...)
говорят на OpenAI Chat Completions API — поэтому один класс покрывает их всех.
"""
from typing import AsyncIterator

from openai import AsyncOpenAI

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk


def to_openai_messages(messages) -> list[dict]:
    """Единый формат -> OpenAI content (текст или текст+картинки)."""
    out = []
    for m in messages:
        if not any(p.kind == "image" for p in m.parts):
            out.append({
                "role": m.role,
                "content": "\n".join(p.text for p in m.parts if p.kind == "text" and p.text),
            })
            continue
        content = []
        for p in m.parts:
            if p.kind == "text" and p.text:
                content.append({"type": "text", "text": p.text})
            elif p.kind == "image":
                content.append({
                    "type": "image_url",
                    "image_url": {"url": f"data:{p.mime};base64,{p.image_b64}"},
                })
        out.append({"role": m.role, "content": content})
    return out


class OpenAICompatProvider(LLMProvider):
    def __init__(self, name: str, api_key: str, base_url: str | None = None):
        self.name = name
        self.client = AsyncOpenAI(api_key=api_key or "none", base_url=base_url)

    def _kwargs(self, req: ChatRequest) -> dict:
        kw: dict = {"model": req.model, "messages": to_openai_messages(req.messages)}
        # o-серия OpenAI отвергает temperature/max_tokens, но OpenRouter их прощает.
        if req.temperature is not None:
            kw["temperature"] = req.temperature
        if req.top_p is not None:
            kw["top_p"] = req.top_p
        if req.max_tokens:
            kw["max_tokens"] = req.max_tokens
        return kw

    async def chat(self, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.chat.completions.create(stream=False, **self._kwargs(req))
        except Exception as e:  # noqa: BLE001 - показываем пользователю как есть
            raise ProviderError(f"{self.name}: {e}") from e
        usage = getattr(resp, "usage", None)
        return ChatResult(
            text=resp.choices[0].message.content or "",
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
        )

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamChunk]:
        try:
            stream = await self.client.chat.completions.create(
                stream=True, stream_options={"include_usage": True}, **self._kwargs(req)
            )
            in_tok = out_tok = 0
            async for chunk in stream:
                if chunk.usage:
                    in_tok = chunk.usage.prompt_tokens or in_tok
                    out_tok = chunk.usage.completion_tokens or out_tok
                if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                    yield StreamChunk(delta=chunk.choices[0].delta.content)
            yield StreamChunk(input_tokens=in_tok, output_tokens=out_tok)
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"{self.name}: {e}") from e

    async def list_model_ids(self) -> list[str]:
        try:
            return [m.id async for m in self.client.models.list()]
        except Exception:  # noqa: BLE001 - недоступность вендора не должна ронять каталог
            return []

    # --- фичи, которые есть только у настоящего OpenAI ---

    async def transcribe(self, audio_bytes: bytes, mime: str = "audio/ogg") -> str:
        """Голосовое сообщение -> текст (Whisper)."""
        try:
            resp = await self.client.audio.transcriptions.create(
                model="whisper-1",
                file=("voice.ogg", audio_bytes, mime),
            )
            return resp.text
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"Whisper: {e}") from e

    async def generate_image(self, prompt: str) -> bytes:
        """Текст -> картинка (PNG-байты)."""
        try:
            resp = await self.client.images.generate(model="gpt-image-1", prompt=prompt)
            import base64
            b64 = resp.data[0].b64_json if resp.data else ""
            if not b64:
                raise ProviderError("провайдер не вернул изображение")
            return base64.b64decode(b64)
        except ProviderError:
            raise
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"{self.name}: {e}") from e

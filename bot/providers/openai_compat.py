"""OpenAI-совместимый провайдер: OpenAI, OpenRouter, Ollama, любые compat-endpoint'ы.

Ollama и большинство сторонних провайдеров (DeepSeek, Groq, Together, ...)
говорят на OpenAI Chat Completions API — поэтому один класс покрывает их всех.
"""
import json
from typing import AsyncIterator

from openai import AsyncOpenAI

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk, ToolCall


def _parse_tool_args(raw: str | None) -> dict:
    try:
        return json.loads(raw) if raw else {}
    except (ValueError, TypeError):
        return {}


def to_openai_messages(messages) -> list[dict]:
    """Единый формат -> OpenAI content (текст, картинки, tool-обмен)."""
    out = []
    for m in messages:
        if m.role == "tool_call":
            out.append({
                "role": "assistant",
                "content": None,
                "tool_calls": [{
                    "id": m.tool_id,
                    "type": "function",
                    "function": {"name": m.tool_name, "arguments": m.tool_args or "{}"},
                }],
            })
            continue
        if m.role == "tool_result":
            text = "\n".join(p.text for p in m.parts if p.kind == "text")
            out.append({"role": "tool", "tool_call_id": m.tool_id, "content": text})
            continue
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


def to_openai_tools(tools: list[dict] | None) -> list[dict] | None:
    """Канонический формат -> OpenAI tools. Чистая функция."""
    if not tools:
        return None
    return [
        {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                          "parameters": t["parameters"]}}
        for t in tools
    ]


class OpenAICompatProvider(LLMProvider):
    def __init__(self, name: str, api_key: str, base_url: str | None = None,
                 stt_model: str = "whisper-1"):
        self.name = name
        self.stt_model = stt_model  # Groq хочет whisper-large-v3-turbo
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
        tools = to_openai_tools(req.tools)
        if tools:
            kw["tools"] = tools
        return kw

    async def chat(self, req: ChatRequest) -> ChatResult:
        try:
            resp = await self.client.chat.completions.create(stream=False, **self._kwargs(req))
        except Exception as e:  # noqa: BLE001 - показываем пользователю как есть
            raise ProviderError(f"{self.name}: {e}") from e
        usage = getattr(resp, "usage", None)
        msg = resp.choices[0].message
        tool_calls = [
            ToolCall(id=tc.id, name=tc.function.name, args=_parse_tool_args(tc.function.arguments))
            for tc in (msg.tool_calls or [])
        ]
        return ChatResult(
            text=msg.content or "",
            input_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(usage, "completion_tokens", 0) or 0,
            tool_calls=tool_calls,
        )

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamChunk]:
        try:
            stream = await self.client.chat.completions.create(
                stream=True, stream_options={"include_usage": True}, **self._kwargs(req)
            )
            in_tok = out_tok = 0
            # фрагменты tool-call'ов приходят дельтами — собираем по индексу
            frags: dict[int, dict] = {}
            async for chunk in stream:
                if chunk.usage:
                    in_tok = chunk.usage.prompt_tokens or in_tok
                    out_tok = chunk.usage.completion_tokens or out_tok
                choice = chunk.choices[0] if chunk.choices else None
                if choice and choice.delta and choice.delta.tool_calls:
                    for tc in choice.delta.tool_calls:
                        f = frags.setdefault(tc.index, {"id": "", "name": "", "args": ""})
                        if tc.id:
                            f["id"] = tc.id
                        if tc.function and tc.function.name:
                            f["name"] = tc.function.name
                        if tc.function and tc.function.arguments:
                            f["args"] += tc.function.arguments
                if choice and choice.finish_reason == "tool_calls":
                    yield StreamChunk(
                        input_tokens=in_tok, output_tokens=out_tok,
                        tool_calls=[
                            ToolCall(id=frags[i]["id"], name=frags[i]["name"],
                                     args=_parse_tool_args(frags[i]["args"]))
                            for i in sorted(frags)
                        ],
                    )
                    return
                if choice and choice.delta and choice.delta.content:
                    yield StreamChunk(delta=choice.delta.content)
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
        """Голосовое сообщение -> текст (у Groq — whisper-large, у OpenAI — whisper-1)."""
        try:
            resp = await self.client.audio.transcriptions.create(
                model=self.stt_model,
                file=("voice.ogg", audio_bytes, mime),
            )
            return resp.text
        except Exception as e:  # noqa: BLE001
            raise ProviderError(f"{self.name}: {e}") from e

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

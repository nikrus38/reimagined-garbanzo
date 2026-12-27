"""opencode (агент для кодинга) как провайдер: один headless-режим CLI.

Запускает `opencode run` в subprocess и возвращает ответ агента.
Без --auto: опасные разрешения отклоняются автоматически, агент не может
выполнять команды без одобрения — безопасно для сервера.
Стриминга нет: ответ приходит целиком.
"""
import asyncio
import json
import shutil
from pathlib import Path

from .base import ChatRequest, ChatResult, LLMProvider, ProviderError, StreamChunk

PSEUDO_MODEL = "opencode/agent"
TIMEOUT_S = 300


class OpencodeProvider(LLMProvider):
    name = "opencode"
    supports_stream = False

    def _safe_cwd(self) -> Path:
        """Изолированная пустая директория для агента (audit finding 8)."""
    def _safe_cwd(self) -> Path:
        """Изолированная пустая директория для агента (audit finding 8)."""
        import tempfile
        d = Path(tempfile.mkdtemp(prefix="opencode-agent-"))
        return d

    def _exe(self) -> str:
        exe = shutil.which("opencode")
        if not exe:
            raise ProviderError("opencode CLI не найден в PATH")
        return exe

    async def chat(self, req: ChatRequest) -> ChatResult:
        prompt = "\n".join(
            p.text for m in req.messages if m.role != "system"
            for p in m.parts if p.kind == "text" and p.text
        )
        if not prompt.strip():
            raise ProviderError("пустой запрос")
        try:
            proc = await asyncio.create_subprocess_exec(
                self._exe(), "run", "--format", "json", prompt,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # audit finding 8: изолированный cwd — НЕ рядом с secret.key/БД
                cwd=str(self._safe_cwd()),
                env={"PATH": "/usr/local/bin:/usr/bin:/bin",
                     "HOME": str(self._safe_cwd())},
            )
        except OSError as e:
            raise ProviderError(f"opencode: {e}") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=TIMEOUT_S)
        except TimeoutError:
            proc.kill()
            raise ProviderError(f"opencode: нет ответа за {TIMEOUT_S}с") from None
        raw = out.decode("utf-8", "replace").strip()
        if not raw:
            detail = err.decode("utf-8", "replace")[:300]
            raise ProviderError(f"opencode: пустой ответ{': ' + detail if detail else ''}")
        # --format json отдаёт структуру; достаём текст из известных полей.
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                for key in ("text", "message", "content", "result", "output"):
                    val = data.get(key)
                    if isinstance(val, str) and val.strip():
                        return ChatResult(text=val.strip())
                for item in data.get("messages", []) if isinstance(data.get("messages"), list) else []:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        return ChatResult(text=item["text"].strip())
            return ChatResult(text=json.dumps(data, ensure_ascii=False)[:4000])
        except json.JSONDecodeError:
            # CLI иногда печатает прогресс вперемешку — берём хвост.
            return ChatResult(text=raw[-4000:])

    async def chat_stream(self, req: ChatRequest):  # type: ignore[override]
        result = await self.chat(req)
        yield StreamChunk(delta=result.text)

    async def list_model_ids(self) -> list[str]:
        return [PSEUDO_MODEL]

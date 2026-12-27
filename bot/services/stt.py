"""Распознавание голосовых: свой Groq -> свой OpenAI -> локальный faster-whisper.

Приоритет — бесплатное: у Groq щедрый free tier (whisper-large-v3-turbo);
OpenAI — копейки; локальная модель — 0₽ и офлайн, последний рубеж.
Каждый пользователь — на своих ключах (providers словарь per-user).
"""
import asyncio
import io
import logging
import os
from pathlib import Path

from ..config import Settings

log = logging.getLogger(__name__)

GROQ_STT_MODEL = "whisper-large-v3-turbo"


class SttError(Exception):
    """Ни один движок не справился."""


def choose_engine(cfg: Settings, providers: dict, uid: int = 0) -> str:
    """Какой движок пробуем первым. Чистая функция. env-ключ — только владельцу."""
    if "groq" in providers:
        return "groq"
    if "openai" in providers:
        return "openai"
    if cfg.groq_api_key and uid == cfg.owner_id:
        return "groq_env"  # env-ключ не тратим на чужих (audit finding 13/21)
    return "local"


_local_model = None


def _get_local_model(cfg: Settings):
    """Ленивая инициализация faster-whisper; модель качается один раз в data/."""
    global _local_model
    if _local_model is None:
        from faster_whisper import WhisperModel
        root = Path(os.path.dirname(cfg.db_path) or ".") / "whisper"
        root.mkdir(parents=True, exist_ok=True)
        log.info("загружаю локальный whisper (%s/%s) в %s", cfg.whisper_model, cfg.whisper_compute, root)
        _local_model = WhisperModel(
            cfg.whisper_model, device="cpu",
            compute_type=cfg.whisper_compute, download_root=str(root),
        )
    return _local_model


async def _local_transcribe(audio: bytes, cfg: Settings) -> str:
    def run():
        model = _get_local_model(cfg)
        segments, _info = model.transcribe(io.BytesIO(audio), vad_filter=True)
        return "".join(s.text for s in segments).strip()

    return await asyncio.to_thread(run)


async def transcribe(audio: bytes, cfg: Settings, providers: dict, uid: int = 0) -> str:
    """Текст из голосового. Свой groq -> свой openai -> env-groq (ТОЛЬКО владелец) -> локально."""
    engine = choose_engine(cfg, providers, uid)
    order = [engine] + [e for e in ("groq", "openai", "groq_env", "local") if e != engine]
    errors: list[str] = []
    for name in order:
        try:
            if name == "groq":
                if "groq" not in providers:
                    continue
                return await providers["groq"].transcribe(audio, "audio/ogg")
            if name == "openai":
                if "openai" not in providers:
                    continue
                return await providers["openai"].transcribe(audio, "audio/ogg")
            if name == "groq_env":
                if not cfg.groq_api_key or uid != cfg.owner_id:
                    continue  # env-ключ — только владелец (audit finding 13/21)
                from openai import AsyncOpenAI
                client = AsyncOpenAI(api_key=cfg.groq_api_key,
                                     base_url="https://api.groq.com/openai/v1")
                resp = await client.audio.transcriptions.create(
                    model=GROQ_STT_MODEL, file=("voice.ogg", audio, "audio/ogg"))
                return resp.text or ""
            if name == "local":
                return await _local_transcribe(audio, cfg)
        except Exception as e:  # noqa: BLE001 - падаем на следующий движок
            log.warning("stt %s не сработал: %s: %s", name, e.__class__.__name__, e)
            errors.append(f"{name}: {e.__class__.__name__}")
    raise SttError("распознавание не удалось (" + ", ".join(errors) + ")")

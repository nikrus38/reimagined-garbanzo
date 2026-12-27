"""Шов: цепочка распознавания голоса (groq -> openai -> local) и её выбор."""
import pytest

from bot.config import Settings
from bot.services import stt


def _cfg(**kw) -> Settings:
    base = dict(bot_token="t", owner_id=1, db_path="data/test.db")
    base.update(kw)
    return Settings(**base)


def test_engine_choice_groq_first():
    assert stt.choose_engine(_cfg(groq_api_key="gsk-x"), {"openai": object()}) == "groq"


def test_engine_choice_openai_when_no_groq():
    assert stt.choose_engine(_cfg(), {"openai": object()}) == "openai"


def test_engine_choice_local_when_no_keys():
    assert stt.choose_engine(_cfg(), {"openrouter": object()}) == "local"


async def test_transcribe_falls_back_to_local(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))
    calls = []

    class _OpenAIStub:
        name = "openai"

        async def transcribe(self, audio, mime):
            calls.append("openai")
            raise stt.SttError("429")

    async def fake_local(audio, cfg):
        calls.append("local")
        return "привет из локального"

    monkeypatch.setattr(stt, "_local_transcribe", fake_local)
    text = await stt.transcribe(b"ogg", cfg, {"openai": _OpenAIStub()})
    assert text == "привет из локального"
    assert calls == ["openai", "local"]  # openai упал -> фолбэк на локальный


async def test_transcribe_local_directly_without_keys(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))
    calls = []

    async def fake_local(audio, cfg):
        calls.append("local")
        return "текст без ключей"

    monkeypatch.setattr(stt, "_local_transcribe", fake_local)
    assert await stt.transcribe(b"ogg", cfg, {"openrouter": object()}) == "текст без ключей"
    assert calls == ["local"]  # ни groq, ни openai не дергались


async def test_transcribe_raises_when_everything_fails(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))

    async def fake_local(audio, cfg):
        raise RuntimeError("no cpu")

    monkeypatch.setattr(stt, "_local_transcribe", fake_local)
    with pytest.raises(stt.SttError):
        await stt.transcribe(b"ogg", cfg, {})

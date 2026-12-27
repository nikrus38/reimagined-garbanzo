"""Шов: цепочка распознавания голоса (свой groq -> свой openai -> env-groq -> local)."""
import pytest

from bot.config import Settings
from bot.services import stt


def _cfg(**kw) -> Settings:
    base = dict(bot_token="t", owner_id=1, db_path="data/test.db")
    base.update(kw)
    return Settings(**base)


def test_engine_choice_own_groq_first():
    assert stt.choose_engine(_cfg(), {"groq": object()}) == "groq"


def test_engine_choice_openai_when_no_groq():
    assert stt.choose_engine(_cfg(), {"openai": object()}) == "openai"


def test_engine_choice_env_groq():
    assert stt.choose_engine(_cfg(groq_api_key="gsk-x", owner_id=1), {}, uid=1) == "groq_env"
    # ????? ? env ?? ??????
    assert stt.choose_engine(_cfg(groq_api_key="gsk-x", owner_id=1), {}, uid=2) == "local"


def test_engine_choice_local_when_nothing():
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
    assert calls == ["openai", "local"]


async def test_transcribe_local_directly_without_keys(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))
    calls = []

    async def fake_local(audio, cfg):
        calls.append("local")
        return "текст без ключей"

    monkeypatch.setattr(stt, "_local_transcribe", fake_local)
    assert await stt.transcribe(b"ogg", cfg, {"openrouter": object()}) == "текст без ключей"
    assert calls == ["local"]


async def test_transcribe_groq_provider_used(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))
    calls = []

    class _GroqStub:
        name = "groq"

        async def transcribe(self, audio, mime):
            calls.append("groq")
            return "текст от groq"

    assert await stt.transcribe(b"ogg", cfg, {"groq": _GroqStub()}) == "текст от groq"
    assert calls == ["groq"]  # дальше и не ходили


async def test_transcribe_raises_when_everything_fails(monkeypatch, tmp_path):
    cfg = _cfg(db_path=str(tmp_path / "db.sqlite"))

    async def fake_local(audio, cfg):
        raise RuntimeError("no cpu")

    monkeypatch.setattr(stt, "_local_transcribe", fake_local)
    with pytest.raises(stt.SttError):
        await stt.transcribe(b"ogg", cfg, {})

"""Шов: хранение чат-ключей — шифрование, маска, удаление."""
import pytest
from sqlalchemy import select

from bot.db.models import SettingRow
from bot.services import secrets as sec


@pytest.fixture(autouse=True)
def _tmp_master_key(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "_master_key_path", lambda: tmp_path / "secret.key")


async def test_store_load_roundtrip(session):
    await sec.store_key(session, "openrouter", "sk-or-v1-abc123XYZdef")
    keys = await sec.load_keys(session)
    assert keys == {"openrouter": "sk-or-v1-abc123XYZdef"}


async def test_key_not_stored_plaintext(session):
    await sec.store_key(session, "openai", "sk-supersecret-key")
    rows = (await session.execute(
        select(SettingRow).where(SettingRow.key == "provider_key:openai")
    )).scalars().all()
    assert rows, "запись должна существовать"
    assert "sk-supersecret-key" not in rows[0].value  # в БД — только шифртекст


async def test_delete_key(session):
    await sec.store_key(session, "gemini", "AIza-xyz123456789")
    await sec.delete_key(session, "gemini")
    assert await sec.load_keys(session) == {}


async def test_master_key_generated_once(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "_master_key_path", lambda: tmp_path / "k.key")
    assert not (tmp_path / "k.key").exists()
    f1 = sec._fernet()
    f2 = sec._fernet()
    assert (tmp_path / "k.key").exists()
    # один и тот же мастер-ключ -> одинаковый контекст расшифровки
    assert f1.encrypt(b"x") != f2.encrypt(b"x")  # nonce разный, но расшифровка сойдётся
    assert f1.decrypt(f2.encrypt(b"x")) == b"x"


def test_mask():
    # >12 символов: первые 6 + «…» + последние 4
    assert sec.mask("sk-or-v1-abcdefgh") == "sk-or-…efgh"
    # короткие (len<=12): только хвост из 2 символов
    assert sec.mask("shortkey1") == "…y1"
    assert sec.mask("") == "—"

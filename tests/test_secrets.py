"""Шов: хранение чат-ключей per-user — шифрование, маска, изоляция."""
import pytest
from sqlalchemy import select

from bot.db import repo
from bot.db.models import ProviderKeyRow, AggregatorRow
from bot.services import secrets as sec

OWNER, ALICE = 1, 2


@pytest.fixture(autouse=True)
def _tmp_master_key(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "_master_key_path", lambda: tmp_path / "secret.key")


async def test_store_load_roundtrip(session):
    await sec.store_key(session, ALICE, "openrouter", "sk-or-v1-abc123XYZdef")
    keys = await sec.load_keys(session, ALICE)
    assert keys == {"openrouter": "sk-or-v1-abc123XYZdef"}


async def test_keys_isolated_per_user(session):
    await sec.store_key(session, ALICE, "openai", "sk-alice-key-12345")
    await sec.store_key(session, OWNER, "openai", "sk-owner-key-67890")
    assert (await sec.load_keys(session, ALICE))["openai"] == "sk-alice-key-12345"
    assert (await sec.load_keys(session, OWNER))["openai"] == "sk-owner-key-67890"


async def test_key_not_stored_plaintext(session):
    await sec.store_key(session, ALICE, "openai", "sk-supersecret-key")
    rows = (await session.execute(
        select(ProviderKeyRow).where(ProviderKeyRow.user_id == ALICE,
                                     ProviderKeyRow.provider == "openai")
    )).scalars().all()
    assert rows, "запись должна существовать"
    assert "sk-supersecret-key" not in rows[0].token


async def test_delete_key(session):
    await sec.store_key(session, ALICE, "gemini", "AIza-xyz123456789")
    await sec.delete_key(session, ALICE, "gemini")
    assert await sec.load_keys(session, ALICE) == {}


async def test_master_key_generated_once(tmp_path, monkeypatch):
    monkeypatch.setattr(sec, "_master_key_path", lambda: tmp_path / "k.key")
    assert not (tmp_path / "k.key").exists()
    f1 = sec._fernet()
    f2 = sec._fernet()
    assert (tmp_path / "k.key").exists()
    assert f1.decrypt(f2.encrypt(b"x")) == b"x"


def test_mask():
    assert sec.mask("sk-or-v1-abcdefgh") == "sk-or-…efgh"
    assert sec.mask("shortkey1") == "…y1"
    assert sec.mask("") == "—"


# --- агрегаторы ---

async def test_aggregator_roundtrip(session):
    await sec.add_agg(session, ALICE, "deepseek", "https://api.deepseek.com/v1", "sk-ds-abc123")
    aggs = await sec.load_aggs(session, ALICE)
    assert len(aggs) == 1
    assert aggs[0]["name"] == "deepseek"
    assert aggs[0]["base_url"] == "https://api.deepseek.com/v1"
    assert aggs[0]["api_key"] == "sk-ds-abc123"


async def test_aggregator_key_encrypted(session):
    await sec.add_agg(session, ALICE, "myproxy", "https://my.ai/v1", "sk-secret-agg-key")
    rows = (await session.execute(select(AggregatorRow))).scalars().all()
    assert all("sk-secret-agg-key" not in r.api_key for r in rows)


async def test_delete_aggregator(session):
    await sec.add_agg(session, ALICE, "myproxy", "https://my.ai/v1", "sk-key")
    await sec.delete_agg(session, ALICE, "myproxy")
    assert await sec.load_aggs(session, ALICE) == []

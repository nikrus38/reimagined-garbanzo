"""Шов: подпись initData мини-аппа (HMAC-SHA256 от BOT_TOKEN)."""
import hashlib
import hmac
from urllib.parse import urlencode

from bot.services.panel import validate_init_data

TOKEN = "123456:ABC-test-token"


def _signed(pairs: dict) -> str:
    d = dict(pairs)
    check = "\n".join(f"{k}={v}" for k, v in sorted(d.items()))
    secret = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
    d["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(d)


def test_valid_init_data():
    data = _signed({"auth_date": "1700000000", "user": '{"id":7969569520}'})
    out = validate_init_data(data, TOKEN)
    assert out is not None
    assert out["user"] == '{"id":7969569520}'
    assert out["auth_date"] == "1700000000"


def test_tampered_rejected():
    data = _signed({"user": '{"id":1}'})
    data += "&extra=1"  # дописанное поле ломает подпись
    assert validate_init_data(data, TOKEN) is None


def test_wrong_token_rejected():
    data = _signed({"user": '{"id":1}'})
    assert validate_init_data(data, "999:other-token") is None


def test_missing_hash_rejected():
    assert validate_init_data("auth_date=1&user=x", TOKEN) is None


def test_garbage_rejected():
    assert validate_init_data("not even urlencoded", TOKEN) is None
    assert validate_init_data("", TOKEN) is None

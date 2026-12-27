"""Шов: валидация исходящих URL (SSRF-граница)."""
import pytest

from bot.utils.urlguard import is_private_target


def test_loopback_blocked():
    assert is_private_target("http://127.0.0.1:8080/internal/set-url?url=x")
    assert is_private_target("http://localhost:8080/anything")
    assert is_private_target("http://[::1]:8080/")


def test_private_ranges_blocked():
    assert is_private_target("http://10.0.0.1/api")
    assert is_private_target("http://172.16.0.1/v1")
    assert is_private_target("http://192.168.1.100/panel")
    assert is_private_target("http://169.254.169.254/latest/meta-data")  # cloud metadata


def test_public_hosts_allowed():
    assert not is_private_target("https://api.openai.com/v1")
    assert not is_private_target("https://example.com")
    assert not is_private_target("http://8.8.8.8/")


def test_dns_to_private_blocked():
    # локальные DNS-имена, резолвящиеся в приватный диапазон
    assert is_private_target("http://host.docker.internal/api")  # резолвится в приватный


def test_bad_urls_blocked():
    assert is_private_target("not a url")
    assert is_private_target("")
    assert is_private_target("http://")  # нет hostname


def test_no_hostname_blocked():
    assert is_private_target("http:///path")

"""Валидация исходящих URL: запрет loopback/private/link-local для пользовательских URL.

Закрывает SSRF-семейство (findings 1, 2, 9-12, 14): /url, агрегаторы и
автопоиск не должны ходить на внутренние адреса сервера.
"""
import ipaddress
import socket
from urllib.parse import urlparse

import httpx


def _resolve_all(host: str) -> list[str] | None:
    """Все IP хоста (v4+v6) или None если не резолвится."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        return list({info[4][0] for info in infos})
    except (socket.gaierror, UnicodeError):
        return None


def is_private_target(url: str) -> bool:
    """True если host — loopback, private, link-local или не резолвится (блокируем)."""
    try:
        parsed = urlparse(url)
        host = parsed.hostname
        if not host:
            return True
        # буквальные IP — проверяем напрямую
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
        except ValueError:
            pass
        # домен — резолвим и проверяем все адреса
        ips = _resolve_all(host)
        if not ips:
            return True
        for addr in ips:
            try:
                ip = ipaddress.ip_address(addr)
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                    return True
            except ValueError:
                continue
        return False
    except Exception:  # noqa: BLE001 - плохой URL = блокируем
        return True


async def safe_get(url: str, timeout: int = 20) -> httpx.Response:
    """GET с проверкой хоста ДО запроса и на каждом redirect-хопе."""
    if is_private_target(url):
        raise ValueError("запрещённый хост (внутренний/приватный адрес)")
    async with httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=False,  # проверяем каждый хоп вручную
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
    ) as http:
        resp = await http.get(url)
        hops = 0
        while resp.is_redirect and hops < 5:
            next_url = str(resp.headers.get("location", ""))
            if not next_url.startswith(("http://", "https://")):
                # относительный redirect — резолвим
                next_url = str(resp.url.join(next_url))
            if is_private_target(next_url):
                raise ValueError("redirect на внутренний/приватный адрес")
            resp = await http.get(next_url)
            hops += 1
        return resp

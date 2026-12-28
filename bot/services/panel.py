"""Мини-апп «Панель» (Telegram Web App): настройки профиля, функции, ключи,
модели с сравнением, баланс, пользователи (владелец).

Безопасность:
- каждый запрос к /api валидирует подпись initData (HMAC-SHA256 от BOT_TOKEN),
  проверяет свежесть auth_date (24ч) и принадлежность к белому списку;
- ключи приходят по HTTPS-туннелю, шифруются Fernet и наружу отдаются только маской;
- /internal/* требует bearer-токен, генерируемый при старте (закрывает
  подмену кнопки меню через туннель — audit finding 3/5/6);
- модельные slug'и фильтруются по charset до попадания в SPA (audit finding 4, XSS);
- CSP заголовок на странице.
"""
import contextlib
import hashlib
import hmac
import json
import logging
import re
import secrets as pysecrets
import time
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, WebAppInfo
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import route, usable_models
from ..config import Settings
from ..db import repo
from ..handlers.settings_cmd import STYLES
from ..keyboards import SETTINGS_META
from ..services import usercontext
from ..services.secrets import CHAT_KEY_PROVIDERS, mask
from .balance import balance_data, format_report
from .webchat import send_message as webchat_send

log = logging.getLogger(__name__)

TOGGLE_KEYS = tuple(k for k, _ in SETTINGS_META)
INITDATA_MAX_AGE_S = 24 * 3600  # freshness: подпись живёт сутки
SLUG_SAFE = re.compile(r"^[A-Za-z0-9._:@/\-]+$")  # charset для модельных slug'ов (XSS fix)
CSP = (
    "default-src 'self'; "
    # SPA целиком inline + telegram-web-app.js с telegram.org — иначе панель не стартует
    "script-src 'self' 'unsafe-inline' https://telegram.org; "
    "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
    # Telegram Web/Desktop открывает мини-апп в iframe с web.telegram.org
    "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
)

# токен для /internal/*: генерируется при старте, передаётся туннель-скрипту
_internal_token: str = ""

# вход в веб-панель: заявки на подтверждение в Telegram (в памяти процесса)
LOGIN_TTL_S = 180
_logins: dict[str, dict] = {}       # id -> {uid, status, exp, token}
_login_hits: dict[str, list[float]] = {}  # ip -> времена попыток (rate limit)


def resolve_login(login_id: str, uid: int, approve: bool) -> tuple[bool, str | None]:
    """Подтверждение входа из бота. -> (обработано, токен сессии если approve)."""
    rec = _logins.get(login_id)
    if not rec or rec.get("status") != "pending" or rec["uid"] != uid:
        return False, None
    if time.time() > rec["exp"]:
        rec["status"] = "expired"
        return False, None
    if approve:
        token = pysecrets.token_urlsafe(32)
        rec["token"] = token
        rec["status"] = "ok"
        return True, token
    rec["status"] = "no"
    return True, None

# зарезервированные имена — нельзя использовать для своих агрегаторов
RESERVED_PROVIDER_NAMES = frozenset(
    {"openai", "openrouter", "anthropic", "gemini", "groq", "ollama", "opencode", "compat"}
)


def get_internal_token() -> str:
    global _internal_token
    if not _internal_token:
        _internal_token = pysecrets.token_urlsafe(32)
    return _internal_token


def validate_init_data(init_data: str, bot_token: str) -> dict | None:
    """Проверка подписи initData + свежесть auth_date. None = отвергнуто."""
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
        received = pairs.pop("hash", "")
        if not received:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calc, received):
            return None
        # freshness: отвергаем подписи старше суток (audit finding 20)
        auth_date = pairs.get("auth_date")
        if auth_date and time.time() - float(auth_date) > INITDATA_MAX_AGE_S:
            log.warning("initData отвергнут: подпись старше %ss", INITDATA_MAX_AGE_S)
            return None
        return pairs
    except Exception:  # noqa: BLE001
        return None


async def set_menu_button(bot, url: str) -> None:
    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(text="⚙️ Панель", web_app=WebAppInfo(url=url))
    )


def _json(data, status=200) -> web.Response:
    return web.json_response(
        data, status=status,
        headers={"Content-Security-Policy": CSP},
        dumps=lambda o: json.dumps(o, ensure_ascii=False),
    )


def _has_internal_token(request) -> bool:
    """Bearer-токен на /internal/* (передаётся туннель-скриптом)."""
    auth = request.headers.get("Authorization", "")
    return bool(_internal_token) and hmac.compare_digest(auth, f"Bearer {_internal_token}")


def _safe_slug(slug: str) -> str:
    """Валидный для отображения slug или безопасная маска (XSS fix)."""
    return slug if SLUG_SAFE.match(slug) else re.sub(r"[^A-Za-z0-9._:@\-]", "_", slug)


# ---------------- API ----------------

class Panel:
    """Сборка aiohttp-приложения; держит ссылки на bot/pool/cfg."""

    def __init__(self, cfg: Settings, bot, pool):
        self.cfg = cfg
        self.bot = bot
        self.pool = pool
        get_internal_token()

    def make_app(self) -> web.Application:
        app = web.Application()
        app["cfg"] = self.cfg
        app["bot"] = self.bot
        app["pool"] = self.pool
        app.add_routes([
            web.get("/", self.handle_index),
            web.get("/healthz", self.handle_health),
            web.get("/internal/token", self.handle_token),
            web.post("/api/state", self.handle_state),
            web.post("/api/toggle", self.handle_toggle),
            web.post("/api/profile", self.handle_profile),
            web.post("/api/key", self.handle_key),
            web.post("/api/agg", self.handle_agg),
            web.post("/api/model", self.handle_model),
            web.post("/api/theme", self.handle_theme),
            web.post("/api/imgfmt", self.handle_imgfmt),
            web.post("/api/balance", self.handle_balance),
            web.post("/api/invite", self.handle_invite),
            web.post("/api/revoke", self.handle_revoke),
            web.post("/api/login/start", self.handle_login_start),
            web.get("/api/login/status", self.handle_login_status),
            web.post("/api/chats", self.handle_chats),
            web.post("/api/chat/new", self.handle_chat_new),
            web.post("/api/chat/delete", self.handle_chat_delete),
            web.post("/api/chat/messages", self.handle_chat_messages),
            web.post("/api/chat/send", self.handle_chat_send),
            web.get("/internal/set-url", self.handle_set_url),
        ])
        return app

    async def _session(self):
        return self.pool()

    async def _user(self, request) -> tuple[int | None, AsyncSession]:
        """(uid, session) или (None, session) при отказе доступа.

        Два способа входа: Telegram Mini App (initData) или веб-сессия
        (вход по ID + подтверждение кнопкой в боте -> заголовок X-Session).
        """
        session = self.pool()
        uid: int | None = None
        init_data = request.headers.get("X-Init-Data", "")
        if init_data:
            data = validate_init_data(init_data, self.cfg.bot_token)
            if not data:
                return None, session
            try:
                user = json.loads(data.get("user", "{}"))
            except ValueError:
                return None, session
            uid = user.get("id")
        else:
            token = request.headers.get("X-Session", "")
            if token:
                uid = await repo.get_web_session_uid(session, token)
        if uid is None:
            return None, session
        if uid != self.cfg.owner_id and not await repo.is_whitelisted(session, uid):
            return None, session
        return uid, session

    # --- базовые ---

    async def handle_index(self, _request) -> web.Response:
        return web.Response(text=PAGE, content_type="text/html", charset="utf-8",
                            headers={"Content-Security-Policy": CSP})

    async def handle_health(self, _request) -> web.Response:
        return _json({"ok": True})

    async def handle_token(self, request: web.Request) -> web.Response:
        """Токен для туннель-скрипта: только изнутри контейнера (не через туннель)."""
        # проверяем что запрос пришёл изнутри Docker-сети (не через публичный туннель)
        peer = request.remote or ""
        import ipaddress
        try:
            ip = ipaddress.ip_address(peer)
            if not (ip.is_private or ip.is_loopback):
                return _json({"error": "только изнутри"}, status=403)
        except ValueError:
            return _json({"error": "только изнутри"}, status=403)
        return _json({"token": get_internal_token()})

    async def handle_set_url(self, request: web.Request) -> web.Response:
        if not _has_internal_token(request):
            return _json({"error": "требуется internal-токен"}, status=403)
        url = request.query.get("url", "")
        if not url.startswith("https://"):
            return _json({"error": "нужен https URL"}, status=400)
        with contextlib.suppress(Exception):
            await set_menu_button(self.bot, url)
        log.info("panel url -> %s", url)
        return _json({"ok": True})

    # --- состояние ---

    async def handle_state(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        cfg = self.cfg
        s = await repo.load_settings(session, uid)
        providers = await usercontext.get_providers(session, cfg, uid)
        catalog = await usercontext.get_catalog(session, cfg, uid, providers)
        keys = await repo.load_key_rows(session, uid)
        from ..services.secrets import decrypt as _dec
        keys_masked = {}
        for p in CHAT_KEY_PROVIDERS:
            keys_masked[p] = mask(_dec(keys[p])) if p in keys else None
        aggs = await repo.list_aggregator_rows(session, uid)
        aggs_out = [{"name": a.name, "base_url": a.base_url,
                     "key_mask": mask(_dec(a.api_key))} for a in aggs]
        usable_slugs = {x.slug for x in usable_models(catalog.models, providers)}
        models_out = []
        for m in catalog.models:
            r = route(m.slug, providers) if m.slug in usable_slugs else None
            models_out.append({
                "slug": _safe_slug(m.slug),  # XSS fix: валидный charset
                "name": m.name,  # отображается через esc() на клиенте (пробелы/кириллица важны)
                "badges": m.badges(),
                "context": m.context_window, "in": m.input_cost, "out": m.output_cost,
                "usable": m.slug in usable_slugs,
                "prov": r[0].name if r else None,
                "cur": m.slug == s.get("current_model"),
            })
        users_out, invites_out = [], []
        if uid == cfg.owner_id:
            for u in await repo.list_users(session):
                users_out.append({"user_id": u.user_id,
                                  "created": u.created_at.isoformat()[:10] if u.created_at else "",
                                  "invited_by": u.invited_by, "active": u.active})
            invites_out = [i.code for i in await repo.open_invites(session)]
        return _json({
            "ok": True,
            "uid": uid,
            "is_owner": uid == cfg.owner_id,
            "theme": s.get("theme", ""),
            "imgfmt": s.get("image_format") or "jpeg",
            "profile": {
                "system_prompt": s["system_prompt"],
                "style_name": s.get("style_name") or "",
                "styles": STYLES,
                "facts": s.get("memory_facts") or [],
            },
            "settings": {k: s[k] for k in TOGGLE_KEYS},
            "params": {"temperature": s["temperature"], "top_p": s.get("top_p", 1.0),
                       "max_tokens": s["max_tokens"], "budget": s["budget_usd"]},
            "keys": keys_masked,
            "aggs": aggs_out,
            "models": models_out,
            "cur_model": s.get("current_model"),
            "users": users_out,
            "invites": invites_out,
            "needs_onboarding": not keys and not aggs and not (uid == cfg.owner_id and providers),
        })

    async def handle_toggle(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        key = body.get("key")
        if key not in TOGGLE_KEYS:
            return _json({"error": "неизвестная настройка"}, status=400)
        s = await repo.load_settings(session, uid)
        s[key] = not s[key]
        await repo.set_setting(session, uid, key, s[key])
        return _json({"ok": True, "key": key, "value": s[key]})

    async def handle_profile(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        s = await repo.load_settings(session, uid)
        if "system_prompt" in body:
            await repo.set_setting(session, uid, "system_prompt", str(body["system_prompt"])[:4000])
            await repo.set_setting(session, uid, "style_name", "")
        if "style" in body:
            name = str(body["style"])
            if name in STYLES:
                await repo.set_setting(session, uid, "system_prompt", STYLES[name])
                await repo.set_setting(session, uid, "style_name", name)
            else:
                return _json({"error": "неизвестный стиль"}, status=400)
        if "fact_add" in body:
            fact = str(body["fact_add"]).strip()[:500]
            if fact:
                facts = list(s.get("memory_facts") or [])
                facts.append(fact)
                await repo.set_setting(session, uid, "memory_facts", facts)
        if "fact_del" in body:
            facts = list(s.get("memory_facts") or [])
            try:
                facts.pop(int(body["fact_del"]))
                await repo.set_setting(session, uid, "memory_facts", facts)
            except (ValueError, IndexError):
                return _json({"error": "плохой индекс"}, status=400)
        if "budget" in body:
            try:
                await repo.set_setting(session, uid, "budget_usd", max(0.0, float(body["budget"])))
            except (ValueError, TypeError):
                return _json({"error": "нужно число"}, status=400)
        return _json({"ok": True})

    async def handle_key(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        provider = str(body.get("provider", "")).lower()
        key = str(body.get("key", "")).strip()
        if provider not in CHAT_KEY_PROVIDERS or len(key) < 8:
            return _json({"error": "проверьте провайдера и ключ"}, status=400)
        from ..services.secrets import store_key
        await store_key(session, uid, provider, key)
        usercontext.invalidate_catalogs()
        return _json({"ok": True, "mask": mask(key)})

    async def handle_agg(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        if "del" in body:
            from ..services.secrets import delete_agg
            await delete_agg(session, uid, str(body["del"]).lower())
            usercontext.invalidate_catalogs()
            return _json({"ok": True})
        name = str(body.get("name", "")).lower().strip()[:30]
        base_url = str(body.get("base_url", "")).strip()
        key = str(body.get("key", "")).strip()
        # SSRF fix: валидация хоста + запрет зарезервированных имён (finding 7)
        from ..utils.urlguard import is_private_target
        if name in RESERVED_PROVIDER_NAMES:
            return _json({"error": f"«{name}» — зарезервированное имя, выберите другое"}, status=400)
        if not name.isalnum() or not base_url.startswith(("http://", "https://")) or len(key) < 8:
            return _json({"error": "имя (латиницей), https://… и ключ"}, status=400)
        if is_private_target(base_url):
            return _json({"error": "base_url указывает на приватный/внутренний адрес"}, status=400)
        from ..services.secrets import add_agg
        await add_agg(session, uid, name, base_url, key)
        usercontext.invalidate_catalogs()
        return _json({"ok": True})

    async def handle_model(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        slug = str(body.get("slug", ""))
        cfg = self.cfg
        providers = await usercontext.get_providers(session, cfg, uid)
        catalog = await usercontext.get_catalog(session, cfg, uid, providers)
        if catalog.find(slug) is None:
            return _json({"error": "неизвестная модель"}, status=400)
        await repo.set_setting(session, uid, "current_model", slug)
        return _json({"ok": True})

    async def handle_theme(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        theme = str(body.get("theme", ""))
        if theme not in ("", "dark", "light"):
            return _json({"error": "тема: dark|light|пусто"}, status=400)
        await repo.set_setting(session, uid, "theme", theme)
        return _json({"ok": True})

    async def handle_imgfmt(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        fmt = str(body.get("format", "")).lower()
        if fmt not in ("jpeg", "png", "pdf"):
            return _json({"error": "формат: jpeg|png|pdf"}, status=400)
        await repo.set_setting(session, uid, "image_format", fmt)
        return _json({"ok": True})

    async def handle_balance(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        cfg = self.cfg
        providers = await usercontext.get_providers(session, cfg, uid)
        catalog = await usercontext.get_catalog(session, cfg, uid, providers)
        data = await balance_data(session, catalog, providers, cfg, uid)
        return _json({"ok": True, "text": format_report(data), "data": data})

    # --- вход в веб-панель (Telegram ID + подтверждение кнопкой в боте) ---

    async def handle_login_start(self, request: web.Request) -> web.Response:
        # за Caddy remote всегда 127.0.0.1 — реальный IP клиента в X-Forwarded-For
        fwd = request.headers.get("X-Forwarded-For", "")
        peer = fwd.split(",")[0].strip() if fwd else (request.remote or "?")
        now = time.time()
        hits = [t for t in _login_hits.get(peer, []) if now - t < 60]
        _login_hits[peer] = hits
        if len(hits) >= 5:
            return _json({"error": "Слишком много попыток — подождите минуту"}, status=429)
        try:
            body = await request.json()
        except ValueError:
            return _json({"error": "плохой запрос"}, status=400)
        try:
            tg_id = int(str(body.get("tg_id", "")).strip())
        except (ValueError, TypeError):
            return _json({"error": "Нужен числовой Telegram ID"}, status=400)
        if tg_id <= 0:
            return _json({"error": "Нужен числовой Telegram ID"}, status=400)
        async with self.pool() as session:
            allowed = tg_id == self.cfg.owner_id or await repo.is_whitelisted(session, tg_id)
        if not allowed:
            return _json({"error": "Нет доступа — попросите инвайт-код у владельца"}, status=403)
        hits.append(now)
        login_id = pysecrets.token_urlsafe(12)
        _logins[login_id] = {
            "uid": tg_id, "status": "pending", "exp": now + LOGIN_TTL_S, "token": None,
        }
        # подчистим старые заявки, чтобы память не росла
        for k in [k for k, v in _logins.items() if now - v["exp"] > 600]:
            _logins.pop(k, None)
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Подтвердить", callback_data=f"wl:{login_id}:1"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"wl:{login_id}:0"),
        ]])
        try:
            await self.bot.send_message(
                tg_id,
                "🔐 Вход в веб-панель бота.\n\n"
                "Если это вы — подтвердите вход. Запрос действует 3 минуты.",
                reply_markup=kb,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("login: не смог написать в Telegram %s: %s", tg_id, e.__class__.__name__)
            _logins.pop(login_id, None)
            return _json({"error": "Не смог написать в Telegram — сначала откройте бота и нажмите /start"},
                         status=502)
        return _json({"ok": True, "id": login_id})

    async def handle_login_status(self, request: web.Request) -> web.Response:
        login_id = request.query.get("id", "")
        rec = _logins.get(login_id)
        if rec is None:
            return _json({"status": "expired"})
        if rec["status"] == "pending" and time.time() > rec["exp"]:
            rec["status"] = "expired"
        out = {"status": rec["status"]}
        if rec["status"] == "ok":
            out["token"] = rec["token"]
        return _json(out)

    # --- веб-чаты (несколько диалогов) ---

    async def handle_chats(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        rows = await repo.list_web_chats(session, uid)
        return _json({"ok": True, "chats": [
            {"id": r.id, "title": r.title,
             "updated": r.updated_at.isoformat() if r.updated_at else ""} for r in rows
        ]})

    async def handle_chat_new(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        row = await repo.create_web_chat(session, uid)
        return _json({"ok": True, "id": row.id, "title": row.title})

    async def handle_chat_delete(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        try:
            chat_id = int(body.get("id"))
        except (TypeError, ValueError):
            return _json({"error": "плохой id"}, status=400)
        await repo.delete_web_chat(session, chat_id, uid)
        return _json({"ok": True})

    async def handle_chat_messages(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        try:
            chat_id = int(body.get("id"))
        except (TypeError, ValueError):
            return _json({"error": "плохой id"}, status=400)
        if await repo.get_web_chat(session, chat_id, uid) is None:
            return _json({"error": "чат не найден"}, status=404)
        rows = await repo.get_web_messages(session, chat_id, 200)
        return _json({"ok": True, "messages": [
            {"role": r.role, "content": r.content} for r in rows
        ]})

    async def handle_chat_send(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        body = await request.json()
        try:
            chat_id = int(body.get("id"))
        except (TypeError, ValueError):
            return _json({"error": "плохой id"}, status=400)
        text = str(body.get("text", "")).strip()[:4000]
        if not text:
            return _json({"error": "пустое сообщение"}, status=400)
        chat = await repo.get_web_chat(session, chat_id, uid)
        if chat is None:
            return _json({"error": "чат не найден"}, status=404)
        cfg = self.cfg
        providers = await usercontext.get_providers(session, cfg, uid)
        catalog = await usercontext.get_catalog(session, cfg, uid, providers)
        res = await webchat_send(session, cfg, uid, chat, text, providers, catalog)
        if res.get("error"):
            return _json({"error": res["error"]}, status=400)
        return _json({"ok": True, **res})

    # --- владелец ---

    async def handle_invite(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        if uid != self.cfg.owner_id:
            return _json({"error": "только владелец"}, status=403)
        code = await repo.create_invite(session, uid)
        return _json({"ok": True, "code": code})

    async def handle_revoke(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        if uid != self.cfg.owner_id:
            return _json({"error": "только владелец"}, status=403)
        try:
            target = int((await request.json()).get("user_id", 0))
        except ValueError:
            return _json({"error": "нужен user_id"}, status=400)
        if target == self.cfg.owner_id:
            return _json({"error": "владельца нельзя"}, status=400)
        await repo.deactivate_user(session, target)
        return _json({"ok": True})


async def start_panel(cfg: Settings, bot, pool) -> web.AppRunner:
    panel = Panel(cfg, bot, pool)
    runner = web.AppRunner(panel.make_app())
    await runner.setup()
    site = web.TCPSite(runner, cfg.panel_bind, cfg.panel_port)
    await site.start()
    log.info("панель слушает %s:%s (internal-токен активен)", cfg.panel_bind, cfg.panel_port)
    return runner


# ---------------- SPA ----------------

PAGE = r"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Панель бота</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{
  --bg:#0F1115;--surface:#171A20;--surface2:#1E222B;--inset:#0B0D11;
  --line:rgba(255,255,255,.065);--line2:rgba(255,255,255,.12);
  --tx:#ECEFF5;--tx2:#9AA3B2;--tx3:#6C7484;
  --acc:#F0A36B;--acc-tx:#1A130C;--acc-soft:rgba(240,163,107,.14);
  --ok:#57B98A;--bad:#F07E7E;
  --trk-off:#262B35;--thumb-off:#8A93A3;
  color-scheme:dark;
}
html[data-theme="light"]{
  --bg:#F7F6F2;--surface:#FFFFFF;--surface2:#F0EEE8;--inset:#F3F1EB;
  --line:rgba(35,30,20,.09);--line2:rgba(35,30,20,.16);
  --tx:#20242B;--tx2:#5E6672;--tx3:#8C929C;
  --acc:#A85A28;--acc-tx:#FFFFFF;--acc-soft:rgba(168,90,40,.10);
  --ok:#1E7A4C;--bad:#C23A3A;
  --trk-off:#D8D4CB;--thumb-off:#FFFFFF;
  color-scheme:light;
}
*{box-sizing:border-box;margin:0;padding:0}
[hidden]{display:none!important}
html{-webkit-text-size-adjust:100%}
body{font:15px/1.45 -apple-system,BlinkMacSystemFont,'SF Pro Text','Segoe UI',Roboto,system-ui,sans-serif;
  background:var(--bg);color:var(--tx);min-height:100dvh;
  -webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;
  padding-bottom:calc(78px + env(safe-area-inset-bottom))}
button,input,textarea,select{font:inherit;color:inherit}
button{cursor:pointer;-webkit-tap-highlight-color:transparent}
:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
svg{display:block;flex:0 0 auto}
.top{position:sticky;top:0;z-index:5;display:flex;align-items:center;justify-content:space-between;
  padding:12px 16px 8px;background:var(--bg);
  background:color-mix(in srgb,var(--bg) 86%,transparent);
  backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px)}
.top h1{font-size:19px;font-weight:650;letter-spacing:-.01em;text-wrap:balance}
.iconbtn{width:44px;height:44px;display:grid;place-items:center;border:0;background:transparent;
  color:var(--tx2);border-radius:12px;flex:0 0 auto}
.iconbtn:active{background:var(--surface2);color:var(--tx)}
main{max-width:600px;margin:0 auto;padding:4px 16px 16px}
.sec{margin-bottom:22px}
.sec-h{display:flex;align-items:baseline;justify-content:space-between;margin:0 4px 8px}
.sec-h h2{font-size:13px;font-weight:550;color:var(--tx2)}
.sec-h .meta{font-size:12px;color:var(--tx3);font-variant-numeric:tabular-nums}
.grp{background:var(--surface);border:1px solid var(--line);border-radius:14px;overflow:hidden}
.row{display:flex;align-items:center;gap:12px;padding:11px 14px;min-height:54px;position:relative;text-wrap:pretty}
.row+.row::before{content:"";position:absolute;left:14px;right:0;top:0;height:1px;background:var(--line)}
.mrow{display:flex;align-items:center;gap:12px;padding:11px 14px;position:relative;cursor:pointer}
.mrow+.mrow::before{content:"";position:absolute;left:14px;right:0;top:0;height:1px;background:var(--line)}
.mrow:active{background:var(--surface2)}
.rb{flex:1;min-width:0;display:flex;flex-direction:column;gap:1px}
.rt{font-size:15px;line-height:1.32;overflow-wrap:anywhere}
.rs{font-size:12.5px;color:var(--tx2);line-height:1.38;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
.rs.one{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tile{flex:0 0 auto;width:30px;height:30px;border-radius:9px;background:var(--surface2);
  display:grid;place-items:center;color:var(--tx2)}
.tile.txt{font-size:11.5px;font-weight:700;letter-spacing:.02em}
.sw{flex:0 0 auto;width:48px;height:30px;border-radius:99px;background:var(--trk-off);
  border:1px solid transparent;position:relative;padding:0;transition:background-color .18s ease}
html[data-theme="light"] .sw{border-color:var(--line2)}
.sw::after{content:"";position:absolute;top:2px;left:3px;width:24px;height:24px;border-radius:50%;
  background:var(--thumb-off);transition:transform .18s cubic-bezier(.3,.7,.4,1),background-color .18s ease}
.sw.on{background:var(--acc);border-color:transparent}
.sw.on::after{transform:translateX(16px);background:var(--acc-tx)}
.act{display:flex;width:100%;align-items:center;justify-content:center;gap:8px;min-height:46px;
  background:var(--acc);color:var(--acc-tx);border:0;border-radius:12px;font-size:15px;font-weight:600;
  transition:transform .12s ease,opacity .12s ease}
.act:active{transform:scale(.985);opacity:.9}
.rowact{display:block;width:100%;border:0;border-top:1px solid var(--line);background:none;
  color:var(--acc);font-size:15px;font-weight:600;padding:13px 14px;text-align:center}
.rowact:active{background:var(--surface2)}
.ghost{display:inline-flex;align-items:center;gap:6px;min-height:38px;padding:0 12px;border-radius:10px;
  background:var(--surface2);border:1px solid var(--line);color:var(--tx);font-size:13.5px;font-weight:500;flex:0 0 auto}
.ghost:active{opacity:.8}
.ghost.danger{color:var(--bad)}
.lnk{background:none;border:0;color:var(--acc);font-size:13.5px;font-weight:550;padding:6px 2px;flex:0 0 auto}
.inp{width:100%;background:var(--inset);border:1px solid var(--line2);border-radius:11px;
  color:var(--tx);padding:11px 12px;display:block}
.inp::placeholder{color:var(--tx3)}
.inp:focus{outline:none;border-color:var(--acc);box-shadow:0 0 0 3px var(--acc-soft)}
textarea.inp{min-height:92px;resize:vertical;line-height:1.5}
select.inp{appearance:none;background-image:linear-gradient(45deg,transparent 50%,var(--tx2) 50%),linear-gradient(135deg,var(--tx2) 50%,transparent 50%);
  background-position:calc(100% - 18px) 50%,calc(100% - 13px) 50%;background-size:5px 5px,5px 5px;background-repeat:no-repeat;padding-right:34px}
.stack{display:flex;flex-direction:column;gap:8px}
.pad{padding:12px 14px 14px}
.hint{color:var(--tx2);font-size:12.5px;line-height:1.45;text-wrap:pretty}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{min-height:36px;padding:0 13px;border-radius:99px;border:1px solid var(--line2);
  background:transparent;color:var(--tx2);font-size:13.5px;transition:background-color .15s,color .15s,border-color .15s}
.chip.on{background:var(--acc-soft);border-color:var(--acc);color:var(--acc);font-weight:600}
.cmpgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(104px,1fr));gap:8px}
.cmpcard{background:var(--surface);border:1px solid var(--acc);border-radius:12px;padding:10px;
  display:flex;flex-direction:column;gap:3px;text-align:left;cursor:pointer}
.cmpname{font-size:13px;font-weight:600;line-height:1.25;overflow-wrap:anywhere}
.check{flex:0 0 auto;width:28px;height:28px;border-radius:9px;border:1.5px solid var(--line2);
  display:grid;place-items:center;background:transparent;color:var(--acc);padding:0;position:relative}
.check::after{content:"";position:absolute;inset:-8px}
.check.on{background:var(--acc-soft);border-color:var(--acc)}
.cur-dot{display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--ok);
  margin-right:7px;vertical-align:1px}
.tag{font-size:11.5px;color:var(--ok);font-weight:600;flex:0 0 auto}
.empty{padding:22px 14px;text-align:center;color:var(--tx2);font-size:13.5px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px;font-variant-numeric:tabular-nums}
.dot{flex:0 0 auto;width:8px;height:8px;border-radius:50%;background:var(--ok)}
.dot.off{background:var(--tx3)}
.invs{display:flex;flex-wrap:wrap;gap:8px}
.inv{display:inline-flex;align-items:center;gap:8px;padding:9px 12px;border-radius:10px;
  border:1px dashed var(--line2);background:var(--surface2);color:var(--acc);
  font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:15px;font-weight:700;letter-spacing:.14em}
.inv:active{opacity:.75}
.prose{white-space:pre-line;font-size:14px;line-height:1.65;font-variant-numeric:tabular-nums;color:var(--tx)}
.toast{position:fixed;left:50%;bottom:calc(86px + env(safe-area-inset-bottom));
  transform:translate(-50%,6px);z-index:9;background:var(--surface2);border:1px solid var(--line2);
  color:var(--tx);padding:9px 14px;border-radius:12px;font-size:13.5px;opacity:0;pointer-events:none;
  transition:opacity .18s ease,transform .18s ease;max-width:calc(100% - 32px);text-align:center}
.toast.show{opacity:1;transform:translate(-50%,0)}
nav{position:fixed;left:0;right:0;bottom:0;z-index:6;display:flex;justify-content:space-around;gap:2px;
  padding:6px 8px calc(6px + env(safe-area-inset-bottom));background:var(--bg);border-top:1px solid var(--line)}
nav button{flex:1 1 0;min-width:0;background:none;border:0;color:var(--tx3);display:flex;flex-direction:column;
  align-items:center;gap:3px;padding:6px 1px 4px;font-size:10.5px;font-weight:500;border-radius:10px;
  transition:color .15s ease;white-space:nowrap}
nav button.cur{color:var(--acc)}
@keyframes secin{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
main>section:not([hidden]){animation:secin .18s ease-out}
/* поиск и чипы каталогов */
.search{position:relative;margin-bottom:10px}
.search svg{position:absolute;left:12px;top:50%;transform:translateY(-50%);color:var(--tx3);pointer-events:none}
.search .inp{padding-left:36px}
.chips.sm{gap:6px;margin-bottom:10px}
.chips.sm .chip{min-height:32px;font-size:12.5px;padding:0 11px}
/* баланс */
.big{font-size:34px;font-weight:650;letter-spacing:-.02em;line-height:1.1;font-variant-numeric:tabular-nums}
.bar{height:6px;border-radius:99px;background:var(--surface2);overflow:hidden;margin-top:12px}
.bar i{display:block;height:100%;background:var(--acc);border-radius:99px}
.stats{display:grid;grid-template-columns:1fr 1fr;gap:8px}
.stat{background:var(--surface2);border-radius:12px;padding:11px 12px}
.statv{font-size:21px;font-weight:650;letter-spacing:-.01em;font-variant-numeric:tabular-nums;line-height:1.2}
.statl{font-size:12px;color:var(--tx2);line-height:1.3;margin-top:3px}
.kv{display:flex;justify-content:space-between;gap:12px;padding:9px 0;font-size:13.5px;border-top:1px solid var(--line)}
.kv:first-child{border-top:0;padding-top:0}
.kv span{color:var(--tx2);flex:0 0 auto}
.kv b{font-weight:550;text-align:right;font-variant-numeric:tabular-nums}
.vt{font-size:14px;font-weight:550;flex:0 0 auto;font-variant-numeric:tabular-nums}
/* чат */
.chathead{display:flex;align-items:center;gap:6px;margin-bottom:8px}
.chathead .ttl{flex:1;min-width:0;font-size:16px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.chatrow{display:flex;align-items:center;gap:10px;padding:13px 14px;cursor:pointer;position:relative}
.chatrow+.chatrow::before{content:"";position:absolute;left:14px;right:0;top:0;height:1px;background:var(--line)}
.chatrow:active{background:var(--surface2)}
.chatrow .rb{gap:2px}
.msgs{display:flex;flex-direction:column;gap:8px;padding:4px 0 12px}
.msg{display:flex}
.msg.me{justify-content:flex-end}
.msg.ai{justify-content:flex-start}
.bubble{max-width:86%;padding:9px 12px;border-radius:16px;font-size:14.5px;line-height:1.45;
  white-space:pre-wrap;overflow-wrap:anywhere;text-wrap:pretty}
.msg.me .bubble{background:var(--acc-soft);border:1px solid transparent;border-bottom-right-radius:5px}
.msg.ai .bubble{background:var(--surface);border:1px solid var(--line);border-bottom-left-radius:5px}
.bubble.typing{display:flex;gap:4px;align-items:center;padding:13px 14px}
.bubble.typing i{width:6px;height:6px;border-radius:50%;background:var(--tx2);animation:blink 1.2s infinite ease-in-out}
.bubble.typing i:nth-child(2){animation-delay:.18s}
.bubble.typing i:nth-child(3){animation-delay:.36s}
@keyframes blink{0%,80%,100%{opacity:.25}40%{opacity:1}}
.composer{position:sticky;bottom:calc(60px + env(safe-area-inset-bottom));z-index:4;display:flex;gap:8px;
  align-items:flex-end;background:var(--bg);padding:8px 0 6px}
.composer textarea{flex:1;min-height:44px;max-height:120px;resize:none;padding:11px 12px;line-height:1.4}
.sendbtn{flex:0 0 auto;width:44px;height:44px;border-radius:12px;border:0;background:var(--acc);
  color:var(--acc-tx);display:grid;place-items:center;transition:transform .12s ease,opacity .12s ease}
.sendbtn:active{transform:scale(.94)}
.sendbtn:disabled{opacity:.45}
/* вход по Telegram ID */
#login{position:fixed;inset:0;z-index:25;background:var(--bg);display:flex;padding:24px}
.loginbox{max-width:340px;margin:auto;width:100%;display:flex;flex-direction:column;gap:10px}
.loginbox h2{font-size:21px;font-weight:650;letter-spacing:-.01em;margin-top:4px}
.loginbox .hint{font-size:13px}
#wizard{position:fixed;inset:0;z-index:20;background:var(--bg);display:none;flex-direction:column;
  padding:28px 20px calc(20px + env(safe-area-inset-bottom));max-width:560px;margin:0 auto;overflow:auto}
.wdots{display:flex;gap:6px;margin-bottom:18px}
.wdots i{height:4px;width:22px;border-radius:99px;background:var(--surface2);transition:background-color .2s}
.wdots i.on{background:var(--acc)}
#wizard .wstep{font-size:12.5px;color:var(--tx2);margin-bottom:4px}
#wizard h3{font-size:22px;font-weight:650;letter-spacing:-.01em;margin-bottom:8px;text-wrap:balance}
#wizard .hint{margin-bottom:16px}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{transition-duration:0s!important;animation-duration:0s!important}}
</style></head><body>

<header class="top">
  <h1 id="ttl">Панель</h1>
  <button class="iconbtn" id="themeBtn" onclick="flipTheme()" aria-label="Сменить тему"></button>
</header>

<div id="wizard">
  <div class="wdots" id="wdots"></div>
  <div class="wstep" id="wStep">Шаг 1 из 3</div>
  <h3 id="wTitle"></h3>
  <div class="hint" id="wHint"></div>
  <div id="wBody"></div>
</div>

<main id="app" hidden>
  <section id="tab-profile"></section>
  <section id="tab-funcs"></section>
  <section id="tab-keys"></section>
  <section id="tab-models"></section>
  <section id="tab-chat"></section>
  <section id="tab-balance"></section>
  <section id="tab-users"></section>
</main>

<div id="login" hidden>
  <div class="loginbox">
    <span class="tile" style="width:42px;height:42px;border-radius:12px" id="loginIcon"></span>
    <h2>Вход в панель</h2>
    <p class="hint">Введите ваш Telegram ID — бот пришлёт в чат кнопку подтверждения. ID можно узнать у @userinfobot.</p>
    <input class="inp" id="tgId" inputmode="numeric" autocomplete="off" placeholder="Например, 123456789">
    <button class="act" onclick="loginStart()">Продолжить</button>
    <p class="hint" id="loginStatus"></p>
  </div>
</div>

<nav id="nav"></nav>
<div class="toast" id="toast"></div>

<script>
const wa = window.Telegram.WebApp; wa.ready(); wa.expand();
const $ = id => document.getElementById(id);
// XSS fix: экранируем всё, включая JS-строковые кавычки
const esc = s => String(s==null?'':s).replace(/[&<>"'\`\\]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;','`':'&#96;','\\':'&#92;'}[c]));
const IC = {
  user:'<circle cx="12" cy="8" r="4"/><path d="M4 20c1.5-4 5-6 8-6s6.5 2 8 6"/>',
  sliders:'<path d="M3 6h6M15 6h6M3 12h11M20 12h1M3 18h3M11 18h10"/><circle cx="12" cy="6" r="2.4"/><circle cx="17.5" cy="12" r="2.4"/><circle cx="8.5" cy="18" r="2.4"/>',
  key:'<path d="M21 2l-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/><path d="M15.5 7.5l3 3L22 7l-3-3"/>',
  cpu:'<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  wallet:'<path d="M3 7a2 2 0 0 1 2-2h12"/><rect x="3" y="7" width="18" height="13" rx="2.5"/><circle cx="16.5" cy="13.5" r="1" fill="currentColor" stroke="none"/>',
  users:'<circle cx="9" cy="8" r="3.5"/><path d="M2 20c1-3.5 3.5-5.5 7-5.5s6 2 7 5.5"/><path d="M16 5.2a3.5 3.5 0 0 1 0 6.6M19 20c-.5-3-2-4.6-4-5.4"/>',
  moon:'<path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a6.8 6.8 0 0 0 11 11Z"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
  eye:'<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z"/><circle cx="12" cy="12" r="2.8"/>',
  mic:'<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M9 21h6"/>',
  image:'<rect x="3" y="4" width="18" height="16" rx="2.5"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 15l-5-5-9 9"/>',
  bolt:'<path d="M13 2L4.5 13.5H11L10 22l8.5-11.5H12L13 2Z"/>',
  type:'<path d="M5 6V4h14v2M12 4v16M8 20h8"/>',
  book:'<path d="M4 5a2 2 0 0 1 2-2h13v18H6a2 2 0 0 1-2-2V5Z"/><path d="M8 3v18"/>',
  shuffle:'<path d="M3 7h4l10 10h4M17 13l4 4-4 4M3 17h4l3-3M14 10l3-3h4M17 3l4 4-4 4"/>',
  globe:'<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3a14 14 0 0 1 0 18M12 3a14 14 0 0 0 0 18"/>',
  plus:'<path d="M12 5v14M5 12h14"/>',
  check:'<path d="M4.5 12.5l5 5 10-11"/>',
  trash:'<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5M14 11v5"/>',
  copy:'<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  link:'<path d="M10 13a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/><path d="M14 11a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/>',
  chat:'<path d="M20 4H4v13h4v4l5-4h7V4Z"/>',
  send:'<path d="M21 3 3 10l7 3 3 7 8-17Z"/>',
  back:'<path d="M14.5 5l-7 7 7 7"/>',
  search:'<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
};
const ico = (n,s=20) => `<svg viewBox="0 0 24 24" width="${s}" height="${s}" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${IC[n]||''}</svg>`;

let S = null, tab = 'profile', compare = new Set(), myTheme = '';
let sid = localStorage.getItem('sid') || '';

const TABS = [
  ['profile','user','Профиль'], ['funcs','sliders','Функции'], ['keys','key','Ключи'],
  ['models','cpu','Модели'], ['chat','chat','Чат'], ['balance','wallet','Баланс'],
  ['users','users','Люди'],
];

// capability emoji -> words (no emoji in UI)
const CAPW = {'👁':'фото','🔍':'ocr','🎨':'картинки','🎙':'аудио','🔊':'озвучка','🔧':'инструменты','🧠':'рассуждения','⚡':'стрим','💬':'текст'};
function caps(b){ const out=[]; for(const ch of String(b||'')) if(CAPW[ch]) out.push(CAPW[ch]); return out.join(' · '); }
function numCtx(c){ if(!c) return '—'; return c>=1000 ? Math.round(c/1000)+'k' : String(c); }
function fmtPrice(m){ return (m.in||m.out) ? `$${(+m.in).toFixed(2)}/$${(+m.out).toFixed(2)}` : 'бесплатно'; }

function toast(t){ const el=$('toast'); el.textContent=t; el.classList.add('show');
  clearTimeout(el._t); el._t=setTimeout(()=>el.classList.remove('show'), 2400); }
async function api(path, body){
  const headers = {'Content-Type':'application/json'};
  if(wa.initData) headers['X-Init-Data'] = wa.initData;
  if(sid) headers['X-Session'] = sid;
  const r = await fetch(path, {method:'POST', headers, body: JSON.stringify(body||{})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(j.error || ('HTTP '+r.status));
  return j;
}
function applyTheme(){
  const tg = wa.colorScheme === 'light' ? 'light' : 'dark';
  const cur = myTheme || tg;
  document.documentElement.dataset.theme = cur;
  $('themeBtn').innerHTML = ico(cur === 'dark' ? 'sun' : 'moon', 20);
}
async function flipTheme(){
  const tg = wa.colorScheme === 'light' ? 'light' : 'dark';
  myTheme = (myTheme || tg) === 'dark' ? 'light' : 'dark';
  applyTheme(); save('theme', {theme: myTheme});
}
async function save(path, body){ try{ await api('/api/'+path, body); }catch(e){ toast(e.message); } }

function nav(){
  const isOwner = S && S.is_owner;
  const items = TABS.filter(t => t[0]!=='users' || isOwner);
  $('nav').innerHTML = items.map(([id,ic,ti]) =>
    `<button data-t="${id}" class="${id===tab?'cur':''}"${id===tab?' aria-current="page"':''} onclick="go('${id}')">${ico(ic,22)}<span>${ti}</span></button>`).join('');
  const cur = items.find(t => t[0]===tab);
  if(cur) $('ttl').textContent = cur[2];
}
function go(id){ tab=id; nav(); render(); window.scrollTo({top:0}); }
function render(){
  for(const id of TABS.map(t=>t[0])) { const el=$('tab-'+id); if(el) el.hidden = (id!==tab); }
  const R = {profile:rProfile, funcs:rFuncs, keys:rKeys, models:rModels, chat:rChat, balance:rBalance, users:rUsers};
  (R[tab]||rProfile)();
}

// ---------- Профиль ----------
function rProfile(){
  const p = S.profile;
  const styles = Object.entries(p.styles).map(([n]) =>
    `<button class="chip ${n===p.style_name?'on':''}" onclick="setStyle('${esc(n)}')">${esc(n)}</button>`).join('');
  const facts = p.facts.map((f,i)=>`<div class="row">
    <div class="rb"><div class="rt">${esc(f)}</div></div>
    <button class="iconbtn" aria-label="Удалить факт" onclick="delFact(${i})">${ico('trash',17)}</button></div>`).join('');
  $('tab-profile').innerHTML = `
    <section class="sec">
      <div class="sec-h"><h2>Стиль общения</h2></div>
      <div class="grp"><div class="pad stack">
        <div class="chips">${styles}</div>
        <textarea class="inp" id="sysPr" placeholder="Как ИИ должен с вами разговаривать?">${esc(p.system_prompt)}</textarea>
      </div><button class="rowact" onclick="savePrompt()">Сохранить промпт</button></div>
    </section>
    <section class="sec">
      <div class="sec-h"><h2>Что обо мне помнить</h2><span class="meta">${p.facts.length||''}</span></div>
      <div class="grp">${facts || '<div class="empty">Расскажите о себе — бот будет учитывать это всегда.</div>'}
        <div class="pad stack" style="border-top:1px solid var(--line)">
          <textarea class="inp" id="factIn" placeholder="Например: живу в Хельсинки, люблю короткие ответы"></textarea>
        </div>
        <button class="rowact" onclick="addFact()">Запомнить</button>
      </div>
    </section>
    <section class="sec">
      <div class="sec-h"><h2>Месячный бюджет</h2><span class="meta">USD</span></div>
      <div class="grp"><div class="pad stack">
        <input class="inp" inputmode="decimal" id="bud" value="${S.params.budget||''}" placeholder="0 — без лимита">
        <div class="hint">Бот остановится, когда лимит исчерпан.</div>
      </div><button class="rowact" onclick="saveBudget()">Сохранить</button></div>
    </section>`;
}
async function savePrompt(){ await save('profile',{system_prompt: $('sysPr').value}); toast('Промпт сохранён'); refresh(); }
async function setStyle(n){ await save('profile',{style:n}); toast('Стиль: '+n); refresh(); }
async function addFact(){ const v=$('factIn').value.trim(); if(!v) return;
  await save('profile',{fact_add:v}); toast('Запомнил'); refresh(); }
async function delFact(i){ await save('profile',{fact_del:i}); refresh(); }
async function saveBudget(){ const v=parseFloat(($('bud').value||'0').replace(',','.'))||0;
  await save('profile',{budget:v}); toast('Бюджет: $'+v); refresh(); }

// ---------- Функции ----------
const FEAT = {
  vision:['eye','Фото и OCR','Модель видит и читает изображения'],
  voice:['mic','Голосовые','Речь превращается в текст'],
  image_gen:['image','Генерация картинок','Команда /image'],
  streaming:['bolt','Стриминг','Ответ печатается по мере генерации'],
  markdown:['type','Markdown','Форматирование ответов'],
  memory:['book','Память диалога','Контекст последних сообщений'],
  auto_route:['shuffle','Автовыбор модели','Подмена под задачу: фото → vision-модель'],
  web_auto:['globe','Автопоиск','Поиск и чтение ссылок'],
  render_image:['image','Ответ картинкой','Тот же ответ приходит фото (без ИИ)'],
};
function rFuncs(){
  const rows = Object.entries(S.settings).map(([k,v])=>{
    const f = FEAT[k] || ['sliders', k, ''];
    return `<div class="row"><span class="tile">${ico(f[0],17)}</span>
      <div class="rb"><div class="rt">${esc(f[1])}</div>${f[2]?`<div class="rs">${esc(f[2])}</div>`:''}</div>
      <button class="sw ${v?'on':''}" role="switch" aria-checked="${v}" aria-label="${esc(f[1])}" onclick="tog('${esc(k)}')"></button></div>`;
  }).join('');
  const fmtChips = ['jpeg','png','pdf'].map(f=>
    `<button class="chip ${S.imgfmt===f?'on':''}" onclick="setImgFmt('${f}')">${f==='pdf'?'PDF':f.toUpperCase()}</button>`).join('');
  $('tab-funcs').innerHTML = `
    <section class="sec"><div class="sec-h"><h2>Возможности</h2></div><div class="grp">${rows}</div></section>
    <section class="sec"><div class="sec-h"><h2>Формат картинки ответа</h2><span class="meta">${S.imgfmt==='pdf'?'документ':'фото'}</span></div>
      <div class="grp"><div class="pad stack"><div class="chips sm">${fmtChips}</div>
        <p class="hint">JPEG и PNG приходят как фото, PDF — документом. Используется, когда включена «Ответ картинкой».</p>
      </div></div></section>`;
}
async function setImgFmt(f){
  try{ await api('/api/imgfmt',{format:f}); S.imgfmt=f; rFuncs(); toast('Формат: '+f.toUpperCase()); }
  catch(e){ toast(e.message); }
}
async function tog(k){ const v=!S.settings[k]; S.settings[k]=v; render();
  try{ await api('/api/toggle',{key:k}); }catch(e){ toast(e.message); refresh(); } }

// ---------- Ключи ----------
const PROV = {openai:['O','OpenAI'],openrouter:['OR','OpenRouter'],anthropic:['A','Anthropic'],gemini:['G','Gemini'],groq:['GQ','Groq']};
function rKeys(){
  const keyRows = Object.entries(S.keys).map(([p,m])=>{
    const [mono,title] = PROV[p] || [p.slice(0,2).toUpperCase(), p];
    return `<div class="row"><span class="tile txt">${esc(mono)}</span>
      <div class="rb"><div class="rt">${esc(title)}</div><div class="rs">${m?esc(m):'не добавлен'}</div></div>
      ${m?`<button class="ghost" onclick="addKey('${esc(p)}')">Заменить</button>`
         :`<button class="ghost" onclick="addKey('${esc(p)}')">${ico('plus',15)} Добавить</button>`}</div>`;
  }).join('');
  const aggRows = S.aggs.map(a=>`<div class="row"><span class="tile">${ico('link',16)}</span>
      <div class="rb"><div class="rt">${esc(a.name)}</div><div class="rs one" title="${esc(a.base_url)}">${esc(a.base_url)} · ${esc(a.key_mask)}</div></div>
      <button class="iconbtn" aria-label="Удалить агрегатор" onclick="delAgg('${esc(a.name)}')">${ico('trash',17)}</button></div>`).join('');
  $('tab-keys').innerHTML = `
    <section class="sec">
      <div class="sec-h"><h2>API-ключи</h2><span class="meta">шифруются</span></div>
      <div class="grp">${keyRows}</div>
    </section>
    <section class="sec">
      <div class="sec-h"><h2>Свои агрегаторы</h2></div>
      <div class="grp">
        ${aggRows || '<div class="empty">DeepSeek, свой прокси, LM Studio — любой OpenAI-совместимый endpoint.</div>'}
        <div class="pad stack" style="border-top:1px solid var(--line)">
          <input class="inp" id="agName" placeholder="Имя (латиницей), напр. myapi">
          <input class="inp" type="url" id="agUrl" placeholder="https://api.example.com/v1">
          <input class="inp" type="password" id="agKey" placeholder="Ключ">
          <button class="act" onclick="addAgg()">Добавить агрегатор</button>
        </div>
      </div>
    </section>
    <p class="hint" style="padding:0 4px">Ключ живёт у вас: чужие запросы его не тратят.</p>`;
}
async function addKey(p){
  const k = prompt('Вставьте ключ '+p+':'); if(!k) return;
  try{ const r=await api('/api/key',{provider:p,key:k}); toast('Ключ '+p+' сохранён: '+r.mask); refresh(); }
  catch(e){ toast(e.message); }
}
async function addAgg(){
  const b={name:$('agName').value, base_url:$('agUrl').value, key:$('agKey').value};
  try{ await api('/api/agg',b); toast('Агрегатор добавлен'); refresh(); }catch(e){ toast(e.message); }
}
async function delAgg(n){ await save('agg',{del:n}); toast('Убран'); refresh(); }

// ---------- Модели ----------
let mq = '', mcat = 'all', mlimit = 50;
const PROVLBL = {openrouter:'OpenRouter', openai:'OpenAI', anthropic:'Anthropic', gemini:'Gemini', groq:'Groq', ollama:'Ollama', opencode:'opencode'};

function modelRow(m){
  return `<div class="mrow" onclick="pick('${esc(m.slug)}')">
    <button class="check ${compare.has(m.slug)?'on':''}" aria-label="Сравнить" onclick="event.stopPropagation();toggleCmp('${esc(m.slug)}')">${compare.has(m.slug)?ico('check',15):''}</button>
    <div class="rb"><div class="rt">${m.cur?'<span class="cur-dot"></span>':''}${esc(m.name)}</div>
      <div class="rs">${esc(caps(m.badges)||'текст')} · ${numCtx(m.context)} · ${fmtPrice(m)}</div></div>
    ${m.cur?'<span class="tag">выбрана</span>':''}
  </div>`;
}
function mFiltered(){
  const q = mq.trim().toLowerCase();
  const arr = S.models.filter(m=>m.usable && (mcat==='all'||m.prov===mcat)
    && (!q || (m.name+' '+m.slug).toLowerCase().includes(q)));
  return arr.sort((a,b)=>(b.cur?1:0)-(a.cur?1:0));
}
function updateModelList(){
  const arr = mFiltered();
  const box = $('mList'); if(!box) return;
  const show = mq.trim() ? arr : arr.slice(0, mlimit);
  box.innerHTML = show.map(modelRow).join('') || '<div class="empty">Ничего не нашлось</div>';
  if($('mCount')) $('mCount').textContent = arr.length;
  const more = $('mMore');
  if(more){
    const rest = arr.length - mlimit;
    more.hidden = !(!mq.trim() && rest > 0);
    more.textContent = `Показать ещё ${Math.min(50, rest)}`;
  }
}
function rModels(){
  const usable = S.models.filter(m=>m.usable);
  const other = S.models.filter(m=>!m.usable);
  const cats = {};
  usable.forEach(m=>{ const p=m.prov||'other'; cats[p]=(cats[p]||0)+1; });
  const order = ['openrouter','openai','anthropic','gemini','groq','ollama','opencode'];
  const catNames = Object.keys(cats).sort((a,b)=>{
    const ia=order.indexOf(a), ib=order.indexOf(b);
    return ((ia<0?99:ia)-(ib<0?99:ib)) || a.localeCompare(b);
  });
  if(mcat!=='all' && !cats[mcat]) mcat='all';

  let cmp = '';
  if(compare.size){
    const cards = [...compare].map(sl=>S.models.find(m=>m.slug===sl)).filter(Boolean).map(m=>`
      <div class="cmpcard" onclick="toggleCmp('${esc(m.slug)}')">
        <div class="cmpname">${esc(m.name)}</div>
        <div class="rs">${esc(caps(m.badges)||'текст')}</div>
        <div class="rs">контекст ${numCtx(m.context)}</div>
        <div class="rs">${fmtPrice(m)} за 1M</div>
      </div>`).join('');
    cmp = `<section class="sec"><div class="sec-h"><h2>Сравнение</h2><span class="meta">${compare.size} из 3</span></div>
      <div class="cmpgrid">${cards}</div></section>`;
  }

  const chips = [`<button class="chip ${mcat==='all'?'on':''}" onclick="setCat('all')">Все · ${usable.length}</button>`]
    .concat(catNames.map(c=>`<button class="chip ${mcat===c?'on':''}" onclick="setCat('${esc(c)}')">${esc(PROVLBL[c]||c)} · ${cats[c]}</button>`))
    .join('');

  $('tab-models').innerHTML = cmp + `
    <section class="sec">
      <div class="sec-h"><h2>Доступные модели</h2><span class="meta" id="mCount"></span></div>
      <div class="search">${ico('search',17)}<input class="inp" id="mSearch" value="${esc(mq)}" placeholder="Поиск по названию…" oninput="onModelSearch(this.value)"></div>
      <div class="chips sm">${chips}</div>
      <div class="grp" id="mList"></div>
      <div style="margin-top:10px;text-align:center"><button class="ghost" id="mMore" onclick="mMore()">Показать ещё</button></div>
      <p class="hint" style="padding:8px 4px 0">Нажмите на модель, чтобы выбрать. Квадратик слева — добавить в сравнение.</p>
    </section>
    ${other.length?`<section class="sec"><div class="sec-h"><h2>Нет ключа</h2><span class="meta">${other.length}</span></div>
      <div class="grp"><div class="pad rs">${other.slice(0,30).map(m=>esc(m.name)).join(' · ')}${other.length>30?' …':''}</div></div></section>`:''}`;
  updateModelList();
}
function onModelSearch(v){ mq=v; mlimit=50; updateModelList(); }
function setCat(c){ mcat=c; mlimit=50; rModels(); }
function mMore(){ mlimit+=50; updateModelList(); }
function toggleCmp(slug){
  if(compare.has(slug)) compare.delete(slug);
  else if(compare.size<3) compare.add(slug);
  render();
}
async function pick(slug){
  try{ await api('/api/model',{slug}); toast('Модель выбрана'); }
  catch(e){ toast(e.message); }
  refresh();
}

// ---------- Баланс ----------
function usd(v){ return '$' + Number(v).toFixed(2); }
function usd4(v){ return '$' + Number(v).toFixed(4); }
function balanceHtml(d){
  let html = '';
  const orr = d.openrouter;
  if(orr && !orr.error){
    const pct = orr.total > 0 ? Math.max(0, Math.min(100, Math.round(orr.used / orr.total * 100))) : 0;
    html += `<section class="sec"><div class="sec-h"><h2>OpenRouter</h2><span class="meta">остаток</span></div>
      <div class="grp"><div class="pad">
        <div class="big">${usd(orr.left)}</div>
        <div class="rs">куплено ${usd(orr.total)} · потрачено ${usd(orr.used)}</div>
        <div class="bar"><i style="width:${pct}%"></i></div>
      </div></div></section>`;
  } else if(orr && orr.error){
    html += `<section class="sec"><div class="sec-h"><h2>OpenRouter</h2></div>
      <div class="grp"><div class="pad rs">Баланс недоступен — проверьте ключ на вкладке «Ключи».</div></div></section>`;
  }
  const vrows = d.vendors.map(v=>`<div class="row">
      <div class="rb"><div class="rt">${esc(v.title)}</div><div class="rs">баланс API не отдаёт · траты через бота</div></div>
      <span class="vt">${usd(v.month)}</span></div>`);
  if(d.local) vrows.push(`<div class="row"><div class="rb"><div class="rt">Ollama</div><div class="rs">локальные модели</div></div><span class="tag">бесплатно</span></div>`);
  if(vrows.length) html += `<section class="sec"><div class="sec-h"><h2>Другие ключи</h2><span class="meta">за месяц</span></div><div class="grp">${vrows.join('')}</div></section>`;

  const m = d.model;
  if(!m){
    html += `<div class="grp"><div class="empty">Модель не выбрана — выберите на вкладке «Модели».</div></div>`;
  } else if(m.free){
    html += `<section class="sec"><div class="sec-h"><h2>Запас хода</h2><span class="meta">${esc(m.name)}</span></div>
      <div class="grp"><div class="pad"><div class="rt">${esc(m.name)}</div>
      <div class="rs">баланс не расходует — ${esc(m.free_reason)}</div></div></div></section>`;
  } else {
    const left = orr && !orr.error ? orr.left : null;
    const stats = (left !== null && m.requests_left != null)
      ? `<div class="stats">
          <div class="stat"><div class="statv">≈ ${Math.floor(m.requests_left).toLocaleString('ru-RU')}</div><div class="statl">запросов при вашем среднем</div></div>
          ${m.full_contexts_left != null ? `<div class="stat"><div class="statv">≈ ${Math.floor(m.full_contexts_left).toLocaleString('ru-RU')}</div><div class="statl">полных контекстов</div></div>` : ''}
        </div>`
      : `<div class="hint">На сколько хватит — посчитаю, когда известен баланс: его отдаёт только OpenRouter.</div>`;
    html += `<section class="sec"><div class="sec-h"><h2>Запас хода</h2><span class="meta">${esc(m.name)}</span></div>
      <div class="grp"><div class="pad stack">
        ${stats}
        <div>
          <div class="kv"><span>Средний запрос</span><b>${m.avg_in}+${m.avg_out} ткн · ${usd4(m.cost_per_request)}</b></div>
          ${m.full_context_cost ? `<div class="kv"><span>Полный контекст (${numCtx(m.context)})</span><b>${usd(m.full_context_cost)}</b></div>` : ''}
          <div class="kv"><span>Цена вход / выход</span><b>${fmtPrice(m)}</b></div>
          <div class="kv"><span>Расчёт</span><b>${esc(m.basis)}</b></div>
        </div>
      </div></div></section>`;
  }
  return html;
}
async function rBalance(){
  $('tab-balance').innerHTML = '<div class="grp"><div class="empty">Считаю…</div></div>';
  try{
    const r = await api('/api/balance');
    if(!r.data){
      $('tab-balance').innerHTML = `<div class="grp"><div class="pad"><div class="prose">${esc(r.text||'')}</div></div></div>`;
      return;
    }
    $('tab-balance').innerHTML = balanceHtml(r.data);
  }catch(e){ $('tab-balance').innerHTML = `<div class="grp"><div class="empty">${esc(e.message)}</div></div>`; }
}

// ---------- Чат (веб) ----------
let chats = [], curChat = null, chatMsgs = null, chatBusy = false;
function scrollChat(){ try{ window.scrollTo({top: document.documentElement.scrollHeight}); }catch(e){} }
function bubble(m){ return `<div class="msg ${m.role==='user'?'me':'ai'}"><div class="bubble">${esc(m.content)}</div></div>`; }
function rChat(){
  if(curChat && chatMsgs){ drawChat(); return; }
  $('tab-chat').innerHTML = '<div class="grp"><div class="empty">Загрузка…</div></div>';
  api('/api/chats').then(r=>{
    chats = r.chats || [];
    if(tab!=='chat') return;
    drawChatList();
  }).catch(e=>{ if(tab==='chat') $('tab-chat').innerHTML = `<div class="grp"><div class="empty">${esc(e.message)}</div></div>`; });
}
function drawChatList(){
  const rows = chats.map(c=>`<div class="chatrow" onclick="openChat(${c.id})">
      <span class="tile">${ico('chat',16)}</span>
      <div class="rb"><div class="rt">${esc(c.title)}</div><div class="rs">${esc((c.updated||'').slice(0,10))}</div></div>
      <button class="iconbtn" aria-label="Удалить чат" onclick="event.stopPropagation();delChat(${c.id})">${ico('trash',17)}</button>
    </div>`).join('');
  $('tab-chat').innerHTML = `
    <section class="sec">
      <div class="sec-h"><h2>Мои чаты</h2><span class="meta">${chats.length}</span></div>
      <div class="grp">${rows || '<div class="empty">Пока пусто — начните новый чат.</div>'}</div>
      <div style="margin-top:12px"><button class="act" onclick="newChat()">${ico('plus',16)} Новый чат</button></div>
    </section>`;
}
async function newChat(){
  try{
    const r = await api('/api/chat/new');
    chats.unshift({id:r.id, title:r.title||'Новый чат', updated:''});
    openChat(r.id);
  }catch(e){ toast(e.message); }
}
async function openChat(id){
  try{
    const r = await api('/api/chat/messages',{id});
    curChat = chats.find(c=>c.id===id) || {id, title:'Чат'};
    chatMsgs = r.messages || [];
    drawChat();
  }catch(e){ toast(e.message); }
}
function drawChat(){
  $('tab-chat').innerHTML = `
    <div class="chathead">
      <button class="iconbtn" onclick="backChats()" aria-label="К списку чатов">${ico('back',22)}</button>
      <div class="ttl" id="chatTitle">${esc(curChat.title)}</div>
      <button class="iconbtn" onclick="newChat()" aria-label="Новый чат">${ico('plus',22)}</button>
    </div>
    <div class="msgs" id="msgs">${chatMsgs.map(bubble).join('') || '<div class="empty">Напишите первое сообщение.</div>'}</div>
    <div class="composer">
      <textarea class="inp" id="chatIn" rows="1" placeholder="Сообщение…"></textarea>
      <button class="sendbtn" id="sendBtn" onclick="sendChat()" aria-label="Отправить">${ico('send',20)}</button>
    </div>`;
  const ta = $('chatIn');
  ta.addEventListener('keydown', e=>{ if(e.key==='Enter' && !e.shiftKey){ e.preventDefault(); sendChat(); } });
  scrollChat();
}
function backChats(){ curChat=null; chatMsgs=null; drawChatList(); }
async function delChat(id){
  if(!confirm('Удалить чат?')) return;
  try{
    await api('/api/chat/delete',{id});
    chats = chats.filter(c=>c.id!==id);
    if(curChat && curChat.id===id){ curChat=null; chatMsgs=null; }
    drawChatList();
  }catch(e){ toast(e.message); }
}
async function sendChat(){
  if(chatBusy || !curChat) return;
  const ta = $('chatIn'); const text = (ta.value||'').trim(); if(!text) return;
  chatBusy = true; ta.value=''; ta.disabled=true; $('sendBtn').disabled=true;
  const box = $('msgs');
  if(box.querySelector('.empty')) box.innerHTML='';
  box.insertAdjacentHTML('beforeend', `<div class="msg me" id="uLast"><div class="bubble">${esc(text)}</div></div>`);
  box.insertAdjacentHTML('beforeend', `<div class="msg ai" id="typing"><div class="bubble typing"><i></i><i></i><i></i></div></div>`);
  scrollChat();
  try{
    const r = await api('/api/chat/send',{id:curChat.id, text});
    const t = $('typing'); if(t) t.remove();
    chatMsgs.push({role:'user',content:text},{role:'assistant',content:r.reply});
    box.insertAdjacentHTML('beforeend', bubble({role:'assistant',content:r.reply}));
    if(r.title){
      curChat.title = r.title;
      const tt=$('chatTitle'); if(tt) tt.textContent = r.title;
      const c = chats.find(x=>x.id===curChat.id); if(c) c.title = r.title;
    }
  }catch(e){
    const t=$('typing'); if(t) t.remove();
    const u=$('uLast'); if(u) u.remove();
    ta.value = text; toast(e.message);
  }finally{
    chatBusy=false; ta.disabled=false; $('sendBtn').disabled=false; ta.focus(); scrollChat();
  }
}

// ---------- Люди (владелец) ----------
function rUsers(){
  if(!S.is_owner){ $('tab-users').innerHTML=''; return; }
  const rows = S.users.map(u=>`<div class="row">
    <span class="dot ${u.active?'':'off'}"></span>
    <div class="rb"><div class="rt mono">${u.user_id}${u.user_id===S.uid?' <span class="tag">это вы</span>':''}</div>
      <div class="rs">${u.active?'активен':'доступ отозван'}</div></div>
    ${u.user_id!==S.uid&&u.active?`<button class="ghost danger" onclick="revoke(${u.user_id})">Отозвать</button>`:''}
  </div>`).join('');
  const inv = S.invites.length
    ? S.invites.map(c=>`<button class="inv" onclick="copyInv('${esc(c)}')">${esc(c)}${ico('copy',14)}</button>`).join('')
    : '<div class="empty">Свободных кодов нет</div>';
  $('tab-users').innerHTML = `
    <section class="sec"><div class="sec-h"><h2>Белый список</h2><span class="meta">${S.users.length}</span></div>
      <div class="grp">${rows}</div></section>
    <section class="sec"><div class="sec-h"><h2>Инвайт-коды</h2></div>
      <div class="grp"><div class="pad stack">
        <div class="invs">${inv}</div>
        <div class="hint">Один код — один человек: друг пишет боту <span class="mono">/start КОД</span></div>
        <button class="act" onclick="mkInvite()">Создать код</button>
      </div></div></section>`;
}
function copyInv(c){ try{ navigator.clipboard.writeText(c); toast('Код скопирован'); }catch(e){ toast(c); } }
async function mkInvite(){ try{ const r=await api('/api/invite'); toast('Код: '+r.code); refresh(); }catch(e){toast(e.message);} }
async function revoke(id){ if(!confirm('Отозвать доступ?')) return;
  await save('revoke',{user_id:id}); toast('Доступ отозван'); refresh(); }

// ---------- вход по Telegram ID (для браузера) ----------
let loginTimer = null;
function showLogin(){
  clearInterval(loginTimer);
  $('wizard').style.display = 'none';
  $('app').hidden = true;
  $('login').hidden = false;
  $('ttl').textContent = 'Панель';
  const ic = $('loginIcon'); if(ic && !ic.innerHTML) ic.innerHTML = ico('key', 20);
}
async function loginStart(){
  const idv = ($('tgId').value || '').trim();
  if(!/^\d{4,}$/.test(idv)){ $('loginStatus').textContent = 'Нужен числовой Telegram ID (например, 123456789).'; return; }
  $('loginStatus').textContent = 'Отправляю запрос…';
  try{
    const r = await fetch('/api/login/start', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({tg_id: Number(idv)})});
    const j = await r.json().catch(()=>({}));
    if(!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
    $('loginStatus').textContent = 'Подтвердите вход в Telegram-боте — нажмите «Подтвердить» в сообщении.';
    pollLogin(j.id);
  }catch(e){ $('loginStatus').textContent = e.message; }
}
function pollLogin(id){
  clearInterval(loginTimer);
  loginTimer = setInterval(async ()=>{
    try{
      const r = await fetch('/api/login/status?id=' + encodeURIComponent(id));
      const j = await r.json();
      if(j.status === 'ok' && j.token){
        clearInterval(loginTimer);
        sid = j.token; localStorage.setItem('sid', sid);
        $('login').hidden = true; $('loginStatus').textContent = '';
        refresh();
      } else if(j.status === 'no'){
        clearInterval(loginTimer); $('loginStatus').textContent = 'Вход отклонён в Telegram.';
      } else if(j.status === 'expired'){
        clearInterval(loginTimer); $('loginStatus').textContent = 'Запрос устарел — попробуйте снова.';
      }
    }catch(e){}
  }, 1500);
}

// ---------- данные ----------
async function refresh(){
  try{ S = await api('/api/state'); }
  catch(e){
    if(!wa.initData){
      sid = ''; localStorage.removeItem('sid');
      showLogin();
      return;
    }
    document.body.innerHTML = `<div class="empty" style="padding-top:40vh">${esc(e.message)}</div>`;
    return;
  }
  $('login').hidden = true;
  applyTheme();
  $('app').hidden = false;
  if(S.needs_onboarding){ startWizard(); return; }
  nav(); render();
}

// ---------- онбординг ----------
let wStep = 0;
function startWizard(){ wStep=0; $('wizard').style.display='flex'; step(); }
function endWizard(){ $('wizard').style.display='none'; refresh(); }
function step(){
  $('wdots').innerHTML = [0,1,2].map(i=>`<i class="${i<=wStep?'on':''}"></i>`).join('');
  const T = [
    ['Шаг 1 из 3 · Ключ','Добавьте свой API-ключ',
      'Ключ — только ваш: никто другой его не тратит. Бесплатный Groq (console.groq.com) — самый быстрый путь.',
      `<div class="stack">
        <select class="inp" id="wProv">
          <option value="groq">Groq (бесплатный ключ)</option><option value="openrouter">OpenRouter</option>
          <option value="openai">OpenAI</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select>
        <input class="inp" type="password" id="wKey" placeholder="Вставьте ключ">
        <button class="act" onclick="wKey()">Добавить ключ</button></div>`],
    ['Шаг 2 из 3 · Модель','Выберите модель',
      'Каталог построен из вашего ключа. Модель можно сменить в любой момент.',
      `<div class="grp" id="wModels"></div>`],
    ['Шаг 3 из 3 · Готово','Всё настроено',
      'Профиль, функции, баланс — всё в этой панели. Пишите боту в чат как обычно.',
      `<button class="act" onclick="endWizard()">Начать общение</button>`],
  ][wStep];
  $('wStep').textContent = T[0]; $('wTitle').textContent = T[1]; $('wHint').textContent = T[2]; $('wBody').innerHTML = T[3];
  if(wStep===1){
    const usable = S.models.filter(m=>m.usable);
    $('wModels').innerHTML = usable.slice(0,25).map(m=>
      `<div class="mrow" onclick="wModel('${esc(m.slug)}')">
        <div class="rb"><div class="rt">${esc(m.name)}</div><div class="rs">${esc(caps(m.badges))}</div></div>
        <span class="lnk">Выбрать</span></div>`).join('')
      || '<div class="empty">Модели появятся через несколько секунд — обновите.</div><div class="pad"><button class="ghost" onclick="refresh()">Обновить</button></div>';
  }
}
async function wKey(){
  const p = $('wProv').value, k = $('wKey').value.trim();
  if(k.length<8){ toast('Ключ похож на короткий'); return; }
  try{ await api('/api/key',{provider:p,key:k}); toast('Ключ сохранён'); wStep=1; refresh().then(step); }
  catch(e){ toast(e.message); }
}
async function wModel(slug){
  try{ await api('/api/model',{slug}); toast('Модель выбрана'); }catch(e){ toast(e.message); }
  wStep=2; step();
}

applyTheme();
refresh();
</script></body></html>"""

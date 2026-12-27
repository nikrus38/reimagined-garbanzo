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
from aiogram.types import MenuButtonWebApp, WebAppInfo
from sqlalchemy.ext.asyncio import AsyncSession

from ..catalog.router import usable_models
from ..config import Settings
from ..db import repo
from ..handlers.settings_cmd import STYLES
from ..keyboards import SETTINGS_META
from ..services import usercontext
from ..services.secrets import CHAT_KEY_PROVIDERS, mask
from .balance import render_report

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
            web.post("/api/balance", self.handle_balance),
            web.post("/api/invite", self.handle_invite),
            web.post("/api/revoke", self.handle_revoke),
            web.get("/internal/set-url", self.handle_set_url),
        ])
        return app

    async def _session(self):
        return self.pool()

    async def _user(self, request) -> tuple[int | None, AsyncSession]:
        """(uid, session) или (None, session) при отказе доступа."""
        session = self.pool()
        data = validate_init_data(request.headers.get("X-Init-Data", ""), self.cfg.bot_token)
        if not data:
            return None, session
        try:
            user = json.loads(data.get("user", "{}"))
        except ValueError:
            return None, session
        uid = user.get("id")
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
        models = usable_models(catalog.models, providers)
        models_out = []
        for m in catalog.models:
            models_out.append({
                "slug": _safe_slug(m.slug),  # XSS fix: валидный charset
                "name": _safe_slug(m.name),
                "badges": m.badges(),
                "context": m.context_window, "in": m.input_cost, "out": m.output_cost,
                "usable": m.slug in {x.slug for x in models},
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

    async def handle_balance(self, request: web.Request) -> web.Response:
        uid, session = await self._user(request)
        if uid is None:
            return _json({"error": "нет доступа"}, status=403)
        cfg = self.cfg
        providers = await usercontext.get_providers(session, cfg, uid)
        catalog = await usercontext.get_catalog(session, cfg, uid, providers)
        text = await render_report(session, catalog, providers, cfg, uid)
        return _json({"ok": True, "text": text})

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
  --bg:#15171C;--card:#1E2128;--line:#2A2E36;--inb:#5E6572;
  --tx:#E9ECF2;--tx2:#A6ADBA;--acc:#F5A86E;--acc-tx:#15171C;
  --ok:#5BB98C;--bad:#F08484;--on-t:#6B4A2F;--on-h:#F5A86E;--off-t:#32363F;--off-h:#A6ADBA;
}
html[data-theme="light"]{
  --bg:#FAF9F6;--card:#FFFFFF;--line:#E7E4DE;--inb:#8A877F;
  --tx:#2B2F36;--tx2:#5C6470;--acc:#A85A28;--acc-tx:#FFFFFF;
  --ok:#1E7A4C;--bad:#C23A3A;--on-t:#C97E45;--on-h:#FFFFFF;--off-t:#D8D4CC;--off-h:#FFFFFF;
}
*{box-sizing:border-box;margin:0;padding:0}
body{font:15px/1.5 -apple-system,'Segoe UI',Roboto,sans-serif;background:var(--bg);color:var(--tx);
  min-height:100vh;padding:0 0 72px;-webkit-tap-highlight-color:transparent}
header{position:sticky;top:0;z-index:5;background:var(--bg);padding:14px 16px 10px;
  display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--line)}
header h1{font-size:17px;font-weight:650}
.tbtn{background:var(--card);border:1px solid var(--line);color:var(--tx2);border-radius:10px;
  padding:6px 10px;font-size:13px;cursor:pointer}
nav{position:fixed;bottom:0;left:0;right:0;z-index:6;background:var(--card);
  border-top:1px solid var(--line);display:flex;overflow-x:auto;padding:6px 4px calc(6px + env(safe-area-inset-bottom))}
nav button{flex:1 0 20%;background:none;border:0;color:var(--tx2);font-size:10.5px;
  padding:7px 2px;border-radius:10px;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:3px}
nav button .ic{font-size:19px;line-height:1}
nav button.cur{color:var(--acc)}
main{max-width:680px;margin:0 auto;padding:14px 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px;margin-bottom:14px}
.card h2{font-size:13.5px;color:var(--tx2);font-weight:600;margin-bottom:10px}
.hint{color:var(--tx2);font-size:13px}
.row{display:flex;justify-content:space-between;align-items:center;padding:11px 0;border-bottom:1px solid var(--line);gap:10px}
.row:last-child{border-bottom:0}
.sw{flex:0 0 auto;width:46px;height:27px;border-radius:99px;border:1px solid var(--inb);
  background:var(--off-t);position:relative;cursor:pointer;transition:background .18s}
.sw i{position:absolute;top:2.5px;left:3px;width:19px;height:19px;border-radius:50%;
  background:var(--off-h);transition:left .18s}
.sw.on{background:var(--on-t);border-color:var(--on-t)}
.sw.on i{left:22px;background:var(--on-h)}
button.act{background:var(--acc);color:var(--acc-tx);border:0;border-radius:12px;
  padding:11px 16px;font-size:14px;font-weight:600;cursor:pointer;width:100%}
button.act:active{opacity:.85}
button.ghost{background:none;border:1px solid var(--line);color:var(--tx2);border-radius:12px;
  padding:10px 14px;font-size:13.5px;cursor:pointer}
textarea,input[type=text],input[type=url],input[type=password]{width:100%;background:var(--bg);
  border:1px solid var(--inb);border-radius:12px;color:var(--tx);padding:11px 12px;font:inherit;margin:6px 0}
textarea{min-height:88px;resize:vertical}
.chip{display:inline-block;border:1px solid var(--line);border-radius:99px;padding:5px 12px;
  margin:3px 4px 3px 0;font-size:13px;cursor:pointer;color:var(--tx);background:var(--bg)}
.chip.on{border-color:var(--acc);color:var(--acc)}
.mrow{display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.mrow:last-child{border-bottom:0}
.badge{font-size:11.5px}
.price{color:var(--tx2);font-size:12px}
.cmpbox{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.cmpbox .mrow{border:1.5px solid var(--acc);border-radius:12px;padding:10px;margin:0}
.del{background:none;border:0;color:var(--bad);cursor:pointer;font-size:13px}
.inv{font-family:ui-monospace,monospace;font-size:16px;letter-spacing:2px;color:var(--acc);font-weight:700}
.toast{position:fixed;left:50%;transform:translateX(-50%);bottom:88px;z-index:9;
  background:var(--tx);color:var(--bg);padding:9px 16px;border-radius:99px;font-size:13.5px;
  opacity:0;transition:opacity .2s;pointer-events:none;max-width:92%}
.toast.show{opacity:1}
#wizard{position:fixed;inset:0;z-index:20;background:var(--bg);display:none;
  flex-direction:column;justify-content:center;padding:24px;max-width:520px;margin:0 auto}
#wizard .step{font-size:12.5px;color:var(--acc);font-weight:700;margin-bottom:6px}
#wizard h3{font-size:19px;margin-bottom:8px}
#wizard .hint{margin-bottom:14px}
.empty{padding:26px 8px;text-align:center;color:var(--tx2)}
</style></head><body>

<header>
  <h1>🤖 Панель</h1>
  <div class="tools"><button class="tbtn" id="themeBtn" onclick="flipTheme()">🌙</button></div>
</header>

<div id="wizard">
  <div class="step" id="wStep">Шаг 1 из 3</div>
  <h3 id="wTitle"></h3>
  <div class="hint" id="wHint"></div>
  <div id="wBody"></div>
</div>

<main id="app" hidden>
  <section id="tab-profile"></section>
  <section id="tab-funcs"></section>
  <section id="tab-keys"></section>
  <section id="tab-models"></section>
  <section id="tab-balance"></section>
  <section id="tab-users"></section>
</main>

<nav id="nav"></nav>
<div class="toast" id="toast"></div>

<script>
const wa = window.Telegram.WebApp; wa.ready(); wa.expand();
const $ = id => document.getElementById(id);
// XSS fix: экранируем ВСЁ, включая JS-строковые кавычки (находитка 4)
const esc = s => String(s==null?'':s).replace(/[&<>"'\`\\]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;','`':'&#96;','\\':'&#92;'}[c]));
let S = null, tab = 'profile', compare = new Set(), myTheme = '';

const TABS = [
  ['profile','🧑','Профиль'], ['funcs','⚙️','Функции'], ['keys','🔑','Ключи'],
  ['models','🧠','Модели'], ['balance','💰','Баланс'], ['users','👥','Люди'],
];

function toast(t){ const el=$('toast'); el.textContent=t; el.classList.add('show');
  clearTimeout(el._t); el._t=setTimeout(()=>el.classList.remove('show'), 2400); }
async function api(path, body){
  const r = await fetch(path, {method:'POST',
    headers:{'Content-Type':'application/json','X-Init-Data': wa.initData},
    body: JSON.stringify(body||{})});
  const j = await r.json().catch(()=>({}));
  if(!r.ok) throw new Error(j.error || ('HTTP '+r.status));
  return j;
}
function applyTheme(){
  const tg = wa.colorScheme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = myTheme || tg;
  $('themeBtn').textContent = (myTheme || tg) === 'dark' ? '🌙' : '☀️';
}
async function flipTheme(){
  const tg = wa.colorScheme === 'light' ? 'light' : 'dark';
  myTheme = (myTheme || tg) === 'dark' ? 'light' : 'dark';
  applyTheme(); save('theme', {theme: myTheme});
}
async function save(path, body){ try{ await api('/api/'+path, body); }catch(e){ toast(e.message); } }

function nav(){
  const isOwner = S && S.is_owner;
  $('nav').innerHTML = TABS.filter(t => t[0]!=='users' || isOwner)
    .map(([id,ic,ti]) => `<button data-t="${id}" class="${id===tab?'cur':''}" onclick="go('${id}')">
      <span class="ic">${ic}</span>${ti}</button>`).join('');
}
function go(id){ tab=id; nav(); render(); window.scrollTo({top:0}); }
function render(){
  for(const [id] of TABS) { const el=$('tab-'+id); if(el) el.hidden = (id!==tab); }
  const R = {profile:rProfile, funcs:rFuncs, keys:rKeys, models:rModels, balance:rBalance, users:rUsers};
  (R[tab]||rProfile)();
}

// ---------- Профиль ----------
function rProfile(){
  const p = S.profile;
  const styles = Object.entries(p.styles).map(([n,pr]) =>
    `<span class="chip ${n===p.style_name?'on':''}" onclick="setStyle('${esc(n)}')">${esc(n)}</span>`).join('');
  const facts = p.facts.map((f,i)=>`<div class="row"><span>${esc(f)}</span>
    <button class="del" onclick="delFact(${i})">убрать</button></div>`).join('')
    || `<div class="empty">Пока пусто — расскажите о себе: бот будет учитывать это всегда.</div>`;
  $('tab-profile').innerHTML = `
    <div class="card"><h2>Стиль общения (системный промпт)</h2>
      ${styles}
      <textarea id="sysPr" placeholder="Как ИИ должен с вами разговаривать?">${esc(p.system_prompt)}</textarea>
      <button class="act" onclick="savePrompt()">Сохранить промпт</button>
    </div>
    <div class="card"><h2>🧠 Что обо мне помнить</h2>${facts}
      <textarea id="factIn" placeholder="Например: живу в Хельсинки, люблю короткие ответы"></textarea>
      <button class="act" onclick="addFact()">Запомнить</button>
    </div>
    <div class="card"><h2>💵 Мой месячный бюджет, $</h2>
      <input type="text" id="bud" value="${S.params.budget||''}" placeholder="0 = без лимита">
      <button class="act" onclick="saveBudget()">Сохранить</button>
      <div class="hint">Бот остановится, когда лимит исчерпан.</div>
    </div>`;
}
async function savePrompt(){ await save('profile',{system_prompt: $('sysPr').value}); toast('Промпт сохранён'); refresh(); }
async function setStyle(n){ await save('profile',{style:n}); toast('Стиль: '+n); refresh(); }
async function addFact(){ const v=$('factIn').value.trim(); if(!v) return;
  await save('profile',{fact_add:v}); toast('Запомнил'); refresh(); }
async function delFact(i){ await save('profile',{fact_del:i}); refresh(); }
async function saveBudget(){ const v=parseFloat(($('bud').value||'0').replace(',','.'))||0;
  await save('profile',{budget:v}); toast('Бюджет: $'+v); }

// ---------- Функции ----------
const FNAMES = {vision:'📷 Чтение фото', voice:'🎙 Голос → текст',
  image_gen:'🎨 Генерация картинок', streaming:'⚡ Стриминг ответов',
  markdown:'📝 Markdown в ответах', memory:'🧠 Память диалога',
  auto_route:'🧭 Автовыбор модели', web_auto:'🔍 Автопоиск'};
function rFuncs(){
  $('tab-funcs').innerHTML = `<div class="card"><h2>Функции бота</h2>` +
    Object.entries(S.settings).map(([k,v]) => `<div class="row"><span>${FNAMES[k]||esc(k)}</span>
      <div class="sw ${v?'on':''}" onclick="tog('${esc(k)}')"><i></i></div></div>`).join('') +
    `</div>`;
}
async function tog(k){ const v=!S.settings[k]; S.settings[k]=v; render();
  try{ await api('/api/toggle',{key:k}); }catch(e){ toast(e.message); refresh(); } }

// ---------- Ключи ----------
function rKeys(){
  const provs = {openai:'OpenAI', openrouter:'OpenRouter', anthropic:'Anthropic', gemini:'Gemini', groq:'Groq (Whisper бесплатно)'};
  const keyRows = Object.entries(S.keys).map(([p,m]) => m
    ? `<div class="row"><span>${esc(provs[p]||p)}</span><span class="price">${esc(m)}</span></div>`
    : `<div class="row"><span>${esc(provs[p]||p)}</span>
        <button class="ghost" onclick="addKey('${esc(p)}')">➕ добавить</button></div>`).join('');
  const aggRows = S.aggs.map(a=>`<div class="row">
      <span>${esc(a.name)}<div class="price">${esc(a.base_url)} · ${esc(a.key_mask)}</div></span>
      <button class="del" onclick="delAgg('${esc(a.name)}')">убрать</button></div>`).join('');
  $('tab-keys').innerHTML = `
    <div class="card"><h2>Ваши API-ключи (шифруются, видны только маски)</h2>${keyRows}
      <div class="hint" style="margin-top:8px">Ключ живёт у вас: чужие запросы его не тратят.</div>
    </div>
    <div class="card"><h2>Свои агрегаторы (OpenAI-совместимые)</h2>
      ${aggRows || '<div class="empty">DeepSeek, свой прокси, LM Studio — любой совместимый endpoint.</div>'}
      <input type="text" id="agName" placeholder="имя (латиницей), напр. myapi">
      <input type="url" id="agUrl" placeholder="https://api.example.com/v1">
      <input type="password" id="agKey" placeholder="ключ">
      <button class="act" onclick="addAgg()">Добавить агрегатор</button>
    </div>`;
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
function modelRow(m){
  const price = (m.in||m.out) ? `$${(+m.in).toFixed(2)}/$${(+m.out).toFixed(2)} за 1M` : 'бесплатно';
  const ctx = m.context ? (m.context/1000)+'k' : '—';
  return `<div class="mrow">
    <span style="flex:1">${esc(m.name)} <span class="badge">${esc(m.badges)}</span>
      <div class="price">${ctx} · ${price}</div></span>
    <button class="ghost" onclick="pick('${esc(m.slug)}')">${m.cur?'✅ выбрана':(compare.has(m.slug)?'− сравнение':'сравнить')}</button>
  </div>`;
}
function rModels(){
  const usable = S.models.filter(m=>m.usable);
  const other = S.models.filter(m=>!m.usable);
  let cmp = '';
  if(compare.size){
    const cards = [...compare].map(sl=>S.models.find(m=>m.slug===sl)).filter(Boolean).map(m=>modelRow(m)).join('');
    cmp = `<div class="card"><h2>Сравнение (${compare.size})</h2><div class="cmpbox">${cards}</div>
      <div class="hint" style="margin-top:8px">«На сколько хватит» — на вкладке 💰 Баланс.</div></div>`;
  }
  $('tab-models').innerHTML = cmp + `
    <div class="card"><h2>Доступные вам модели (${usable.length})</h2>
      ${usable.map(modelRow).join('') || '<div class="empty">Нет ключей — добавьте на вкладке 🔑 Ключи.</div>'}
    </div>
    ${other.length?`<div class="card"><h2>Есть в каталоге, но нет ключа</h2><div class="hint">
      ${other.slice(0,30).map(m=>esc(m.name)).join(' · ')}${other.length>30?' …':''}</div></div>`:''}`;
}
async function pick(slug){
  if(compare.has(slug)) compare.delete(slug);
  else if(compare.size<3) compare.add(slug);
  try{ await api('/api/model',{slug}); toast('Модель выбрана'); }
  catch(e){ /* модель недоступна — просто сравнение */ }
  refresh();
}

// ---------- Баланс ----------
async function rBalance(){
  $('tab-balance').innerHTML = '<div class="card"><h2>Считаю…</h2></div>';
  try{ const r = await api('/api/balance');
    $('tab-balance').innerHTML = `<div class="card"><h2>Баланс и запас хода</h2>
      <div style="white-space:pre-line">${esc(r.text)}</div></div>`;
  }catch(e){ $('tab-balance').innerHTML = `<div class="card"><h2>Ошибка</h2>${esc(e.message)}</div>`; }
}

// ---------- Люди (владелец) ----------
function rUsers(){
  if(!S.is_owner){ $('tab-users').innerHTML=''; return; }
  const rows = S.users.map(u=>`<div class="row">
    <span>${u.user_id}${u.user_id===S.uid?' <span class="badge">— это вы</span>':''}
      <div class="price">${u.active?'активен':'отозван'}</div></span>
    ${u.user_id!==S.uid&&u.active?`<button class="del" onclick="revoke(${u.user_id})">отозвать</button>`:''}
  </div>`).join('');
  const inv = S.invites.length
    ? S.invites.map(c=>`<div class="inv">${esc(c)}</div>`).join('') + '<div class="hint">Один код — один человек</div>'
    : '<div class="hint">Свободных кодов нет</div>';
  $('tab-users').innerHTML = `
    <div class="card"><h2>Белый список (${S.users.length})</h2>${rows}</div>
    <div class="card"><h2>Инвайт-коды</h2>${inv}
      <button class="act" onclick="mkInvite()">Создать код</button></div>`;
}
async function mkInvite(){ try{ const r=await api('/api/invite'); toast('Код: '+r.code); refresh(); }catch(e){toast(e.message);} }
async function revoke(id){ if(!confirm('Отозвать доступ?')) return;
  await save('revoke',{user_id:id}); toast('Доступ отозван'); refresh(); }

// ---------- данные ----------
async function refresh(){
  try{ S = await api('/api/state'); }
  catch(e){ document.body.innerHTML = `<div class="empty" style="padding-top:40vh">${esc(e.message)}</div>`; return; }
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
  const T = [
    ['Шаг 1 из 3','🔑 Добавьте свой API-ключ',
      'Ключ — только ваш: никто другой его не тратит. Бесплатный Groq (console.groq.com) — самый быстрый путь.',
      `<select id="wProv" style="width:100%;padding:11px;border-radius:12px;background:var(--bg);color:var(--tx);border:1px solid var(--inb)">
        <option value="groq">Groq (бесплатный ключ)</option><option value="openrouter">OpenRouter</option>
        <option value="openai">OpenAI</option><option value="anthropic">Anthropic</option><option value="gemini">Gemini</option></select>
       <input type="password" id="wKey" placeholder="вставьте ключ">
       <button class="act" onclick="wKey()">Добавить ключ</button>`],
    ['Шаг 2 из 3','🧠 Выберите модель',
      'Каталог построен из вашего ключа. Модель можно сменить в любой момент.',
      `<div id="wModels"></div>`],
    ['Шаг 3 из 3','🎉 Готово',
      'Профиль, функции, баланс — всё в этой панели. Пишите боту в чат как обычно.',
      `<button class="act" onclick="endWizard()">Начать общение</button>`],
  ][wStep];
  $('wStep').textContent = T[0]; $('wTitle').textContent = T[1]; $('wHint').textContent = T[2]; $('wBody').innerHTML = T[3];
  if(wStep===1){
    const usable = S.models.filter(m=>m.usable);
    $('wModels').innerHTML = usable.slice(0,25).map(m=>
      `<div class="mrow" onclick="wModel('${esc(m.slug)}')" style="cursor:pointer">
        <span>${esc(m.name)} <span class="badge">${esc(m.badges)}</span></span><span class="price">выбрать</span></div>`).join('')
      || '<div class="empty">Модели появятся через несколько секунд — обновите (кнопка ниже).</div><button class="ghost" onclick="refresh()">Обновить</button>';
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

refresh();
</script></body></html>"""

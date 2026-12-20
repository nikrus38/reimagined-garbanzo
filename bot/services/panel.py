"""Мини-апп «Панель» (Telegram Web App): статус, тумблеры, расходы.

- aiohttp-сервер слушает только 127.0.0.1 — наружу его публикует cloudflared
  (deploy/panel-tunnel.sh), который сообщает публичный URL боту через
  /internal/set-url, и бот сам обновляет кнопку меню.
- /api/* требуют подписанный Telegram initData (HMAC-SHA256 от BOT_TOKEN)
  и совпадения user.id с OWNER_ID;
- /internal/* принимаются только с localhost;
- сама страница без валидного initData ничего не показывает.
"""
import contextlib
import hashlib
import hmac
import json
import logging
from urllib.parse import parse_qsl

from aiohttp import web
from aiogram.types import MenuButtonWebApp, WebAppInfo

from ..catalog.router import route, usable_models
from ..db import repo
from ..keyboards import SETTINGS_META

log = logging.getLogger(__name__)


def validate_init_data(init_data: str, bot_token: str) -> dict | None:
    """Проверка подписи initData (алгоритм Telegram). None = отвергнуто."""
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
        return pairs
    except Exception:  # noqa: BLE001
        return None


async def set_menu_button(bot, url: str) -> None:
    await bot.set_chat_menu_button(
        menu_button=MenuButtonWebApp(text="⚙️ Панель", web_app=WebAppInfo(url=url))
    )


PAGE = """<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Панель бота</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:#171a21;--card:#1f2430;--line:#2c3342;--tx:#e8ecf3;--mut:#8b94a7;--ok:#3ecf8e;--err:#ff6b6b}
*{box-sizing:border-box;margin:0}
body{font:15px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--tx);padding:16px;max-width:640px;margin:0 auto}
h1{font-size:18px;margin-bottom:4px}
.sub{color:var(--mut);font-size:13px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;margin-bottom:12px}
.card h2{font-size:13px;color:var(--mut);font-weight:600;margin-bottom:8px;text-transform:none}
.tg,.row{display:flex;justify-content:space-between;align-items:center;padding:9px 0;border-bottom:1px solid var(--line)}
.tg:last-child,.row:last-child{border-bottom:0}
.pill{border:1px solid var(--line);background:#232a38;color:var(--tx);border-radius:999px;padding:4px 12px;font-size:13px;cursor:pointer}
.pill.on{color:var(--ok);border-color:var(--ok)}
#err{color:var(--err)}
</style></head><body>
<h1>🤖 Панель</h1><div class="sub" id="meta">загрузка…</div>
<div class="card"><h2>Модель</h2><div id="model"></div><div class="sub" id="cost"></div></div>
<div class="card"><h2>Функции</h2><div id="toggles"></div></div>
<div class="card"><h2>Расходы за месяц</h2><div id="usage"></div></div>
<div class="sub" id="err"></div>
<script>
const wa = window.Telegram.WebApp; wa.ready(); wa.expand();
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const RUB = {vision:'Чтение фото', voice:'Голос → текст', image_gen:'Генерация картинок',
             streaming:'Стриминг', markdown:'Markdown', memory:'Память диалога', auto_route:'Автовыбор модели'};
async function api(path, body) {
  const r = await fetch(path, {method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Init-Data': wa.initData},
    body: JSON.stringify(body || {})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
  return j;
}
async function refresh() {
  try {
    const s = await api('/api/state');
    $('model').innerHTML = s.model
      ? `<b>${esc(s.model.name)}</b> <span>${esc(s.model.badges)}</span>${s.model.usable ? '' : ' <span style="color:var(--err)">нет ключа</span>'}`
      : '— не выбрана';
    $('meta').textContent = `${s.usable_models} из ${s.catalog} моделей · провайдеры: ${s.providers.join(', ') || 'нет'}`;
    $('cost').textContent = `$${s.month_cost} за месяц` + (s.budget ? ` · лимит $${s.budget}` : '');
    $('toggles').innerHTML = Object.entries(s.settings).map(([k, v]) =>
      `<div class="tg"><span>${RUB[k] || k}</span>
       <button class="pill ${v ? 'on' : ''}" onclick="flip('${k}')">${v ? 'вкл' : 'выкл'}</button></div>`).join('');
    $('usage').innerHTML = s.usage.length
      ? s.usage.map(([m, i, o, c]) => `<div class="row"><span>${esc(m)}</span><span>${i}+${o} ткн · $${(+c).toFixed(4)}</span></div>`).join('')
      : '<div class="row">расходов ещё нет</div>';
  } catch (e) { $('err').textContent = 'Ошибка: ' + e.message; }
}
async function flip(k) {
  try { await api('/api/toggle', {key: k}); refresh(); }
  catch (e) { $('err').textContent = 'Ошибка: ' + e.message; }
}
refresh();
</script></body></html>"""


def _auth(request) -> dict | None:
    data = validate_init_data(
        request.headers.get("X-Init-Data", ""), request.app["bot_token"]
    )
    if not data:
        return None
    try:
        user = json.loads(data.get("user", "{}"))
    except ValueError:
        return None
    if user.get("id") != request.app["owner_id"]:
        return None
    return data


def _deny() -> web.Response:
    return web.json_response({"error": "нет доступа"}, status=403)


async def handle_index(_request) -> web.Response:
    return web.Response(text=PAGE, content_type="text/html", charset="utf-8")


async def handle_health(_request) -> web.Response:
    return web.json_response({"ok": True})


async def handle_state(request) -> web.Response:
    if not _auth(request):
        return _deny()
    catalog = request.app["catalog"]
    providers = request.app["providers"]
    async with request.app["pool"]() as session:
        s = await repo.load_settings(session)
        usage = await repo.usage_month(session)
        month_cost = await repo.month_cost(session)
    model = catalog.find(s.get("current_model"))
    model_json = None
    if model:
        model_json = {
            "name": model.name, "badges": model.badges(), "card": model.card(),
            "usable": route(model.slug, providers) is not None,
        }
    return web.json_response({
        "ok": True,
        "model": model_json,
        "providers": sorted(providers.keys()),
        "usable_models": len(usable_models(catalog.models, providers)),
        "catalog": len(catalog),
        "settings": {k: s[k] for k, _ in SETTINGS_META},
        "usage": usage,
        "month_cost": round(month_cost, 4),
        "budget": s["budget_usd"],
    }, dumps=lambda o: json.dumps(o, ensure_ascii=False))


async def handle_toggle(request) -> web.Response:
    if not _auth(request):
        return _deny()
    try:
        body = await request.json()
    except ValueError:
        return web.json_response({"error": "плохой запрос"}, status=400)
    key = body.get("key")
    if key not in dict(SETTINGS_META):
        return web.json_response({"error": "неизвестная настройка"}, status=400)
    async with request.app["pool"]() as session:
        s = await repo.load_settings(session)
        s[key] = not s[key]
        await repo.set_setting(session, key, s[key])
    return web.json_response({"ok": True, "key": key, "value": s[key]})


def _is_local(peer: str | None) -> bool:
    """loopback или приватный диапазон.

    Локально это 127.0.0.1. В Docker порт публикуется на loopback хоста,
    но внутрь контейнера запрос приходит с адреса Docker-моста (172.18.x.x):
    из интернета эндпоинт недостижим (нет публичного порта), так что приватные
    адреса = «свой хост».
    """
    if not peer:
        return False
    if peer in ("127.0.0.1", "::1"):
        return True
    try:
        import ipaddress
        ip = ipaddress.ip_address(peer)
        return ip.is_private or ip.is_link_local
    except ValueError:
        return False


async def handle_set_url(request) -> web.Response:
    if not _is_local(request.remote):
        return web.json_response({"error": "только localhost"}, status=403)
    url = request.query.get("url", "")
    if not url.startswith("https://"):
        return web.json_response({"error": "нужен https URL"}, status=400)
    with contextlib.suppress(Exception):
        await set_menu_button(request.app["bot"], url)
    async with request.app["pool"]() as session:
        await repo.set_setting(session, "panel_url", url)
    log.info("panel url -> %s", url)
    return web.json_response({"ok": True})


async def start_panel(cfg, bot, pool, catalog, providers) -> web.AppRunner:
    app = web.Application()
    app["bot"] = bot
    app["bot_token"] = cfg.bot_token
    app["owner_id"] = cfg.owner_id
    app["pool"] = pool
    app["catalog"] = catalog
    app["providers"] = providers
    app.add_routes([
        web.get("/", handle_index),
        web.get("/healthz", handle_health),
        web.post("/api/state", handle_state),
        web.post("/api/toggle", handle_toggle),
        web.get("/internal/set-url", handle_set_url),
    ])
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, cfg.panel_bind, cfg.panel_port)
    await site.start()
    log.info("панель слушает %s:%s", cfg.panel_bind, cfg.panel_port)
    return runner

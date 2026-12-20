"""Одноразовый деплой бота на VPS по SSH (paramiko).

Запуск (пароль и секреты через переменные окружения, не через командную строку):

    $env:DEPLOY_PASSWORD="..."; $env:BOT_TOKEN="..."; $env:OWNER_ID="..."
    .venv\\Scripts\\python.exe scripts\\deploy.py

Что делает:
  1. recon (OS, docker, cloudflared)
  2. ставит docker/cloudflared при отсутствии
  3. заливает проект (SFTP) в /opt/telegram-ai-bot
  4. пишет .env из переменных
  5. docker compose up -d --build + проверка логов
  6. включает systemd-туннель панели, проверяет https URL
"""
import os
import sys
from pathlib import Path

import paramiko

# Windows-консоль (cp1251) падает на символах systemd-вывода — печатаем всё в utf-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HOST = os.environ.get("DEPLOY_HOST", "2.27.207.76")
USER = os.environ.get("DEPLOY_USER", "root")
PASSWORD = os.environ["DEPLOY_PASSWORD"]
REMOTE = os.environ.get("DEPLOY_DIR", "/opt/telegram-ai-bot")
BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = os.environ["OWNER_ID"]

ROOT = Path(__file__).resolve().parent.parent
UPLOAD_DIRS = ["bot", "tests", "deploy"]
UPLOAD_FILES = [
    "models.json", "pyproject.toml", "Dockerfile", "docker-compose.yml",
    "README.md", "SECURITY.md", ".env.example",
]
EXCLUDE_DIRS = {"__pycache__", ".venv", "data", ".pytest_cache", "graphify-out", ".git", ".idea"}

ENV_CONTENT = (
    f"BOT_TOKEN={BOT_TOKEN}\n"
    f"OWNER_ID={OWNER_ID}\n"
    "DB_PATH=data/bot.db\n"
    "PANEL_PORT=8080\n"
    # внутри контейнера слушаем все интерфейсы: публикация порта на хосте
    # и так только 127.0.0.1 (compose: "127.0.0.1:8080:8080")
    "PANEL_BIND=0.0.0.0\n"
    "\n"
    "# Ключи провайдеров удобнее добавлять в чате: /addkey openrouter <ключ>\n"
    "OPENAI_API_KEY=\nOPENROUTER_API_KEY=\nANTHROPIC_API_KEY=\nGEMINI_API_KEY=\n"
    "OLLAMA_BASE_URL=\nCOMPAT_NAME=\nCOMPAT_BASE_URL=\nCOMPAT_API_KEY=\nOPENCODE_ENABLED=0\n"
    "PANEL_PUBLIC_URL=\n"
)


def log(msg: str) -> None:
    print(msg, flush=True)


def run(ssh, cmd: str, timeout: int = 180, check: bool = True, quiet: bool = False) -> str:
    if not quiet:
        log(f">>> {cmd}")
    _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if out.strip() and not quiet:
        log(out.strip()[:2500])
    if err.strip() and "WARNING" not in err:
        log("[stderr] " + err.strip()[:1200])
    if check and code != 0:
        raise SystemExit(f"FAIL ({code}): {cmd}")
    return out


def mkdirs(sftp, path: str) -> None:
    cur = ""
    for part in path.strip("/").split("/"):
        cur += "/" + part
        try:
            sftp.stat(cur)
        except FileNotFoundError:
            sftp.mkdir(cur)


def upload(sftp, local: Path, remote: str) -> int:
    n = 0
    if local.is_dir():
        mkdirs(sftp, remote)
        for item in local.iterdir():
            if item.name in EXCLUDE_DIRS:
                continue
            n += upload(sftp, item, f"{remote}/{item.name}")
    else:
        sftp.put(str(local), remote)
        n = 1
    return n


def main() -> None:
    log(f"подключение {USER}@{HOST} …")
    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(HOST, username=USER, password=PASSWORD,
                look_for_keys=False, allow_agent=False, timeout=25)

    log("=== recon ===")
    run(ssh, "head -2 /etc/os-release; uname -m; nproc; free -m | head -2; df -h / | tail -1")
    has_docker = "NO" not in run(ssh, "command -v docker || echo NO", quiet=True)
    has_cf = "NO" not in run(ssh, "command -v cloudflared || echo NO", quiet=True)
    log(f"docker: {has_docker}, cloudflared: {has_cf}")

    if not has_docker:
        log("=== установка docker ===")
        run(ssh, "curl -fsSL https://get.docker.com | sh", timeout=900)

    if not has_cf:
        arch = run(ssh, "uname -m", quiet=True).strip()
        cf_bin = "cloudflared-linux-amd64" if "x86_64" in arch or "amd64" in arch else "cloudflared-linux-arm64"
        log(f"=== установка cloudflared ({cf_bin}) ===")
        run(ssh, f"curl -fsSL -o /usr/local/bin/cloudflared "
                 f"https://github.com/cloudflare/cloudflared/releases/latest/download/{cf_bin} "
                 f"&& chmod +x /usr/local/bin/cloudflared && cloudflared --version", timeout=300)

    log("=== заливка файлов ===")
    sftp = ssh.open_sftp()
    mkdirs(sftp, REMOTE)
    total = 0
    for d in UPLOAD_DIRS:
        total += upload(sftp, ROOT / d, f"{REMOTE}/{d}")
    for f in UPLOAD_FILES:
        total += upload(sftp, ROOT / f, f"{REMOTE}/{f}")
    with sftp.open(f"{REMOTE}/.env", "w") as fh:
        fh.write(ENV_CONTENT)
    # том для SQLite и мастер-ключа: владелец = uid приложения в контейнере
    run(ssh, f"mkdir -p {REMOTE}/data && chown 1000:1000 {REMOTE}/data")
    # страховка от CRLF, если файлы заливались с Windows
    run(ssh, f"sed -i 's/\\r$//' {REMOTE}/deploy/panel-tunnel.sh {REMOTE}/deploy/*.service 2>/dev/null || true",
        check=False, quiet=True)
    log(f"залито файлов: {total}")

    log("=== docker compose up ===")
    run(ssh, f"cd {REMOTE} && docker compose up -d --build", timeout=900)
    run(ssh, f"cd {REMOTE} && docker compose ps --format 'table {{{{.Name}}}}\t{{{{.Status}}}}'")
    run(ssh, f"cd {REMOTE} && sleep 5 && docker compose logs --tail 25 bot | tail -25")

    log("=== туннель панели ===")
    run(ssh, f"cp {REMOTE}/deploy/panel-tunnel.service /etc/systemd/system/telegram-ai-bot-tunnel.service")
    run(ssh, "systemctl daemon-reload && systemctl enable telegram-ai-bot-tunnel && systemctl restart telegram-ai-bot-tunnel")
    log("ждём туннель 15с…")
    run(ssh, "sleep 15", timeout=30)
    url = ""
    for attempt in range(3):
        out = run(ssh, "journalctl -u telegram-ai-bot-tunnel --no-pager | "
                       "grep -oE 'https://[a-z0-9-]+\\.trycloudflare\\.com' | tail -1", check=False, quiet=True)
        url = out.strip().splitlines()[-1] if out.strip() else ""
        if url:
            break
        run(ssh, "sleep 8", timeout=20)
    if url:
        log(f"панель: {url}")
        run(ssh, f"curl -fsS {url}/healthz", check=False)
    else:
        log("⚠️ URL туннеля не найден в логах — проверьте: journalctl -u telegram-ai-bot-tunnel -f")

    log("=== статус контейнера ===")
    state = run(ssh, f"cd {REMOTE} && docker compose ps --format '{{{{.Status}}}}'", quiet=True)
    log(f"контейнер: {state.strip()}")
    if "Up" not in state:
        raise SystemExit("контейнер не поднялся — смотрите: docker compose logs")
    log("✅ деплой завершён")

    ssh.close()


if __name__ == "__main__":
    try:
        main()
    except KeyError as e:
        sys.exit(f"не задана переменная окружения: {e}")

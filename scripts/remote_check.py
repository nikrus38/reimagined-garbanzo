"""Диагностика сервера после деплоя: контейнер, панель, туннель-юнит."""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import paramiko  # noqa: E402

HOST = os.environ.get("DEPLOY_HOST", "2.27.207.76")
USER = os.environ.get("DEPLOY_USER", "root")
PASSWORD = os.environ["DEPLOY_PASSWORD"]
REMOTE = os.environ.get("DEPLOY_DIR", "/opt/telegram-ai-bot")


def run(ssh, cmd, timeout=60):
    print(f"\n>>> {cmd}", flush=True)
    _, stdout, stderr = ssh.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace").strip()
    err = stderr.read().decode("utf-8", "replace").strip()
    if out:
        print(out[:4000])
    if err:
        print("[stderr]", err[:2000])
    return out


ssh = paramiko.SSHClient()
ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
ssh.connect(HOST, username=USER, password=PASSWORD, look_for_keys=False, allow_agent=False, timeout=25)

run(ssh, f"cd {REMOTE} && docker compose ps --format 'table {{{{.Name}}}}\\t{{{{.Status}}}}'")
run(ssh, f"cd {REMOTE} && docker compose logs --tail 40 bot")
run(ssh, "curl -fsS http://127.0.0.1:8080/healthz || echo PANEL_DOWN")
run(ssh, "systemctl status telegram-ai-bot-tunnel -l --no-pager || true")
run(ssh, "journalctl -u telegram-ai-bot-tunnel -n 40 --no-pager || true")
run(ssh, "cat /etc/systemd/system/telegram-ai-bot-tunnel.service")
run(ssh, "cat -A /opt/telegram-ai-bot/deploy/panel-tunnel.sh | head -6")
run(ssh, "ls -la /opt/telegram-ai-bot/deploy/ /usr/local/bin/cloudflared")
run(ssh, "systemctl is-active docker; systemctl is-enabled telegram-ai-bot-tunnel || true")
ssh.close()
print("\n=== done ===")

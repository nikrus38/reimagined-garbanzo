#!/usr/bin/env bash
# Публичный HTTPS-URL для мини-аппа «Панель» без домена и аккаунта:
# cloudflared quick tunnel -> бот сам обновляет кнопку меню через /internal/set-url.
# URL меняется при перезапуске туннеля — бот подхватывает новый автоматически.
# Работает поверх systemd: см. deploy/panel-tunnel.service
set -u
BOT_LOCAL="http://127.0.0.1:8080"

while true; do
  cloudflared tunnel --url "$BOT_LOCAL" 2>&1 | while IFS= read -r line; do
    echo "$line"
    U=$(echo "$line" | grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' | head -1)
    if [ -n "$U" ]; then
      i=0
      while [ $i -lt 10 ]; do
        if curl -fsS "$BOT_LOCAL/internal/set-url?url=$U" >/dev/null; then
          echo "[panel] кнопка меню обновлена -> $U"
          break
        fi
        i=$((i+1)); sleep 3  # панель могла ещё не подняться
      done
    fi
  done
  echo "[panel] туннель упал, перезапуск через 5с"
  sleep 5
done

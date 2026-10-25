#!/bin/bash
# Runs ON the meals container as root (deploy/push.sh copies the source there and calls this). Safe to run again.
#   /opt/meals          code + venv (root-owned, read-only to the service)
#   /var/lib/meals      database, photos, backups (owned by meals)
#   /etc/meals.env      settings and token (root:meals, 640)
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
APP=/opt/meals; STATE=/var/lib/meals; ENV_FILE=/etc/meals.env
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
id meals >/dev/null 2>&1 || useradd --system --user-group --no-create-home --home-dir "$STATE" --shell /usr/sbin/nologin meals
mkdir -p "$APP" "$STATE/backups"
rm -rf "$APP/app" "$APP/web" "$APP/deploy"
cp -a "$SRC/app" "$SRC/web" "$SRC/deploy" "$SRC/requirements.txt" "$APP/"
find "$APP" -name __pycache__ -prune -exec rm -rf {} +
[ -x "$APP/.venv/bin/python" ] || python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install -q -r "$APP/requirements.txt"
chown -R root:root "$APP"; chmod -R go-w,a+rX "$APP"
chown -R meals:meals "$STATE"; chmod 750 "$STATE"
if [ ! -f "$ENV_FILE" ]; then
  token="$("$APP/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(18))')"
  ( umask 077; sed "s|^MEALS_API_TOKEN=.*|MEALS_API_TOKEN=${token}|" "$SRC/deploy/env.example" > "$ENV_FILE" )
  echo "wrote $ENV_FILE with a new access code"
else
  echo "kept existing $ENV_FILE"
fi
if ! grep -q '^MEALS_BOARD_TOKEN=.' "$ENV_FILE"; then
  btoken="$("$APP/.venv/bin/python" -c 'import secrets; print(secrets.token_urlsafe(12))')"
  sed -i '/^MEALS_BOARD_TOKEN=/d' "$ENV_FILE"; echo "MEALS_BOARD_TOKEN=${btoken}" >> "$ENV_FILE"
  echo "added a board-only code for the tablet"
fi
chown root:meals "$ENV_FILE"; chmod 640 "$ENV_FILE"
cp "$SRC/deploy/meals-api.service" "$SRC/deploy/meals-backup.service" "$SRC/deploy/meals-backup.timer" \
   "$SRC/deploy/meals-deals.service" "$SRC/deploy/meals-deals.timer" \
   "$SRC/deploy/meals-tick.service" "$SRC/deploy/meals-tick.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable meals-api.service meals-backup.timer meals-deals.timer meals-tick.timer >/dev/null 2>&1
systemctl restart meals-api.service
systemctl start meals-backup.timer meals-deals.timer meals-tick.timer
sleep 2
systemctl is-active meals-api.service
curl -fsS http://127.0.0.1:8430/v1/health && echo

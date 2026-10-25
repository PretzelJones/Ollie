#!/bin/bash
# Runs ON the meals container as root. Sets up HTTPS for meals.pattywagon.duckdns.org. Safe to run again.
#   - acme.sh gets and renews a Let's Encrypt cert with the DuckDNS DNS challenge (token in /etc/meals-duckdns.env,
#     root-only; nothing is opened on the router).
#   - Caddy serves it on 443 and forwards to the app on 127.0.0.1:8430; port 80 redirects to https.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DOMAIN=meals.pattywagon.duckdns.org
TOKEN_FILE=/etc/meals-duckdns.env
ACME_VERSION=3.1.1
[ "$(id -u)" = 0 ] || { echo "run as root"; exit 1; }
[ -s "$TOKEN_FILE" ] || { echo "missing $TOKEN_FILE (one line: DuckDNS_Token=...)"; exit 1; }
chmod 600 "$TOKEN_FILE"; chown root:root "$TOKEN_FILE"

command -v caddy >/dev/null || { apt-get update -qq; DEBIAN_FRONTEND=noninteractive apt-get install -y -qq caddy >/dev/null; }

if [ ! -x /root/.acme.sh/acme.sh ]; then
  tmp=$(mktemp -d)
  curl -fsSL "https://github.com/acmesh-official/acme.sh/archive/refs/tags/${ACME_VERSION}.tar.gz" | tar -xz -C "$tmp"
  ( cd "$tmp/acme.sh-${ACME_VERSION}" && ./acme.sh --install --nocron >/dev/null )
  rm -rf "$tmp"
fi
ACME=/root/.acme.sh/acme.sh
chmod -R go-rwx /root/.acme.sh          # account.conf keeps a copy of the DuckDNS token for renewals

mkdir -p /etc/caddy/certs
if [ ! -s /etc/caddy/certs/fullchain.pem ]; then
  # The token is read into the environment only for this command; acme.sh keeps its own root-only copy for renewals.
  ( set -a; . "$TOKEN_FILE"; set +a
    "$ACME" --issue --server letsencrypt --dns dns_duckdns -d "$DOMAIN" --keylength ec-256 --dnssleep 90 )
  # --dnssleep: wait instead of checking over DNS-over-HTTPS, which AdGuard blocks on this network
fi
"$ACME" --install-cert -d "$DOMAIN" --ecc \
  --fullchain-file /etc/caddy/certs/fullchain.pem --key-file /etc/caddy/certs/key.pem \
  --reloadcmd "chown -R root:caddy /etc/caddy/certs && chmod 750 /etc/caddy/certs && chmod 640 /etc/caddy/certs/*.pem && systemctl reload caddy || true"

cp "$SRC/deploy/Caddyfile" /etc/caddy/Caddyfile
cp "$SRC/deploy/meals-cert-renew.service" "$SRC/deploy/meals-cert-renew.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now meals-cert-renew.timer >/dev/null 2>&1
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null
systemctl enable caddy >/dev/null 2>&1
systemctl restart caddy
sleep 2
curl -fsS --resolve "$DOMAIN:443:127.0.0.1" "https://$DOMAIN/v1/health" && echo
"$ACME" --list

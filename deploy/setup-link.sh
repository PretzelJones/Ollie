#!/bin/bash
# Prints the one-time setup links (they contain access codes: do not paste them into chat).
#   deploy/setup-link.sh          phone app (full access)
#   deploy/setup-link.sh board    shared tablet (needs board only)
SSH="ssh -i /root/.ssh/id_ed25519_meals -o IdentitiesOnly=yes root@192.168.2.11"
if $SSH test -s /etc/caddy/certs/fullchain.pem 2>/dev/null; then BASE=https://meals.pattywagon.duckdns.org; else BASE=http://192.168.2.11:8430; fi
if [ "${1:-}" = board ]; then
  CODE=$($SSH "sed -n 's/^MEALS_BOARD_TOKEN=//p' /etc/meals.env" 2>/dev/null); echo "${BASE}/board#code=${CODE}"
else
  CODE=$($SSH "sed -n 's/^MEALS_API_TOKEN=//p' /etc/meals.env" 2>/dev/null); echo "${BASE}/#code=${CODE}"
fi

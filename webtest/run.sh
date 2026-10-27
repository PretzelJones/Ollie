#!/bin/bash
# Starts a throwaway local server (fake vision), runs the browser-style check, stops the server. The browser runs on
# home time and the server is turned back to noon in the evening (serve_at_noon.py), so the checks pass at any hour.
cd "$(dirname "$0")/.."
D=$(mktemp -d); PORT=8433
MEALS_DATA_DIR=$D .venv/bin/python -m app.seed >/dev/null
MEALS_DATA_DIR=$D .venv/bin/python -m app.plan seed-family >/dev/null
MEALS_DATA_DIR=$D .venv/bin/python -m app.plan pantry on >/dev/null      # smoke.js clicks through the pantry screens
MEALS_DATA_DIR=$D MEALS_API_TOKEN=webtest MEALS_BOARD_TOKEN=kids MEALS_VISION=fake MEALS_MAX_PHOTOS_PER_BATCH=3 MEALS_API_PORT=$PORT .venv/bin/python webtest/serve_at_noon.py >$D/server.log 2>&1 &
PID=$!
sleep 3
BASE=http://127.0.0.1:$PORT TOKEN=webtest TZ=America/New_York node webtest/smoke.js
RC=$?
MEALS_DATA_DIR=$D .venv/bin/python -m app.plan pantry off >/dev/null     # then the way the family uses it now
BASE=http://127.0.0.1:$PORT TOKEN=webtest TZ=America/New_York node webtest/simple.js || RC=1
[ $RC -ne 0 ] && grep -iE "error|traceback|exception| 50[0-9] " $D/server.log | tail -20
kill $PID; rm -rf "$D"
exit $RC

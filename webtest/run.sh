#!/bin/bash
# Starts a throwaway local server (fake vision), runs the browser-style check, stops the server.
cd "$(dirname "$0")/.."
D=$(mktemp -d); PORT=8433
MEALS_DATA_DIR=$D .venv/bin/python -m app.seed >/dev/null
MEALS_DATA_DIR=$D .venv/bin/python -m app.plan seed-family >/dev/null
MEALS_DATA_DIR=$D MEALS_API_TOKEN=webtest MEALS_BOARD_TOKEN=kids MEALS_VISION=fake MEALS_MAX_PHOTOS_PER_BATCH=3 MEALS_API_PORT=$PORT .venv/bin/python -m app.serve >$D/server.log 2>&1 &
PID=$!
sleep 3
BASE=http://127.0.0.1:$PORT TOKEN=webtest node webtest/smoke.js
RC=$?
kill $PID; rm -rf "$D"
exit $RC

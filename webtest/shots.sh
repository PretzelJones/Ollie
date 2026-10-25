#!/bin/bash
# Screenshots of the app at phone size into /tmp/claude-0/meals-shots (throwaway server, fake vision).
cd "$(dirname "$0")/.."
D=$(mktemp -d); PORT=8434; OUT=/tmp/claude-0/meals-shots; mkdir -p $OUT
MEALS_DATA_DIR=$D .venv/bin/python -m app.seed >/dev/null
MEALS_DATA_DIR=$D .venv/bin/python -m app.plan seed-family >/dev/null
# sample weekly-ad data so the deals parts of the List screen have something to show
MEALS_DATA_DIR=$D .venv/bin/python - <<'PY'
from app import db, core
from app.config import Settings
c = db.connect(Settings().db_path)
for fid, store in ((1, "giant"), (2, "target"), (3, "walmart")):
    c.execute("INSERT INTO ad_flyers(id,store,title,valid_to,fetched_at) VALUES(?,?,?,?,?)", (fid, store, "ad", "2099-01-01T00:00:00Z", core.now()))
rows = [(1, "giant", "Giant Grade A Large White Eggs", 1.79, None, "12 ct. ctn."), (1, "giant", "73% Lean Ground Beef", 3.49, "/lb.", "Family Size"),
        (1, "giant", "Banana", 0.59, "/lb.", None), (2, "target", "Good & Gather large eggs", 2.49, None, "12 ct."),
        (2, "target", "Chobani Greek yogurt", 6.0, "6/", "5.3 oz."), (3, "walmart", "Bounty Paper Towels Select-A-Size", 20.94, None, "6 Mega Rolls"),
        (1, "giant", "Giant Paper Towels", 1.0, None, "Selected Varieties")]
for n, (fid, st, name, price, unit, size) in enumerate(rows, 1):
    c.execute("INSERT INTO ad_items(id,flyer_id,store,name,price,unit_text,size_text,valid_to,detail_done) VALUES(?,?,?,?,?,?,?,?,1)",
              (n, fid, st, name, price, unit, size, "2026-10-29T23:59:59Z"))
c.execute("INSERT INTO usage_log(ts,feature,model) VALUES(?,?,?)", (core.now(), "deals_refresh", "flipp"))
PY
MEALS_DATA_DIR=$D MEALS_API_TOKEN=webtest MEALS_BOARD_TOKEN=kids MEALS_VISION=fake MEALS_API_PORT=$PORT .venv/bin/python -m app.serve >$D/server.log 2>&1 &
PID=$!; sleep 3
BASE=http://127.0.0.1:$PORT TOKEN=webtest OUT=$OUT node webtest/shots.js
kill $PID; rm -rf "$D"

"""python -m app.tick : run every few minutes by meals-tick.timer.

- The evening reminder (6:30 PM by default): "Spaghetti tonight. Did you make it?" to the phones that turned it on.
- 8 PM: tonight's planned dinner counts as made if nobody said otherwise (it shows as "marked at 8 PM" to check).
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime

from . import db, plan, push
from .config import Settings

log = logging.getLogger("meals.tick")


def run(conn, settings: Settings, now_local: datetime | None = None, sender=None) -> dict:
    out = {"reminded": None, "made": []}
    row = plan.reminder_due(conn, settings.remind_at, now_local)
    if row is not None:
        plan.mark_reminded(conn, row["day"])                 # once, even if a phone is offline
        out["reminded"] = push.send(conn, settings, {
            "title": f"{row['title']} tonight?", "tag": "dinner-" + row["day"], "url": "./#checkin",
            "body": "Did you make it? Tap to check in, or it's marked made at 8 PM."}, sender=sender)
    out["made"] = plan.apply_due(conn, now_local)
    return out


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    s = Settings()
    conn = db.connect(s.db_path)
    out = run(conn, s)
    if out["reminded"] is not None or out["made"]:
        log.info("%s", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

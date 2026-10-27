"""The web checks' server, with the clock set to Monday noon (home time) of the current week.

The Dinner screen shows one Monday-to-Sunday week, planned from today on. With today fixed on a Monday, all seven nights
are still ahead, so the checks plan and change whole weeks and pass on any day and at any hour (from 8 PM on, tonight's
dinner would count as made). Only this test server and the test browser are shifted; the app never is. WEBTEST_SHIFT_MS
(set by run.sh) tells the browser side the same shift."""
import datetime as _dt
import os
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
from app import chat, core, deals, needs, plan, tick  # noqa: E402

HOME = ZoneInfo("America/New_York")


def shift() -> _dt.timedelta:
    real = _dt.datetime.now(HOME)
    return (real - _dt.timedelta(days=real.weekday())).replace(hour=12, minute=0, second=0, microsecond=0) - real


SHIFT = _dt.timedelta(milliseconds=int(os.environ["WEBTEST_SHIFT_MS"])) if os.environ.get("WEBTEST_SHIFT_MS") else shift()


class Clock(_dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return _dt.datetime.now(tz) + SHIFT

    @classmethod
    def utcnow(cls):
        return _dt.datetime.utcnow() + SHIFT


for mod in (chat, core, deals, needs, plan, tick):
    if getattr(mod, "datetime", None) is _dt.datetime:
        mod.datetime = Clock

if __name__ == "__main__":
    import uvicorn

    from app.api import create_app
    from app.config import Settings
    if SHIFT:
        print(f"clock set to Monday noon ({SHIFT})", flush=True)
    s = Settings()
    uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level="info")

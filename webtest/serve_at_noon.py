"""The web checks' server, with the clock turned back to noon (home time) when they run in the evening.

From 8 PM on, today's planned dinner counts as made, so a check that plans or changes tonight's dinner would fail just
because of when it ran. Only this test server is shifted; the app never is. Same date, so the browser side agrees."""
import datetime as _dt
import sys
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
from app import chat, core, deals, needs, plan, tick  # noqa: E402

HOME = ZoneInfo("America/New_York")
real = _dt.datetime.now(HOME)
SHIFT = real.replace(hour=12, minute=0, second=0, microsecond=0) - real if real.hour >= 19 else _dt.timedelta(0)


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
        print(f"clock turned back {SHIFT} to noon", flush=True)
    s = Settings()
    uvicorn.run(create_app(s), host=s.api_host, port=s.api_port, log_level="info")

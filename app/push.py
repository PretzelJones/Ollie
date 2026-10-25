"""Phone notifications (Web Push) for the evening dinner reminder.

Works for the app added to the Home Screen: iPhone (Safari, iOS 16.4+) and Android (Chrome). Each phone asks once
(Allow), and its subscription is kept here. The signing key (VAPID) is made on first use and lives in the data folder;
it never leaves the server.
"""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

from . import core
from .config import Settings

log = logging.getLogger("meals.push")


def _key_path(settings: Settings) -> Path:
    return settings.data_dir / "vapid_private.pem"


def _vapid(settings: Settings):
    from py_vapid import Vapid02
    p = _key_path(settings)
    if not p.exists():
        v = Vapid02()
        v.generate_keys()
        p.parent.mkdir(parents=True, exist_ok=True)
        v.save_key(str(p))
        p.chmod(0o600)
    return Vapid02.from_file(str(p))


def public_key(settings: Settings) -> str:
    """The key a phone needs to subscribe (applicationServerKey), base64url."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    raw = _vapid(settings).public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def subscribe(conn, sub: dict, who: str | None) -> None:
    endpoint, keys = str(sub.get("endpoint") or ""), sub.get("keys") or {}
    if not endpoint.startswith("https://") or not keys.get("p256dh") or not keys.get("auth"):
        raise core.PantryError("that isn't a push subscription")
    conn.execute("INSERT INTO push_subs(endpoint,p256dh,auth,who,created_at) VALUES(?,?,?,?,?) ON CONFLICT(endpoint) DO UPDATE "
                 "SET p256dh=excluded.p256dh, auth=excluded.auth, who=excluded.who, fails=0",
                 (endpoint[:1000], str(keys["p256dh"])[:200], str(keys["auth"])[:100], core._author(who), core.now()))


def unsubscribe(conn, endpoint: str) -> bool:
    return conn.execute("DELETE FROM push_subs WHERE endpoint=?", (endpoint,)).rowcount > 0


def subscribed(conn, endpoint: str) -> bool:
    return conn.execute("SELECT 1 FROM push_subs WHERE endpoint=?", (endpoint,)).fetchone() is not None


def send(conn, settings: Settings, payload: dict, *, endpoint: str | None = None, sender=None) -> int:
    """Send to every subscribed phone (or one). Phones that are gone (404/410) are dropped. Returns how many got it."""
    rows = conn.execute("SELECT * FROM push_subs" + (" WHERE endpoint=?" if endpoint else ""),
                        (endpoint,) if endpoint else ()).fetchall()
    if not rows:
        return 0
    if sender is None:
        from pywebpush import WebPushException, webpush
        vapid = _vapid(settings)

        def sender(info, data):
            try:
                webpush(info, data=data, vapid_private_key=vapid, vapid_claims={"sub": settings.push_subject}, ttl=4 * 3600,
                        timeout=15)
                return 201
            except WebPushException as exc:
                return getattr(exc.response, "status_code", 0) or 0
    ok = 0
    data = json.dumps(payload)
    for r in rows:
        status = sender({"endpoint": r["endpoint"], "keys": {"p256dh": r["p256dh"], "auth": r["auth"]}}, data)
        if 200 <= status < 300:
            ok += 1
            conn.execute("UPDATE push_subs SET last_ok=?, fails=0 WHERE endpoint=?", (core.now(), r["endpoint"]))
        elif status in (404, 410) or r["fails"] >= 9:
            conn.execute("DELETE FROM push_subs WHERE endpoint=?", (r["endpoint"],))
        else:
            log.warning("push to %s… failed with %s", r["endpoint"][:40], status)
            conn.execute("UPDATE push_subs SET fails=fails+1 WHERE endpoint=?", (r["endpoint"],))
    return ok

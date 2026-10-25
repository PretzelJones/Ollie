"""Housekeeping: python -m app.maintenance prune | backup <dest>"""
from __future__ import annotations

import sqlite3
import sys
import time
from pathlib import Path

from . import db
from .config import Settings


def prune_photos(settings: Settings, now_ts: float | None = None) -> int:
    """Delete original photos older than photo_keep_days and forget their paths. Returns how many files went."""
    cutoff = (now_ts or time.time()) - settings.photo_keep_days * 86400
    conn = db.connect(settings.db_path)
    removed = 0
    for r in conn.execute("SELECT id, path FROM capture_photos WHERE path IS NOT NULL").fetchall():
        p = Path(r["path"])
        try:
            old = p.stat().st_mtime < cutoff
        except FileNotFoundError:
            conn.execute("UPDATE capture_photos SET path=NULL WHERE id=?", (r["id"],))
            continue
        if old:
            p.unlink(missing_ok=True)
            conn.execute("UPDATE capture_photos SET path=NULL WHERE id=?", (r["id"],))
            removed += 1
    for d in settings.photo_dir.glob("*"):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()
    return removed


def backup(settings: Settings, dest: Path) -> Path:
    """Clean copy of the database using SQLite's own backup (safe while the app is running)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(settings.db_path))
    out = sqlite3.connect(str(dest))
    with out:
        src.backup(out)
    out.close()
    src.close()
    return dest


def main(argv: list[str]) -> int:
    s = Settings()
    if argv[:1] == ["prune"]:
        print(f"removed {prune_photos(s)} photos")
        return 0
    if argv[:1] == ["backup"] and len(argv) == 2:
        print(backup(s, Path(argv[1])))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

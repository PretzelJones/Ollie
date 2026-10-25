"""Apply a reviewed pantry clean-up: generic names, brands, package counts and sizes, and merges.

    MEALS_DATA_DIR=/var/lib/meals python tools/apply_cleanup.py plan.json [--dry-run]

plan.json:
  {"items": [{"id": 24, "name": "Pasta sauce", "brand": "Ragú Chunky", "qty_num": 0.49, "qty_unit": "jar",
              "pkg_size": 4.1, "pkg_unit": "lb", "qty_note": null, "confidence": 1, "merge_into": null}, ...],
   "uses": [{"id": 1, "qty_before": 0.98, "qty_after": 0.24, "unit": "jar"}],          # past cooking, in the new units
   "ran_out": [{"cook_id": 7, "item_ids": [20, 112]}]}                                 # attach to a made meal
An item with merge_into leaves the pantry (status 'merged'); the target's entry carries the combined amount.
Take a backup first (python -m app.maintenance backup ...). Everything is one transaction.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import core, db, units  # noqa: E402
from app.config import Settings  # noqa: E402

FIELDS = ("name", "brand", "qty_num", "qty_unit", "pkg_size", "pkg_unit", "qty_note", "confidence")


def apply(conn, plan: dict) -> dict:
    out = {"renamed": 0, "merged": 0, "uses": 0, "ran_out": 0}
    for it in plan.get("items", []):
        row = conn.execute("SELECT * FROM items WHERE id=?", (it["id"],)).fetchone()
        if row is None:
            raise SystemExit(f"item {it['id']} doesn't exist")
        if it.get("merge_into"):
            conn.execute("UPDATE items SET status='merged', qty_note=?, updated_at=? WHERE id=?",
                         (f"merged into #{it['merge_into']}", core.now(), it["id"]))
            out["merged"] += 1
            continue
        fields = {k: it[k] for k in FIELDS if k in it}
        name = core._clean_name(fields.get("name", row["name"]))
        conn.execute("UPDATE items SET name=?, key=?, brand=?, qty_num=?, qty_unit=?, pkg_size=?, pkg_unit=?, qty_note=?, "
                     "confidence=?, updated_at=? WHERE id=?",
                     (name, core.normalize_key(name), core._brand(fields.get("brand", row["brand"])),
                      fields.get("qty_num", row["qty_num"]), units.canon(fields.get("qty_unit", row["qty_unit"])),
                      fields.get("pkg_size", row["pkg_size"]),
                      units.canon(fields.get("pkg_unit", row["pkg_unit"])) if fields.get("pkg_size", row["pkg_size"]) else None,
                      core._note(fields.get("qty_note", row["qty_note"])), fields.get("confidence", row["confidence"]),
                      core.now(), it["id"]))
        out["renamed"] += 1
    for u in plan.get("uses", []):
        conn.execute("UPDATE plan_use SET qty_before=?, qty_after=?, unit=? WHERE id=?",
                     (u["qty_before"], u["qty_after"], units.canon(u["unit"]), u["id"]))
        out["uses"] += 1
    for r in plan.get("ran_out", []):
        ev = conn.execute("SELECT * FROM meals_cooked WHERE id=?", (r["cook_id"],)).fetchone()
        for iid in r["item_ids"]:
            i = conn.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
            if i is None or conn.execute("SELECT 1 FROM plan_use WHERE cook_id=? AND item_id=?", (ev["id"], iid)).fetchone():
                continue
            conn.execute("INSERT INTO plan_use(day,item_id,ingredient,qty_before,qty_after,unit,was_status,was_location,cook_id) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (ev["day"], iid, "ran out", i["qty_num"], i["qty_num"], i["qty_unit"],
                                                       "active", None, ev["id"]))
            out["ran_out"] += 1
    return out


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    plan = json.loads(Path(argv[1]).read_text())
    conn = db.connect(Settings().db_path)
    conn.execute("BEGIN")
    try:
        out = apply(conn, plan)
        if "--dry-run" in argv:
            conn.execute("ROLLBACK")
            out["dry_run"] = True
        else:
            conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

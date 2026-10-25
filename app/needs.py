"""'Needs info': the few things the app has to ask once so the pantry can keep itself right.

- size:   a recipe measures this food in ounces (or eggs), but nobody has said how big its box/jar is.
- amount: a recipe line has no amount ('Meatballs' in Spaghetti), so making it can't take anything out by itself.
- unsure: a photo read it but wasn't sure what it was.

Only asked for food that's in the pantry and a meal actually uses (no nagging about the snack nobody cooks with), and a
skipped question is never asked again. Recipe amounts are asked only for dinners planned this week; the after-dinner
check-in asks about the rest when a meal is actually made.
"""
from __future__ import annotations

from datetime import date, timedelta

from . import core, units
from .plan import is_staple


def _planned_meals(conn) -> set[int]:
    today = date.fromisoformat(core.local_today())
    return {r[0] for r in conn.execute("SELECT meal_id FROM plan_days WHERE meal_id IS NOT NULL AND used_at IS NULL AND day BETWEEN ? AND ?",
                                       (today.isoformat(), (today + timedelta(days=6)).isoformat()))}


def _skipped(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT key FROM needs_skip")}


def skip(conn, key: str) -> None:
    key = str(key)[:120]
    if key:
        conn.execute("INSERT OR IGNORE INTO needs_skip(key,created_at) VALUES(?,?)", (key, core.now()))


def questions(conn) -> list[dict]:
    """Grouped by pantry item: [{item_id, item, amount_text, questions: [...]}]."""
    skipped = _skipped(conn)
    meals = core.list_family_meals(conn)
    soon = _planned_meals(conn)
    groups: dict[int, dict] = {}
    asked_lines: set[tuple[int, str]] = set()

    def group(i):
        return groups.setdefault(i["id"], {"item_id": i["id"], "item": i["name"], "location": i["location"],
                                           "amount_text": i["amount_text"], "brand": i.get("brand"), "questions": []})

    for i in core.list_items(conn, limit=2000):
        if i["confidence"] is not None and i["confidence"] < 0.7 and f"unsure:{i['id']}" not in skipped:
            group(i)["questions"].append({"kind": "unsure", "key": f"unsure:{i['id']}", "note": i.get("qty_note")})
        uses = core.uses_of(conn, i["name"], meals)
        if not uses:
            continue
        need_size = core.size_matters(i, uses)
        if need_size and f"size:{i['id']}" not in skipped:
            group(i)["questions"].append({"kind": "size", "key": f"size:{i['id']}", "unit": units.canon(i["qty_unit"]) or "package",
                                          "meals": need_size})
        for u in uses:
            a = units.parse(u["line"])
            k = f"amount:{u['meal_id']}:{core.normalize_key(u['line'])}"
            if a.num is not None or is_staple(a.rest) or k in skipped or u["meal_id"] not in soon or (u["meal_id"], u["line"]) in asked_lines:
                continue
            asked_lines.add((u["meal_id"], u["line"]))
            group(i)["questions"].append({"kind": "amount", "key": k, "meal_id": u["meal_id"], "meal": u["meal"],
                                          "line": u["line"], "unit": units.canon(i["qty_unit"])})
    return [g for g in groups.values() if g["questions"]]


def count(conn) -> int:
    return sum(len(g["questions"]) for g in questions(conn))

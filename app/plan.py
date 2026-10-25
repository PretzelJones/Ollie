"""Weekly meal plan: who eats what, which meals the pantry already covers, and what has to go on the shopping list.

Plain code does the bookkeeping (pantry coverage, family rules, list lines, undo when a day changes); the AI only
picks meals from the family's own list. A day can always be set or cleared by hand.

    python -m app.plan draft-ingredients     # AI drafts main ingredients for meals that have none yet
"""
from __future__ import annotations

import json
import random
import sys
import tempfile
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import core, db
from .claude import extract_json, run_claude
from .config import Settings

COOKED_KINDS = ("home", "breakfast_dinner")            # what the planner may pick (not desserts or takeout)

# Basics nobody wants on the plan's shopping list ("don't worry about spices and things like that").
STAPLES = {"salt", "pepper", "black pepper", "salt and pepper", "oil", "olive oil", "vegetable oil", "canola oil",
           "cooking spray", "flour", "sugar", "brown sugar", "powdered sugar", "water", "butter", "baking powder",
           "baking soda", "vanilla", "vanilla extract", "cinnamon", "oregano", "basil", "paprika", "cumin",
           "chili powder", "garlic powder", "onion powder", "italian seasoning", "garlic salt", "ketchup", "mustard",
           "mayo", "mayonnaise", "vinegar", "soy sauce", "hot sauce", "spices", "seasoning", "nutmeg", "thyme",
           "parsley flakes", "red pepper flakes", "bay leaves", "cornstarch", "yeast", "honey", "syrup", "maple syrup"}

DEFAULT_FIXED = {"4": {"title": "Pizza night", "kind": "takeout", "options": ["Marco's", "Papa John's", "Ledo's"]}}


def is_staple(name: str) -> bool:
    k = " ".join(name.lower().replace("&", " and ").split())
    return k in STAPLES or k.endswith(" seasoning") or k.endswith(" powder") or k.endswith(" spice") or k.endswith(" extract")


def main_ingredients(meal: dict | None) -> list[str]:
    return [i for i in (meal or {}).get("ingredients", []) if not is_staple(i)]


def label(day: str) -> str:
    return date.fromisoformat(day).strftime("%a")


def _day(day: str) -> str:
    try:
        return date.fromisoformat(day).isoformat()
    except (TypeError, ValueError):
        raise core.PantryError("day must look like 2026-10-27")


# ------------------------------------------------------------ settings

def get_setting(conn, key: str, default):
    r = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return json.loads(r[0]) if r else default


def set_setting(conn, key: str, value) -> None:
    conn.execute("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value)))


def fixed_days(conn) -> dict:
    return get_setting(conn, "plan_fixed", DEFAULT_FIXED)


# --------------------------------------------------------- people, rules

def list_people(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM people ORDER BY id")]


def add_person(conn, name: str) -> dict:
    name = " ".join((name or "").split())[:40]
    if not name:
        raise core.PantryError("name is required")
    conn.execute("INSERT OR IGNORE INTO people(name) VALUES(?)", (name,))
    return dict(conn.execute("SELECT * FROM people WHERE name=?", (name,)).fetchone())


def remove_person(conn, person_id: int) -> bool:
    return conn.execute("DELETE FROM people WHERE id=?", (person_id,)).rowcount > 0


def _rule(r) -> dict:
    d = dict(r)
    d["home_only"] = bool(d["home_only"])
    d["swap_items"] = json.loads(d["swap_items"]) if d["swap_items"] else []
    return d


def list_rules(conn) -> list[dict]:
    return [_rule(r) for r in conn.execute(
        "SELECT r.*, p.name AS person FROM meal_rules r JOIN people p ON p.id=r.person_id ORDER BY p.id, r.id")]


def add_rule(conn, *, person: str, keyword: str, swap_text: str | None = None, swap_items: list[str] | None = None,
             home_only: bool = False) -> dict:
    p = add_person(conn, person)
    keyword = " ".join((keyword or "").lower().split())[:40]
    if not keyword:
        raise core.PantryError("say which meals the rule is about (e.g. burger, chili)")
    swap_text = " ".join((swap_text or "").split())[:120] or None
    items = core.clean_ingredients(swap_items or [])
    dup = conn.execute("SELECT id FROM meal_rules WHERE person_id=? AND keyword=? AND home_only=?", (p["id"], keyword, int(home_only))).fetchone()
    if dup:                                           # saying it again updates it
        conn.execute("UPDATE meal_rules SET swap_text=?, swap_items=? WHERE id=?", (swap_text, json.dumps(items), dup[0]))
        rid = dup[0]
    else:
        rid = conn.execute("INSERT INTO meal_rules(person_id,keyword,home_only,swap_text,swap_items,created_at) VALUES(?,?,?,?,?,?)",
                           (p["id"], keyword, int(home_only), swap_text, json.dumps(items), core.now())).lastrowid
    _resync_all(conn)
    return next(r for r in list_rules(conn) if r["id"] == rid)


def remove_rule(conn, rule_id: int) -> bool:
    ok = conn.execute("DELETE FROM meal_rules WHERE id=?", (rule_id,)).rowcount > 0
    if ok:
        _resync_all(conn)
    return ok


def swaps_for(conn, title: str, kind: str) -> list[dict]:
    """Who eats something else for this meal. kind: the meal's kind ('takeout' meals skip home_only rules)."""
    t = title.lower()
    out = []
    for r in list_rules(conn):
        if r["keyword"] in t and not (r["home_only"] and kind == "takeout"):
            out.append({"person": r["person"], "swap_text": r["swap_text"], "swap_items": r["swap_items"], "rule_id": r["id"]})
    return out


# ---------------------------------------------------------------- days

def _row(conn, day: str) -> dict | None:
    r = conn.execute("SELECT * FROM plan_days WHERE day=?", (day,)).fetchone()
    return dict(r) if r else None


def needs(conn, row: dict | None) -> tuple[list[str], list[str], list[dict]]:
    """(have, missing, swaps) for a planned day. Missing = main ingredients of the meal and of anyone's swap that
    the pantry doesn't show."""
    if row is None:
        return [], [], []
    meal = core.get_family_meal(conn, row["meal_id"]) if row["meal_id"] else None
    kind = "takeout" if row["kind"] == "takeout" else (meal["kind"] if meal else "home")
    swaps = swaps_for(conn, row["title"], kind)
    wanted = ([] if row["kind"] == "takeout" else main_ingredients(meal)) + [i for s in swaps for i in s["swap_items"]]
    if row.get("used_at"):                           # already cooked: nothing left to buy for it
        return wanted, [], swaps
    have, missing, seen = [], [], set()
    for i in wanted:
        k = core.normalize_key(i)
        if not k or k in seen:
            continue
        seen.add(k)
        (have if core.covered(conn, i) else missing).append(i)
    return have, missing, swaps


def sync_list(conn, day: str) -> None:
    """Make the shopping list match this day: add what's missing (linked to the day), and take back lines the day
    added that it no longer needs (only if nobody ticked them and no other day wants them)."""
    row = _row(conn, day)
    _, missing, _ = needs(conn, row)
    want = {core.normalize_key(core.split_amount(m)[1]): core.split_amount(m)[1] for m in missing}      # the list says "spaghetti sauce", not "3 pounds"
    linked = {r[0]: r[1] for r in conn.execute(
        "SELECT s.id, s.key FROM plan_links l JOIN shopping_items s ON s.id=l.shop_id WHERE l.day=?", (day,))}
    touched = set(linked)
    for sid, key in linked.items():
        if key not in want:
            conn.execute("DELETE FROM plan_links WHERE day=? AND shop_id=?", (day, sid))
    if row is not None:
        have_keys = set(linked.values())
        for key, name in want.items():
            if key in have_keys:
                continue
            s = core.shop_add(conn, name=name, source="plan")
            conn.execute("INSERT OR IGNORE INTO plan_links(day,shop_id) VALUES(?,?)", (day, s["id"]))
            touched.add(s["id"])
    for sid in touched:
        _relabel_or_drop(conn, sid)


def _relabel_or_drop(conn, sid: int) -> None:
    s = conn.execute("SELECT * FROM shopping_items WHERE id=?", (sid,)).fetchone()
    if s is None or s["source"] != "plan":
        return                                            # lines people added themselves are theirs
    days = [r[0] for r in conn.execute(
        "SELECT l.day FROM plan_links l WHERE l.shop_id=? ORDER BY l.day", (sid,))]
    if not days:
        if s["status"] == "open":
            conn.execute("DELETE FROM shopping_items WHERE id=?", (sid,))
        return
    if len(days) == 1:
        title = conn.execute("SELECT title FROM plan_days WHERE day=?", (days[0],)).fetchone()[0]
        text = f"for {label(days[0])}: {title}"
    else:
        text = "for " + ", ".join(label(d) for d in days)
    conn.execute("UPDATE shopping_items SET qty_text=? WHERE id=?", (core._note(text), sid))


def _resync_all(conn) -> None:
    for (d,) in conn.execute("SELECT day FROM plan_days WHERE day>=? ORDER BY day", (core.now()[:10],)).fetchall():
        sync_list(conn, d)


def set_day(conn, day: str, *, meal_id: int | None = None, title: str | None = None, kind: str | None = None,
            note: str | None = None, why: str | None = None) -> dict:
    """Plan one day: a known meal (meal_id), a takeout place, or anything typed (title)."""
    day = _day(day)
    undo_usage(conn, day)                              # a changed plan means whatever was taken out wasn't (or isn't) used
    meal = core.get_family_meal(conn, meal_id) if meal_id else None
    if meal_id and meal is None:
        raise core.PantryError("no such meal")
    if meal is None and title:
        meal = core.find_family_meal(conn, title)         # typed a known meal's name: use it
    if meal:
        title, kind = meal["name"], "takeout" if meal["kind"] == "takeout" else (kind if kind == "takeout" else "meal")
    title = " ".join((title or "").split())[:120]
    if not title:
        raise core.PantryError("pick a meal or type what you're having")
    kind = kind if kind in ("meal", "takeout", "custom") else "custom"
    conn.execute("INSERT INTO plan_days(day,meal_id,title,kind,note,why,updated_at) VALUES(?,?,?,?,?,?,?) "
                 "ON CONFLICT(day) DO UPDATE SET meal_id=excluded.meal_id, title=excluded.title, kind=excluded.kind, "
                 "note=excluded.note, why=excluded.why, updated_at=excluded.updated_at",
                 (day, meal["id"] if meal else None, title, kind, core._note(note), (why or None) and why[:200], core.now()))
    sync_list(conn, day)
    return day_view(conn, day)


def clear_day(conn, day: str) -> bool:
    day = _day(day)
    undo_usage(conn, day)
    linked = [r[0] for r in conn.execute("SELECT shop_id FROM plan_links WHERE day=?", (day,))]
    ok = conn.execute("DELETE FROM plan_days WHERE day=?", (day,)).rowcount > 0     # links go with it (cascade)
    for sid in linked:
        _relabel_or_drop(conn, sid)
    return ok


# ------------------------------------------------- cooking takes things out of the pantry

USE_AFTER_HOUR = 20                                # dinner is done by 8 PM: from then on a planned meal counts as made


def apply_usage(conn, day: str) -> list[dict]:
    """The planned meal was made: take the amounts it calls for out of the pantry (only ingredients with a weight or
    volume, like '3 pounds spaghetti sauce', that the pantry covers in measured amounts). Once per day."""
    day = _day(day)
    row = _row(conn, day)
    if row is None or row["kind"] == "takeout" or row.get("used_at"):
        return []
    meal = core.get_family_meal(conn, row["meal_id"]) if row["meal_id"] else None
    done = []
    for ing in main_ingredients(meal):
        need, _ = core.split_amount(ing)
        if need is None:
            continue
        have = [(i, core.to_ounces(i["qty_num"], i["qty_unit"])) for i in core.match_items(conn, [ing])]
        if not have or any(oz is None for _, oz in have) or sum(oz for _, oz in have) < need * 0.95:
            continue                               # can't measure it, or there isn't enough: leave the pantry alone
        left = need
        for item, oz in sorted(have, key=lambda t: t[0]["id"]):
            take = min(oz, left)
            if take <= 0:
                continue
            per_unit = oz / item["qty_num"]
            after = max(0.0, round(item["qty_num"] - take / per_unit, 2))
            conn.execute("INSERT INTO plan_use(day,item_id,ingredient,qty_before,qty_after,unit,was_status,was_location) VALUES(?,?,?,?,?,?,?,?)",
                         (day, item["id"], ing, item["qty_num"], after, item["qty_unit"], item["status"], item["location"]))
            core.update_item(conn, item["id"], qty_num=after)
            if after * per_unit < 0.5:             # under half an ounce is empty
                core.bulk_update(conn, [item["id"]], action="used")
            elif item["location"] != "fridge" and core.goes_in_fridge_when_opened(conn, item):
                core.bulk_update(conn, [item["id"]], location="fridge", action="move")        # opened sauce lives in the fridge
            left -= take
            done.append({"item": item["name"], "ingredient": ing, "before": item["qty_num"], "after": after, "unit": item["qty_unit"]})
            if left <= 0.01:
                break
    conn.execute("UPDATE plan_days SET used_at=? WHERE day=?", (core.now(), day))
    sync_list(conn, day)                           # made: whatever the list still had for it isn't needed any more
    return done


def undo_usage(conn, day: str) -> int:
    """Put back what apply_usage took (the plan changed, or it wasn't made after all)."""
    day = _day(day)
    rows = conn.execute("SELECT * FROM plan_use WHERE day=? ORDER BY id DESC", (day,)).fetchall()
    for r in rows:
        conn.execute("UPDATE items SET qty_num=?, status=?, location=COALESCE(?, location), updated_at=? WHERE id=?",
                     (r["qty_before"], r["was_status"], r["was_location"], core.now(), r["item_id"]))
    conn.execute("DELETE FROM plan_use WHERE day=?", (day,))
    conn.execute("UPDATE plan_days SET used_at=NULL WHERE day=?", (day,))
    return len(rows)


def apply_due(conn, now_local: datetime | None = None) -> None:
    """Called whenever the plan, list or pantry is read: planned meals whose evening has come are marked made."""
    now_local = now_local or datetime.now(ZoneInfo("America/New_York"))
    today = now_local.date().isoformat()
    for r in conn.execute("SELECT day FROM plan_days WHERE used_at IS NULL AND kind='meal' AND day<=?", (today,)).fetchall():
        if r["day"] < today or now_local.hour >= USE_AFTER_HOUR:
            apply_usage(conn, r["day"])


# ------------------------------------------- "make it easier" and "how was it?"

EFFORT_RANK = {"easy": 0, "medium": 1, "hard": 2}


def _stars(likes) -> str:
    return f"{likes:g} stars" if likes is not None else "not rated yet"


def easier_options(conn, day: str, limit: int = 3) -> dict:
    """Ideas for a night Elizabeth wants to be easier: meals that take less effort than the planned one, that we have every
    main ingredient for, liked best, not made lately or planned this week. If the pantry can't cover one, order out."""
    day = _day(day)
    row = _row(conn, day)
    cur = core.get_family_meal(conn, row["meal_id"]) if row and row["meal_id"] else None
    cur_rank = EFFORT_RANK.get((cur or {}).get("effort"), 1)
    if row and row["kind"] == "takeout":
        cur_rank = 0
    skip = {r[0].lower() for r in conn.execute("SELECT title FROM plan_days WHERE day!=? AND day>=?", (day, core.now()[:10]))}
    skip |= {r["name"].lower() for r in core.recent_cooked(conn, 7)}
    if row:
        skip.add(row["title"].lower())
    home, places = [], []
    for m in core.list_family_meals(conn):
        if m["name"].lower() in skip:
            continue
        if m["kind"] == "takeout":
            places.append(m)
            continue
        if m["kind"] not in COOKED_KINDS:
            continue
        rank = EFFORT_RANK.get(m["effort"], 1)
        ing = main_ingredients(m)
        if rank > max(cur_rank - 1, 0) or not ing or not all(core.covered(conn, i) for i in ing):
            continue
        home.append((m["likes"] if m["likes"] is not None else 3.0, -rank, m))
    home.sort(key=lambda t: (-t[0], -t[1], t[2]["name"]))
    options = [{"meal_id": m["id"], "name": m["name"], "takeout": False, "effort": m["effort"], "likes": m["likes"],
                "why": f"{(m['effort'] or 'medium').capitalize()} to make, {_stars(m['likes'])}, and we have everything for it"}
               for _, _, m in home[:limit]]
    note = None
    if len(options) < limit:
        if not options:
            note = "Nothing easy fits what's in the pantry right now, so here are places to order from."
        last = {}
        for m in places:                                                     # best liked first, then the one ordered from longest ago
            r1 = conn.execute("SELECT MAX(cooked_at) FROM meals_cooked WHERE name=? COLLATE NOCASE", (m["name"],)).fetchone()[0] or ""
            r2 = conn.execute("SELECT MAX(day) FROM plan_days WHERE title=? COLLATE NOCASE", (m["name"],)).fetchone()[0] or ""
            last[m["id"]] = max(r1, r2)
        places.sort(key=lambda m: (-(m["likes"] if m["likes"] is not None else 3.0), last[m["id"]], m["name"]))
        for m in places[:limit - len(options)]:
            options.append({"meal_id": m["id"], "name": m["name"], "takeout": True, "effort": "easy", "likes": m["likes"],
                            "why": "Order out or go out" + (f", {_stars(m['likes'])}" if m["likes"] is not None else "")})
    return {"day": day, "options": options, "note": note}


def to_rate(conn, now_local: datetime | None = None) -> dict | None:
    """The most recent dinner that is over and hasn't been rated yet (looks back 3 days)."""
    now_local = now_local or datetime.now(ZoneInfo("America/New_York"))
    today = now_local.date()
    for r in conn.execute("SELECT day, meal_id, title FROM plan_days WHERE meal_id IS NOT NULL AND day<=? AND day>=? ORDER BY day DESC",
                          (today.isoformat(), (today - timedelta(days=3)).isoformat())).fetchall():
        if r["day"] == today.isoformat() and now_local.hour < USE_AFTER_HOUR:
            continue
        if not conn.execute("SELECT 1 FROM meal_ratings WHERE meal_id=? AND day=?", (r["meal_id"], r["day"])).fetchone():
            return {"day": r["day"], "meal_id": r["meal_id"], "title": r["title"]}
    return None


EFFORT_SYSTEM = "You judge how hard dinners are for a busy home cook. Reply with ONLY a JSON object."


def effort_prompt(names: list[str]) -> str:
    return ("Rate how much effort each home-cooked meal is for a family cook. easy = about 30 minutes or less, few steps, "
            "mostly heating or assembling (tacos, grilled cheese, pasta with jar sauce, hot dogs). medium = 30 to 60 minutes "
            "or several steps. hard = long cook time, many steps or lots of dishes (lasagna, roasts, anything from scratch).\n\nMEALS:\n"
            + "\n".join(f"- {n}" for n in names) + '\n\nReply as {"meals":[{"name":"exact name from the list","effort":"easy|medium|hard"}]}')


def draft_effort(conn, settings: Settings, runner=None, environ=None) -> int:
    """AI first guess at effort for meals that don't have one (the family corrects them in the app)."""
    meals = [m for m in core.list_family_meals(conn) if m["kind"] in COOKED_KINDS + ("dessert",) and not m["effort"]]
    if not meals:
        return 0
    with tempfile.TemporaryDirectory(prefix="meals-effort-") as d:
        reply = run_claude(settings, effort_prompt([m["name"] for m in meals]), cwd=d, model=settings.dinner_model, tools="",
                           system_prompt=EFFORT_SYSTEM, max_turns=2, effort="low", timeout=180, runner=runner, environ=environ)
    by_name = {m["name"].lower(): m for m in meals}
    n = 0
    for item in extract_json(reply.text).get("meals", []):
        m = by_name.get(str(item.get("name", "")).strip().lower()) if isinstance(item, dict) else None
        if m and item.get("effort") in core.EFFORTS:
            core.set_effort(conn, m["id"], item["effort"])
            n += 1
    return n


def day_view(conn, day: str) -> dict:
    row = _row(conn, day)
    have, missing, swaps = needs(conn, row)
    meal = core.get_family_meal(conn, row["meal_id"]) if row and row["meal_id"] else None
    used = [dict(r) for r in conn.execute(
        "SELECT u.ingredient, u.qty_before, u.qty_after, u.unit, u.was_location, i.name, i.location FROM plan_use u JOIN items i ON i.id=u.item_id WHERE u.day=? ORDER BY u.id", (day,))]
    made = bool(row and row.get("used_at"))
    rated = conn.execute("SELECT rating FROM meal_ratings WHERE meal_id=? AND day=?", (row["meal_id"], day)).fetchone() if row and row["meal_id"] else None
    return {"day": day, "weekday": label(day), "plan": row, "have": have, "missing": missing, "swaps": swaps,
            "ingredients": main_ingredients(meal), "made": made, "used": used,
            "effort": meal["effort"] if meal else None, "rating": rated["rating"] if rated else None}


def set_note(conn, day: str, note: str | None) -> dict:
    """Change only the note on a planned day (the meal and anything already taken out of the pantry stay)."""
    day = _day(day)
    if conn.execute("UPDATE plan_days SET note=?, updated_at=? WHERE day=?", (core._note(note), core.now(), day)).rowcount == 0:
        raise core.PantryError("nothing planned that day")
    return day_view(conn, day)


def week(conn, days: list[str]) -> dict:
    out = [day_view(conn, _day(d)) for d in days]
    # The pantry knows what we have, not how much: flag ingredients that two planned days both count on.
    uses: dict[str, list[str]] = {}
    for d in out:
        for i in d["have"]:
            uses.setdefault(core.normalize_key(i), []).append(d["weekday"])
    names = {core.normalize_key(i): i for d in out for i in d["have"]}
    warnings = [f"{names[k]}: planned {', '.join(v)}. Check there's enough." for k, v in uses.items() if len(v) > 1]
    titles: dict[str, list[str]] = {}
    for d in out:
        if d["plan"] and d["plan"]["kind"] != "takeout":
            titles.setdefault(d["plan"]["title"].lower(), []).append(d["weekday"])
    warnings += [f"{next(d['plan']['title'] for d in out if d['plan'] and d['plan']['title'].lower() == k)} is planned twice "
                 f"({', '.join(v)}). Change one so it isn't repeated." for k, v in titles.items() if len(v) > 1]
    return {"days": out, "warnings": warnings, "fixed": fixed_days(conn), "to_rate": to_rate(conn)}


# ------------------------------------------------------------ planning

def candidates(conn) -> list[dict]:
    """Meals the planner may pick, with how much of each the pantry already covers."""
    out = []
    for m in core.list_family_meals(conn):
        if m["kind"] not in COOKED_KINDS:
            continue
        ing = main_ingredients(m)
        have = [i for i in ing if core.covered(conn, i)]
        out.append({"id": m["id"], "name": m["name"], "kind": m["kind"], "ingredients": ing, "have": have,
                    "likes": m["likes"], "effort": m["effort"],
                    "missing": [i for i in ing if i not in have], "coverage": len(have) / len(ing) if ing else 0.0})
    return out


LIKED = 4.0        # a meal averaging this or more is a family favourite: it comes up more often
DISLIKED = 2.0     # at or below this (once rated) it only comes up when nothing else fits


def _taste(c: dict) -> float:
    """How much to lean toward a meal when picking: +0.6 for favourites, -0.6 for ones the family doesn't like."""
    likes = c.get("likes")
    if likes is None:
        return 0.0
    return 0.6 if likes >= LIKED else (-0.6 if likes <= DISLIKED else 0.0)


def _fixed_pick(conn, options: list[str]) -> str:
    """Rotate the takeout places: the one ordered (or planned) longest ago comes next."""
    last = {}
    for o in options:
        r1 = conn.execute("SELECT MAX(cooked_at) FROM meals_cooked WHERE name=? COLLATE NOCASE", (o,)).fetchone()[0] or ""
        r2 = conn.execute("SELECT MAX(day) FROM plan_days WHERE title=? COLLATE NOCASE", (o,)).fetchone()[0] or ""
        last[o] = max(r1, r2)
    return min(options, key=lambda o: (last[o], options.index(o)))


def build_prompt(conn, todo: list[str], keep: dict[str, str], cands: list[dict]) -> str:
    recent = core.recent_cooked(conn, 14)
    rules = list_rules(conn)
    lines = [
        "Plan family dinners. Pick ONLY from the MEALS list, using the exact name.",
        "",
        "DAYS TO PLAN: " + "; ".join(f"{d} ({date.fromisoformat(d).strftime('%A')})" for d in todo),
        "ALREADY PLANNED THIS WEEK (don't repeat): " + ("; ".join(f"{label(d)}: {t}" for d, t in sorted(keep.items())) or "nothing"),
        "COOKED RECENTLY (avoid, except family favorites after 7 days): " + ("; ".join(f"{r['name']} ({r['cooked_at'][:10]})" for r in recent) or "nothing logged"),
        "",
        "MEALS (have = main ingredients already in the pantry):",
    ]
    for c in cands:
        ing = f"have {len(c['have'])}/{len(c['ingredients'])}" + (f", missing: {', '.join(c['missing'])}" if c["missing"] else "") \
            if c["ingredients"] else "ingredients unknown"
        tags = [t for t in ((c["effort"] + " to make") if c.get("effort") else None,
                            f"family rating {c['likes']:g}/5" if c.get("likes") is not None else None,
                            "FAMILY FAVORITE" if c.get("likes") is not None and c["likes"] >= LIKED else None) if t]
        lines.append(f"- {c['name']}{' (breakfast for dinner)' if c['kind'] == 'breakfast_dinner' else ''}: {ing}"
                     + (f" [{', '.join(tags)}]" if tags else ""))
    if rules:
        lines += ["", "FAMILY NOTES (already handled; just don't stack these meals back to back):"]
        lines += [f"- {r['person']} doesn't eat {r['keyword']}{' (homemade)' if r['home_only'] else ''}"
                  + (f"; has {r['swap_text']} instead" if r["swap_text"] else "") for r in rules]
    lines += [
        "",
        "Rules: strongly prefer meals the pantry mostly covers. No meal twice in the week, ever. FAMILY FAVORITES (rated 4 or "
        "5) should come up more often than other meals: pick them whenever they fit, and they may return after a week even if "
        "cooked recently. Avoid meals rated 2 or below. Vary it (not pasta every night; mix chicken, beef, pasta, soup). "
        "Breakfast for dinner at most once a week. Keep weeknights simple (easy or medium effort); save hard meals for the weekend.",
        'Reply with ONLY JSON: {"days":[{"date":"YYYY-MM-DD","meal":"exact name","why":"under 12 words"}]}',
    ]
    return "\n".join(lines)


def fallback_picks(todo: list[str], keep: dict[str, str], cands: list[dict], recent: set[str], rng=random,
                   recent_week: set[str] | None = None) -> dict[str, dict]:
    """No AI: pantry coverage plus how much the family likes it, no repeats in the week, skipping recent meals when possible.
    Favourites (4+ stars) may come back after a week; meals the family doesn't like are picked last."""
    used = {t.lower() for t in keep.values()}
    recent_week = recent if recent_week is None else recent_week
    pool = sorted(cands, key=lambda c: (-(c["coverage"] + _taste(c)), rng.random()))
    picks = {}
    for d in todo:
        def lately(c):
            return c["name"].lower() in (recent_week if _taste(c) > 0 else recent)
        choice = next((c for c in pool if c["name"].lower() not in used and not lately(c)), None) \
            or next((c for c in pool if c["name"].lower() not in used), None)
        if choice is None:
            break
        used.add(choice["name"].lower())
        picks[d] = {"meal": choice["name"], "why": "A family favorite." if _taste(choice) > 0
                    else "Uses what's in the pantry." if choice["coverage"] >= .5 else "A change of pace."}
    return picks


def generate(conn, days: list[str], todo: list[str], planner=None) -> dict:
    """(Re)plan the days in `todo` (all within the week `days`). Fixed nights (Friday pizza) are filled without the AI.
    Returns the week plus a note when the AI couldn't help and plain code picked instead."""
    days = [_day(d) for d in days]
    todo = [_day(d) for d in todo]
    fixed = fixed_days(conn)
    keep = {d: r["title"] for d in days if d not in todo and (r := _row(conn, d))}
    ai_days = []
    for d in todo:
        f = fixed.get(str(date.fromisoformat(d).weekday()))
        if f:
            title = _fixed_pick(conn, f["options"]) if f.get("options") else f["title"]
            set_day(conn, d, title=title, kind=f.get("kind", "takeout"), why=f["title"])
            keep[d] = title
        else:
            ai_days.append(d)
    note = None
    if ai_days:
        cands = candidates(conn)
        by_name = {c["name"].lower(): c for c in cands}
        picks: dict[str, dict] = {}
        if planner is not None:
            try:
                raw = planner.ask(build_prompt(conn, ai_days, keep, cands))
                used = {t.lower() for t in keep.values()}
                for p in raw if isinstance(raw, list) else []:
                    if not isinstance(p, dict):
                        continue
                    d, name = str(p.get("date", "")), str(p.get("meal", "")).strip().lower()
                    if d in ai_days and d not in picks and name in by_name and name not in used:
                        picks[d] = {"meal": by_name[name]["name"], "why": str(p.get("why") or "")[:200]}
                        used.add(name)
            except Exception as exc:                          # the plan still gets made
                note = f"The AI couldn't help just now ({str(exc)[:80]}), so these are picked from the pantry."
        left = [d for d in ai_days if d not in picks]
        if left:
            recent = {r["name"].lower() for r in core.recent_cooked(conn, 14)}
            recent_week = {r["name"].lower() for r in core.recent_cooked(conn, 7)}
            picks.update(fallback_picks(left, {**keep, **{d: p["meal"] for d, p in picks.items()}}, cands, recent, recent_week=recent_week))
        for d in ai_days:
            if d in picks:
                set_day(conn, d, meal_id=by_name[picks[d]["meal"].lower()]["id"], why=picks[d]["why"])
    return {**week(conn, days), "note": note}


# ------------------------------------------------------------------ AI

PLAN_SYSTEM = "You plan a family's dinners from their own meal list. Calm and practical. Reply with ONLY a JSON object."
ING_SYSTEM = ("You list the MAIN ingredients a home cook buys for a meal (an American family). Reply with ONLY a JSON object.")


class ClaudePlanner:
    def __init__(self, settings: Settings, runner=None, environ=None):
        self.settings, self.runner, self.environ = settings, runner, environ

    def ask(self, prompt: str) -> list:
        s = self.settings
        with tempfile.TemporaryDirectory(prefix="meals-plan-") as d:
            reply = run_claude(s, prompt, cwd=d, model=s.dinner_model, tools="", system_prompt=PLAN_SYSTEM, max_turns=2,
                               effort="low", timeout=max(s.dinner_timeout, 90), runner=self.runner, environ=self.environ)
        return extract_json(reply.text).get("days", [])


def ingredients_prompt(names: list[str]) -> str:
    return ("For each meal, list its main ingredients: the things you'd buy at the store. Use plain generic names "
            "('ground beef', 'taco shells', 'shredded mozzarella', 'pasta sauce'). Leave out spices, salt, pepper, oil, "
            "flour, sugar, butter and water. At most 8 per meal.\n\nMEALS:\n" + "\n".join(f"- {n}" for n in names) +
            '\n\nReply as {"meals":[{"name":"exact name from the list","ingredients":["..."]}]}')


def draft_ingredients(conn, settings: Settings, runner=None, environ=None, only_missing: bool = True) -> int:
    """AI first draft of each meal's main ingredients (the family fixes them in the app). Returns meals filled."""
    meals = [m for m in core.list_family_meals(conn) if m["kind"] in COOKED_KINDS + ("dessert",)
             and (not only_missing or not m["ingredients"])]
    if not meals:
        return 0
    with tempfile.TemporaryDirectory(prefix="meals-ing-") as d:
        reply = run_claude(settings, ingredients_prompt([m["name"] for m in meals]), cwd=d, model=settings.dinner_model,
                           tools="", system_prompt=ING_SYSTEM, max_turns=2, effort="low", timeout=180,
                           runner=runner, environ=environ)
    by_name = {m["name"].lower(): m for m in meals}
    n = 0
    for item in extract_json(reply.text).get("meals", []):
        m = by_name.get(str(item.get("name", "")).strip().lower()) if isinstance(item, dict) else None
        ing = core.clean_ingredients(item.get("ingredients")) if m else []
        if m and ing:
            core.update_family_meal(conn, m["id"], ingredients=ing)
            n += 1
    _resync_all(conn)
    return n


def make_planner(settings: Settings):
    """None = plain-code picks (fake mode, or no Claude token yet)."""
    import os
    from pathlib import Path
    if settings.vision_backend == "fake" or not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or not Path(settings.claude_bin).exists():
        return None
    return ClaudePlanner(settings)


def seed_family(conn) -> None:
    """The family and the rules Sean described (2026-10-23). Safe to run again."""
    for p in ("Sean", "Elizabeth", "Brody", "Emma", "Keegan"):
        add_person(conn, p)
    core.add_family_meal(conn, name="Ledo's", kind="takeout")
    add_rule(conn, person="Brody", keyword="burger", swap_text="Hot dog on a bun", swap_items=["hot dogs", "hot dog buns"])
    add_rule(conn, person="Emma", keyword="pizza", home_only=True, swap_text="Ramen or chicken nuggets, with grapes, blueberries or strawberries",
             swap_items=["ramen noodles", "chicken nuggets", "fruit (grapes, blueberries or strawberries)"])
    for kid in ("Brody", "Emma"):
        add_rule(conn, person=kid, keyword="chili")          # no swap yet: the plan flags it


def main(argv: list[str]) -> int:
    s = Settings()
    conn = db.connect(s.db_path)
    if argv[1:2] == ["draft-ingredients"]:
        print("filled", draft_ingredients(conn, s), "meals")
        return 0
    if argv[1:2] == ["seed-family"]:
        seed_family(conn)
        print(json.dumps({"people": [p["name"] for p in list_people(conn)], "rules": len(list_rules(conn))}))
        return 0
    print("usage: python -m app.plan draft-ingredients | seed-family")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

"""Weekly meal plan: who eats what, which meals the pantry already covers, and what has to go on the shopping list.

Plain code does the bookkeeping (pantry coverage, family rules, list lines, undo when a day changes); the AI only
picks meals from the family's own list. A day can always be set or cleared by hand.

    python -m app.plan draft-ingredients     # AI drafts main ingredients for meals that have none yet
"""
from __future__ import annotations

import json
import random
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import core, db, units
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


# ------------------------------------------- pantry tracking on or off ("what we probably have")

# The family stopped keeping a pantry list (2026-10-26): the plan works from the recipes, a short list of things always
# on hand, what was bought lately and what to use up. The pantry code stays; `python -m app.plan pantry on` brings it back.
PANTRY_DEFAULT = False
BOUGHT_DAYS = 6                                      # something bought in the last 6 days probably hasn't been used up
COMMON_SIDES = ("Salad", "Green beans", "Corn", "Broccoli", "Peas", "Carrots", "Mashed potatoes", "Baked potatoes",
                "French fries", "Tater tots", "Rice", "Mac and cheese", "Garlic bread", "Dinner rolls", "Applesauce", "Fruit")


def tracking(conn) -> bool:
    """Is the family keeping a pantry list? Off: nothing is taken out of a pantry and the Pantry and Add screens hide."""
    return bool(get_setting(conn, "pantry_tracking", PANTRY_DEFAULT))


def on_hand(conn) -> list[str]:
    """Things the family always keeps (rice, eggs, butter): never on "What we need" as something to buy."""
    v = get_setting(conn, "on_hand", [])
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def add_on_hand(conn, name: str) -> list[str]:
    name = core._clean_name(name)[:60]
    cur = on_hand(conn)
    if core.normalize_key(name) not in {core.normalize_key(x) for x in cur}:
        set_setting(conn, "on_hand", cur + [name])
    return on_hand(conn)


def remove_on_hand(conn, name: str) -> list[str]:
    set_setting(conn, "on_hand", [x for x in on_hand(conn) if core.normalize_key(x) != core.normalize_key(name)])
    return on_hand(conn)


def use_up(conn) -> list[dict]:
    """'We have extra ground beef, use it this week': [{name, until}], dropped after a week."""
    today = core.local_today()
    v = get_setting(conn, "use_up", [])
    return [x for x in v if isinstance(x, dict) and x.get("name") and str(x.get("until", "")) >= today] if isinstance(v, list) else []


def add_use_up(conn, name: str) -> list[dict]:
    name = core._clean_name(name)[:60]
    until = (date.fromisoformat(core.local_today()) + timedelta(days=7)).isoformat()
    cur = [x for x in use_up(conn) if core.normalize_key(x["name"]) != core.normalize_key(name)]
    set_setting(conn, "use_up", cur + [{"name": name, "until": until}])
    return use_up(conn)


def remove_use_up(conn, name: str) -> list[dict]:
    set_setting(conn, "use_up", [x for x in use_up(conn) if core.normalize_key(x["name"]) != core.normalize_key(name)])
    return use_up(conn)


def _local_day(ts: str) -> str:
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(HOME_TZ).date().isoformat()


def bought_lately(conn) -> list[dict]:
    """Shopping-list lines ticked off in the last few days, newest first, minus anything a dinner made since then
    used (bought Saturday for Monday's tacos: gone once the tacos are made). [{name, day, got_at}]"""
    cutoff = (datetime.now(HOME_TZ) - timedelta(days=BOUGHT_DAYS)).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute("SELECT name, got_at FROM shopping_items WHERE status IN ('got','bought') AND got_at>=? ORDER BY got_at DESC",
                        (cutoff,)).fetchall()
    if not rows:
        return []
    made = conn.execute("SELECT cooked_at, meal_id FROM meals_cooked WHERE undone_at IS NULL AND meal_id IS NOT NULL AND cooked_at>=?",
                        (rows[-1]["got_at"],)).fetchall()
    used = [(r["cooked_at"], (core.get_family_meal(conn, r["meal_id"]) or {}).get("ingredients", [])) for r in made]
    out, seen = [], set()
    for r in rows:
        k = core.normalize_key(r["name"])
        if k in seen:
            continue
        seen.add(k)
        if any(at > r["got_at"] and any(core.ingredient_matches(line, r["name"]) for line in lines) for at, lines in used):
            continue
        out.append({"name": r["name"], "day": _local_day(r["got_at"]), "got_at": r["got_at"]})
    return out


def probably_have(conn, ingredient: str, *, _cache: dict | None = None) -> dict | None:
    """Why we probably have this: {"why": "pantry"} (tracking on and the pantry covers it), "always" (always on hand),
    "use_up" or "bought" (with its day). None: probably need to buy it."""
    if tracking(conn):
        return {"why": "pantry"} if core.covered(conn, ingredient) else None
    c = _cache if _cache is not None else {}
    if "on_hand" not in c:
        c.update(on_hand=on_hand(conn), use_up=use_up(conn), bought=bought_lately(conn))
    if any(core.ingredient_matches(ingredient, n) for n in c["on_hand"]):
        return {"why": "always"}
    if any(core.ingredient_matches(ingredient, u["name"]) for u in c["use_up"]):
        return {"why": "use_up"}
    b = next((b for b in c["bought"] if core.ingredient_matches(ingredient, b["name"])), None)
    return {"why": "bought", "day": b["day"]} if b else None


def _have(conn, ingredient: str, cache: dict | None = None) -> bool:
    return probably_have(conn, ingredient, _cache=cache) is not None


def fixed_days(conn) -> dict:
    return get_setting(conn, "plan_fixed", DEFAULT_FIXED)


def set_fixed_day(conn, weekday: int, title: str, options=(), kind: str = "takeout") -> dict:
    """A fixed night ("Pizza Friday!"): planned without the AI and without the planning rules. With options (a few takeout
    places) they take turns; with none the night is just the title."""
    title = " ".join((title or "").split())[:60]
    if not title or not isinstance(weekday, int) or not 0 <= weekday <= 6:
        raise core.PantryError("say which day and what it is")
    opts = [o for o in dict.fromkeys(" ".join(str(x).split())[:40] for x in options or ()) if o][:8]
    fixed = dict(fixed_days(conn))
    fixed[str(weekday)] = {"title": title, "kind": "takeout" if kind == "takeout" else "meal", "options": opts}
    set_setting(conn, "plan_fixed", fixed)
    return fixed[str(weekday)]


def add_request(conn, text: str, author: str | None = None) -> dict:
    """Something the family asked Ollie for that the app can't do yet: kept for whoever builds the app (open until done)."""
    text = " ".join((text or "").split())[:400]
    if not text:
        raise core.PantryError("say what you'd like")
    reqs = get_setting(conn, "feature_requests", [])
    r = {"id": max((x["id"] for x in reqs), default=0) + 1, "text": text, "author": (author or "")[:40] or None,
         "created_at": core.now(), "done": False}
    set_setting(conn, "feature_requests", reqs + [r])
    return r


def list_requests(conn, open_only: bool = True) -> list[dict]:
    return [r for r in get_setting(conn, "feature_requests", []) if not (open_only and r.get("done"))]


def clear_fixed_day(conn, weekday: int) -> bool:
    fixed = dict(fixed_days(conn))
    gone = fixed.pop(str(weekday), None) is not None
    set_setting(conn, "plan_fixed", fixed)
    return gone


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


# ------------------------------------------------- planning rules ("Sundays: 4 or 5 stars, hard to make")
# Told to Ollie in the chat and kept in app_settings. `text` is what the family said; the AI planner always reads it.
# The fields beside it are what plain code can check, so a pick that breaks them is replaced (and a rule with none of
# them is left to the AI). days: 0=Monday..6=Sunday, empty means every night.
STYLE_NAMES = ("Italian", "Mexican", "Asian", "Cajun", "Burgers & sandwiches", "Soup & chili", "Breakfast")


def _words(v, n=6) -> list[str]:
    return [w for w in dict.fromkeys(" ".join(str(x).lower().split())[:30] for x in (v or []) if isinstance(x, str)) if w][:n]


def list_plan_rules(conn) -> list[dict]:
    return get_setting(conn, "plan_rules", [])


def add_plan_rule(conn, *, text: str, days=(), min_stars: int | None = None, effort=(), kinds=(), not_kinds=(),
                  words=(), not_words=(), months=()) -> dict:
    text = " ".join((text or "").split())[:160]
    if not text:
        raise core.PantryError("say what the rule is")
    rules = list_plan_rules(conn)
    same = next((x for x in rules if x["text"].lower() == text.lower()), None)       # saying it twice doesn't add it twice
    if same:
        return same
    r = {"id": max((x["id"] for x in rules), default=0) + 1, "text": text,
         "days": sorted({d for d in days or () if isinstance(d, int) and 0 <= d <= 6}),
         "min_stars": min_stars if isinstance(min_stars, int) and 1 <= min_stars <= 5 else None,
         "effort": [e for e in core.EFFORTS if e in (effort or ())],
         "kinds": [k for k in STYLE_NAMES if k in (kinds or ())], "not_kinds": [k for k in STYLE_NAMES if k in (not_kinds or ())],
         "words": _words(words), "not_words": _words(not_words),
         "months": sorted({m for m in months or () if isinstance(m, int) and not isinstance(m, bool) and 1 <= m <= 12}),
         "created_at": core.now()}
    set_setting(conn, "plan_rules", rules + [r])
    return r


def remove_plan_rule(conn, rule_id: int) -> bool:
    rules = list_plan_rules(conn)
    keep = [r for r in rules if r["id"] != rule_id]
    set_setting(conn, "plan_rules", keep)
    return len(keep) < len(rules)


def checked(r: dict) -> bool:
    """Does plain code hold the plan to this rule, or only the AI?"""
    return any(r.get(k) for k in ("min_stars", "effort", "kinds", "not_kinds", "words", "not_words"))


def applies(r: dict, day: str) -> bool:
    """Is rule `r` in force on `day`? (Its weekdays and months, when it names any; empty = always.)"""
    d = date.fromisoformat(day)
    return (not r.get("days") or d.weekday() in r["days"]) and (not r.get("months") or d.month in r["months"])


def rule_allows(r: dict, c: dict, day: str) -> bool:
    """Can meal `c` (a candidate: name, likes, effort, style) go on `day` under rule `r`?"""
    if not applies(r, day):
        return True
    name = c["name"].lower()
    return ((not r["min_stars"] or (c.get("likes") is not None and c["likes"] >= r["min_stars"]))
            and (not r["effort"] or c.get("effort") in r["effort"])
            and (not r["kinds"] or c.get("style") in r["kinds"])
            and c.get("style") not in r["not_kinds"]
            and (not r["words"] or any(w in name for w in r["words"]))
            and not any(w in name for w in r["not_words"]))


def follows_rules(rules: list[dict], c: dict, day: str) -> bool:
    return all(rule_allows(r, c, day) for r in rules)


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
    sides = [] if row["kind"] == "takeout" else _sides(row)
    wanted = ([] if row["kind"] == "takeout" else main_ingredients(meal)) + [i for s in swaps for i in s["swap_items"]] \
        + [i for s in sides if not s.get("have") for i in side_ingredients(conn, s["name"])]
    known = [s["name"] for s in sides if s.get("have")]              # "we have it" (not tracked in the pantry)
    if row.get("used_at"):                           # already cooked: nothing left to buy for it
        return wanted + known, [], swaps
    have, missing, seen, cache = [], [], set(), {}
    for i in known:
        seen.add(core.normalize_key(i)); have.append(i)
    for i in wanted:
        k = core.normalize_key(i)
        if not k or k in seen:
            continue
        seen.add(k)
        (have if _have(conn, i, cache) else missing).append(i)
    return have, missing, swaps


# ------------------------------------------- learning from what the family turns down and swaps

PASS_DAYS = 30        # an idea turned down counts for a month
PASS_COST = 0.25      # how much each "Pick another" (up to three) pushes a meal down the list
PASSED_OFTEN = 2      # told to the AI as "turned down lately" from here


def pass_on(conn, meal_id: int) -> int:
    """Someone tapped "Pick another" on this idea. Returns how many times it has been turned down this month."""
    if core.get_family_meal(conn, meal_id) is None:
        raise core.PantryError("no such meal")
    conn.execute("INSERT INTO meal_passes(meal_id, at) VALUES(?,?)", (meal_id, core.now()))
    return passed_counts(conn).get(meal_id, 0)


def passed_counts(conn) -> dict[int, int]:
    cutoff = core.ago(PASS_DAYS * 86400)
    return {r[0]: r[1] for r in conn.execute("SELECT meal_id, COUNT(*) FROM meal_passes WHERE at>=? GROUP BY meal_id", (cutoff,))}


def forget_passes(conn, meal_id: int) -> None:
    conn.execute("DELETE FROM meal_passes WHERE meal_id=?", (meal_id,))


def list_day_swaps(conn, day: str, title: str | None = None) -> list[dict]:
    rows = [dict(r) for r in conn.execute("SELECT * FROM day_swaps WHERE day=? ORDER BY id", (day,))]
    return [r for r in rows if title is None or r["title"].lower() == title.lower()]


def add_day_swap(conn, day: str, person: str, instead: str) -> dict:
    """One person eats something else with this night's dinner (only that night). Saying it again replaces it."""
    day = _day(day)
    row = _row(conn, day)
    if row is None:
        raise core.PantryError("pick the meal first")
    who = next((p["name"] for p in list_people(conn) if p["name"].lower() == " ".join((person or "").split()).lower()), None)
    if who is None:
        raise core.PantryError("pick someone from the family")
    instead = " ".join((instead or "").split())[:120]
    if not instead:
        raise core.PantryError("say what they're having")
    conn.execute("DELETE FROM day_swaps WHERE day=? AND person=? COLLATE NOCASE", (day, who))
    conn.execute("INSERT INTO day_swaps(day,title,person,instead,created_at) VALUES(?,?,?,?,?)", (day, row["title"], who, instead, core.now()))
    return day_view(conn, day)


def remove_day_swap(conn, day: str, person: str) -> dict:
    day = _day(day)
    conn.execute("DELETE FROM day_swaps WHERE day=? AND person=? COLLATE NOCASE", (day, person))
    return day_view(conn, day)


def swap_key(person: str, title: str, instead: str) -> str:
    return "|".join(core.normalize_key(x) for x in (person, title, instead))


def swap_suggestions(conn) -> list[dict]:
    """Swaps the family keeps making: the same person has the same thing instead of the same dinner on two different
    days, and no rule covers it yet. [{key, person, meal, instead, times, keyword}], most often first."""
    seen: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM day_swaps ORDER BY id"):
        e = seen.setdefault(swap_key(r["person"], r["title"], r["instead"]),
                            {"person": r["person"], "meal": r["title"], "instead": r["instead"], "days": set()})
        e["days"].add(r["day"])
        e["instead"] = r["instead"]
    dismissed = set(get_setting(conn, "swap_dismissed", []))
    rules = list_rules(conn)
    out = []
    for key, e in seen.items():
        if len(e["days"]) < 2 or key in dismissed:
            continue
        if any(r["person"].lower() == e["person"].lower() and r["keyword"] in e["meal"].lower() for r in rules):
            continue                                     # a rule already covers it
        out.append({"key": key, "person": e["person"], "meal": e["meal"], "instead": e["instead"], "times": len(e["days"]),
                    "keyword": e["meal"].lower()[:40]})
    return sorted(out, key=lambda x: (-x["times"], x["meal"].lower()))


def dismiss_swap_suggestion(conn, key: str) -> None:
    dismissed = get_setting(conn, "swap_dismissed", [])
    if key not in dismissed:
        set_setting(conn, "swap_dismissed", dismissed + [key])


# ------------------------------------------------------------ sides

# What counts as a side, best first (vegetables, then starches and breads). Matched like recipe ingredients, so
# "corn" is the bag of corn but not corn tortillas, and "rice" is rice but not jambalaya mix.
SIDE_WORDS = ("broccoli", "green beans", "corn", "peas", "carrots", "edamame", "asparagus", "brussels sprouts", "zucchini",
              "squash", "salad", "coleslaw", "cream-style corn", "baked beans", "refried beans", "black beans", "potatoes",
              "mashed potatoes", "sweet potatoes", "french fries", "tater tots", "rice", "rice pilaf mix", "mac and cheese",
              "shells and cheese", "stuffing mix", "garlic bread", "dinner rolls", "rolls", "biscuits", "applesauce",
              "pasta salad kit")
FRUIT_WORDS = ("blueberries", "strawberries", "bananas", "apples", "grapes", "oranges", "pineapple", "melon", "fruit", "applesauce")
SIDE_FALLBACK = ("Salad", "Green beans", "Corn", "Broccoli", "Peas", "Carrots")   # nothing we have fits: these go on "What we need"


def _sides(row: dict | None) -> list[dict]:
    try:
        v = json.loads((row or {}).get("sides") or "[]")
    except ValueError:
        return []
    return [s for s in v if isinstance(s, dict) and s.get("name")] if isinstance(v, list) else []


def _save_sides(conn, day: str, sides: list[dict]) -> None:
    """'[]' means "decided: no side" (NULL means never decided, so a side is suggested)."""
    conn.execute("UPDATE plan_days SET sides=? WHERE day=?", (json.dumps(sides[:4]), day))


def _side_rank(name: str, words) -> int | None:
    return next((n for n, w in enumerate(words) if core.ingredient_matches(w, name)), None)


def _food_we_have(conn) -> list[str]:
    """Names of food we have or probably have: the pantry (tracking on), else always on hand, use up and bought lately."""
    if tracking(conn):
        return [i["name"] for i in core.list_items(conn, limit=2000)]
    return on_hand(conn) + [u["name"] for u in use_up(conn)] + [b["name"] for b in bought_lately(conn)]


def our_sides(conn) -> list[dict]:
    """The side dishes the family keeps in Our meals (kind 'side'), the ones picked most often first."""
    picks: dict[str, int] = {}
    for r in conn.execute("SELECT sides FROM plan_days WHERE sides IS NOT NULL AND sides != '[]'"):
        for sd in _sides(dict(r)):
            if not sd.get("auto"):
                k = core.normalize_key(sd["name"])
                picks[k] = picks.get(k, 0) + 1
    ours = [m for m in core.list_family_meals(conn) if m["kind"] == "side"]
    return sorted(ours, key=lambda m: (-picks.get(core.normalize_key(m["name"]), 0), m["name"].lower()))


def side_ingredients(conn, name: str) -> list[str]:
    """What a side needs from the store: its ingredients when it's one of our sides and has them, else just its name."""
    m = core.find_family_meal(conn, name)
    return (main_ingredients(m) or [name]) if m and m["kind"] == "side" else [name]


def side_options(conn) -> dict:
    """What the side picker offers: our sides first, then sides we have (or probably have), vegetables first, then
    (tracking off) the common sides. {"options": [...], "have": [...], "ours": [...]}"""
    ours = [m["name"] for m in our_sides(conn)]
    seen = {n.lower() for n in ours}
    out = {}
    for n in _food_we_have(conn):
        r = _side_rank(n, SIDE_WORDS + FRUIT_WORDS)
        if r is not None and n.lower() not in out and n.lower() not in seen:
            out[n.lower()] = (r, n)
    have = [n for _, n in sorted(out.values())]
    common = [] if tracking(conn) else [s for s in COMMON_SIDES if s.lower() not in out and s.lower() not in seen]
    return {"options": ours + have + common, "have": have, "ours": ours}


# Ollie learns which sides go with which dinner: a side picked by hand with the same meal LEARN_AFTER times (or one
# the family told Ollie about) is added by itself from then on. Until then a dinner gets no side, only ideas.
LEARN_AFTER = 2


def usual_sides_all(conn) -> dict[int, list[dict]]:
    """{meal_id: [{name, how: 'told'|'learned', times}]}, at most 3 a meal. Told ones come first; ones the family said
    aren't usual are never learned."""
    counts: dict[int, dict[str, tuple[str, set]]] = {}
    for r in conn.execute("SELECT meal_id, day, sides FROM plan_days WHERE meal_id IS NOT NULL AND sides IS NOT NULL AND sides != '[]'"):
        for sd in _sides(dict(r)):
            if not sd.get("auto"):
                e = counts.setdefault(r["meal_id"], {}).setdefault(core.normalize_key(sd["name"]), (sd["name"], set()))
                e[1].add(r["day"])
    told = get_setting(conn, "usual_sides", {})
    out = {}
    for mid in set(counts) | {int(k) for k in told}:
        cfg, seen = told.get(str(mid), {}), counts.get(mid, {})
        no = {core.normalize_key(n) for n in cfg.get("no", [])}
        res = [{"name": n, "how": "told", "times": len(seen.get(core.normalize_key(n), ("", set()))[1])} for n in cfg.get("yes", [])]
        skip = {core.normalize_key(x["name"]) for x in res} | no
        res += [{"name": n, "how": "learned", "times": len(ds)}
                for k, (n, ds) in sorted(seen.items(), key=lambda kv: -len(kv[1][1])) if len(ds) >= LEARN_AFTER and k not in skip]
        if res:
            out[mid] = res[:3]
    return out


def usual_sides(conn, meal_id: int | None) -> list[dict]:
    return usual_sides_all(conn).get(meal_id, []) if meal_id else []


def set_usual_side(conn, meal_id: int, name: str, usual: bool = True) -> list[dict]:
    """The family says a side always goes with this meal (usual=True), or that it doesn't (False: never learned)."""
    if core.get_family_meal(conn, meal_id) is None:
        raise core.PantryError("no such meal")
    name = core._clean_name(name)[:60]
    if not name:
        raise core.PantryError("say which side")
    told = get_setting(conn, "usual_sides", {})
    cfg = told.setdefault(str(meal_id), {"yes": [], "no": []})
    k = core.normalize_key(name)
    for key in ("yes", "no"):
        cfg[key] = [n for n in cfg.get(key, []) if core.normalize_key(n) != k]
    cfg["yes" if usual else "no"].append(name)
    set_setting(conn, "usual_sides", told)
    if usual and core.find_family_meal(conn, name) is None:                 # a side typed in by hand is kept, so it can be picked next time
        core.add_family_meal(conn, name=name, kind="side")
    return usual_sides(conn, meal_id)


def suggest_sides(conn, day: str) -> list[dict]:
    """The sides a planned dinner gets by itself: its usual ones, once Ollie knows them. None before that."""
    row = _row(conn, day)
    if row is None or row["kind"] != "meal":
        return []
    return [{"name": u["name"], "auto": True, "usual": True} for u in usual_sides(conn, row["meal_id"])]


def side_ideas(conn, day: str, limit: int = 6) -> list[str]:
    """One-tap ideas under Sides: our sides, then what we (probably) have that fits, then the plain ones. Not what the
    meal already has, not what's on the day, and nearby nights' sides go last."""
    row = _row(conn, day)
    if row is None or row["kind"] != "meal":
        return []
    meal = core.get_family_meal(conn, row["meal_id"]) if row["meal_id"] else None
    breakfast = bool(meal and meal["kind"] == "breakfast_dinner")
    lines = (meal or {}).get("ingredients", [])
    on_day = {core.normalize_key(s["name"]) for s in _sides(row)}
    d0 = date.fromisoformat(day)
    nearby = {core.normalize_key(s["name"]) for r in conn.execute("SELECT * FROM plan_days WHERE day!=? AND day BETWEEN ? AND ?",
              (day, (d0 - timedelta(days=3)).isoformat(), (d0 + timedelta(days=3)).isoformat())) for s in _sides(dict(r))}
    words = FRUIT_WORDS if breakfast else SIDE_WORDS
    have = sorted((r, n) for n in _food_we_have(conn) if (r := _side_rank(n, words)) is not None)
    pool = [m["name"] for m in our_sides(conn)] + [n for _, n in have] + ([] if breakfast else list(SIDE_FALLBACK))
    out, seen = [], set(on_day)
    for n in pool:
        k = core.normalize_key(n)
        if k in seen or any(core.ingredient_matches(l, n) for l in lines):
            continue
        seen.add(k)
        out.append(n)
    return sorted(out, key=lambda n: core.normalize_key(n) in nearby)[:limit]


def suggest_side(conn, day: str, exclude: set[str] | None = None) -> dict | None:
    """One side for a planned dinner: from the pantry when something fits (not something the meal already has, not
    what nearby nights already have), else a plain one to buy. Breakfast for dinner gets fruit or nothing."""
    row = _row(conn, day)
    if row is None or row["kind"] != "meal":
        return None
    meal = core.get_family_meal(conn, row["meal_id"]) if row["meal_id"] else None
    breakfast = bool(meal and meal["kind"] == "breakfast_dinner")
    words = FRUIT_WORDS if breakfast else SIDE_WORDS
    if not breakfast and not tracking(conn):           # rice and potatoes are always around: suggest a vegetable
        words = SIDE_WORDS[:SIDE_WORDS.index("baked beans")]
    lines = (meal or {}).get("ingredients", [])
    exclude = {x.lower() for x in (exclude or set())}
    d0 = date.fromisoformat(day)
    nearby = {s["name"].lower() for r in conn.execute("SELECT * FROM plan_days WHERE day!=? AND day BETWEEN ? AND ?",
                                                      (day, (d0 - timedelta(days=3)).isoformat(), (d0 + timedelta(days=3)).isoformat()))
              for s in _sides(dict(r))}
    cands = []
    for n in _food_we_have(conn):
        r = _side_rank(n, words)
        if r is None or n.lower() in exclude or any(core.ingredient_matches(l, n) for l in lines):
            continue
        cands.append((n.lower() in nearby, r, n))
    if cands:
        return {"name": min(cands)[2], "auto": True}
    if breakfast:
        return None
    ok = [n for n in SIDE_FALLBACK if n.lower() not in exclude and not any(core.ingredient_matches(l, n) for l in lines)]
    pick = next((n for n in ok if n.lower() not in nearby), ok[0] if ok else None)     # a repeat beats no side at all
    return {"name": pick, "auto": True} if pick else None


def add_side(conn, day: str, name: str, have: bool = False, save: bool = False) -> dict:
    """A side picked or typed for a day. have=True: "we have it" even though the pantry doesn't show it. save=True:
    also keep it in our sides. Picking one by hand is how Ollie learns the usual sides."""
    day = _day(day)
    row = _row(conn, day)
    if row is None:
        raise core.PantryError("pick the meal first")
    name = core._clean_name(name)[:60]
    if save and name and not core.find_family_meal(conn, name):
        core.add_family_meal(conn, name=name, kind="side")
    sides = [s for s in _sides(row) if core.normalize_key(s["name"]) != core.normalize_key(name)]
    sides.append({"name": name, "have": True if have else None, "auto": False})
    _save_sides(conn, day, sides)
    return day_view(conn, day)


def remove_side(conn, day: str, name: str) -> dict:
    day = _day(day)
    row = _row(conn, day)
    if row is None:
        raise core.PantryError("nothing planned that day")
    _save_sides(conn, day, [s for s in _sides(row) if core.normalize_key(s["name"]) != core.normalize_key(name)])
    return day_view(conn, day)


def another_side(conn, day: str) -> dict:
    """Swap the suggested side for a different one (sides someone picked stay)."""
    day = _day(day)
    row = _row(conn, day)
    if row is None:
        raise core.PantryError("nothing planned that day")
    old = _sides(row)
    s = suggest_side(conn, day, exclude={x["name"] for x in old})
    kept = [x for x in old if not x.get("auto")]
    _save_sides(conn, day, kept + ([s] if s else []))
    return day_view(conn, day)


def sync_list(conn, day: str) -> None:
    """Planning doesn't write the shopping list any more: the family picks from "What we need" (the pantry is only a
    guess). Lines an earlier plan put there still follow their day: taken back once the day no longer needs them
    (only if nobody ticked them and no other day wants them)."""
    row = _row(conn, day)
    _, missing, _ = needs(conn, row)
    want = {core.normalize_key(core.split_amount(m)[1]) for m in missing}
    linked = {r[0]: r[1] for r in conn.execute(
        "SELECT s.id, s.key FROM plan_links l JOIN shopping_items s ON s.id=l.shop_id WHERE l.day=?", (day,))}
    for sid, key in linked.items():
        if key not in want:
            conn.execute("DELETE FROM plan_links WHERE day=? AND shop_id=?", (day, sid))
    for sid in linked:
        _relabel_or_drop(conn, sid)


def _total(amounts: list[units.Amount]) -> str | None:
    """The week's amounts of one ingredient added up: '2 lb' + '1 lb' -> '3 lb'; different units stay side by side
    ('1 lb + 1 package')."""
    sums: dict[str | None, float] = {}
    for a in amounts:
        if a.num is not None:
            sums[a.unit] = sums.get(a.unit, 0) + a.num
    parts = [units._fmt(n) if u is None else f"{units._fmt(n)} {units.plural(u, n)}" for u, n in sums.items()]
    return " + ".join(parts) or None


def what_we_need(conn, days: list[str]) -> list[dict]:
    """Every main ingredient the planned dinners in `days` call for, once each: the amounts added up, whether we
    probably have it (and why), which dinners want it, and whether it's already on the shopping list. Made and
    skipped days are left out. [{name, key, amount, missing, why, on_list, for}], the probably-missing ones first."""
    out: dict[str, dict] = {}
    cache: dict = {}
    for d in [_day(x) for x in days]:
        row = _row(conn, d)
        if row is None or row.get("used_at") or row.get("skipped_at"):
            continue
        have, missing, _ = needs(conn, row)
        for ing, miss in [(i, False) for i in have] + [(i, True) for i in missing]:
            a = units.parse(ing)
            name = a.rest if a.num is not None else ing          # the list says "spaghetti sauce", not "3 pounds"
            key = core.normalize_key(name)
            if not key:
                continue
            e = out.setdefault(key, {"name": name, "key": key, "missing": False, "amounts": [], "days": [], "why": None, "day": None})
            e["missing"] = e["missing"] or miss
            e["amounts"].append(a)
            if not miss and not e["why"]:
                p = probably_have(conn, ing, _cache=cache)
                e["why"], e["day"] = (p["why"], p.get("day")) if p else ("said", None)    # no reason: someone said "we have it"
            if (d, row["title"]) not in e["days"]:
                e["days"].append((d, row["title"]))
    listed = {r[0] for r in conn.execute("SELECT key FROM shopping_items WHERE status IN ('open','got')")}
    res = []
    for e in out.values():
        days_ = e.pop("days")
        e["amount"] = _total(e.pop("amounts"))
        e["for"] = f"for {label(days_[0][0])}: {days_[0][1]}" if len(days_) == 1 else "for " + ", ".join(label(x) for x, _ in days_)
        e["on_list"] = e["key"] in listed
        if e["missing"]:
            e["why"] = e["day"] = None
        res.append(e)
    return sorted(res, key=lambda e: (not e["missing"], e["name"].lower()))


def add_needed(conn, days: list[str], names: list[str]) -> int:
    """Put the ticked ingredients on the shopping list with the week's amount, labeled with the dinners they're for."""
    wanted = {core.normalize_key(n) for n in names}
    n = 0
    for e in what_we_need(conn, days):
        if e["key"] in wanted and not e["on_list"]:
            core.shop_add(conn, name=e["name"], qty_text=" · ".join(x for x in (e["amount"], e["for"]) if x), source="dinner")
            n += 1
    return n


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
    undo_usage(conn, day, skip=False)                  # a changed plan means whatever was taken out wasn't (or isn't) used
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
    before = _row(conn, day)
    conn.execute("INSERT INTO plan_days(day,meal_id,title,kind,note,why,updated_at) VALUES(?,?,?,?,?,?,?) "
                 "ON CONFLICT(day) DO UPDATE SET meal_id=excluded.meal_id, title=excluded.title, kind=excluded.kind, "
                 "note=excluded.note, why=excluded.why, updated_at=excluded.updated_at, skipped_at=NULL",
                 (day, meal["id"] if meal else None, title, kind, core._note(note), (why or None) and why[:200], core.now()))
    # Sides: a new meal drops the suggested sides (sides someone picked stay); a dinner nobody has decided on gets its
    # usual sides, once Ollie has learned them.
    changed = before is None or before["title"].lower() != title.lower()
    sides = _sides(before)
    if changed:
        sides = [s for s in sides if not s.get("auto")]
    if kind == "takeout":
        sides = []
    _save_sides(conn, day, sides)
    if kind == "meal" and not sides and (changed or before.get("sides") is None):
        _save_sides(conn, day, suggest_sides(conn, day))
    sync_list(conn, day)
    return day_view(conn, day)


def fill_sides(conn, days: list[str]) -> None:
    """Coming dinners never decided get their usual sides; a guessed side from before Ollie learned (2026-10-26: no
    side until it knows) is taken off."""
    for d in days:
        r = _row(conn, d)
        if not r or r["kind"] != "meal" or r.get("used_at") or d < core.local_today():
            continue
        old = _sides(r)
        kept = [x for x in old if not x.get("auto") or x.get("usual")]
        if r.get("sides") is None or len(kept) != len(old):
            _save_sides(conn, d, kept or suggest_sides(conn, d))


def clear_day(conn, day: str) -> bool:
    day = _day(day)
    undo_usage(conn, day)
    linked = [r[0] for r in conn.execute("SELECT shop_id FROM plan_links WHERE day=?", (day,))]
    ok = conn.execute("DELETE FROM plan_days WHERE day=?", (day,)).rowcount > 0     # links go with it (cascade)
    conn.execute("DELETE FROM day_swaps WHERE day=?", (day,))
    for sid in linked:
        _relabel_or_drop(conn, sid)
    return ok


def clear_days(conn, days: list[str]) -> list[str]:
    """"Clear the week": take the plan off every night still ahead. Nights already made, and days gone by, stay as they
    were (they are the meal history)."""
    today, out = core.local_today(), []
    for d in days:
        d = _day(d)
        r = _row(conn, d)
        if r and not r.get("used_at") and d >= today and clear_day(conn, d):
            out.append(d)
    return out


# ------------------------------------------------- cooking takes things out of the pantry

USE_AFTER_HOUR = 20                                # dinner is done by 8 PM: from then on a planned meal counts as made
HOME_TZ = ZoneInfo("America/New_York")


def take_ingredients(conn, cook_id: int, day: str, meal: dict | None) -> list[dict]:
    """Take what the recipe calls for out of the pantry: every line with an amount the pantry can measure ('3 pounds
    spaghetti sauce', '1 box spaghetti', '2 eggs'). Lines without an amount, or that the pantry can't measure, are
    left for the family to tick (the check-in) instead of guessed."""
    done = []
    for ing in (meal or {}).get("ingredients", []):
        need = units.parse(ing)
        if need.num is None:
            continue
        hits = [i for i in core.match_items(conn, [ing]) if i["qty_num"]]
        holds = [(i, units.amount_in(i, need)) for i in hits]
        if not holds or any(h is None for _, h in holds) or sum(h for _, h in holds) < need.num * 0.95:
            continue                               # can't measure it, or there isn't enough: leave the pantry alone
        left = need.num
        for item, h in sorted(holds, key=lambda t: t[0]["id"]):
            if left <= 1e-6 or not h:
                break
            after, used = units.take(item, units.Amount(left, need.unit, need.rest, need.size_num, need.size_unit))
            conn.execute("INSERT INTO plan_use(day,item_id,ingredient,qty_before,qty_after,unit,was_status,was_location,cook_id) "
                         "VALUES(?,?,?,?,?,?,?,?,?)",
                         (day, item["id"], ing, item["qty_num"], after, item["qty_unit"], item["status"], item["location"], cook_id))
            core.update_item(conn, item["id"], qty_num=after)
            if h - used <= max(0.02 * h, 1e-6):     # nothing left worth counting: it's used up
                core.bulk_update(conn, [item["id"]], action="used")
            elif item["location"] != "fridge" and core.goes_in_fridge_when_opened(conn, item):
                core.bulk_update(conn, [item["id"]], location="fridge", action="move")        # opened sauce lives in the fridge
            left -= used
            done.append({"item": item["name"], "ingredient": ing, "before": item["qty_num"], "after": after, "unit": item["qty_unit"]})
    return done


def cook_row(conn, cook_id: int) -> dict | None:
    r = conn.execute("SELECT * FROM meals_cooked WHERE id=?", (cook_id,)).fetchone()
    return dict(r) if r else None


def day_cook(conn, day: str) -> dict | None:
    """The made-dinner row for a planned day, if it was made."""
    r = conn.execute("SELECT * FROM meals_cooked WHERE day=? AND plan_day=1 AND undone_at IS NULL ORDER BY id DESC LIMIT 1",
                     (day,)).fetchone()
    return dict(r) if r else None


def mark_made(conn, day: str, *, by: str | None = None, auto: bool = False) -> dict:
    """The planned dinner was made (or ordered). The one path for the button, the chat and the 8 PM step: it logs the
    dinner, takes its amounts out of the pantry and takes its lines off the shopping list. Once per day."""
    day = _day(day)
    row = _row(conn, day)
    if row is None:
        raise core.PantryError("nothing planned that day")
    if row.get("used_at"):
        ev = day_cook(conn, day)
        return {"used": [], "cook_id": ev["id"] if ev else None}
    meal = core.get_family_meal(conn, row["meal_id"]) if row["meal_id"] else None
    ev = core.log_cooked(conn, row["title"], day=day, meal_id=row["meal_id"], plan_day=True, by=by, auto=auto)
    used = [] if row["kind"] == "takeout" or not tracking(conn) else take_ingredients(conn, ev["id"], day, meal)
    conn.execute("UPDATE plan_days SET used_at=?, skipped_at=NULL WHERE day=?", (core.now(), day))
    if row["meal_id"]:
        forget_passes(conn, row["meal_id"])        # they made it after all: it's not one they keep turning down
    sync_list(conn, day)                           # made: whatever the list still had for it isn't needed any more
    return {"used": used, "cook_id": ev["id"]}


def made_other(conn, *, meal_id: int | None = None, name: str | None = None, by: str | None = None,
               day: str | None = None) -> dict:
    """Something made that wasn't the planned dinner (Elizabeth's Sunday cookies). Its recipe comes out of the pantry
    the same way; the dinner plan is left alone."""
    meal = core.get_family_meal(conn, meal_id) if meal_id else (core.find_family_meal(conn, name) if name else None)
    if meal_id and meal is None:
        raise core.PantryError("no such meal")
    title = meal["name"] if meal else " ".join((name or "").split())
    if not title:
        raise core.PantryError("say what you made")
    day = _day(day) if day else core.local_today()
    ev = core.log_cooked(conn, title, day=day, meal_id=meal["id"] if meal else None, by=by)
    used = take_ingredients(conn, ev["id"], day, meal) if meal and meal["kind"] != "takeout" and tracking(conn) else []
    return {"used": used, "cook_id": ev["id"]}


def apply_usage(conn, day: str) -> list[dict]:
    """The planned home-cooked meal was made: mark_made, returning what came out of the pantry (takeout: nothing)."""
    row = _row(conn, _day(day))
    if row is None or row["kind"] == "takeout" or row.get("used_at"):
        return []
    return mark_made(conn, day)["used"]


def _put_back(conn, r) -> None:
    """Undo one pantry change: add back what was taken (so an amount edited since then isn't lost), un-use it, and move
    an opened jar back where it lived."""
    item = core.get_item(conn, r["item_id"])
    if item is None:
        return
    delta = (r["qty_before"] or 0) - (r["qty_after"] or 0)
    qty = item["qty_num"] + delta if item["qty_num"] is not None else r["qty_before"]
    status = r["was_status"] if item["status"] in ("used", "removed") and r["was_status"] == "active" else item["status"]
    loc = r["was_location"] if r["was_location"] and item["location"] == "fridge" else item["location"]
    conn.execute("UPDATE items SET qty_num=?, status=?, location=?, updated_at=? WHERE id=?",
                 (round(qty, 3) if qty is not None else None, status, loc, core.now(), r["item_id"]))


def undo_cook(conn, cook_id: int, *, skip: bool = True) -> int:
    """It wasn't made after all: put back everything it took out. A planned day goes back to not made; skip=True also
    tells the 8 PM step to leave that day alone."""
    ev = cook_row(conn, cook_id)
    if ev is None or ev["undone_at"]:
        return 0
    rows = conn.execute("SELECT * FROM plan_use WHERE cook_id=? ORDER BY id DESC", (cook_id,)).fetchall()
    for r in rows:
        _put_back(conn, r)
    conn.execute("DELETE FROM plan_use WHERE cook_id=?", (cook_id,))
    conn.execute("UPDATE meals_cooked SET undone_at=? WHERE id=?", (core.now(), cook_id))
    if ev["plan_day"] and ev["day"]:
        conn.execute("UPDATE plan_days SET used_at=NULL, skipped_at=? WHERE day=?", (core.now() if skip else None, ev["day"]))
        sync_list(conn, ev["day"])
    return len(rows)


def undo_usage(conn, day: str, *, skip: bool = True) -> int:
    """Put back what a made day took (the plan changed, or it wasn't made after all)."""
    day = _day(day)
    ev = day_cook(conn, day)
    n = undo_cook(conn, ev["id"], skip=skip) if ev else 0
    conn.execute("UPDATE plan_days SET used_at=NULL WHERE day=?", (day,))
    return n


def restore_use(conn, use_id: int) -> dict | None:
    """Put back one thing a made meal took (the noodles really did run out, the sauce didn't)."""
    r = conn.execute("SELECT * FROM plan_use WHERE id=?", (use_id,)).fetchone()
    if r is None:
        return None
    _put_back(conn, r)
    conn.execute("DELETE FROM plan_use WHERE id=?", (use_id,))
    return core.get_item(conn, r["item_id"])


def mark_ran_out(conn, cook_id: int, ids: list[int]) -> int:
    """Ticked in the check-in: these ran out making it. Kept with the meal so 'Put it all back' undoes them too."""
    ev = cook_row(conn, cook_id)
    if ev is None or ev["undone_at"]:
        raise core.PantryError("that meal isn't marked made")
    n = 0
    for iid in [int(i) for i in ids][:60]:
        item = core.get_item(conn, iid)
        if item is None or item["status"] != "active":
            continue
        conn.execute("INSERT INTO plan_use(day,item_id,ingredient,qty_before,qty_after,unit,was_status,was_location,cook_id) "
                     "VALUES(?,?,?,?,?,?,?,?,?)", (ev["day"] or core.local_today(), iid, "ran out", item["qty_num"], item["qty_num"],
                                                    item["qty_unit"], "active", None, cook_id))
        core.bulk_update(conn, [iid], action="used")
        n += 1
    return n


def mark_reviewed(conn, cook_id: int) -> None:
    conn.execute("UPDATE meals_cooked SET reviewed_at=? WHERE id=? AND reviewed_at IS NULL", (core.now(), cook_id))


def cook_view(conn, cook_id: int) -> dict | None:
    """Everything the after-dinner check-in shows: what came out of the pantry, what the recipe uses that wasn't taken
    (tick it if it ran out), recipe lines with no amount yet, and how it went."""
    ev = cook_row(conn, cook_id)
    if ev is None:
        return None
    meal = core.get_family_meal(conn, ev["meal_id"]) if ev["meal_id"] else None
    used = []
    for r in conn.execute("SELECT u.*, i.name, i.location, i.status, i.qty_unit AS now_unit, i.pkg_size, i.pkg_unit "
                          "FROM plan_use u JOIN items i ON i.id=u.item_id WHERE u.cook_id=? ORDER BY u.id", (cook_id,)):
        u = dict(r)
        shape = {"qty_unit": u["unit"], "pkg_size": u["pkg_size"], "pkg_unit": u["pkg_unit"]}
        u["before_text"] = units.describe({**shape, "qty_num": u["qty_before"]})
        u["after_text"] = "all gone" if u["status"] in ("used", "removed") else units.describe({**shape, "qty_num": u["qty_after"]})
        u["ran_out"] = u["ingredient"] == "ran out"
        used.append(u)
    taken = {u["item_id"] for u in used}
    cands, lines = [], []
    plan_row_ = _row(conn, ev["day"]) if ev["plan_day"] and ev["day"] else None
    for sd in _sides(plan_row_):
        for i in core.match_items(conn, [sd["name"]]):
            if i["id"] not in taken and i["id"] not in {c["id"] for c in cands}:
                cands.append({**i, "ingredient": sd["name"], "measured": core.measured(i)})
    for line in (meal or {}).get("ingredients", []):
        hits = [i for i in core.match_items(conn, [line]) if i["id"] not in taken]
        need = units.parse(line)
        for i in hits:
            if i["id"] not in {c["id"] for c in cands}:
                cands.append({**i, "ingredient": line, "measured": core.measured(i)})
        if hits and need.num is None and not is_staple(need.rest):
            lines.append({"line": line, "item": hits[0]["name"], "unit": units.canon(hits[0]["qty_unit"])})
    rating = conn.execute("SELECT rating FROM meal_ratings WHERE meal_id=? AND day=?", (ev["meal_id"], ev["day"])).fetchone() \
        if ev["meal_id"] else None
    plan_row = _row(conn, ev["day"]) if ev["plan_day"] and ev["day"] else None
    return {**ev, "auto": bool(ev["auto"]), "plan_day": bool(ev["plan_day"]), "used": used, "candidates": cands,
            "no_amount": lines, "kind": meal["kind"] if meal else ("takeout" if plan_row and plan_row["kind"] == "takeout" else "custom"),
            "effort": meal["effort"] if meal else None, "rating": rating[0] if rating else None,
            "note": plan_row["note"] if plan_row else None}


def to_review(conn, now_local: datetime | None = None) -> dict | None:
    """The latest dinner the 8 PM step marked made by itself that nobody has checked yet (last 3 days). Only while the
    pantry is tracked: otherwise there's nothing to check."""
    if not tracking(conn):
        return None
    today = (now_local or datetime.now(HOME_TZ)).date()
    r = conn.execute("SELECT * FROM meals_cooked WHERE auto=1 AND reviewed_at IS NULL AND undone_at IS NULL AND day>=? "
                     "ORDER BY day DESC, id DESC LIMIT 1", ((today - timedelta(days=3)).isoformat(),)).fetchone()
    return dict(r) if r else None


def trash(conn) -> dict:
    """The garbage can in two parts: meals (each made meal with everything it took out, restorable together) and items
    removed or used up by hand."""
    cutoff = (datetime.now(HOME_TZ) - timedelta(days=core.TRASH_DAYS)).date().isoformat()
    meals, in_meals = [], set()
    for ev in conn.execute("SELECT id FROM meals_cooked WHERE undone_at IS NULL AND day>=? AND EXISTS "
                           "(SELECT 1 FROM plan_use u WHERE u.cook_id=meals_cooked.id) ORDER BY day DESC, id DESC LIMIT 40",
                           (cutoff,)).fetchall():
        v = cook_view(conn, ev["id"])
        meals.append({k: v[k] for k in ("id", "name", "day", "made_by", "auto", "plan_day", "used")})
        in_meals |= {u["item_id"] for u in v["used"] if u["status"] in ("used", "removed")}
    items = [i for i in core.trash_items(conn) if i["id"] not in in_meals]
    return {"meals": meals, "items": items, "days": core.TRASH_DAYS}


def apply_due(conn, now_local: datetime | None = None) -> list[str]:
    """Planned meals whose evening has come (8 PM) are marked made by themselves, unless someone said they weren't.
    Run by the timer every few minutes, and whenever the plan, list or pantry is read. Returns the days it marked."""
    now_local = now_local or datetime.now(HOME_TZ)
    today = now_local.date().isoformat()
    done = []
    for r in conn.execute("SELECT day FROM plan_days WHERE used_at IS NULL AND skipped_at IS NULL AND kind='meal' AND day<=?",
                          (today,)).fetchall():
        if r["day"] < today or now_local.hour >= USE_AFTER_HOUR:
            mark_made(conn, r["day"], auto=True)
            done.append(r["day"])
    return done


def reminder_due(conn, remind_at: str, now_local: datetime | None = None) -> dict | None:
    """Tonight's planned home-cooked dinner, if it's reminder time (before 8 PM), nobody has answered yet and the
    reminder hasn't gone out."""
    now_local = now_local or datetime.now(HOME_TZ)
    try:
        hh, mm = (int(x) for x in remind_at.split(":"))
    except ValueError:
        hh, mm = 18, 30
    if (now_local.hour, now_local.minute) < (hh, mm) or now_local.hour >= USE_AFTER_HOUR:
        return None
    row = _row(conn, now_local.date().isoformat())
    if row is None or row["kind"] != "meal" or row.get("used_at") or row.get("skipped_at") or row.get("reminded_at"):
        return None
    return row


def skip_day(conn, day: str) -> dict:
    """'Not making it tonight': the plan stays, but 8 PM won't mark it made (undo it if it was)."""
    day = _day(day)
    if _row(conn, day) is None:
        raise core.PantryError("nothing planned that day")
    undo_usage(conn, day)
    conn.execute("UPDATE plan_days SET skipped_at=? WHERE day=?", (core.now(), day))
    return day_view(conn, day)


def mark_reminded(conn, day: str) -> None:
    conn.execute("UPDATE plan_days SET reminded_at=? WHERE day=?", (core.now(), day))


THAW_WORDS = ("chicken", "beef", "pork", "turkey", "sausage", "steak", "shrimp", "fish", "salmon", "tilapia", "cod", "meatballs",
              "ribs", "roast", "ground")
NOT_THAWED = ("broth", "stock", "bouillon", "soup", "sauce", "gravy", "seasoning", "nugget", "pepper", "cinnamon", "ginger")


def heads_up(conn, row: dict) -> str:
    """The afternoon heads-up (pantry tracking off): 'With green beans. Take the chicken breasts out to thaw if
    they're frozen.'"""
    meal = core.get_family_meal(conn, row["meal_id"]) if row.get("meal_id") else None
    sides = _sides(row)
    out = [f"With {' and '.join(s['name'].lower() for s in sides)}."] if sides else []
    meat = next((units.parse(i).rest for i in main_ingredients(meal) if any(w in i.lower() for w in THAW_WORDS)
                 and not any(w in i.lower() for w in NOT_THAWED)), None)
    if meat:
        out.append(f"Take the {meat.lower()} out to thaw if it's frozen.")
    return " ".join(out) or "Tap to see the plan."


# ------------------------------------------- "make it easier" and "how was it?"

EFFORT_RANK = {"easy": 0, "medium": 1, "hard": 2}


def _stars(likes) -> str:
    return f"{likes:g} stars" if likes is not None else "not rated yet"


def easier_options(conn, day: str, limit: int = 3) -> dict:
    """Ideas for a night Elizabeth wants to be easier: meals that take less effort than the planned one (and, while the
    pantry is tracked, that we have every main ingredient for), liked best, not made lately or planned this week. If
    nothing fits, order out."""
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
    home, places, pantry = [], [], tracking(conn)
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
        if rank > max(cur_rank - 1, 0) or (pantry and (not ing or not all(core.covered(conn, i) for i in ing))):
            continue
        home.append((m["likes"] if m["likes"] is not None else 3.0, -rank, m))
    home.sort(key=lambda t: (-t[0], -t[1], t[2]["name"]))
    options = [{"meal_id": m["id"], "name": m["name"], "takeout": False, "effort": m["effort"], "likes": m["likes"],
                "why": f"{(m['effort'] or 'medium').capitalize()} to make, {_stars(m['likes'])}"
                       + (", and we have everything for it" if pantry else "")}
               for _, _, m in home[:limit]]
    note = None
    if len(options) < limit:
        if not options:
            note = ("Nothing easy fits what's in the pantry right now" if pantry else "Nothing on our list is easier than that")  \
                + ", so here are places to order from."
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
    made = bool(row and row.get("used_at"))
    ev = day_cook(conn, day) if made else None
    used = cook_view(conn, ev["id"])["used"] if ev else []
    rated = conn.execute("SELECT rating FROM meal_ratings WHERE meal_id=? AND day=?", (row["meal_id"], day)).fetchone() if row and row["meal_id"] else None
    sides, pantry = [], tracking(conn)
    for sd in (_sides(row) if row and row["kind"] != "takeout" else []):
        likely = "pantry" if pantry else "likely"             # likely: always on hand, to use up or bought lately
        sides.append({**sd, "status": "have" if sd.get("have") else (likely if _have(conn, sd["name"]) else "buy")})
    ideas = side_ideas(conn, day) if row and row["kind"] == "meal" and not made else []
    day_swaps = list_day_swaps(conn, day, row["title"]) if row else []
    return {"day": day, "weekday": label(day), "plan": row, "have": have, "missing": missing, "swaps": swaps, "sides": sides,
            "side_ideas": ideas, "day_swaps": day_swaps,
            "ingredients": main_ingredients(meal), "made": made, "used": used,
            "cook_id": ev["id"] if ev else None, "auto": bool(ev and ev["auto"]), "reviewed": bool(ev and ev["reviewed_at"]),
            "made_by": ev["made_by"] if ev else None, "skipped": bool(row and row.get("skipped_at")),
            "effort": meal["effort"] if meal else None, "rating": rated["rating"] if rated else None}


def set_note(conn, day: str, note: str | None) -> dict:
    """Change only the note on a planned day (the meal and anything already taken out of the pantry stay)."""
    day = _day(day)
    if conn.execute("UPDATE plan_days SET note=?, updated_at=? WHERE day=?", (core._note(note), core.now(), day)).rowcount == 0:
        raise core.PantryError("nothing planned that day")
    return day_view(conn, day)


def week(conn, days: list[str]) -> dict:
    out = [day_view(conn, _day(d)) for d in days]
    # An ingredient two dinners both count on shows in "What we need" as "for Sun, Wed"; only a repeated meal is flagged.
    warnings: list[str] = []
    titles: dict[str, list[str]] = {}
    for d in out:
        if d["plan"] and d["plan"]["kind"] != "takeout":
            titles.setdefault(d["plan"]["title"].lower(), []).append(d["weekday"])
    warnings += [f"{next(d['plan']['title'] for d in out if d['plan'] and d['plan']['title'].lower() == k)} is planned twice "
                 f"({', '.join(v)}). Change one so it isn't repeated." for k, v in titles.items() if len(v) > 1]
    return {"days": out, "warnings": warnings, "fixed": fixed_days(conn), "to_rate": to_rate(conn), "to_review": to_review(conn),
            "use_up": use_up(conn), "pantry": tracking(conn), "learned_swaps": swap_suggestions(conn)[:1]}


# ------------------------------------------------------------ planning

def candidates(conn) -> list[dict]:
    """Meals the planner may pick, with how much of each we already have (or probably have)."""
    out, cache, passes = [], {}, passed_counts(conn)
    for m in core.list_family_meals(conn):
        if m["kind"] not in COOKED_KINDS:
            continue
        ing = main_ingredients(m)
        have = [i for i in ing if _have(conn, i, cache)]
        out.append({"id": m["id"], "name": m["name"], "kind": m["kind"], "ingredients": ing, "have": have,
                    "likes": m["likes"], "effort": m["effort"], "style": meal_style(m["name"], m["kind"], m["ingredients"]),
                    "passed": passes.get(m["id"], 0),
                    "missing": [i for i in ing if i not in have], "coverage": len(have) / len(ing) if ing else 0.0})
    return out


# ------------------------------------------------- variety: what kind of dinner it is
# Two Italian dinners (pasta, lasagna, pizza) on Saturday and Sunday is too much of a kind. The kind comes from the name
# first, then from telltale ingredients; anything else has no kind and is never held back.
STYLES = (("Italian", ("pizza", "pasta", "spaghetti", "lasagna", "ziti", "shells", "ravioli", "tortellini", "alfredo", "parm",
                       "marinara", "manicotti", "penne", "fettuccine", "linguine", "gnocchi", "calzone", "stromboli", "meatball")),
          ("Mexican", ("taco", "enchilada", "burrito", "quesadilla", "fajita", "nacho", "tamale", "chimichanga", "tex-mex")),
          ("Asian", ("stir fry", "stir-fry", "teriyaki", "fried rice", "lo mein", "chinese", "sushi", "ramen", "curry", "pad thai",
                     "orange chicken", "sesame chicken", "dumpling", "egg roll")),
          ("Cajun", ("jambalaya", "gumbo", "etouffee", "étouffée", "red beans")),
          ("Burgers & sandwiches", ("burger", "hot dog", "sandwich", "slider", "grilled cheese", "sloppy joe")),
          ("Soup & chili", ("soup", "chili", "stew", "chowder")))
STYLE_INGREDIENTS = (("Italian", ("pasta sauce", "marinara", "pizza sauce", "pizza dough", "lasagna", "ziti", "ricotta")),
                     ("Mexican", ("tortilla", "taco", "enchilada sauce", "salsa")))
CLOSE = 2          # the same kind of dinner: never on back-to-back nights, and not two nights apart if it can be helped
STYLE_CAP = 2      # and at most two of a kind in any week (pizza night counts as Italian)


def _has(text: str, words) -> bool:
    return any(re.search(r"\b" + re.escape(w), text) for w in words)


def meal_style(title: str, kind: str | None = None, ingredients=(), why: str | None = None) -> str | None:
    """'Lasagna' -> Italian, 'Tacos' -> Mexican, breakfast for dinner -> Breakfast, Friday's pizza place -> Italian."""
    if kind == "breakfast_dinner":
        return "Breakfast"
    for text, table in ((f"{title} {why or ''}".lower(), STYLES), (" ".join(ingredients).lower(), STYLE_INGREDIENTS)):
        hit = next((name for name, words in table if _has(text, words)), None)
        if hit:
            return hit
    return None


def row_style(conn, row: dict | None) -> str | None:
    if row is None:
        return None
    meal = core.get_family_meal(conn, row["meal_id"]) if row.get("meal_id") else None
    return meal_style(row["title"], meal["kind"] if meal else None, (meal or {}).get("ingredients", []), row.get("why"))


def _apart(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def fits(day: str, style: str | None, taken: dict[str, str | None], close: int = CLOSE, cap: int | None = STYLE_CAP) -> bool:
    """Can a dinner of this kind go on `day`, given the kinds already on other nights ({day: style})?"""
    if not style:
        return True
    same = [d for d, s in taken.items() if s == style and d != day]
    if any(_apart(d, day) <= close for d in same):
        return False
    return cap is None or sum(1 for d in same if _apart(d, day) <= 3) < cap


def taken_styles(conn, days: list[str], skip: set[str]) -> dict[str, str | None]:
    """The kind of dinner on every planned night from two days before `days` to two days after (minus `skip`)."""
    lo = (date.fromisoformat(min(days)) - timedelta(days=CLOSE)).isoformat()
    hi = (date.fromisoformat(max(days)) + timedelta(days=CLOSE)).isoformat()
    return {r["day"]: row_style(conn, dict(r)) for r in conn.execute("SELECT * FROM plan_days WHERE day BETWEEN ? AND ?", (lo, hi))
            if r["day"] not in skip and not r["skipped_at"]}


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


def build_prompt(conn, todo: list[str], keep: dict[str, str], cands: list[dict], taken: dict[str, str | None] | None = None,
                 avoid: set[str] | None = None) -> str:
    recent = core.recent_cooked(conn, 14)
    rules = list_rules(conn)
    pantry, extra = tracking(conn), [u["name"] for u in use_up(conn)]
    lines = [
        "Plan family dinners. Pick ONLY from the MEALS list, using the exact name.",
        "",
        "DAYS TO PLAN: " + "; ".join(f"{d} ({date.fromisoformat(d).strftime('%A')})" for d in todo),
        "ALREADY PLANNED THIS WEEK (don't repeat): " + ("; ".join(f"{label(d)} {d}: {t}" + (f" [{(taken or {}).get(d)}]" if (taken or {}).get(d) else "")
                                                                   for d, t in sorted(keep.items())) or "nothing"),
        "NEARBY NIGHTS (kind of dinner): " + ("; ".join(f"{d}: {s}" for d, s in sorted((taken or {}).items()) if s and d not in keep) or "nothing"),
        "DON'T PICK (they just asked for something different): " + (", ".join(sorted(avoid)) if avoid else "nothing"),
        "COOKED RECENTLY (avoid, except family favorites after 7 days): " + ("; ".join(f"{r['name']} ({r['cooked_at'][:10]})" for r in recent) or "nothing logged"),
        "",
        "USE UP THIS WEEK (plan meals that use these, early in the week): " + (", ".join(extra) or "nothing"),
        "",
        "MEALS (have = main ingredients already in the pantry):" if pantry else
        "MEALS (have = main ingredients we probably have: always on hand, bought this week, or to use up):",
    ]
    for c in cands:
        ing = f"have {len(c['have'])}/{len(c['ingredients'])}" + (f", missing: {', '.join(c['missing'])}" if c["missing"] else "") \
            if c["ingredients"] else "ingredients unknown"
        tags = [t for t in ((c["effort"] + " to make") if c.get("effort") else None,
                            f"family rating {c['likes']:g}/5" if c.get("likes") is not None else None,
                            "FAMILY FAVORITE" if c.get("likes") is not None and c["likes"] >= LIKED else None,
                            "TURNED DOWN LATELY" if c.get("passed", 0) >= PASSED_OFTEN else None) if t]
        tags = ([c["style"]] if c.get("style") else []) + tags
        lines.append(f"- {c['name']}{' (breakfast for dinner)' if c['kind'] == 'breakfast_dinner' else ''}: {ing}"
                     + (f" [{', '.join(tags)}]" if tags else ""))
    if rules:
        lines += ["", "FAMILY NOTES (already handled; just don't stack these meals back to back):"]
        lines += [f"- {r['person']} doesn't eat {r['keyword']}{' (homemade)' if r['home_only'] else ''}"
                  + (f"; has {r['swap_text']} instead" if r["swap_text"] else "") for r in rules]
    house = [r for r in list_plan_rules(conn) if any(applies(r, d) for d in todo)]
    if house:
        lines += ["", "HOUSE RULES (the family set these; follow them before everything below):"]
        lines += [f"- {r['text']}" for r in house]
    lines += [
        "",
        ("Rules: strongly prefer meals the pantry mostly covers. " if pantry else "Rules: ")
        + "Plan the USE UP items first. No meal twice in the week, ever. FAMILY FAVORITES (rated 4 or "
        "5) should come up more often than other meals: pick them whenever they fit, and they may return after a week even if "
        "cooked recently. Avoid meals rated 2 or below, and pick TURNED DOWN LATELY meals only when nothing else fits. VARIETY: the [kind] tags (Italian includes pasta and pizza, and pizza night is "
        "Italian): never the same kind on back-to-back nights or with only one night between, and at most two of a kind in a week. "
        "Mix chicken, beef, pasta, soup. "
        "Breakfast for dinner at most once a week. Keep weeknights simple (easy or medium effort); save hard meals for the weekend.",
        'Reply with ONLY JSON: {"days":[{"date":"YYYY-MM-DD","meal":"exact name","why":"under 12 words"}]}',
    ]
    return "\n".join(lines)


def fallback_picks(todo: list[str], keep: dict[str, str], cands: list[dict], recent: set[str], rng=random,
                   recent_week: set[str] | None = None, taken: dict[str, str | None] | None = None,
                   avoid: set[str] | None = None, rules: list[dict] | None = None) -> dict[str, dict]:
    """No AI: what we have plus how much the family likes it, no repeats in the week, skipping recent meals and the same
    kind of dinner close by when possible (`taken`: {day: kind} of the other nights). Favourites (4+ stars) may come back
    after a week; meals the family doesn't like are picked last; `avoid` (just replaced) never. The house `rules` come
    first of all; when no meal fits them the pick is marked `broke` so the family hears about it."""
    used = {t.lower() for t in keep.values()} | {a.lower() for a in avoid or ()}
    taken = dict(taken or {})
    rules = [r for r in rules or () if checked(r)]
    recent_week = recent if recent_week is None else recent_week
    pool = sorted(cands, key=lambda c: (-(c["coverage"] + _taste(c) - PASS_COST * min(c.get("passed", 0), 3)), rng.random()))
    picks = {}
    ruled = lambda d: any(applies(r, d) for r in rules)
    for d in sorted(todo, key=lambda d: not ruled(d)):         # nights with a rule first, so others don't use up their meals
        def lately(c):
            return c["name"].lower() in (recent_week if _taste(c) > 0 else recent)
        tiers = (lambda c: not lately(c) and fits(d, c.get("style"), taken),           # best: fresh, and spaced out
                 lambda c: not lately(c) and fits(d, c.get("style"), taken, close=1, cap=None),
                 lambda c: fits(d, c.get("style"), taken, close=1, cap=None),
                 lambda c: True)
        free = [c for c in pool if c["name"].lower() not in used]
        ok_rules = [c for c in free if follows_rules(rules, c, d)]
        choice = next((c for group in (ok_rules, free) for ok in tiers for c in group if ok(c)), None)
        if choice is None:
            break
        used.add(choice["name"].lower())
        taken[d] = choice.get("style")
        mine = [r for r in rules if applies(r, d)]
        picks[d] = {"meal": choice["name"], "why": "A family favorite." if _taste(choice) > 0
                    else "Uses what we have." if choice["coverage"] >= .5 else "A change of pace."}
        asks = next((r for r in mine if r["min_stars"] or r["effort"] or r["kinds"] or r["words"]), None)    # "no grilling" isn't why a meal was picked
        if asks and choice in ok_rules:
            picks[d]["why"] = f"Our rule: {asks['text']}"[:200]
        elif mine:
            picks[d]["broke"] = mine[0]["text"]
    return picks


def choose(conn, days: list[str], todo: list[str], planner=None, avoid: list[str] | None = None) -> tuple[dict[str, dict], str | None]:
    """Pick dinners for the days in `todo` (all within the week `days`) without saving anything. Fixed nights (Friday
    pizza) rotate their places without the AI. A night being replanned never gets its own meal back, nor anything in
    `avoid` (ideas already turned down for it). ({day: {title, meal_id, kind, why}}, note when the AI couldn't help)."""
    days = [_day(d) for d in days]
    todo = [_day(d) for d in todo]
    fixed = fixed_days(conn)
    keep = {d: r["title"] for d in days if d not in todo and (r := _row(conn, d))}
    avoid_set = {a.strip().lower() for a in avoid or [] if a and a.strip()}
    avoid_set |= {r["title"].lower() for d in todo if (r := _row(conn, d)) and r["kind"] != "takeout"}
    taken = taken_styles(conn, days, set(todo))
    out: dict[str, dict] = {}
    ai_days = []
    for d in todo:
        f = fixed.get(str(date.fromisoformat(d).weekday()))
        if f:
            opts = [o for o in f.get("options") or [] if o.lower() not in avoid_set] or f.get("options")
            title = _fixed_pick(conn, opts) if opts else f["title"]
            out[d] = {"title": title, "meal_id": None, "kind": f.get("kind", "takeout"),
                      "why": f["title"] if opts else ""}
            keep[d] = title
            taken[d] = meal_style(title, why=f["title"])
        else:
            ai_days.append(d)
    note = None
    if ai_days:
        cands = candidates(conn)
        by_name = {c["name"].lower(): c for c in cands}
        house = list_plan_rules(conn)
        picks: dict[str, dict] = {}
        if planner is not None:
            try:
                raw = planner.ask(build_prompt(conn, ai_days, keep, cands, taken, avoid_set))
                used = {t.lower() for t in keep.values()} | avoid_set
                raw = sorted((p for p in raw if isinstance(p, dict)), key=lambda p: str(p.get("date", ""))) if isinstance(raw, list) else []
                for p in raw:
                    d, name = str(p.get("date", "")), str(p.get("meal", "")).strip().lower()
                    if d in ai_days and d not in picks and name in by_name and name not in used \
                            and fits(d, by_name[name]["style"], taken) \
                            and follows_rules(house, by_name[name], d):        # too much of a kind, or against a rule: plain code picks instead
                        picks[d] = {"meal": by_name[name]["name"], "why": str(p.get("why") or "")[:200]}
                        used.add(name)
                        taken[d] = by_name[name]["style"]
            except Exception as exc:                          # the plan still gets made
                note = f"Ollie couldn't help just now ({str(exc)[:80]}), so these are picked from our favorites."
        left = [d for d in ai_days if d not in picks]
        if left:
            recent = {r["name"].lower() for r in core.recent_cooked(conn, 14)}
            recent_week = {r["name"].lower() for r in core.recent_cooked(conn, 7)}
            picks.update(fallback_picks(left, {**keep, **{d: p["meal"] for d, p in picks.items()}}, cands, recent, recent_week=recent_week,
                                        taken=taken, avoid=avoid_set, rules=house))
        broke = sorted({p["broke"] for p in picks.values() if p.get("broke")})
        if broke:
            note = " ".join(f"No meal fits “{b}” yet, so Ollie picked the next best." for b in broke)
        for d, p in picks.items():
            c = by_name[p["meal"].lower()]
            out[d] = {"title": c["name"], "meal_id": c["id"], "kind": "meal", "why": p["why"]}
    return out, note


def generate(conn, days: list[str], todo: list[str], planner=None, avoid: list[str] | None = None) -> dict:
    """(Re)plan the days in `todo` and save them. Returns the week plus a note when the AI couldn't help and plain code
    picked instead."""
    picks, note = choose(conn, days, todo, planner, avoid)
    for d, p in sorted(picks.items()):
        if p["meal_id"]:
            set_day(conn, d, meal_id=p["meal_id"], why=p["why"])
        else:
            set_day(conn, d, title=p["title"], kind=p["kind"], why=p["why"])
    return {**week(conn, [_day(d) for d in days]), "note": note}


def suggest(conn, days: list[str], day: str, planner=None, avoid: list[str] | None = None) -> dict:
    """One idea for one night, not saved: the day sheet shows it with "Use it" / "Pick another".
    {"suggestion": {title, meal_id, kind, why, style, effort, likes} | None, "note"}"""
    day = _day(day)
    picks, note = choose(conn, days if day in days else days + [day], [day], planner, avoid)
    p = picks.get(day)
    if p:
        m = core.get_family_meal(conn, p["meal_id"]) if p["meal_id"] else None
        p = {**p, "style": meal_style(p["title"], m["kind"] if m else None, (m or {}).get("ingredients", []), p["why"]),
             "effort": m["effort"] if m else None, "likes": m["likes"] if m else None}
    return {"suggestion": p, "note": note}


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
    if argv[1:2] == ["pantry"] and argv[2:3] in (["on"], ["off"]):
        set_setting(conn, "pantry_tracking", argv[2] == "on")
        print("pantry tracking", "on" if tracking(conn) else "off")
        return 0
    if argv[1:2] == ["seed-family"]:
        seed_family(conn)
        print(json.dumps({"people": [p["name"] for p in list_people(conn)], "rules": len(list_rules(conn))}))
        return 0
    print("usage: python -m app.plan draft-ingredients | seed-family | pantry on|off")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))

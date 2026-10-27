"""Pantry logic in plain code. The HTTP API (and later the MCP server) only call these functions."""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import sections, units
from .config import KINDS, LOCATIONS


class PantryError(ValueError):
    """A request the caller got wrong (bad location, wrong batch state, ...)."""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ago(seconds: int) -> str:
    return datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plain(text: str) -> str:
    """Lower case without accents: 'Ragú' -> 'ragu' (not 'rag')."""
    return "".join(c for c in unicodedata.normalize("NFKD", text or "") if not unicodedata.combining(c)).lower()


def normalize_key(name: str) -> str:
    """Lower-case, letters and digits only, light singularisation, so 'Eggs' and 'egg' match."""
    words = re.sub(r"[^a-z0-9 ]+", " ", plain(name)).split()
    if not words:
        return ""
    last = words[-1]
    if last.endswith("ies") and len(last) > 4:
        last = last[:-3] + "y"
    elif last.endswith("s") and not last.endswith("ss") and len(last) > 3:
        last = last[:-1]
    words[-1] = last
    return " ".join(words)


def _check_location(location: str) -> str:
    location = (location or "").strip().lower()
    if location not in LOCATIONS:
        raise PantryError(f"location must be one of {', '.join(LOCATIONS)}")
    return location


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise PantryError("name is required")
    return name[:120]


def _note(v):
    """Quantity notes are one short phrase; cut anything longer at a word boundary."""
    v = " ".join(str(v).split()) if v else None
    if v and len(v) > 60:
        v = v[:60].rsplit(" ", 1)[0]
    return v or None


def row(r: sqlite3.Row | None) -> dict | None:
    return dict(r) if r is not None else None


# ---------------------------------------------------------------- items

def _item(r) -> dict | None:
    if r is None:
        return None
    i = dict(r)
    i["amount_text"] = units.describe(i)
    return i


def list_items(conn, *, location: str | None = None, q: str | None = None, limit: int = 500) -> list[dict]:
    sql, args = "SELECT * FROM items WHERE status='active'", []
    if location:
        sql += " AND location=?"
        args.append(_check_location(location))
    sql += " ORDER BY location, name COLLATE NOCASE"
    rows = [_item(r) for r in conn.execute(sql, args)]
    if q:
        # every word of the search, in any order, accents and plurals ignored ('sauce pasta', 'tomatoes'), or a name the
        # family uses for the same food ('ragu' and 'marinara' find Pasta sauce)
        words = [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in re.sub(r"[^a-z0-9 ]+", " ", plain(q)).split()]
        rows = [i for i in rows if all(w in plain(i["name"]) for w in words) or ingredient_matches(q, i["name"])]
    return rows[:max(1, min(limit, 2000))]


def get_item(conn, item_id: int) -> dict | None:
    return _item(conn.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone())


def _size(v) -> float | None:
    try:
        v = float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        raise PantryError("size must be a number")
    return v if v and v > 0 else None


def add_item(conn, *, name: str, location: str, qty_num: float | None = None, qty_unit: str | None = None,
             qty_note: str | None = None, category: str | None = None, use_by: str | None = None,
             purchased_at: str | None = None, confidence: float = 1.0, source: str = "manual",
             pkg_size: float | None = None, pkg_unit: str | None = None) -> dict:
    name = _clean_name(name)
    location = _check_location(location)
    pkg_size = _size(pkg_size)
    ts = now()
    cur = conn.execute(
        "INSERT INTO items(name,key,category,qty_num,qty_unit,qty_note,location,purchased_at,use_by,confidence,"
        "source,status,created_at,updated_at,pkg_size,pkg_unit) VALUES(?,?,?,?,?,?,?,?,?,?,?,'active',?,?,?,?)",
        (name, normalize_key(name), category, qty_num, units.canon(qty_unit), _note(qty_note), location, purchased_at, use_by,
         confidence, source, ts, ts, pkg_size, units.canon(pkg_unit) if pkg_size else None))
    return get_item(conn, cur.lastrowid)


def _combined(e: dict, n: float, unit: str | None, size: float | None, size_unit: str | None) -> dict | None:
    """Fields for an item that gets `n unit` more of the same thing (a receipt, a shopping trip, a manual add).
    None when the two amounts can't be added up."""
    eq, eu, ek = e["qty_num"], units.canon(e["qty_unit"]), units.kind(e["qty_unit"])
    nu, nk = units.canon(unit), units.kind(unit)
    if eq is None:
        return {"qty_num": n, "qty_unit": nu or eu, **({"pkg_size": size, "pkg_unit": size_unit} if size else {})}
    if (ek == "package" or eu is None) and (nk == "package" or nu is None):
        out = {"qty_num": eq + n, "qty_unit": eu or nu}
        es, eu2 = e.get("pkg_size"), e.get("pkg_unit")
        if size and not es:
            out.update(pkg_size=size, pkg_unit=size_unit)
        elif size and es and units.kind(size_unit) == units.kind(eu2):
            a, b = units.to_base(es, eu2), units.to_base(size, size_unit)
            if a and b and abs(a - b) > 0.01:                  # a 16 oz box and a 12 oz box: 2 boxes of 14 oz
                out["pkg_size"] = round((eq * a + n * b) / (eq + n) / units.to_base(1, eu2), 2)
        return out
    if ek in ("weight", "volume"):
        add = units.to_base(n, nu) if nk in ("weight", "volume") else (n * units.to_base(size, size_unit) if size and nk == "package" else None)
        frm = nk if nk in ("weight", "volume") else units.kind(size_unit)
        add = units.convert(add, frm, ek, e["name"]) if add is not None and frm else None
        return {"qty_num": round(eq + add / units.to_base(1, eu), 3)} if add is not None else None
    if ek == "count" and nk in ("count", None) and (nu is None or nu == eu or nu == "ct"):
        return {"qty_num": eq + n}
    return None


def add_or_merge(conn, *, name: str, location: str, mode: str = "add", qty_num: float | None = None,
                 qty_unit: str | None = None, pkg_size: float | None = None, pkg_unit: str | None = None,
                 qty_note: str | None = None, source: str = "manual",
                 confidence: float = 1.0, purchased_at: str | None = None, use_by: str | None = None) -> tuple[dict, bool]:
    """The one way things enter the pantry. The same food in the same place is one row: mode 'add' (bought more:
    receipt, shopping trip, typed in) adds to its amount, mode 'set' (a shelf photo is a recount) replaces it.
    Returns (item, merged)."""
    location = _check_location(location)
    pkg_size = _size(pkg_size)
    pkg_unit = units.canon(pkg_unit) if pkg_size else None
    existing = find_match(conn, name, location)
    if existing is None:
        return add_item(conn, name=name, location=location, qty_num=qty_num, qty_unit=qty_unit, qty_note=qty_note,
                        source=source, confidence=confidence, purchased_at=purchased_at, use_by=use_by,
                        pkg_size=pkg_size, pkg_unit=pkg_unit), False
    fields: dict = {}
    if qty_num is not None:
        if mode == "set":
            fields.update(qty_num=qty_num, qty_unit=units.canon(qty_unit) or existing["qty_unit"])
            if pkg_size:
                fields.update(pkg_size=pkg_size, pkg_unit=pkg_unit)
        else:
            both = _combined(existing, qty_num, qty_unit, pkg_size, pkg_unit)
            if both is not None:
                fields.update(both)
            else:
                fields["qty_note"] = f"plus {units.describe({'qty_num': qty_num, 'qty_unit': qty_unit, 'pkg_size': pkg_size, 'pkg_unit': pkg_unit})} bought {now()[:10]}"
    elif mode == "add" and units.kind(existing["qty_unit"]) in ("package", None) and existing["qty_num"] is not None:
        fields["qty_num"] = existing["qty_num"] + 1               # "bought spaghetti": one more of whatever it comes in
    if pkg_size and not existing.get("pkg_size") and "pkg_size" not in fields:
        fields.update(pkg_size=pkg_size, pkg_unit=pkg_unit)
    if qty_note and "qty_note" not in fields:
        fields["qty_note"] = qty_note
    if purchased_at:
        fields["purchased_at"] = purchased_at
    if use_by:
        fields["use_by"] = use_by
    fields["confidence"] = max(existing["confidence"] or 0, confidence)
    return update_item(conn, existing["id"], **fields), True


_ITEM_FIELDS = ("name", "category", "qty_num", "qty_unit", "qty_note", "location", "purchased_at", "use_by", "confidence",
                "pkg_size", "pkg_unit")


def update_item(conn, item_id: int, **fields) -> dict | None:
    item = get_item(conn, item_id)
    if item is None or item["status"] != "active":
        return None
    sets, args = [], []
    for k, v in fields.items():
        if k not in _ITEM_FIELDS:
            continue
        if k == "name":
            v = _clean_name(v)
            sets.append("key=?")
            args.append(normalize_key(v))
        if k == "location":
            v = _check_location(v)
        if k == "qty_note":
            v = _note(v)
        if k in ("qty_unit", "pkg_unit"):
            v = units.canon(v)
        if k == "pkg_size":
            v = _size(v)
        sets.append(f"{k}=?")
        args.append(v)
    if sets:
        sets.append("updated_at=?")
        args.append(now())
        conn.execute(f"UPDATE items SET {', '.join(sets)} WHERE id=?", (*args, item_id))
    return get_item(conn, item_id)


def remove_item(conn, item_id: int, *, used: bool = False) -> bool:
    """Items are never deleted outright: they leave the active list but stay as history."""
    cur = conn.execute("UPDATE items SET status=?, updated_at=? WHERE id=? AND status='active'",
                       ("used" if used else "removed", now(), item_id))
    return cur.rowcount > 0


TRASH_DAYS = 60


def trash_items(conn, *, limit: int = 200) -> list[dict]:
    """Removed and used-up pantry items from the last two months, newest first (the garbage can)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=TRASH_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [dict(r) for r in conn.execute(
        "SELECT * FROM items WHERE status IN ('removed','used') AND updated_at>=? ORDER BY updated_at DESC, id DESC LIMIT ?",
        (cutoff, max(1, min(limit, 500))))]


def restore_item(conn, item_id: int) -> dict | None:
    """Take an item out of the garbage can and put it back in the pantry where it was."""
    cur = conn.execute("UPDATE items SET status='active', updated_at=? WHERE id=? AND status IN ('removed','used')", (now(), item_id))
    return get_item(conn, item_id) if cur.rowcount else None


def bulk_update(conn, ids: list[int], *, location: str | None = None, action: str = "move") -> int:
    """Move, remove or mark used several items at once. Returns how many active items changed."""
    ids = [int(i) for i in ids][:500]
    if not ids:
        return 0
    if action not in ("move", "remove", "used"):
        raise PantryError("action must be move, remove or used")
    marks = ",".join("?" * len(ids))
    if action == "move":
        location = _check_location(location or "")
        cur = conn.execute(f"UPDATE items SET location=?, updated_at=? WHERE status='active' AND id IN ({marks})",
                           (location, now(), *ids))
    else:
        cur = conn.execute(f"UPDATE items SET status=?, updated_at=? WHERE status='active' AND id IN ({marks})",
                           ("used" if action == "used" else "removed", now(), *ids))
    return cur.rowcount


_QTY_UNITS = {"lb", "pound", "oz", "ounce", "cup", "can", "jar", "package", "pkg", "box", "bag", "bottle", "tbsp", "tsp",
              "tablespoon", "teaspoon", "clove", "stick", "loaf", "dozen", "gallon", "quart", "pint", "of", "a", "an"}
_SHAPES = {"spaghetti", "penne", "rotini", "macaroni", "shell", "ziti", "lasagna", "linguine", "fettuccine", "rigatoni",
           "elbow", "bowtie", "farfalle", "angel", "orzo", "ditalini", "tortellini", "ravioli", "manicotti"}
_PASTA = _SHAPES | {"noodle", "pasta"}
# Things the family calls by different names: an ingredient that is exactly one of these matches an item holding any of them.
_SAME = [
    {"spaghetti sauce", "pasta sauce", "marinara", "marinara sauce", "red sauce", "tomato sauce", "ragu", "prego"},
    {"garlic bread", "garlic toast", "texas toast"},
    {"pasta", "noodle"},                                          # a bare "pasta" is any shape
    {"chicken broth", "chicken stock"}, {"beef broth", "beef stock"}, {"vegetable broth", "vegetable stock"},
    {"pie crust", "pie shell"}, {"cream cheese", "neufchatel"}, {"powdered sugar", "confectioners sugar"},
    {"green onion", "scallion"},
]
# Words a recipe adds that don't change what you buy ('2 large eggs', 'all-purpose flour', 'frozen french fries').
_OPTIONAL = {"large", "medium", "small", "fresh", "frozen", "jarred", "boxed", "bagged", "all", "purpose", "granulated",
             "unsalted", "salted", "semisweet", "light", "dark", "packed", "softened", "melted", "chopped", "minced",
             "sliced", "beaten", "cooked", "peeled", "cubed", "grated", "lean", "boneless", "skinless", "extra", "virgin",
             "whole", "plain", "regular", "original", "pure"}
_STOP = {"and", "with", "of", "the", "a", "an", "in", "or", "for", "to"}
# An item with one of these words is a different food from the plain ingredient ('tomatoes' is not tomato soup, 'milk' is
# not malted milk, 'garlic' is not garlic powder), unless the recipe line says that word too.
_PRODUCT = {"soup", "crumb", "fry", "fries", "chip", "powder", "salt", "mix", "sauce", "paste", "juice", "ketchup", "dressing",
            "seasoning", "spice", "broth", "stock", "bar", "cracker", "cookie", "cereal", "kit", "syrup", "glaze", "dip",
            "candy", "pie", "cake", "muffin", "gravy", "vinegar", "oil", "extract", "flake", "bouillon", "stuffing",
            "pudding", "gelatin", "sweetener", "drink", "soda", "tea", "coffee", "creamer", "yogurt", "ice", "jam", "jelly",
            "salsa", "relish", "hash", "noodle", "pasta", "tortilla", "pita", "bun", "bagel", "biscuit", "wrap",
            "evaporated", "malted", "powdered", "instant", "canned", "flavor", "flavored", "dessert"}
_DIFFERENT_MILK = {"condensed", "chocolate", "almond", "oat", "coconut", "soy", "buttermilk"}
_CHEESES = {"mozzarella", "parmesan", "cheddar", "ricotta", "colby", "jack", "provolone", "swiss", "feta", "american",
            "monterey", "gouda", "romano", "asiago", "pepperjack", "muenster", "havarti", "brie"}


def _tokens(text: str) -> list[str]:
    out = []
    t = plain(text).replace("semi-sweet", "semisweet").replace("breadcrumb", "bread crumb").replace("&", " and ")
    for w in re.sub(r"[^a-z0-9 ]+", " ", t).split():
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith(("xes", "ches", "shes", "oes")) and len(w) > 4:          # boxes, peaches, tomatoes
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        out.append(w)
    return out


def _ingredient_spec(name: str) -> tuple[list[set[str]], set[str]]:
    """(word sets an item may contain to count as this ingredient, words the item may have that would otherwise make it
    a different food). '3 pounds spaghetti sauce' -> pasta-sauce words; 'spaghetti noodles' -> just 'spaghetti'."""
    words = _tokens(units.parse(name).rest)
    while words and (words[0] in _QTY_UNITS or re.fullmatch(r"[\d./]+", words[0])):
        words.pop(0)
    said = set(words)
    words = [w for w in words if w not in _STOP and w not in _OPTIONAL] or [w for w in words if w not in _STOP]
    if set(words) & _SHAPES and len(words) > 1:
        words = [w for w in words if w not in ("noodle", "pasta")]
    if "cheese" in words and set(words) & _CHEESES:
        words = [w for w in words if w != "cheese"]               # 'parmesan cheese' is in a bag called 'Parmesan'
    allowed = said | (_PASTA if said & _SHAPES else set())
    ws = set(words)
    if not ws:
        return [], allowed
    phrase = " ".join(words)
    for group in _SAME:
        if phrase in group or (len(words) == 1 and words[0] in group):
            alts = [set(_tokens(g)) for g in group]
            if group == _SAME[2]:
                alts = [{w} for w in _PASTA]
            return alts, allowed | {t for a in alts for t in a} | {"and"}
    return [ws], allowed


def _item_words(name: str) -> tuple[set[str], set[str]]:
    """(the item's words, the words before its last 'and': 'Diced tomatoes and green chilies' is a combination food,
    'Good & Gather Large Eggs' is just eggs)."""
    raw = _tokens(re.sub(r"\([^)]*\)", " ", name))                       # '(canned)', '(in produce bag)' are notes
    ws = set(raw) - _STOP
    ws = ws - {"cheese"} if ws & _CHEESES else ws
    before = set(raw[:len(raw) - raw[::-1].index("and") - 1]) if "and" in raw else set()
    return ws, before


def _is(spec: tuple[list[set[str]], set[str]], item: tuple[set[str], set[str]]) -> bool:
    options, allowed = spec
    words, before_and = item
    hit = next((o for o in options if o <= words), None)
    if hit is None:
        return False
    if before_and and "and" not in allowed and hit <= before_and:
        return False                       # 'tomatoes' isn't 'diced tomatoes and green chilies' (Ro-Tel)
    extra = words - allowed
    if extra & _PRODUCT:
        return False
    return not ("milk" in words and "milk" in allowed and extra & _DIFFERENT_MILK)


def ingredient_matches(ingredient: str, item_name: str) -> bool:
    """Is this pantry item what the recipe line means? Every word of the ingredient is in the item's name, and the item
    isn't a different food that happens to share a word ('tomatoes' vs tomato soup or ketchup, 'bread' vs bread crumbs)."""
    return _is(_ingredient_spec(ingredient), _item_words(item_name))


def match_items(conn, names: list[str]) -> list[dict]:
    """Pantry items that a meal's ingredient names refer to (plurals, quantities like '3 pounds', and names like
    'spaghetti noodles' / 'pasta sauce' are understood)."""
    items = list_items(conn, limit=2000)
    toks = {i["id"]: _item_words(i["name"]) for i in items}
    out, seen = [], set()
    for name in names[:30]:
        spec = _ingredient_spec(name)
        for i in items:
            if i["id"] not in seen and _is(spec, toks[i["id"]]):
                out.append(i)
                seen.add(i["id"])
    return out


# ------------------------------------------------- amounts ("3 pounds spaghetti sauce" vs "4 lb in the pantry")

def to_ounces(qty: float | None, unit: str | None) -> float | None:
    """A weighed or measured pantry amount in ounces, or None if it's a count (jar, box, 12 eggs)."""
    return units.to_base(float(qty), unit) if qty is not None and units.kind(unit) in ("weight", "volume") else None


def measured(item: dict) -> bool:
    """Does the app know how much of this item there is in ounces (so 'used some' can be worked out)?"""
    return units.total_base(item, "weight") is not None or units.total_base(item, "volume") is not None


def split_amount(text: str) -> tuple[float | None, str]:
    """('3 pounds spaghetti sauce') -> (48.0 ounces, 'spaghetti sauce'). Amount is None when it isn't a weight or volume."""
    a = units.parse(text)
    if a.num is None:
        return None, (text or "").strip()
    oz = units.to_base(a.num, a.unit) if units.kind(a.unit) in ("weight", "volume") else None
    return oz, a.rest


def covered(conn, ingredient: str) -> bool:
    """Do we have enough of this ingredient? Name match first; if the recipe gives an amount and every matching pantry item
    can be measured in it, they must add up to it. Anything we can't compare counts as enough."""
    hits = match_items(conn, [ingredient])
    if not hits:
        return False
    need = units.parse(ingredient)
    if need.num is None:
        return True
    have = [units.amount_in(i, need) for i in hits]
    if any(h is None for h in have):
        return True
    return sum(have) >= need.num * 0.95


# ----------------------------- things that go in the fridge once opened (sealed they live in the pantry)

OPEN_FRIDGE_DEFAULT = ["pasta sauce"]            # also covers spaghetti sauce, marinara, tomato sauce, Ragú, Prego


def fridge_when_opened(conn) -> list[str]:
    r = conn.execute("SELECT value FROM app_settings WHERE key='fridge_when_opened'").fetchone()
    try:
        v = json.loads(r[0]) if r else OPEN_FRIDGE_DEFAULT
    except ValueError:
        v = OPEN_FRIDGE_DEFAULT
    return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else OPEN_FRIDGE_DEFAULT


def set_fridge_when_opened(conn, names: list[str]) -> list[str]:
    names = [" ".join(str(n).split())[:60] for n in names if str(n).strip()][:40]
    conn.execute("INSERT INTO app_settings(key,value) VALUES('fridge_when_opened',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (json.dumps(names),))
    return names


def goes_in_fridge_when_opened(conn, item: dict) -> bool:
    names = fridge_when_opened(conn)
    return bool(names) and any(i["id"] == item["id"] for i in match_items(conn, names))


def find_match(conn, name: str, location: str) -> dict | None:
    key = normalize_key(name)
    if not key:
        return None
    return row(conn.execute("SELECT * FROM items WHERE status='active' AND key=? AND location=? ORDER BY id LIMIT 1",
                            (key, location)).fetchone())


# ------------------------------------------------------------- batches

def create_batch(conn, *, location: str, kind: str = "shelf") -> dict:
    location = _check_location(location)
    if kind not in KINDS:
        raise PantryError(f"kind must be one of {', '.join(KINDS)}")
    cur = conn.execute("INSERT INTO capture_batches(location,kind,status,created_at) VALUES(?,?, 'open', ?)",
                       (location, kind, now()))
    return get_batch(conn, cur.lastrowid)


def get_batch(conn, batch_id: int) -> dict | None:
    b = row(conn.execute("SELECT * FROM capture_batches WHERE id=?", (batch_id,)).fetchone())
    if b is None:
        return None
    b["photos"] = conn.execute("SELECT COUNT(*) FROM capture_photos WHERE batch_id=?", (batch_id,)).fetchone()[0]
    return b


def list_batches(conn, *, status: str | None = None, limit: int = 20) -> list[dict]:
    sql, args = "SELECT id FROM capture_batches", []
    if status:
        sql += " WHERE status=?"
        args.append(status)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    return [get_batch(conn, r["id"]) for r in conn.execute(sql, args)]


def add_photo(conn, batch_id: int, *, sha256: str, path: str, size: int) -> tuple[dict, bool]:
    """Returns (photo row, is_new). The same bytes uploaded twice to one batch are kept once."""
    batch = get_batch(conn, batch_id)
    if batch is None:
        raise PantryError("no such batch")
    if batch["status"] != "open":
        raise PantryError(f"batch is {batch['status']}, not open")
    existing = conn.execute("SELECT * FROM capture_photos WHERE batch_id=? AND sha256=?", (batch_id, sha256)).fetchone()
    if existing:
        return dict(existing), False
    cur = conn.execute("INSERT INTO capture_photos(batch_id,path,sha256,bytes,created_at) VALUES(?,?,?,?,?)",
                       (batch_id, path, sha256, size, now()))
    return dict(conn.execute("SELECT * FROM capture_photos WHERE id=?", (cur.lastrowid,)).fetchone()), True


def photo_paths(conn, batch_id: int) -> list[str]:
    return [r["path"] for r in conn.execute(
        "SELECT path FROM capture_photos WHERE batch_id=? AND path IS NOT NULL ORDER BY id", (batch_id,))]


def set_status(conn, batch_id: int, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE capture_batches SET status=?, error=? WHERE id=?", (status, error, batch_id))


def start_processing(conn, batch_id: int) -> dict:
    batch = get_batch(conn, batch_id)
    if batch is None:
        raise PantryError("no such batch")
    if batch["status"] not in ("open", "error"):
        raise PantryError(f"batch is {batch['status']}")
    if batch["photos"] == 0:
        raise PantryError("batch has no photos")
    set_status(conn, batch_id, "processing")
    return get_batch(conn, batch_id)


# ------------------------------------------------------------- pending

def set_pending(conn, batch_id: int, detected: list[dict]) -> list[dict]:
    """Replace the batch's pending items with what the model found. Same name twice -> kept once (larger quantity)."""
    batch = get_batch(conn, batch_id)
    if batch is None:
        raise PantryError("no such batch")
    merged: dict[str, dict] = {}
    for d in detected:
        try:
            name = _clean_name(d.get("name", ""))
        except PantryError:
            continue
        if sections.is_drink(name):
            continue                                     # drinks aren't tracked in the pantry
        key = normalize_key(name)
        old = merged.get(key)
        qty = _num(d.get("qty_num"))
        if old is None:
            merged[key] = {**d, "name": name, "qty_num": qty}
        elif qty is not None and old.get("qty_num") is not None and units.canon(d.get("qty_unit")) == units.canon(old.get("qty_unit")) \
                and batch["kind"] == "receipt":
            old["qty_num"] += qty                        # two lines of the same food on one receipt: bought both
        elif (qty or 0) > (old.get("qty_num") or 0):
            merged[key] = {**d, "name": name, "qty_num": qty, "unsure_note": d.get("unsure_note") or old.get("unsure_note")}
    conn.execute("DELETE FROM pending_items WHERE batch_id=?", (batch_id,))
    for d in merged.values():
        match = find_match(conn, d["name"], batch["location"])
        size = _num(d.get("size_num", d.get("pkg_size")))
        conn.execute(
            "INSERT INTO pending_items(batch_id,name,qty_num,qty_unit,qty_note,location,unsure_note,merge_with_item_id,pkg_size,pkg_unit)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (batch_id, d["name"], d.get("qty_num"), units.canon(d.get("qty_unit")), _note(d.get("qty_note")), batch["location"],
             d.get("unsure_note"), match["id"] if match else None, size if size and size > 0 else None,
             units.canon(d.get("size_unit", d.get("pkg_unit"))) if size else None))
    set_status(conn, batch_id, "review")
    return list_pending(conn, batch_id)


def _num(v) -> float | None:
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def uses_of(conn, name: str, meals: list[dict] | None = None) -> list[dict]:
    """Our meals whose ingredient lines mean this food: [{meal_id, meal, line}]."""
    meals = list_family_meals(conn) if meals is None else meals
    return [{"meal_id": m["id"], "meal": m["name"], "line": line} for m in meals if m["kind"] != "takeout"
            for line in m["ingredients"] if ingredient_matches(line, name)]


def size_matters(item: dict, uses: list[dict]) -> list[str]:
    """Meals that measure this food in a way its amount can't answer yet (a recipe asks for '8 oz' of something counted
    in boxes, and nobody has said how big a box is)."""
    out = []
    for u in uses:
        need = units.parse(u["line"])
        if need.num is not None and units.amount_in({**item, "qty_num": item.get("qty_num") or 1}, need) is None:
            out.append(u["meal"])
    return sorted(set(out))


def list_pending(conn, batch_id: int) -> list[dict]:
    out = []
    meals = list_family_meals(conn)
    for r in conn.execute(
            "SELECT p.*, i.name AS merge_name, i.qty_num AS merge_qty_num, i.qty_unit AS merge_qty_unit, "
            "i.pkg_size AS merge_pkg_size, i.pkg_unit AS merge_pkg_unit "
            "FROM pending_items p LEFT JOIN items i ON i.id=p.merge_with_item_id WHERE p.batch_id=? ORDER BY p.id",
            (batch_id,)):
        p = dict(r)
        p["amount_text"] = units.describe(p)
        if p["merge_with_item_id"]:
            p["merge_amount_text"] = units.describe({"qty_num": p["merge_qty_num"], "qty_unit": p["merge_qty_unit"],
                                                     "pkg_size": p["merge_pkg_size"], "pkg_unit": p["merge_pkg_unit"]})
        p["size_missing"] = units.kind(p["qty_unit"]) == "package" and not p["pkg_size"] and not p["merge_pkg_size"]
        uses = uses_of(conn, p["name"], meals)
        p["used_by"] = sorted({u["meal"] for u in uses})
        p["size_needed_by"] = size_matters({**p, "pkg_size": p["pkg_size"] or p["merge_pkg_size"],
                                            "pkg_unit": p["pkg_unit"] or p["merge_pkg_unit"]}, uses)
        out.append(p)
    return out


def _require_review(conn, batch_id: int) -> dict:
    batch = get_batch(conn, batch_id)
    if batch is None:
        raise PantryError("no such batch")
    if batch["status"] != "review":
        raise PantryError(f"batch is {batch['status']}, not in review")
    return batch


def update_pending(conn, pending_id: int, **fields) -> dict | None:
    p = conn.execute("SELECT * FROM pending_items WHERE id=?", (pending_id,)).fetchone()
    if p is None:
        return None
    _require_review(conn, p["batch_id"])
    sets, args = [], []
    for k, v in fields.items():
        if k not in ("name", "qty_num", "qty_unit", "qty_note", "location", "decision", "unsure_note", "pkg_size", "pkg_unit"):
            continue
        if k == "name":
            v = _clean_name(v)
        if k == "location":
            v = _check_location(v)
        if k == "decision" and v not in ("keep", "delete"):
            raise PantryError("decision must be keep or delete")
        if k in ("qty_unit", "pkg_unit"):
            v = units.canon(v)
        if k == "pkg_size":
            v = _size(v)
        sets.append(f"{k}=?")
        args.append(v)
    if sets:
        conn.execute(f"UPDATE pending_items SET {', '.join(sets)} WHERE id=?", (*args, pending_id))
        cur = conn.execute("SELECT * FROM pending_items WHERE id=?", (pending_id,)).fetchone()
        match = find_match(conn, cur["name"], cur["location"])
        conn.execute("UPDATE pending_items SET merge_with_item_id=? WHERE id=?",
                     (match["id"] if match else None, pending_id))
    return next((p for p in list_pending(conn, p["batch_id"]) if p["id"] == pending_id), None)


def add_pending(conn, batch_id: int, *, name: str, qty_num: float | None = None, qty_unit: str | None = None,
                qty_note: str | None = None, location: str | None = None,
                pkg_size: float | None = None, pkg_unit: str | None = None) -> dict:
    batch = _require_review(conn, batch_id)
    name = _clean_name(name)
    location = _check_location(location or batch["location"])
    match = find_match(conn, name, location)
    pkg_size = _size(pkg_size)
    cur = conn.execute(
        "INSERT INTO pending_items(batch_id,name,qty_num,qty_unit,qty_note,location,merge_with_item_id,pkg_size,pkg_unit)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (batch_id, name, qty_num, units.canon(qty_unit), qty_note, location, match["id"] if match else None,
         pkg_size, units.canon(pkg_unit) if pkg_size else None))
    return next(p for p in list_pending(conn, batch_id) if p["id"] == cur.lastrowid)


def confirm_batch(conn, batch_id: int) -> dict:
    """Move the kept pending items into the pantry. An item already on the shelf is updated, not doubled: a receipt adds
    to what is there, a shelf photo is a recount."""
    batch = _require_review(conn, batch_id)
    source = "receipt" if batch["kind"] == "receipt" else "photo"
    added = updated = skipped = 0
    conn.execute("BEGIN")
    try:
        for p in list_pending(conn, batch_id):
            if p["decision"] != "keep":
                skipped += 1
                continue
            _, merged = add_or_merge(conn, name=p["name"], location=p["location"], mode="add" if source == "receipt" else "set",
                                     qty_num=p["qty_num"], qty_unit=p["qty_unit"], pkg_size=p["pkg_size"], pkg_unit=p["pkg_unit"],
                                     qty_note=p["qty_note"], source=source,
                                     confidence=0.6 if p["unsure_note"] else 0.9,
                                     purchased_at=now()[:10] if source == "receipt" else None)
            if merged:
                updated += 1
            else:
                added += 1
        conn.execute("DELETE FROM pending_items WHERE batch_id=?", (batch_id,))
        conn.execute("UPDATE capture_batches SET status='confirmed', confirmed_at=? WHERE id=?", (now(), batch_id))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"added": added, "updated": updated, "skipped": skipped}


def discard_batch(conn, batch_id: int) -> bool:
    batch = get_batch(conn, batch_id)
    if batch is None or batch["status"] in ("confirmed", "discarded"):
        return False
    conn.execute("DELETE FROM pending_items WHERE batch_id=?", (batch_id,))
    set_status(conn, batch_id, "discarded")
    return True


# ----------------------------------------------- family meals and tastes

MEAL_KINDS = ("home", "breakfast_dinner", "dessert", "takeout", "side")
PREF_KINDS = ("like", "avoid", "allergy", "note")


def _meal(r) -> dict | None:
    if r is None:
        return None
    m = dict(r)
    m["ingredients"] = json.loads(m["ingredients"]) if m.get("ingredients") else []
    return m


EFFORTS = ("easy", "medium", "hard")


def _with_ratings(conn, meals: list[dict]) -> list[dict]:
    """Adds likes (average of the 1-5 ratings, or None) and rated (how many ratings) to each meal."""
    stats = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT meal_id, AVG(rating), COUNT(*) FROM meal_ratings GROUP BY meal_id")}
    for m in meals:
        avg, n = stats.get(m["id"], (None, 0))
        m["likes"] = round(avg, 1) if avg is not None else None
        m["rated"] = n
    return meals


def list_family_meals(conn) -> list[dict]:
    return _with_ratings(conn, [_meal(r) for r in conn.execute("SELECT * FROM family_meals ORDER BY kind, name COLLATE NOCASE")])


def get_family_meal(conn, meal_id: int) -> dict | None:
    m = _meal(conn.execute("SELECT * FROM family_meals WHERE id=?", (meal_id,)).fetchone())
    return _with_ratings(conn, [m])[0] if m else None


def find_family_meal(conn, name: str) -> dict | None:
    m = _meal(conn.execute("SELECT * FROM family_meals WHERE name=? COLLATE NOCASE", (" ".join((name or "").split()),)).fetchone())
    return _with_ratings(conn, [m])[0] if m else None


def set_effort(conn, meal_id: int, effort: str | None) -> None:
    if effort not in (None, "") and effort not in EFFORTS:
        raise PantryError(f"effort must be one of {', '.join(EFFORTS)}")
    conn.execute("UPDATE family_meals SET effort=? WHERE id=?", (effort or None, meal_id))


def rate_meal(conn, meal_id: int, day: str, rating: int | None) -> None:
    """How much the family liked it, 1-5, for that day (one rating per meal per day). 0/None removes it."""
    if get_family_meal(conn, meal_id) is None:
        raise PantryError("no such meal")
    if not rating:
        conn.execute("DELETE FROM meal_ratings WHERE meal_id=? AND day=?", (meal_id, day))
        return
    if not isinstance(rating, int) or not 1 <= rating <= 5:
        raise PantryError("rating must be 1 to 5")
    conn.execute("INSERT INTO meal_ratings(meal_id,day,rating,created_at) VALUES(?,?,?,?) "
                 "ON CONFLICT(meal_id,day) DO UPDATE SET rating=excluded.rating, created_at=excluded.created_at",
                 (meal_id, day, rating, now()))


def clean_ingredients(items) -> list[str]:
    """Ingredient lines: short, no repeats, at most 25 (a recipe card can list baking basics too)."""
    out, seen = [], set()
    for x in items if isinstance(items, list) else []:
        x = " ".join(str(x).split())[:80]
        if x and x.lower() not in seen:
            seen.add(x.lower()); out.append(x)
    return out[:25]


def set_ingredient_amount(conn, meal_id: int, line: str, amount: str) -> dict:
    """'Meatballs' in Spaghetti becomes '1 bag Meatballs', so making it takes a bag out of the pantry by itself."""
    m = get_family_meal(conn, meal_id)
    if m is None:
        raise PantryError("no such meal")
    if line not in m["ingredients"]:
        raise PantryError("that meal has no such ingredient")
    a = units.parse(f"{amount} x")
    if a.num is None or a.num <= 0:
        raise PantryError("say how much, like '1 box' or '8 oz'")
    what = units.parse(line).rest
    new = f"{' '.join(amount.split())} {what}"[:80]
    lines = [new if x == line else x for x in m["ingredients"]]
    conn.execute("UPDATE family_meals SET ingredients=? WHERE id=?", (json.dumps(clean_ingredients(lines)), meal_id))
    return get_family_meal(conn, meal_id)


def add_family_meal(conn, *, name: str, kind: str = "home", notes: str | None = None,
                    ingredients: list[str] | None = None) -> dict:
    name = _clean_name(name)
    if kind not in MEAL_KINDS:
        raise PantryError(f"kind must be one of {', '.join(MEAL_KINDS)}")
    ing = json.dumps(clean_ingredients(ingredients)) if ingredients else None
    conn.execute("INSERT OR IGNORE INTO family_meals(name,kind,notes,ingredients) VALUES(?,?,?,?)", (name, kind, notes, ing))
    m = find_family_meal(conn, name)
    if ingredients and not m["ingredients"]:
        conn.execute("UPDATE family_meals SET ingredients=? WHERE id=?", (ing, m["id"]))
        m = get_family_meal(conn, m["id"])
    return m


def update_family_meal(conn, meal_id: int, *, name: str | None = None, kind: str | None = None,
                       ingredients: list[str] | None = None) -> dict | None:
    if get_family_meal(conn, meal_id) is None:
        return None
    if name is not None:
        conn.execute("UPDATE family_meals SET name=? WHERE id=?", (_clean_name(name), meal_id))
    if kind is not None:
        if kind not in MEAL_KINDS:
            raise PantryError(f"kind must be one of {', '.join(MEAL_KINDS)}")
        conn.execute("UPDATE family_meals SET kind=? WHERE id=?", (kind, meal_id))
    if ingredients is not None:
        conn.execute("UPDATE family_meals SET ingredients=? WHERE id=?", (json.dumps(clean_ingredients(ingredients)), meal_id))
    return get_family_meal(conn, meal_id)


def remove_family_meal(conn, meal_id: int) -> bool:
    return conn.execute("DELETE FROM family_meals WHERE id=?", (meal_id,)).rowcount > 0


def list_prefs(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM preferences ORDER BY kind, id")]


def add_pref(conn, *, kind: str, text: str) -> dict:
    if kind not in PREF_KINDS:
        raise PantryError(f"kind must be one of {', '.join(PREF_KINDS)}")
    text = _clean_name(text)
    cur = conn.execute("INSERT INTO preferences(kind,text) VALUES(?,?)", (kind, text))
    return dict(conn.execute("SELECT * FROM preferences WHERE id=?", (cur.lastrowid,)).fetchone())


def remove_pref(conn, pref_id: int) -> bool:
    return conn.execute("DELETE FROM preferences WHERE id=?", (pref_id,)).rowcount > 0


def local_today() -> str:
    return datetime.now(ZoneInfo("America/New_York")).date().isoformat()


def log_cooked(conn, name: str, rating: int | None = None, *, day: str | None = None, meal_id: int | None = None,
               plan_day: bool = False, by: str | None = None, auto: bool = False) -> dict:
    """Something was made (or ordered). Every made dinner is one row here: the planned one, the 8 PM one, and
    anything made outside the plan (cookies on a Sunday)."""
    name = _clean_name(name)
    cur = conn.execute("INSERT INTO meals_cooked(name,cooked_at,rating,day,meal_id,plan_day,made_by,auto) VALUES(?,?,?,?,?,?,?,?)",
                       (name, now(), rating, day or local_today(), meal_id, int(plan_day), _author(by), int(auto)))
    return dict(conn.execute("SELECT * FROM meals_cooked WHERE id=?", (cur.lastrowid,)).fetchone())


def recent_cooked(conn, days: int = 14) -> list[dict]:
    since = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [dict(r) for r in conn.execute("SELECT * FROM meals_cooked WHERE cooked_at>=? AND undone_at IS NULL ORDER BY cooked_at DESC", (since,))]


# ----------------------------------------------------- needs board

def _author(v) -> str | None:
    v = " ".join(str(v).split())[:40] if v else None
    return v or None


def board_list(conn, *, done_limit: int = 30) -> dict:
    """Open things first (oldest on top), then the most recently ticked-off ones."""
    open_ = [dict(r) for r in conn.execute("SELECT * FROM board_items WHERE done_at IS NULL ORDER BY id")]
    done = [dict(r) for r in conn.execute("SELECT * FROM board_items WHERE done_at IS NOT NULL ORDER BY done_at DESC, id DESC LIMIT ?", (done_limit,))]
    return {"open": open_, "done": done}


def board_add(conn, *, text: str, author: str | None = None) -> dict:
    text = " ".join((text or "").split())[:200]
    if not text:
        raise PantryError("write what is needed")
    dup = conn.execute("SELECT * FROM board_items WHERE done_at IS NULL AND lower(text)=lower(?)", (text,)).fetchone()
    if dup:                                      # same thing written twice is still one thing
        return dict(dup)
    cur = conn.execute("INSERT INTO board_items(text,author,created_at) VALUES(?,?,?)", (text, _author(author), now()))
    shop_add(conn, name=list_name(text), source="board", board_id=cur.lastrowid)     # the board feeds the shopping list
    return dict(conn.execute("SELECT * FROM board_items WHERE id=?", (cur.lastrowid,)).fetchone())


def board_update(conn, item_id: int, *, done: bool | None = None, text: str | None = None) -> dict | None:
    if conn.execute("SELECT 1 FROM board_items WHERE id=?", (item_id,)).fetchone() is None:
        return None
    if text is not None:
        text = " ".join(text.split())[:200]
        if not text:
            raise PantryError("write what is needed")
        conn.execute("UPDATE board_items SET text=? WHERE id=?", (text, item_id))
    if done is not None:
        conn.execute("UPDATE board_items SET done_at=? WHERE id=?", (now() if done else None, item_id))
        if done:
            conn.execute("UPDATE shopping_items SET status='got', got_at=? WHERE board_id=? AND status='open'", (now(), item_id))
        else:
            conn.execute("UPDATE shopping_items SET status='open', got_at=NULL WHERE board_id=? AND status='got'", (item_id,))
    return dict(conn.execute("SELECT * FROM board_items WHERE id=?", (item_id,)).fetchone())


def board_remove(conn, item_id: int, *, max_age_s: int | None = None) -> bool:
    """max_age_s limits removal to items added in the last few seconds (the tablet's 'undo')."""
    if max_age_s is not None:
        r = conn.execute("SELECT created_at FROM board_items WHERE id=?", (item_id,)).fetchone()
        if r is None:
            return False
        age = datetime.now(timezone.utc) - datetime.strptime(r[0], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if age.total_seconds() > max_age_s:
            raise PantryError("too late to undo; ask a grown-up to remove it")
    conn.execute("DELETE FROM shopping_items WHERE board_id=? AND status='open'", (item_id,))
    return conn.execute("DELETE FROM board_items WHERE id=?", (item_id,)).rowcount > 0


def board_clear_done(conn) -> int:
    return conn.execute("DELETE FROM board_items WHERE done_at IS NOT NULL").rowcount


# ------------------------------------------------------- shopping list

STORES = ("giant", "target", "walmart", "harris_teeter", "sams")

_ASK = re.compile(r"^(?:please\s+)?(?:(?:the\s+)?\w+\s+)?(?:need|needs|want|wants|are out of|is out of|ran out of|out of|get|buy)\s+"
                  r"(?:more\s+|some\s+|the\s+|a\s+|an\s+)*", re.I)
_TAIL = re.compile(r"\s*(?:again|please|asap|soon)?[\s.!?]*$", re.I)


def list_name(text: str) -> str:
    """'Kids want the strawberry yogurt again' -> 'strawberry yogurt'. Falls back to the text as written."""
    t = " ".join(text.split())
    t2 = _TAIL.sub("", _ASK.sub("", t, count=1)).strip()
    return (t2 or t)[:120]


def _store(v):
    v = (v or "").strip().lower() or None
    if v is not None and v not in STORES:
        raise PantryError(f"store must be one of {', '.join(STORES)} (or empty for any)")
    return v


def _shop_row(conn, sid):
    return row(conn.execute("SELECT * FROM shopping_items WHERE id=?", (sid,)).fetchone())


def shop_list(conn) -> dict:
    order = "ORDER BY CASE section " + " ".join(f"WHEN '{x}' THEN {n}" for n, x in enumerate(sections.SECTIONS)) + " END, id"
    q = "SELECT * FROM shopping_items WHERE status=? " + order
    rows = lambda st: [{**dict(r), "drink": sections.is_drink(r["name"])} for r in conn.execute(q, (st,))]
    return {"open": rows("open"), "got": rows("got")}


def shop_add(conn, *, name: str, store: str | None = None, qty_text: str | None = None, source: str = "manual",
             board_id: int | None = None, section: str | None = None) -> dict:
    name = _clean_name(name)
    key = normalize_key(name)
    dup = conn.execute("SELECT * FROM shopping_items WHERE status IN ('open','got') AND key=?", (key,)).fetchone()
    if dup:                                      # already on the list: keep one line
        if board_id and not dup["board_id"]:
            conn.execute("UPDATE shopping_items SET board_id=? WHERE id=?", (board_id, dup["id"]))
        return _shop_row(conn, dup["id"])
    section = section if section in sections.SECTIONS else sections.guess(name)
    cur = conn.execute("INSERT INTO shopping_items(name,key,section,store,qty_text,source,board_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (name, key, section, _store(store), _note(qty_text), source, board_id, now()))
    return _shop_row(conn, cur.lastrowid)


# ------------------------------------------------------- weekly regulars (staples)

WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DEFAULT_STAPLES_DAY = 4                          # Friday: the new ads start around then


def staples_day(conn) -> int:
    r = conn.execute("SELECT value FROM app_settings WHERE key='staples_day'").fetchone()
    try:
        d = int(json.loads(r[0])) if r else DEFAULT_STAPLES_DAY
    except (ValueError, TypeError):
        d = DEFAULT_STAPLES_DAY
    return d if 0 <= d <= 6 else DEFAULT_STAPLES_DAY


def set_staples_day(conn, day: int) -> int:
    if not isinstance(day, int) or not 0 <= day <= 6:
        raise PantryError("day must be 0 (Monday) to 6 (Sunday)")
    conn.execute("INSERT INTO app_settings(key,value) VALUES('staples_day',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (json.dumps(day),))
    return day


def staples_list(conn) -> dict:
    return {"items": [dict(r) for r in conn.execute("SELECT id,name,qty_text,last_added FROM staples ORDER BY id")],
            "day": staples_day(conn), "day_name": WEEKDAYS[staples_day(conn)]}


def staple_add(conn, *, name: str, qty_text: str | None = None) -> dict:
    name = _clean_name(name)
    key = normalize_key(name)
    r = conn.execute("SELECT id FROM staples WHERE key=?", (key,)).fetchone()
    if r is None:
        cur = conn.execute("INSERT INTO staples(name,key,qty_text,created_at) VALUES(?,?,?,?)", (name, key, _note(qty_text), now()))
        r = {"id": cur.lastrowid}
    return dict(conn.execute("SELECT id,name,qty_text,last_added FROM staples WHERE id=?", (r["id"],)).fetchone())


def staple_remove(conn, sid: int) -> bool:
    return conn.execute("DELETE FROM staples WHERE id=?", (sid,)).rowcount > 0


def staples_due(conn, today: date | None = None, *, force: bool = False) -> list[dict]:
    """Put each weekly regular on the list once per week, starting on the chosen weekday. Safe to call often: a
    regular added this week (or already on the list) is not added again. force=True adds them all now."""
    today = today or datetime.now(ZoneInfo("America/New_York")).date()
    due = today - timedelta(days=(today.weekday() - staples_day(conn)) % 7)       # most recent chosen weekday
    added = []
    for r in conn.execute("SELECT * FROM staples ORDER BY id").fetchall():
        if not force and r["last_added"] and r["last_added"] >= due.isoformat():
            continue
        line = shop_add(conn, name=r["name"], qty_text=r["qty_text"], source="weekly")
        conn.execute("UPDATE staples SET last_added=? WHERE id=?", (today.isoformat(), r["id"]))
        added.append(line)
    return added


def shop_update(conn, sid: int, **fields) -> dict | None:
    cur = _shop_row(conn, sid)
    if cur is None or cur["status"] == "bought":
        return None
    sets, vals = [], []
    if fields.get("name") is not None:
        name = _clean_name(fields["name"])
        sets += ["name=?", "key=?"]; vals += [name, normalize_key(name)]
    if "store" in fields:
        sets.append("store=?"); vals.append(_store(fields["store"]))
    if "qty_text" in fields:
        sets.append("qty_text=?"); vals.append(_note(fields["qty_text"]))
    if fields.get("section") is not None:
        if fields["section"] not in sections.SECTIONS:
            raise PantryError("unknown section")
        sets.append("section=?"); vals.append(fields["section"])
    if fields.get("got") is not None:
        got = bool(fields["got"])
        sets += ["status=?", "got_at=?"]; vals += ["got" if got else "open", now() if got else None]
        if cur["board_id"]:                        # ticking it off in the store ticks it off the board too
            conn.execute("UPDATE board_items SET done_at=? WHERE id=?", (now() if got else None, cur["board_id"]))
    if sets:
        conn.execute(f"UPDATE shopping_items SET {', '.join(sets)} WHERE id=?", (*vals, sid))
    return _shop_row(conn, sid)


def shop_remove(conn, sid: int) -> bool:
    return conn.execute("DELETE FROM shopping_items WHERE id=? AND status IN ('open','got')", (sid,)).rowcount > 0


def shop_finish(conn, pantry: list[dict]) -> dict:
    """End of a trip: everything in the cart becomes purchase history; the picked ones go into the pantry.
    pantry = [{"id": shopping id, "location": "fridge"}, ...]"""
    got = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM shopping_items WHERE status='got'")}
    added = 0
    for p in pantry[:200]:
        r = got.get(int(p.get("id", 0)))
        if r is None or sections.is_drink(r["name"]):
            continue
        a = units.parse(r["qty_text"] or "")                 # "2 gallons" is an amount; "for Sat: Spaghetti" isn't
        amount = a.num is not None and not a.rest.lower().startswith("for ")
        add_or_merge(conn, name=r["name"], location=p.get("location") or sections.HOME.get(r["section"], "pantry"),
                     qty_num=a.num if amount else 1, qty_unit=a.unit if amount else None,
                     purchased_at=now()[:10], source="shopping")
        added += 1
    n = conn.execute("UPDATE shopping_items SET status='bought' WHERE status='got'").rowcount
    return {"bought": n, "added_to_pantry": added}


# ---------------------------------------------------------------- chat

CHAT_THREADS = ("main", "add")           # the Ollie tab, and the small chat on the Add screens (kept apart)
# Each person has their own conversation with Ollie (by the name they post as); what Ollie changes is still the family's.


def _owner(v) -> tuple[str, tuple]:
    """SQL matching one person's messages (any case), or the no-name ones."""
    v = _author(v)
    return ("owner = ? COLLATE NOCASE", (v,)) if v else ("owner IS NULL", ())


def _thread(v) -> str:
    return v if v in CHAT_THREADS else "main"


def chat_list(conn, *, limit: int = 60, thread: str = "main", owner: str | None = None) -> list[dict]:
    who, args = _owner(owner)
    rows = [dict(r) for r in conn.execute(f"SELECT * FROM chat_messages WHERE thread=? AND {who} ORDER BY id DESC LIMIT ?",
                                          (_thread(thread), *args, limit))][::-1]
    for r in rows:
        r["actions"] = json.loads(r["actions"]) if r["actions"] else []
    return rows


def chat_add(conn, *, role: str, text: str, author: str | None = None, actions: list[dict] | None = None,
             thread: str = "main", reply_to: int | None = None, owner: str | None = None) -> dict:
    text = (text or "").strip()[:4000]
    if not text:
        raise PantryError("write a message")
    cur = conn.execute("INSERT INTO chat_messages(role,author,text,actions,created_at,thread,reply_to,owner) VALUES(?,?,?,?,?,?,?,?)",
                       (role, _author(author), text, json.dumps(actions) if actions else None, now(), _thread(thread), reply_to,
                        _author(owner if owner is not None else author)))
    r = dict(conn.execute("SELECT * FROM chat_messages WHERE id=?", (cur.lastrowid,)).fetchone())
    r["actions"] = actions or []
    return r


def chat_resolve(conn, message_id: int) -> bool:
    return conn.execute("UPDATE chat_messages SET actions=NULL WHERE id=?", (message_id,)).rowcount > 0


def chat_delete(conn, message_id: int) -> list[int]:
    """Remove a message. Someone's message takes Ollie's answer to it along (older answers, saved before replies were
    linked, are the Ollie messages right after it). Returns the ids removed; empty if there was no such message."""
    m = conn.execute("SELECT id, role, thread, owner FROM chat_messages WHERE id=?", (message_id,)).fetchone()
    if m is None:
        return []
    ids = [m["id"]]
    if m["role"] == "user":
        ids += [r[0] for r in conn.execute("SELECT id FROM chat_messages WHERE reply_to=?", (m["id"],))]
        who, args = _owner(m["owner"])
        for r in conn.execute(f"SELECT id, role, reply_to FROM chat_messages WHERE thread=? AND {who} AND id>? ORDER BY id",
                              (m["thread"], *args, m["id"])):
            if r["role"] != "assistant" or r["reply_to"] is not None:
                break
            ids.append(r["id"])
    conn.executemany("DELETE FROM chat_messages WHERE id=?", [(i,) for i in ids])
    return sorted(set(ids))


def chat_clear(conn, thread: str = "main", owner: str | None = None) -> int:
    """Clear one person's conversation; everyone else's stays."""
    who, args = _owner(owner)
    return conn.execute(f"DELETE FROM chat_messages WHERE thread=? AND {who}", (_thread(thread), *args)).rowcount


# --------------------------------------------------------------- usage

def log_usage(conn, *, feature: str, model: str, input_tokens: int, output_tokens: int, est_cost: float) -> None:
    conn.execute("INSERT INTO usage_log(ts,feature,model,input_tokens,output_tokens,est_cost) VALUES(?,?,?,?,?,?)",
                 (now(), feature, model, input_tokens, output_tokens, est_cost))


def spend_today(conn) -> float:
    day = now()[:10]
    r = conn.execute("SELECT COALESCE(SUM(est_cost),0) FROM usage_log WHERE ts>=?", (day,)).fetchone()
    return float(r[0])


def calls_today(conn, prefix: str = "vision_") -> int:
    r = conn.execute("SELECT COUNT(*) FROM usage_log WHERE ts>=? AND feature LIKE ?", (now()[:10], prefix + "%")).fetchone()
    return int(r[0])


def usage_summary(conn, days: int = 30) -> list[dict]:
    since = datetime.now(timezone.utc).timestamp() - days * 86400
    since_s = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [dict(r) for r in conn.execute(
        "SELECT feature, model, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, "
        "ROUND(SUM(est_cost),4) AS est_cost FROM usage_log WHERE ts>=? GROUP BY feature, model ORDER BY est_cost DESC",
        (since_s,))]

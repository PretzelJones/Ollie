"""Amounts in plain code: how much a pantry item holds and what a recipe line asks for.

A pantry item is either packaged (qty_num boxes/cans/jars, with pkg_size/pkg_unit = what ONE package holds, if known)
or loose (qty_num in a weight, a volume, or a count). Recipes can ask in any of those ('1 box spaghetti',
'8 oz spaghetti', '2 eggs'); amount_in() answers "how much of that unit does this item hold?", or None when it can't
be worked out (then the app asks the family once, instead of guessing).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from fractions import Fraction

# Base units: weights in ounces, volumes in fluid ounces, counts in pieces.
WEIGHT = {"oz": 1.0, "lb": 16.0, "g": 0.035274, "kg": 35.274}
VOLUME = {"fl oz": 1.0, "cup": 8.0, "tbsp": 0.5, "tsp": 1 / 6, "ml": 0.033814, "l": 33.814, "pint": 16.0, "quart": 32.0,
          "gallon": 128.0}
COUNT = {"ct": 1.0, "dozen": 12.0}
PACKAGES = ("box", "can", "jar", "bag", "bottle", "carton", "package", "tub", "loaf", "packet", "canister", "container",
            "pouch", "tube", "roll", "sleeve", "bunch", "head", "case", "envelope", "block")

_ALIASES = {
    "oz": "oz", "ounce": "oz", "onz": "oz", "wt oz": "oz", "net wt oz": "oz",
    "fl oz": "fl oz", "floz": "fl oz", "fluid ounce": "fl oz", "fl": "fl oz",
    "lb": "lb", "lbs": "lb", "pound": "lb", "#": "lb",
    "g": "g", "gram": "g", "gr": "g", "kg": "kg", "kilogram": "kg",
    "ml": "ml", "milliliter": "ml", "millilitre": "ml", "l": "l", "liter": "l", "litre": "l",
    "cup": "cup", "c": "cup", "tbsp": "tbsp", "tablespoon": "tbsp", "tbs": "tbsp", "tbl": "tbsp",
    "tsp": "tsp", "teaspoon": "tsp", "pint": "pint", "pt": "pint", "quart": "quart", "qt": "quart",
    "gallon": "gallon", "gal": "gallon",
    "ct": "ct", "count": "ct", "each": "ct", "ea": "ct", "pc": "ct", "pcs": "ct", "piece": "ct", "whole": "ct",
    "dozen": "dozen", "doz": "dozen",
    "pkg": "package", "pack": "package", "packages": "package", "pk": "package", "sleeve": "sleeve",
    "btl": "bottle", "cont": "container", "ctn": "carton",
}

# Ounces of weight per fluid ounce, for recipes that measure dry food in cups ('2 cups flour' from a 5 lb bag).
_DENSITY = [("powdered sugar", 0.5), ("brown sugar", 0.94), ("sugar", 0.875), ("flour", 0.53), ("chocolate chip", 0.75),
            ("oat", 0.4), ("cocoa", 0.375), ("rice", 0.81), ("shredded", 0.5), ("peanut butter", 1.125), ("honey", 1.5),
            ("syrup", 1.375), ("butter", 1.0), ("shortening", 0.85), ("oil", 0.92), ("cornstarch", 0.55),
            ("bread crumb", 0.45), ("breadcrumb", 0.45), ("pasta", 0.45), ("macaroni", 0.45)]


def _singular(w: str) -> str:
    if w in ("glass", "gas", "lbs", "pcs"):
        return w
    if w.endswith(("xes", "ches", "shes")):
        return w[:-2]
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 2:
        return w[:-1]
    return w


def canon(unit: str | None) -> str | None:
    """'Oz', 'ounces', 'fl. oz.', 'Boxes', 'pkg' -> 'oz', 'oz', 'fl oz', 'box', 'package'. Any other word is kept
    (lower case, singular): it is a count of pieces ('eggs', 'buns', 'sticks')."""
    u = re.sub(r"[^a-z# ]", " ", (unit or "").lower())
    u = " ".join(u.split())
    if not u:
        return None
    if u in _ALIASES:
        return _ALIASES[u]
    s = " ".join(_singular(w) for w in u.split())
    if s in _ALIASES:
        return _ALIASES[s]
    if s in PACKAGES or s in WEIGHT or s in VOLUME or s in COUNT:
        return s
    return s[:20]


def kind(unit: str | None) -> str | None:
    """weight, volume, count, package or None (no unit)."""
    u = canon(unit)
    if u is None:
        return None
    if u in WEIGHT:
        return "weight"
    if u in VOLUME:
        return "volume"
    if u in PACKAGES:
        return "package"
    return "count"


def to_base(n: float, unit: str | None) -> float | None:
    """An amount in its kind's base unit (oz, fl oz or pieces). None for packages and no unit."""
    u = canon(unit)
    f = WEIGHT.get(u) or VOLUME.get(u) or COUNT.get(u)
    if f is None and kind(u) == "count":
        f = 1.0
    return n * f if f is not None and n is not None else None


def density(name: str) -> float:
    n = (name or "").lower()
    return next((d for k, d in _DENSITY if k in n), 1.0)


def convert(amount: float, frm: str, to: str, name: str = "") -> float | None:
    """Between base units of two kinds: weight<->volume uses a rough density, counts never convert."""
    if frm == to:
        return amount
    if {frm, to} == {"weight", "volume"}:
        d = density(name)
        return amount * d if frm == "volume" else amount / d
    return None


# ------------------------------------------------------------------ recipe lines

@dataclass
class Amount:
    num: float | None
    unit: str | None              # canonical unit, None = a bare count ("2 eggs")
    rest: str                     # what it is: "spaghetti sauce"
    size_num: float | None = None # "2 (15 oz) cans": the size of one can
    size_unit: str | None = None


_NUM = r"(?:\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?|[½⅓⅔¼¾⅛])"
_VULGAR = {"½": 0.5, "⅓": 1 / 3, "⅔": 2 / 3, "¼": 0.25, "¾": 0.75, "⅛": 0.125}
_UNIT_WORD = r"(?:fl\.?\s*oz\.?|fluid\s+ounces?|[a-zA-Z#]+\.?)"


def _number(raw: str) -> float | None:
    raw = raw.strip()
    m = re.fullmatch(r"(\d+)\s*([½⅓⅔¼¾⅛])", raw)
    if m:
        return int(m.group(1)) + _VULGAR[m.group(2)]
    if raw in _VULGAR:
        return _VULGAR[raw]
    try:
        return float(sum(Fraction(p) for p in raw.split()))
    except (ValueError, ZeroDivisionError):
        return None


def parse(text: str) -> Amount:
    """'3 pounds spaghetti sauce' -> Amount(3, 'lb', 'spaghetti sauce'); '1 box spaghetti' -> (1, 'box', 'spaghetti');
    '2 eggs' -> (2, None, 'eggs'); 'a jar of pasta sauce' -> (1, 'jar', ...); 'meatballs' -> (None, None, 'meatballs')."""
    t = " ".join((text or "").split())
    t = re.sub(r"^(?:an?|one)\s+(?=[a-z])", "1 ", t, flags=re.I)
    t = re.sub(r"^half\s+(?:an?\s+)?", "0.5 ", t, flags=re.I)
    m = re.match(rf"^({_NUM}(?:\s*[½⅓⅔¼¾⅛])?)\s*(?:-\s*{_NUM}\s*)?(.*)$", t)
    if not m:
        return Amount(None, None, t)
    num = _number(m.group(1))
    rest = m.group(2).strip()
    if num is None:
        return Amount(None, None, t)
    size_num = size_unit = None
    sm = re.match(rf"^\(\s*({_NUM})\s*({_UNIT_WORD})\s*\)\s*(.*)$", rest)          # "2 (15 oz) cans black beans"
    if sm and kind(sm.group(2)) in ("weight", "volume"):
        size_num, size_unit, rest = _number(sm.group(1)), canon(sm.group(2)), sm.group(3)
    um = re.match(rf"^({_UNIT_WORD})\s*(?:of\s+)?(.*)$", rest)
    unit = None
    if um:
        word = um.group(1)
        c = canon(word)
        if c in WEIGHT or c in VOLUME or c in COUNT or c in PACKAGES or c == "stick":
            unit, rest = c, um.group(2).strip() or rest
    if unit == "stick":
        if re.search(r"butter|margarine", rest, re.I):
            num, unit = num * 4, "oz"                  # a stick of butter is 4 oz
        else:
            unit = None
    return Amount(num, unit, rest or t, size_num, size_unit)


# ------------------------------------------------------------------ pantry items

def _q(item: dict) -> float | None:
    q = item.get("qty_num")
    return float(q) if q is not None else None


def total_base(item: dict, want: str) -> float | None:
    """Everything the item holds, in the base unit of `want` (weight -> oz, volume -> fl oz, count -> pieces)."""
    q = _q(item)
    if q is None:
        return None
    ik = kind(item.get("qty_unit"))
    if ik == "package":
        if not item.get("pkg_size"):
            return None
        sk = kind(item.get("pkg_unit")) or "count"
        size = to_base(float(item["pkg_size"]), item.get("pkg_unit") or "ct")
        return convert(q * size, sk, want, item.get("name", "")) if size is not None else None
    if ik in ("weight", "volume"):
        return convert(to_base(q, item["qty_unit"]), ik, want, item.get("name", ""))
    return q if want == "count" else None            # loose pieces ("2 bell peppers", "18 eggs")


def amount_in(item: dict, need: Amount) -> float | None:
    """How many of the recipe's unit the item holds, or None if the two can't be compared (no package size, etc.)."""
    q = _q(item)
    if q is None or need.num is None:
        return None
    nk = kind(need.unit) or "count"
    if nk == "package":
        if kind(item.get("qty_unit")) == "package":
            return q                                   # a box is a box (bag, jar...): the family counts packages
        size_num, size_unit = need.size_num, need.size_unit
        if not size_num and item.get("pkg_size"):
            size_num, size_unit = item["pkg_size"], item.get("pkg_unit")
        sk = kind(size_unit)
        if not size_num or sk not in ("weight", "volume", "count"):
            return None
        tb = total_base(item, sk)
        per = to_base(float(size_num), size_unit)
        return tb / per if tb is not None and per else None
    tb = total_base(item, nk)
    if tb is None:
        return None
    if nk == "count":
        return tb / COUNT.get(need.unit, 1.0)
    return tb / (WEIGHT.get(need.unit) or VOLUME.get(need.unit))


def take(item: dict, need: Amount) -> tuple[float, float] | None:
    """What using `need` does to the item: (qty_num after, how much of the need it covered in the need's unit).
    None if it can't be worked out."""
    holds = amount_in(item, need)
    q = _q(item)
    if holds is None or not holds or q is None:
        return None
    used = min(holds, need.num)
    after = max(0.0, q - q * used / holds)
    return round(after, 3), used


# ------------------------------------------------------------------ display

def _fmt(n: float) -> str:
    if n is None:
        return ""
    whole, frac = int(n), n - int(n)
    for f, s in ((0.25, "¼"), (0.5, "½"), (0.75, "¾"), (1 / 3, "⅓"), (2 / 3, "⅔")):
        if abs(frac - f) < 0.02:
            return f"{whole}{s}" if whole else s
    return f"{round(n, 2):g}"


def plural(unit: str, n: float) -> str:
    if unit in WEIGHT or unit in VOLUME or unit in ("ct",):
        return unit
    if n is not None and n <= 1:
        return unit
    if unit in ("loaf", "half", "leaf"):
        return unit[:-1] + "ves"
    if unit.endswith(("x", "ch", "sh")):
        return unit + "es"
    return unit + "s"


def _left(n: float) -> str:
    """'19.92 oz left' reads as '20 oz left'; small amounts keep quarters."""
    return _fmt(round(n) if n >= 4 else round(n * 4) / 4)


def size_text(item: dict) -> str:
    s = item.get("pkg_size")
    return f"{_fmt(float(s))} {item.get('pkg_unit') or ''}".strip() if s else ""


def describe(item: dict) -> str:
    """'2 boxes · 16 oz each', '12 oz left', '½ jar', '4 lb', '18 eggs'. Empty when nothing is known."""
    q = _q(item)
    u = canon(item.get("qty_unit"))
    if q is None:
        return ""
    k = kind(u)
    if k == "package":
        size = size_text(item)
        whole = abs(q - round(q)) < 0.02
        if whole:
            n = int(round(q))
            return f"{n} {plural(u, n)}" + (f" · {size}{' each' if n > 1 else ''}" if size else "")
        if size:
            left = q * float(item["pkg_size"])
            extra = f" in {math.ceil(q)} {plural(u, math.ceil(q))}" if q > 1 else ""
            return f"{_left(left)} {item.get('pkg_unit') or ''} left".replace("  ", " ") + extra
        return f"{_fmt(q)} {plural(u, q)}"
    if k in ("weight", "volume"):
        return f"{_fmt(q)} {u}"
    if u in (None, "ct"):
        return _fmt(q)
    return f"{_fmt(q)} {plural(u, q)}"

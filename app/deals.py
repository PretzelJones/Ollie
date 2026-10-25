"""This week's sale prices from the stores' weekly ads, matched against the shopping list and the things the family
usually buys. Ads come from Flipp (the service behind most US weekly circulars), read like their own app does:
a handful of requests a day. Ads only carry SALE prices; everyday shelf prices are not here.

Run by the daily timer:  python -m app.deals refresh"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import core, db, sections
from .config import Settings

log = logging.getLogger("meals.deals")

BASE = "https://backflipp.wishabi.com/flipp"
MERCHANTS = {"Giant Food": "giant", "Target": "target", "Walmart": "walmart", "Harris Teeter": "harris_teeter",
             "Sam's Club": "sams"}
PETS = {"dog", "cat", "pet", "puppy", "kitten", "bone", "litter"}
MAX_DETAILS = 450          # item-detail lookups per refresh: matches first, then the rest of the grocery items


def http_json(url: str, timeout: int = 20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (family pantry app)", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


# --------------------------------------------------------------- matching

ALIASES = {"coke": ["coca", "cola"]}                       # what the family says vs. what the ad says


def _words(text: str) -> list[str]:
    out = []
    for w in re.sub(r"[^a-z0-9 ]+", " ", text.lower().replace("‑", "-").replace("-", " ")).split():
        if w in ALIASES:
            out += ALIASES[w]
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("es") and len(w) > 4 and w[-3] in "sxz":
            w = w[:-2]
        elif w.endswith("s") and not w.endswith("ss") and len(w) > 3:
            w = w[:-1]
        out.append(w)
    return out


FOOD_WORDS = {w for word in sections._SINGLE for w in _words(word)}     # same spelling rules as the matching


def match(term: str, ads: list[dict]) -> list[dict]:
    """Ads for a list line. 'exact' = every word of the term is in the ad name and it's the same kind of thing
    ('milk' never matches 'milk chocolate'); 'similar' = same last word and aisle ('strawberry yogurt' -> any yogurt)."""
    tw = _words(term)
    if not tw:
        return []
    sec = sections.guess(term)
    out = []
    for a in ads:
        aw = set(_words(a["name"]))
        if aw & PETS and not set(tw) & PETS:                  # "Milk-Bone Dog Biscuits" is not milk
            continue
        if sec != "other" and sections.guess(a["name"]) != sec:
            continue
        if "zero" in tw and len(tw) > 1:                      # "Pepsi zero": a Pepsi ad counts, an ad that says Zero is a sure match
            need = set(tw) - {"zero", "sugar"}
            if need <= aw:
                out.append({**a, "match": "exact" if "zero" in aw else "similar"})
        elif set(tw) <= aw:
            out.append({**a, "match": "exact"})
        elif len(tw) > 1 and tw[-1] in aw and tw[-1] in FOOD_WORDS:      # "yogurt" yes, "delights" no
            out.append({**a, "match": "similar"})
    out.sort(key=lambda a: (a["match"] != "exact", a["price"]))
    return out


# ----------------------------------------------------------------- storage

def current_ads(conn) -> list[dict]:
    today = core.now()
    return [dict(r) for r in conn.execute("SELECT * FROM ad_items WHERE valid_to IS NULL OR valid_to >= ? ORDER BY price",
                                          (today,))]


def usual_terms(conn, days: int = 180) -> list[str]:
    """Things the family buys: past shopping trips and board requests (newest first, no repeats)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    names = [r[0] for r in conn.execute("SELECT name FROM shopping_items WHERE status='bought' AND created_at>=? ORDER BY id DESC", (since,))]
    names += [core.list_name(r[0]) for r in conn.execute("SELECT text FROM board_items WHERE created_at>=? ORDER BY id DESC", (since,))]
    seen, out = set(), []
    for n in names:
        k = core.normalize_key(n)
        if k and k not in seen:
            seen.add(k); out.append(n)
    return out[:60]


def _utc(ts: str | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


def refresh(conn, settings: Settings, fetch=None, pause: float = 0.6) -> dict:
    """Download the current weekly ads for our stores, then fill in size/unit details for items that match the list
    or the usuals. Old flyers are dropped. Returns counts."""
    fetch = fetch or http_json                    # looked up at call time, so tests can swap it
    q = urllib.parse.urlencode({"locale": "en-us", "postal_code": settings.zip_code})
    data = fetch(f"{BASE}/flyers?{q}")
    flyers = data.get("flyers", data) if isinstance(data, dict) else data
    keep, n_items = [], 0
    for f in flyers:
        store = MERCHANTS.get(f.get("merchant"))
        if not store or not f.get("id"):
            continue
        fid = int(f["id"]); keep.append(fid)
        if conn.execute("SELECT 1 FROM ad_flyers WHERE id=?", (fid,)).fetchone():
            continue                                          # already have this week's ad
        time.sleep(pause)
        items = fetch(f"{BASE}/flyers/{fid}?locale=en-us").get("items", [])
        conn.execute("INSERT INTO ad_flyers(id,store,title,valid_from,valid_to,fetched_at) VALUES(?,?,?,?,?,?)",
                     (fid, store, f.get("name"), _utc(f.get("valid_from")), _utc(f.get("valid_to")), core.now()))
        for it in items:
            try:
                price = float(it.get("price") or "")
            except ValueError:
                continue                                      # price only in the picture ("2 for $5"): skip
            if price <= 0 or not it.get("name") or not it.get("id"):
                continue
            conn.execute("INSERT OR REPLACE INTO ad_items(id,flyer_id,store,name,price,valid_to) VALUES(?,?,?,?,?,?)",
                         (int(it["id"]), fid, store, " ".join(str(it["name"]).split())[:200], price, _utc(it.get("valid_to"))))
            n_items += 1
    if keep:
        marks = ",".join("?" * len(keep))
        conn.execute(f"DELETE FROM ad_flyers WHERE id NOT IN ({marks})", keep)
    conn.execute("DELETE FROM ad_flyers WHERE valid_to < ?", (core.now(),))

    # Details (size, "/lb.") for what matches the list or the usuals first, then the other grocery items so the full
    # ads read right too. Each item is looked up once per week (its flyer's lifetime); TVs and sofas are skipped.
    ads = current_ads(conn)
    terms = [i["name"] for i in core.shop_list(conn)["open"]] + usual_terms(conn)
    wanted = list(dict.fromkeys(a["id"] for t in terms for a in match(t, ads) if not a["detail_done"]))
    wanted += [a["id"] for a in ads if not a["detail_done"] and a["id"] not in set(wanted) and sections.guess(a["name"]) != "other"]
    n_details = 0
    for aid in wanted[:MAX_DETAILS]:
        time.sleep(pause)
        try:
            d = fetch(f"{BASE}/items/{aid}?locale=en-us")
        except Exception as exc:                              # one bad item never stops the refresh
            log.warning("ad item %s: %s", aid, exc)
            continue
        d = d.get("item", d) if isinstance(d, dict) else {}
        unit = " ".join(x for x in (d.get("pre_price_text"), d.get("post_price_text")) if x) or None
        conn.execute("UPDATE ad_items SET unit_text=?, size_text=?, sale_story=?, url=?, detail_done=1 WHERE id=?",
                     (unit, size_of(d.get("description")), (d.get("sale_story") or None)[:160] if d.get("sale_story") else None,
                      product_url(d.get("ttm_url")), aid))
        n_details += 1
    conn.execute("INSERT INTO usage_log(ts,feature,model,input_tokens,output_tokens,est_cost) VALUES(?,?,?,?,?,?)",
                 (core.now(), "deals_refresh", "flipp", 0, 0, 0.0))
    return {"flyers": len(keep), "new_items": n_items, "details": n_details}


_SIZE = re.compile(r"\d[\d./ -]*\s*(?:fl\.?\s*)?(?:oz|lb|lbs|ct|count|pk|pack|gal|gallon|qt|l|ml|roll|rolls|mega roll|double roll)\b\.?", re.I)


def size_of(desc: str | None) -> str | None:
    """Short size text: keep short descriptions, pull '12 oz.' out of long marketing blurbs."""
    if not desc:
        return None
    desc = " ".join(desc.split())
    if len(desc) <= 50:
        return desc
    m = _SIZE.search(desc)
    return m.group(0).strip() if m else None


def last_refresh(conn) -> str | None:
    r = conn.execute("SELECT MAX(ts) FROM usage_log WHERE feature='deals_refresh'").fetchone()
    return r[0] if r else None


# ------------------------------------------------------------------ links to the store's own site

# Walmart and Sam's ads carry the product page itself. The others only point at a general savings page, so the app
# opens the store's own search for the item instead.
_PRODUCT_PAGE = re.compile(r"^https?://(?:www\.)?(?:walmart\.com|samsclub\.com)/ip/", re.I)
SEARCH = {"harris_teeter": "https://www.harristeeter.com/search?query={q}",
          "giant": "https://giantfood.com/product-search/{q}",
          "target": "https://www.target.com/s?searchTerm={q}",
          "walmart": "https://www.walmart.com/search?q={q}",
          "sams": "https://www.samsclub.com/s/{q}"}


def product_url(url: str | None) -> str | None:
    """The ad's link, kept only when it's the product's own page (tracking codes dropped)."""
    if not url or not _PRODUCT_PAGE.match(url):
        return None
    return url.split("?")[0].replace("http://", "https://")[:300]


def search_words(name: str) -> str:
    """'14.5 - 15 oz Hunt's or 10 oz. Rotel Can Tomatoes' -> "Hunt's or Rotel Can Tomatoes": what to type in the store's search."""
    t = _SIZE.sub(" ", name)
    t = re.sub(r"^\s*(?:farmers market|harris teeter|giant|good & gather|great value|member's mark)\s+", "", t, flags=re.I)
    return " ".join(t.split())[:100] or name[:100]


def link(a: dict) -> tuple[str | None, str | None]:
    """(url, 'product' | 'search') for an ad item."""
    if a.get("url"):
        return a["url"], "product"
    tpl = SEARCH.get(a["store"])
    return (tpl.format(q=urllib.parse.quote(search_words(a["name"]))), "search") if tpl else (None, None)


# ------------------------------------------------------------------ report

def _deal(a: dict) -> dict:
    url, kind = link(a)
    return {**{k: a[k] for k in ("id", "store", "name", "price", "unit_text", "size_text", "sale_story", "valid_to", "match")},
            "link": url, "link_kind": kind}


def report(conn) -> dict:
    """What the app shows: deals per list line, a per-store summary for the list, and deals on usuals not on the list."""
    ads = current_ads(conn)
    open_ = core.shop_list(conn)["open"]
    lines, summary = {}, {s: {"on_sale": 0, "items": []} for s in core.STORES}
    for i in open_:
        hits = match(i["name"], ads)
        best = {}
        for a in hits:                                         # cheapest exact (else similar) ad per store
            if a["store"] not in best:
                best[a["store"]] = a
        lines[i["id"]] = [_deal(a) for a in sorted(best.values(), key=lambda a: (a["match"] != "exact", a["price"]))]
        for s, a in best.items():
            if a["match"] == "exact":
                summary[s]["on_sale"] += 1
                summary[s]["items"].append(i["name"])
    on_list = {core.normalize_key(i["name"]) for i in open_}
    usuals = []
    for t in usual_terms(conn):
        if core.normalize_key(t) in on_list:
            continue
        hits = [a for a in match(t, ads) if a["match"] == "exact"]
        if hits:
            usuals.append({"term": t, "deals": [_deal(a) for a in hits[:4]]})
    return {"updated": last_refresh(conn), "list_size": len(open_), "lines": lines, "summary": summary,
            "usuals": usuals[:20], "has_ads": bool(ads)}


def store_ad(conn, store: str) -> dict:
    """One store's whole current ad, grouped by aisle (things that aren't groceries go last)."""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM ad_items WHERE store=? AND (valid_to IS NULL OR valid_to >= ?) ORDER BY name COLLATE NOCASE",
        (store, core.now()))]
    groups: dict[str, list] = {k: [] for k in sections.SECTIONS}
    for a in rows:
        groups[sections.guess(a["name"])].append({**_deal({**a, "match": None}), "section": sections.guess(a["name"])})
    return {"store": store, "count": len(rows), "groups": [{"section": k, "label": sections.LABELS[k], "items": v}
                                                            for k, v in groups.items() if v]}


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if argv[1:2] != ["refresh"]:
        print("usage: python -m app.deals refresh")
        return 2
    s = Settings()
    conn = db.connect(s.db_path)
    print(json.dumps(refresh(conn, s)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

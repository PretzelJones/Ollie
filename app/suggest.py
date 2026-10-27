"""'What's for dinner?': build a small context from the pantry and family lists, ask a light model for 2-3 ideas,
and fall back to plain code (recent favorites) if the model is unavailable. The model only suggests; it changes nothing."""
from __future__ import annotations

import random
import tempfile

from . import core, plan
from .claude import extract_json, run_claude
from .config import Settings

MOODS = ("normal", "quicker", "different", "low_energy")

SYSTEM = (
    "You help a busy family decide what to cook for dinner tonight. Calm and simple beats clever. "
    "Reply with ONLY a JSON object, no other text."
)

MOOD_NOTES = {
    "normal": "Pick 3 good options for tonight.",
    "quicker": "They want something QUICKER: every option must take about 30 minutes or less.",
    "different": "They want something DIFFERENT from what they were just shown (listed under 'Already shown'). Pick 3 new ones.",
    "low_energy": "They are out of energy tonight: pick 2 very easy options (minimal effort and cleanup; a takeout favorite is fine).",
}


def pantry_text(conn) -> str:
    items = core.list_items(conn, limit=2000)
    by_loc: dict[str, list[str]] = {}
    for i in items:
        qty = " ".join(str(x) for x in (f"{i['qty_num']:g}" if i["qty_num"] is not None else "", i["qty_unit"] or "") if x)
        by_loc.setdefault(i["location"], []).append(i["name"] + (f" ({qty})" if qty else ""))
    return "\n".join(f"- {loc}: " + "; ".join(v) for loc, v in sorted(by_loc.items())) or "- (nothing recorded yet)"


def have_text(conn) -> str:
    """Pantry tracking off: what we probably have instead of a pantry list."""
    parts = [("always on hand", plan.on_hand(conn)), ("to use up this week", [u["name"] for u in plan.use_up(conn)]),
             ("bought in the last few days", [b["name"] for b in plan.bought_lately(conn)])]
    return "\n".join(f"- {k}: " + "; ".join(v) for k, v in parts if v) or "- (nothing known: assume the basics only)"


def build_context(conn, mood: str, exclude: list[str]) -> str:
    tracked = plan.tracking(conn)
    pantry = pantry_text(conn) if tracked else have_text(conn)
    meals = core.list_family_meals(conn)
    fam = {k: [m["name"] for m in meals if m["kind"] == k] for k in core.MEAL_KINDS}
    recent = core.recent_cooked(conn, 14)
    prefs = core.list_prefs(conn)
    lines = [
        MOOD_NOTES.get(mood, MOOD_NOTES["normal"]),
        "",
        "PANTRY (what is in the house; the list may be incomplete):" if tracked else
        "WHAT WE PROBABLY HAVE (no full pantry list is kept, so this is a guess):", pantry,
        "",
        "FAMILY MEALS they already like and make: " + "; ".join(fam["home"] + fam["breakfast_dinner"]) if fam["home"] or fam["breakfast_dinner"] else "FAMILY MEALS: none recorded yet.",
        "TAKEOUT favorites: " + "; ".join(fam["takeout"]) if fam["takeout"] else "",
        "",
        "COOKED RECENTLY (avoid repeating): " + ("; ".join(f"{r['name']} ({r['cooked_at'][:10]})" for r in recent) or "nothing logged"),
        "ALREADY SHOWN: " + ("; ".join(exclude) or "nothing"),
    ]
    for kind, label in (("allergy", "ALLERGIES (never suggest anything containing these)"), ("avoid", "FOODS TO AVOID"),
                        ("like", "LIKES"), ("note", "NOTES")):
        texts = [p["text"] for p in prefs if p["kind"] == kind]
        if texts:
            lines.append(f"{label}: " + "; ".join(texts))
    house = [r for r in plan.list_plan_rules(conn) if plan.applies(r, core.local_today())]
    if house:
        lines.append("HOUSE RULES for planning (follow them when they apply to tonight): " + "; ".join(r["text"] for r in house))
    lines += [
        "",
        ("Rules: prefer the family's own meals, especially ones they can make from what is in the pantry. A new idea is fine only if it is simple "
         "and uses mostly pantry items. Only list an ingredient under 'have' if it appears in the PANTRY list; otherwise put it under 'missing'. "
         if tracked else
         "Rules: prefer the family's own meals, and ones that use the things to use up. A new idea is fine only if it is simple. Only list "
         "an ingredient under 'have' if it appears under WHAT WE PROBABLY HAVE; otherwise put it under 'missing'. ")
        + 
        "If you are unsure an ingredient is safe for the allergies listed, leave the meal out. Keep descriptions to one short sentence.",
        'Reply as {"suggestions":[{"name":str,"why":str,"minutes":int,"have":[str],"missing":[str],"takeout":bool}]}.',
    ]
    return "\n".join(x for x in lines if x is not None)


def clean(raw: list, limit: int = 3) -> list[dict]:
    out = []
    for r in raw if isinstance(raw, list) else []:
        if not isinstance(r, dict) or not isinstance(r.get("name"), str) or not r["name"].strip():
            continue
        def strs(v): return [str(x)[:60] for x in v][:12] if isinstance(v, list) else []
        try:
            minutes = int(r.get("minutes")) if r.get("minutes") is not None else None
        except (TypeError, ValueError):
            minutes = None
        out.append({"name": r["name"].strip()[:80], "why": str(r.get("why") or "")[:200], "minutes": minutes,
                    "have": strs(r.get("have")), "missing": strs(r.get("missing")), "takeout": bool(r.get("takeout"))})
    return out[:limit]


def fallback(conn, mood: str, exclude: list[str], rng=random) -> list[dict]:
    """No AI needed: a few family favorites not cooked lately. Dinner never depends on a loading spinner."""
    recent = {r["name"].lower() for r in core.recent_cooked(conn, 14)} | {e.lower() for e in exclude}
    meals = core.list_family_meals(conn)
    kinds = ("takeout",) if mood == "low_energy" and any(m["kind"] == "takeout" for m in meals) else ("home", "breakfast_dinner")
    pool = [m for m in meals if m["kind"] in kinds and m["name"].lower() not in recent] or [m for m in meals if m["kind"] in kinds]
    picks = rng.sample(pool, min(3, len(pool)))
    return [{"name": m["name"], "why": "A family favorite.", "minutes": None, "have": [], "missing": [], "takeout": m["kind"] == "takeout"}
            for m in picks]


class ClaudeSuggester:
    def __init__(self, settings: Settings, runner=None, environ=None):
        self.settings, self.runner, self.environ = settings, runner, environ

    def ask(self, prompt: str) -> tuple[list[dict], dict]:
        s = self.settings
        with tempfile.TemporaryDirectory(prefix="meals-dinner-") as d:
            reply = run_claude(s, prompt, cwd=d, model=s.dinner_model, tools="", system_prompt=SYSTEM, max_turns=2,
                               effort="low", timeout=s.dinner_timeout, runner=self.runner, environ=self.environ)
        try:
            data = extract_json(reply.text)
        except ValueError as exc:
            raise RuntimeError(f"could not read the suggestions ({exc})")
        return clean(data.get("suggestions")), {"model": s.dinner_model, "input_tokens": reply.input_tokens, "output_tokens": reply.output_tokens}


class FakeSuggester:
    """For tests and demos: returns the ideas it was given (none by default, which makes the app use its fallback list)."""
    def __init__(self, ideas=None):
        self.ideas, self.prompts = ideas or [], []

    def ask(self, prompt):
        self.prompts.append(prompt)
        return clean(self.ideas), {"model": "fake", "input_tokens": 0, "output_tokens": 0}


def make_suggester(settings: Settings):
    import os
    from pathlib import Path
    if settings.vision_backend == "fake":
        return FakeSuggester()
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        raise RuntimeError("the server has no Claude token yet (CLAUDE_CODE_OAUTH_TOKEN in /etc/meals.env)")
    if not Path(settings.claude_bin).exists():
        raise RuntimeError(f"Claude Code is not installed at {settings.claude_bin}")
    return ClaudeSuggester(settings)

"""Turns photos into a list of detected food items. The model never writes to the pantry: it only returns a list,
which goes to the review step."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .claude import run_claude
from .config import Settings


@dataclass
class Usage:
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class VisionResult:
    items: list[dict] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)


class VisionBackend(Protocol):
    def identify(self, images: list[bytes], *, location: str, kind: str) -> VisionResult: ...


REPORT_TOOL = {
    "name": "report_items",
    "description": "Report the food items found in the photos.",
    "input_schema": {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "description": "What the food is, generic, no brand: 'Spaghetti', 'Pasta sauce', 'Shredded mozzarella'."},
                        "brand": {"type": ["string", "null"], "description": "Brand and product line from the label, e.g. 'Great Value', 'Ragú Chunky'. null if unreadable."},
                        "qty_num": {"type": ["number", "null"], "description": "How many packages (2 boxes -> 2; half a jar left -> 0.5), or the count/weight of loose food. null if unknown."},
                        "qty_unit": {"type": ["string", "null"], "description": "The package word: 'box', 'can', 'jar', 'bag', 'bottle', 'carton', 'package', 'tub'. For loose food: 'ct' or 'lb'."},
                        "size_num": {"type": ["number", "null"], "description": "Net amount of ONE package as printed on the label (16 for '16 oz'). null if you can't read it."},
                        "size_unit": {"type": ["string", "null"], "description": "Unit of size_num: 'oz', 'fl oz', 'lb', 'g', 'ml', or 'ct' (an 18-egg carton)."},
                        "qty_note": {"type": ["string", "null"], "description": "At most 6 words, e.g. 'about half full'. Leave null if nothing useful."},
                        "unsure_note": {"type": ["string", "null"], "description": "Set when you are not sure what it is or what is in it. Never guess ingredients."},
                    },
                    "required": ["name"],
                },
            }
        },
        "required": ["items"],
    },
}

NAMING = (
    "name is WHAT THE FOOD IS, the plain generic name a recipe or shopping list would use, with no brand: 'Spaghetti', "
    "'Penne', 'Lasagna noodles', 'Pasta sauce', 'Alfredo sauce', 'Shredded mozzarella', 'Cottage cheese', 'Cream cheese', "
    "'Ketchup', 'Tomato soup', 'Diced tomatoes', 'Black beans', 'Eggs', 'Butter', 'Flour'. Keep different foods apart "
    "(penne vs spaghetti, tomato soup vs diced tomatoes) but do NOT split by variety or diet style: whole wheat, light, "
    "low-fat, reduced sodium, organic and similar all get the plain name. Mixes and kits are named for what they make "
    "('Pancake mix', 'Mac and cheese', 'Taco dinner kit'). The brand and product line go in brand. "
    "qty_num + qty_unit count PACKAGES with the package word (2 + 'box', 3 + 'can', 1 + 'jar'); half a jar left is 0.5. "
    "Loose food without a package (fruit, vegetables, meat from the counter) is a count ('ct') or a weight ('lb'). "
    "size_num + size_unit is what ONE package holds, as printed on the label (16 + 'oz', 24 + 'fl oz', 18 + 'ct' for an "
    "egg carton); null if you can't read it - never guess a size."
)

SHELF_PROMPT = (
    "These photos show food in a home {location}. Several photos may show the same shelf from different angles: "
    "list each distinct item once (two boxes of the same pasta are one item with qty_num 2). Identify food only "
    "(skip drinks, containers, appliances, non-food). " + NAMING + " If a container looks partly used, give the fraction "
    "left in qty_num. If a label is unreadable or an item is hidden, include it with an unsure_note instead of guessing; "
    "never guess allergens or ingredients. Call report_items."
)

RECEIPT_PROMPT = (
    "This is a grocery receipt (possibly several photos of one receipt). List the food items bought, expanding store "
    "abbreviations ('GV SPAGHETTI 16OZ' -> name 'Spaghetti', brand 'Great Value', 1 box, size 16 oz). " + NAMING +
    " qty_num is how many were bought. Skip drinks, bags, tax, coupons, fees and non-food. If an abbreviation is "
    "ambiguous, include your best reading with an unsure_note. Call report_items."
)

RECIPE_PROMPT = (
    "These photos show one recipe (a recipe card, a cookbook page or a screenshot). Read it and reply with ONLY a JSON "
    'object: {{"name": str, "kind": "home|breakfast_dinner|dessert", "ingredients": [str], "unsure": str|null}}. '
    "kind: dessert for sweets and baking, breakfast_dinner for breakfast foods, else home. ingredients: one line per "
    "ingredient as AMOUNT UNIT FOOD with the plain generic food name and no preparation words: '2 1/4 cups flour', "
    "'1 cup butter', '2 eggs', '1 tsp baking soda', '2 cups chocolate chips', '1 box spaghetti'. Keep the recipe's own "
    "amounts and units. Leave out water. If a word is unreadable, put your best reading and say so in unsure."
)


LIST_PROMPT = (
    "These photos show things the family wants to put on their shopping list: a nearly empty package, a product, "
    "a label or barcode side, a handwritten note, or an item on a store shelf. List each distinct thing the photo is "
    "about once, as a short shopping-list entry (e.g. 'whole milk', 'paper towels', 'Cheerios'). Include non-food "
    "household items too. Ignore things only in the background. If you cannot tell what it is, include your best "
    "reading with an unsure_note. Call report_items."
)


def prompt_for(kind: str, location: str) -> str:
    if kind == "list":
        return LIST_PROMPT
    return RECEIPT_PROMPT if kind == "receipt" else SHELF_PROMPT.format(location=location)


class AnthropicVision:
    def __init__(self, settings: Settings, client=None):
        self.settings = settings
        if client is None:
            import anthropic
            client = anthropic.Anthropic()   # reads ANTHROPIC_API_KEY
        self.client = client

    def identify(self, images: list[bytes], *, location: str, kind: str) -> VisionResult:
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(b).decode()}} for b in images]
        content.append({"type": "text", "text": prompt_for(kind, location)})
        resp = self.client.messages.create(
            model=self.settings.vision_model,
            max_tokens=self.settings.vision_max_tokens,
            tools=[REPORT_TOOL],
            tool_choice={"type": "tool", "name": "report_items"},
            messages=[{"role": "user", "content": content}],
        )
        items: list[dict] = []
        for block in resp.content:
            if getattr(block, "type", "") == "tool_use" and block.name == "report_items":
                items = [i for i in (block.input or {}).get("items", []) if isinstance(i, dict)]
        usage = Usage(self.settings.vision_model, getattr(resp.usage, "input_tokens", 0), getattr(resp.usage, "output_tokens", 0))
        return VisionResult(items, usage)

    def read_recipe(self, images: list[bytes]) -> tuple[dict, Usage]:
        content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                 "data": base64.b64encode(b).decode()}} for b in images]
        content.append({"type": "text", "text": RECIPE_PROMPT.format()})
        resp = self.client.messages.create(model=self.settings.vision_model, max_tokens=self.settings.vision_max_tokens,
                                           messages=[{"role": "user", "content": content}])
        text = "".join(getattr(b, "text", "") for b in resp.content)
        return parse_recipe(text), Usage(self.settings.vision_model, getattr(resp.usage, "input_tokens", 0),
                                         getattr(resp.usage, "output_tokens", 0))


JSON_ONLY = (
    "\n\nThe photos are image files; open each one with the Read tool:\n{files}\n"
    "When you have looked at all of them, reply with ONLY a JSON object, no other text, shaped like "
    '{{"items": [{{"name": str, "brand": str|null, "qty_num": number|null, "qty_unit": str|null, "size_num": number|null, '
    '"size_unit": str|null, "qty_note": str|null, "unsure_note": str|null}}]}}.'
)


def parse_recipe(text: str) -> dict:
    """The recipe JSON out of a model reply: {name, kind, ingredients, unsure}."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reply had no JSON object")
    data = json.loads(text[start:end + 1])
    if not isinstance(data, dict) or not str(data.get("name") or "").strip():
        raise ValueError("couldn't find a recipe in the photo")
    kind = data.get("kind") if data.get("kind") in ("home", "breakfast_dinner", "dessert") else "home"
    ing = [str(x) for x in data.get("ingredients") or [] if str(x).strip()]
    return {"name": str(data["name"]).strip()[:120], "kind": kind, "ingredients": ing[:25],
            "unsure": str(data.get("unsure") or "")[:200] or None}


def parse_items(text: str) -> list[dict]:
    """Pull the JSON object out of a model reply (it may be wrapped in a code fence or chatter)."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reply had no JSON object")
    data = json.loads(text[start:end + 1])
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ValueError("the reply had no items list")
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("name"), str)]


class ClaudeCodeVision:
    """Reads photos with headless Claude Code. The photos are written to a temp folder and opened with the Read tool
    only; no other tool is allowed."""

    def __init__(self, settings: Settings, runner=None, environ=None):
        self.settings = settings
        self.runner = runner
        self.environ = environ

    def identify(self, images: list[bytes], *, location: str, kind: str) -> VisionResult:
        s = self.settings
        with tempfile.TemporaryDirectory(prefix="meals-read-") as d:
            names = []
            for n, b in enumerate(images, 1):
                p = Path(d) / f"photo{n}.jpg"
                p.write_bytes(b)
                names.append(str(p))
            prompt = prompt_for(kind, location) + JSON_ONLY.format(files="\n".join(names))
            reply = run_claude(s, prompt, cwd=d, model=s.vision_model, tools="Read", allowed="Read",
                               runner=self.runner, environ=self.environ)
            try:
                items = parse_items(reply.text)
            except ValueError as exc:
                raise RuntimeError(f"could not read the item list ({exc})")
            return VisionResult(items, Usage(s.vision_model, reply.input_tokens, reply.output_tokens))

    def read_recipe(self, images: list[bytes]) -> tuple[dict, Usage]:
        s = self.settings
        with tempfile.TemporaryDirectory(prefix="meals-recipe-") as d:
            names = []
            for n, b in enumerate(images, 1):
                p = Path(d) / f"photo{n}.jpg"
                p.write_bytes(b)
                names.append(str(p))
            prompt = RECIPE_PROMPT.format() + "\n\nThe photos are image files; open each one with the Read tool:\n" + "\n".join(names)
            reply = run_claude(s, prompt, cwd=d, model=s.vision_model, tools="Read", allowed="Read",
                               runner=self.runner, environ=self.environ)
            try:
                return parse_recipe(reply.text), Usage(s.vision_model, reply.input_tokens, reply.output_tokens)
            except ValueError as exc:
                raise RuntimeError(f"could not read the recipe ({exc})")


class FakeVision:
    """Canned, repeatable items: for tests and for trying the screens before an API key exists."""
    POOL = [
        {"name": "Milk", "brand": "Great Value 2%", "qty_num": 1, "qty_unit": "gallon"},
        {"name": "Eggs", "brand": "Good & Gather", "qty_num": 1, "qty_unit": "carton", "size_num": 18, "size_unit": "ct"},
        {"name": "Butter", "qty_num": 1, "qty_unit": "box", "size_num": 16, "size_unit": "oz"},
        {"name": "Shredded mozzarella", "brand": "Great Value", "qty_num": 2, "qty_unit": "bag"},
        {"name": "Orange juice", "qty_num": 0.5, "qty_unit": "carton", "qty_note": "about half full"},
        {"name": "Leftovers in a container", "unsure_note": "can't tell what this is"},
        {"name": "Penne", "brand": "Barilla", "qty_num": 2, "qty_unit": "box", "size_num": 16, "size_unit": "oz"},
        {"name": "Pasta sauce", "brand": "Ragú", "qty_num": 1, "qty_unit": "jar", "size_num": 24, "size_unit": "oz"},
    ]

    def identify(self, images: list[bytes], *, location: str, kind: str) -> VisionResult:
        digest = hashlib.sha256(b"".join(images)).digest()
        n = 3 + digest[0] % 4
        start = digest[1] % len(self.POOL)
        items = [dict(self.POOL[(start + i) % len(self.POOL)]) for i in range(n)]
        return VisionResult(items, Usage("fake", 0, 0))

    def read_recipe(self, images: list[bytes]) -> tuple[dict, Usage]:
        return ({"name": "Chocolate Chip Cookies", "kind": "dessert", "unsure": None,
                 "ingredients": ["2 1/4 cups flour", "1 tsp baking soda", "1 cup butter", "3/4 cup sugar", "3/4 cup brown sugar",
                                 "2 eggs", "1 tsp vanilla", "2 cups chocolate chips"]}, Usage("fake", 0, 0))


def make_backend(settings: Settings) -> VisionBackend:
    if settings.vision_backend == "fake":
        return FakeVision()
    if settings.vision_backend == "claude-code":
        if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
            raise RuntimeError("the server has no Claude token yet (CLAUDE_CODE_OAUTH_TOKEN in /etc/meals.env)")
        if not Path(settings.claude_bin).exists():
            raise RuntimeError(f"Claude Code is not installed at {settings.claude_bin}")
        return ClaudeCodeVision(settings)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("the server has no Anthropic API key yet (ANTHROPIC_API_KEY in /etc/meals.env)")
    return AnthropicVision(settings)


def estimate_cost(settings: Settings, usage: Usage) -> float:
    return (usage.input_tokens * settings.price_in_per_mtok + usage.output_tokens * settings.price_out_per_mtok) / 1_000_000

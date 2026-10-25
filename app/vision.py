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
                        "name": {"type": "string", "description": "Plain product or ingredient name, e.g. 'whole milk', 'penne pasta'."},
                        "qty_num": {"type": ["number", "null"], "description": "How many, if you can count or read it. null if unknown."},
                        "qty_unit": {"type": ["string", "null"], "description": "Unit such as 'oz', 'fl oz', 'lb' for things sold by weight or volume (qty_num is then the total amount), else 'jar', 'box', 'bag', 'count'."},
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

SHELF_PROMPT = (
    "These photos show food in a home {location}. Several photos may show the same shelf from different angles: "
    "list each distinct item once. Identify food and drink only (skip containers, appliances, non-food). "
    "Estimate quantity only when you can see or read it. For packaged food sold by weight or volume (sauces, soups, "
    "canned goods, pasta, flour, oil, drinks), read the net weight or volume printed on the label and report the TOTAL "
    "amount in qty_num with qty_unit 'oz', 'fl oz' or 'lb' (3 cans of 15 oz -> 45 oz, with qty_note '3 cans'); if the "
    "container looks partly used, say so in qty_note. For things counted (eggs, bananas, buns) use a count. If a label is unreadable or an item is hidden, "
    "include it with an unsure_note instead of guessing; never guess allergens or ingredients. Call report_items."
)

RECEIPT_PROMPT = (
    "This is a grocery receipt (possibly several photos of one receipt). List the food and drink items bought, "
    "expanding store abbreviations into plain product names (e.g. 'GV 2% GAL' -> 'milk, 2%, gallon'). "
    "Use qty_num for the quantity purchased. Skip bags, tax, coupons, fees and non-food. If an abbreviation is "
    "ambiguous, include your best reading with an unsure_note. Call report_items."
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


JSON_ONLY = (
    "\n\nThe photos are image files; open each one with the Read tool:\n{files}\n"
    "When you have looked at all of them, reply with ONLY a JSON object, no other text, shaped like "
    '{{"items": [{{"name": str, "qty_num": number|null, "qty_unit": str|null, "qty_note": str|null, "unsure_note": str|null}}]}}.'
)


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


class FakeVision:
    """Canned, repeatable items: for tests and for trying the screens before an API key exists."""
    POOL = [
        {"name": "whole milk", "qty_num": 1, "qty_unit": "gallon"},
        {"name": "eggs", "qty_num": 12, "qty_unit": "count"},
        {"name": "butter", "qty_num": 1, "qty_unit": "box"},
        {"name": "shredded cheese", "qty_num": 2, "qty_unit": "bag"},
        {"name": "orange juice", "qty_num": 1, "qty_unit": "carton", "qty_note": "about half full"},
        {"name": "leftovers in a container", "unsure_note": "can't tell what this is"},
        {"name": "penne pasta", "qty_num": 2, "qty_unit": "box"},
        {"name": "jarred pasta sauce", "qty_num": 1, "qty_unit": "jar"},
    ]

    def identify(self, images: list[bytes], *, location: str, kind: str) -> VisionResult:
        digest = hashlib.sha256(b"".join(images)).digest()
        n = 3 + digest[0] % 4
        start = digest[1] % len(self.POOL)
        items = [dict(self.POOL[(start + i) % len(self.POOL)]) for i in range(n)]
        return VisionResult(items, Usage("fake", 0, 0))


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

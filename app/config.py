"""Settings, read from the environment (systemd EnvironmentFile in production)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LOCATIONS = ("fridge", "freezer", "pantry", "counter")
KINDS = ("shelf", "receipt")


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def _float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(os.environ.get("MEALS_DATA_DIR", ROOT / "data")))
    db_path: Path | None = None
    web_dir: Path = field(default_factory=lambda: Path(os.environ.get("MEALS_WEB_DIR", ROOT / "web")))

    api_host: str = field(default_factory=lambda: os.environ.get("MEALS_API_HOST", "127.0.0.1"))
    api_port: int = field(default_factory=lambda: _int("MEALS_API_PORT", 8430))
    api_token: str = field(default_factory=lambda: os.environ.get("MEALS_API_TOKEN", ""))
    # Devices on the home network need no code. The router is excluded: anything it forwards from the internet
    # (a future Alexa door) or hairpins must still show a code. Comma-separated; empty = always ask for the code.
    trusted_nets: str = field(default_factory=lambda: os.environ.get("MEALS_TRUSTED_NETS", "192.168.2.0/24,10.10.10.0/24"))
    untrusted_hosts: str = field(default_factory=lambda: os.environ.get("MEALS_UNTRUSTED_HOSTS", "192.168.2.1"))
    # Second, weaker code for a shared tablet: it can only see the needs board, add to it, and undo its own fresh adds.
    board_token: str = field(default_factory=lambda: os.environ.get("MEALS_BOARD_TOKEN", ""))

    # Vision: "claude-code" (headless Claude Code on the owner's subscription, needs CLAUDE_CODE_OAUTH_TOKEN),
    # "anthropic" (API key, pay per use) or "fake" (canned items, for demos and tests).
    vision_backend: str = field(default_factory=lambda: os.environ.get("MEALS_VISION", "claude-code"))
    claude_bin: str = field(default_factory=lambda: os.environ.get("MEALS_CLAUDE_BIN", "/opt/claude/claude"))
    claude_timeout: int = field(default_factory=lambda: _int("MEALS_CLAUDE_TIMEOUT", 300))
    claude_home: Path | None = None
    # 0 = no cap. Photo/receipt reads (one per batch) allowed per UTC day; protects the subscription's usage limits.
    daily_call_cap: int = field(default_factory=lambda: _int("MEALS_DAILY_CALL_CAP", 40))
    # Dinner suggestions: light model by default, own daily cap (0 = none); the fallback list shows when it is reached.
    dinner_model: str = field(default_factory=lambda: os.environ.get("MEALS_DINNER_MODEL", "claude-haiku-5-5"))
    dinner_timeout: int = field(default_factory=lambda: _int("MEALS_DINNER_TIMEOUT", 45))
    daily_dinner_cap: int = field(default_factory=lambda: _int("MEALS_DAILY_DINNER_CAP", 60))
    # Chat: Sonnet at medium effort (it reads the family's rules and plan and proposes the changes), no daily cap (0 = none).
    # The chat is the only place the AI sees free text from the family.
    chat_model: str = field(default_factory=lambda: os.environ.get("MEALS_CHAT_MODEL", "claude-sonnet-5-5"))
    chat_effort: str = field(default_factory=lambda: os.environ.get("MEALS_CHAT_EFFORT", "medium"))
    chat_timeout: int = field(default_factory=lambda: _int("MEALS_CHAT_TIMEOUT", 110))
    daily_chat_cap: int = field(default_factory=lambda: _int("MEALS_DAILY_CHAT_CAP", 0))
    # Weekly ads (deals) are looked up for this ZIP code.
    zip_code: str = field(default_factory=lambda: os.environ.get("MEALS_ZIP", "21114"))
    # Evening dinner reminder (phones that turned it on), local time HH:MM. Push services want a contact: a mailto: or
    # the site's https address.
    remind_at: str = field(default_factory=lambda: os.environ.get("MEALS_REMIND_AT", "18:30"))
    # With pantry tracking off the reminder is an afternoon heads-up instead ("Tacos tonight. Take the beef out to thaw").
    heads_up_at: str = field(default_factory=lambda: os.environ.get("MEALS_HEADS_UP_AT", "15:00"))
    push_subject: str = field(default_factory=lambda: os.environ.get("MEALS_PUSH_SUBJECT", "mailto:ollie@example.com"))
    assistant_name: str = field(default_factory=lambda: os.environ.get("MEALS_ASSISTANT_NAME", "Ollie"))
    vision_model: str = field(default_factory=lambda: os.environ.get("MEALS_VISION_MODEL", "claude-sonnet-5-5"))
    vision_max_tokens: int = field(default_factory=lambda: _int("MEALS_VISION_MAX_TOKENS", 2000))
    # Price per million tokens, for the cost estimate in usage_log. 0 = unknown (tokens are still logged).
    price_in_per_mtok: float = field(default_factory=lambda: _float("MEALS_PRICE_IN_PER_MTOK", 0.0))
    price_out_per_mtok: float = field(default_factory=lambda: _float("MEALS_PRICE_OUT_PER_MTOK", 0.0))
    # 0 = no cap. When today's estimated spend reaches the cap, new photo processing is refused (not the app).
    daily_cost_cap: float = field(default_factory=lambda: _float("MEALS_DAILY_COST_CAP", 0.0))

    # Image handling.
    max_image_edge: int = field(default_factory=lambda: _int("MEALS_MAX_IMAGE_EDGE", 1600))
    max_upload_bytes: int = field(default_factory=lambda: _int("MEALS_MAX_UPLOAD_BYTES", 15 * 1024 * 1024))
    max_photos_per_batch: int = field(default_factory=lambda: _int("MEALS_MAX_PHOTOS_PER_BATCH", 12))
    photo_keep_days: int = field(default_factory=lambda: _int("MEALS_PHOTO_KEEP_DAYS", 14))

    def __post_init__(self) -> None:
        self.data_dir = Path(self.data_dir)
        if self.db_path is None:
            self.db_path = self.data_dir / "meals.sqlite"
        self.db_path = Path(self.db_path)
        if self.claude_home is None:
            self.claude_home = self.data_dir / "claude-home"
        self.claude_home = Path(self.claude_home)

    @property
    def photo_dir(self) -> Path:
        return self.data_dir / "photos"

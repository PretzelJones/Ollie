"""SQLite connection and schema."""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    key           TEXT NOT NULL,
    category      TEXT,
    qty_num       REAL,
    qty_unit      TEXT,
    qty_note      TEXT,
    location      TEXT NOT NULL,
    purchased_at  TEXT,
    use_by        TEXT,
    confidence    REAL NOT NULL DEFAULT 1,
    source        TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'active',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS items_status_loc ON items(status, location);
CREATE INDEX IF NOT EXISTS items_key ON items(key);

CREATE TABLE IF NOT EXISTS capture_batches (
    id          INTEGER PRIMARY KEY,
    location    TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'shelf',
    status      TEXT NOT NULL DEFAULT 'open',   -- open, processing, review, confirmed, discarded, error
    error       TEXT,
    created_at  TEXT NOT NULL,
    confirmed_at TEXT
);

CREATE TABLE IF NOT EXISTS capture_photos (
    id           INTEGER PRIMARY KEY,
    batch_id     INTEGER NOT NULL REFERENCES capture_batches(id) ON DELETE CASCADE,
    path         TEXT,
    sha256       TEXT NOT NULL,
    bytes        INTEGER NOT NULL,
    created_at   TEXT NOT NULL,
    UNIQUE(batch_id, sha256)
);

CREATE TABLE IF NOT EXISTS pending_items (
    id                 INTEGER PRIMARY KEY,
    batch_id           INTEGER NOT NULL REFERENCES capture_batches(id) ON DELETE CASCADE,
    name               TEXT NOT NULL,
    qty_num            REAL,
    qty_unit           TEXT,
    qty_note           TEXT,
    location           TEXT NOT NULL,
    unsure_note        TEXT,
    merge_with_item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,
    decision           TEXT NOT NULL DEFAULT 'keep'    -- keep or delete
);
CREATE INDEX IF NOT EXISTS pending_batch ON pending_items(batch_id);

CREATE TABLE IF NOT EXISTS meals_cooked (
    id        INTEGER PRIMARY KEY,
    name      TEXT NOT NULL,
    cooked_at TEXT NOT NULL,
    rating    INTEGER
);

CREATE TABLE IF NOT EXISTS family_meals (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind  TEXT NOT NULL DEFAULT 'home',     -- home, breakfast_dinner, dessert, takeout
    notes TEXT
);

-- How the family liked a meal on a day (1-5). day='manual' is a rating typed into the meal's edit sheet.
CREATE TABLE IF NOT EXISTS meal_ratings (
    meal_id    INTEGER NOT NULL REFERENCES family_meals(id) ON DELETE CASCADE,
    day        TEXT NOT NULL,
    rating     INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (meal_id, day)
);

CREATE TABLE IF NOT EXISTS people (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE COLLATE NOCASE
);

-- "When we have <keyword> meals, <person> has <swap> instead." No swap = they skip it (the plan flags it).
CREATE TABLE IF NOT EXISTS meal_rules (
    id          INTEGER PRIMARY KEY,
    person_id   INTEGER NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    keyword     TEXT NOT NULL,              -- matched inside meal names: "burger" hits "Cheeseburgers and Fries"
    home_only   INTEGER NOT NULL DEFAULT 0, -- 1 = only home-cooked meals (takeout pizza is fine, homemade isn't)
    swap_text   TEXT,
    swap_items  TEXT,                       -- JSON list of main ingredients the swap needs (go on the list if missing)
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS plan_days (
    day        TEXT PRIMARY KEY,            -- YYYY-MM-DD (the family's local date, sent by the app)
    meal_id    INTEGER REFERENCES family_meals(id) ON DELETE SET NULL,
    title      TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'meal', -- meal, takeout, custom
    note       TEXT,
    why        TEXT,
    updated_at TEXT NOT NULL
);

-- What a cooked day took out of the pantry, so it can be put back (undo) if the plan changes.
CREATE TABLE IF NOT EXISTS plan_use (
    id         INTEGER PRIMARY KEY,
    day        TEXT NOT NULL,
    item_id    INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    ingredient TEXT NOT NULL,
    qty_before REAL NOT NULL,
    qty_after  REAL NOT NULL,
    unit       TEXT,
    was_status TEXT NOT NULL,
    was_location TEXT                      -- where it lived before it was opened (moved to the fridge)
);

-- Which shopping-list lines a planned day put there, so changing the day can take them back off.
CREATE TABLE IF NOT EXISTS plan_links (
    day     TEXT NOT NULL REFERENCES plan_days(day) ON DELETE CASCADE,
    shop_id INTEGER NOT NULL REFERENCES shopping_items(id) ON DELETE CASCADE,
    PRIMARY KEY (day, shop_id)
);

CREATE TABLE IF NOT EXISTS app_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL                     -- JSON
);

CREATE TABLE IF NOT EXISTS preferences (
    id    INTEGER PRIMARY KEY,
    kind  TEXT NOT NULL,       -- like, avoid, allergy, note
    text  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS board_items (
    id         INTEGER PRIMARY KEY,
    text       TEXT NOT NULL,
    author     TEXT,
    created_at TEXT NOT NULL,
    done_at    TEXT
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    key        TEXT NOT NULL,
    section    TEXT NOT NULL DEFAULT 'other',
    store      TEXT,                        -- NULL = any store
    qty_text   TEXT,
    source     TEXT NOT NULL,               -- board, dinner, manual
    board_id   INTEGER REFERENCES board_items(id) ON DELETE SET NULL,
    status     TEXT NOT NULL DEFAULT 'open', -- open, got (in the cart), bought (trip finished: purchase history)
    created_at TEXT NOT NULL,
    got_at     TEXT
);
CREATE INDEX IF NOT EXISTS shopping_status ON shopping_items(status);

CREATE TABLE IF NOT EXISTS staples (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,
    key        TEXT NOT NULL UNIQUE,
    qty_text   TEXT,
    last_added TEXT,                        -- date (YYYY-MM-DD) of the last time it was put on the list
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ad_flyers (
    id         INTEGER PRIMARY KEY,         -- the ad service's flyer id
    store      TEXT NOT NULL,
    title      TEXT,
    valid_from TEXT,
    valid_to   TEXT,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ad_items (
    id          INTEGER PRIMARY KEY,        -- the ad service's item id
    flyer_id    INTEGER NOT NULL REFERENCES ad_flyers(id) ON DELETE CASCADE,
    store       TEXT NOT NULL,
    name        TEXT NOT NULL,
    price       REAL NOT NULL,
    unit_text   TEXT,                       -- "/lb.", "/ea." (from the item details)
    size_text   TEXT,                       -- "3 ct. pkg."
    sale_story  TEXT,                       -- "save at least $2.00 per lb. with your VIC card"
    valid_to    TEXT,
    detail_done INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ad_items_store ON ad_items(store);

CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY,
    role       TEXT NOT NULL,               -- user, assistant
    author     TEXT,
    text       TEXT NOT NULL,
    actions    TEXT,                        -- JSON list of changes the assistant proposes; NULL once handled
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_log (
    id            INTEGER PRIMARY KEY,
    ts            TEXT NOT NULL,
    feature       TEXT NOT NULL,
    model         TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    est_cost      REAL NOT NULL DEFAULT 0
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Columns added after the first release (CREATE TABLE IF NOT EXISTS never changes an existing table)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(family_meals)")}
    if "ingredients" not in cols:
        conn.execute("ALTER TABLE family_meals ADD COLUMN ingredients TEXT")      # JSON list of main ingredients
    if "effort" not in cols:
        conn.execute("ALTER TABLE family_meals ADD COLUMN effort TEXT")           # easy, medium, hard (NULL = not set)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plan_use)")}
    if cols and "was_location" not in cols:
        conn.execute("ALTER TABLE plan_use ADD COLUMN was_location TEXT")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plan_days)")}
    if "used_at" not in cols:
        conn.execute("ALTER TABLE plan_days ADD COLUMN used_at TEXT")             # when the pantry was told the meal was made

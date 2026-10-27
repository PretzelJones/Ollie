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

-- Ideas Ollie showed that someone turned down ("Pick another"): a meal passed on a lot comes up less for a month.
CREATE TABLE IF NOT EXISTS meal_passes (
    id      INTEGER PRIMARY KEY,
    meal_id INTEGER NOT NULL REFERENCES family_meals(id) ON DELETE CASCADE,
    at      TEXT NOT NULL
);

-- "Brody is having nuggets tonight": one person eating something else with a planned dinner. The same swap on two
-- days of the same dinner is offered as a family rule.
CREATE TABLE IF NOT EXISTS day_swaps (
    id         INTEGER PRIMARY KEY,
    day        TEXT NOT NULL,
    title      TEXT NOT NULL,
    person     TEXT NOT NULL,
    instead    TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS family_meals (
    id    INTEGER PRIMARY KEY,
    name  TEXT NOT NULL UNIQUE COLLATE NOCASE,
    kind  TEXT NOT NULL DEFAULT 'home',     -- home, breakfast_dinner, dessert, takeout, side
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

-- Phones that asked for the dinner reminder (Web Push).
CREATE TABLE IF NOT EXISTS push_subs (
    endpoint   TEXT PRIMARY KEY,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    who        TEXT,
    created_at TEXT NOT NULL,
    last_ok    TEXT,
    fails      INTEGER NOT NULL DEFAULT 0
);

-- Questions the family said not to ask again ("Needs info" -> Skip).
CREATE TABLE IF NOT EXISTS needs_skip (
    key        TEXT PRIMARY KEY,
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
    if "skipped_at" not in cols:
        conn.execute("ALTER TABLE plan_days ADD COLUMN skipped_at TEXT")          # "not made": 8 PM leaves it alone
        conn.execute("ALTER TABLE plan_days ADD COLUMN reminded_at TEXT")         # the evening reminder went out
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plan_days)")}
    if "sides" not in cols:
        conn.execute("ALTER TABLE plan_days ADD COLUMN sides TEXT")             # JSON list of sides; NULL = nobody (or the app) has picked yet
    cols = {r[1] for r in conn.execute("PRAGMA table_info(chat_messages)")}
    if "thread" not in cols:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN thread TEXT NOT NULL DEFAULT 'main'")    # 'add' = Ask Ollie on the Add screens
    if "reply_to" not in {r[1] for r in conn.execute("PRAGMA table_info(chat_messages)")}:
        conn.execute("ALTER TABLE chat_messages ADD COLUMN reply_to INTEGER")     # Ollie's answer: the message it answers
    if "owner" not in {r[1] for r in conn.execute("PRAGMA table_info(chat_messages)")}:
        # Whose conversation it is (each person chats with Ollie on their own): someone's message is theirs, and Ollie's
        # answer belongs to whoever it answered (older answers: the last person to write before it). NULL = no name given.
        conn.execute("ALTER TABLE chat_messages ADD COLUMN owner TEXT")
        last: dict[str, str | None] = {}
        for r in conn.execute("SELECT id, role, author, thread, reply_to FROM chat_messages ORDER BY id").fetchall():
            if r["role"] == "user":
                owner = last[r["thread"]] = r["author"]
            else:
                linked = conn.execute("SELECT author FROM chat_messages WHERE id=?", (r["reply_to"],)).fetchone() if r["reply_to"] else None
                owner = linked["author"] if linked else last.get(r["thread"])
            conn.execute("UPDATE chat_messages SET owner=? WHERE id=?", (owner, r["id"]))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(ad_items)")}
    if "url" not in cols:
        conn.execute("ALTER TABLE ad_items ADD COLUMN url TEXT")                 # the product's own page, when the ad has one
        conn.execute("UPDATE ad_items SET detail_done=0 WHERE store IN ('walmart','sams')")   # look them up again for it
    # Generic names ('Spaghetti') and how much one package holds. (brand is unused: the family doesn't track brands.)
    for table in ("items", "pending_items"):
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if "brand" not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN brand TEXT")
            conn.execute(f"ALTER TABLE {table} ADD COLUMN pkg_size REAL")         # one package holds pkg_size pkg_unit
            conn.execute(f"ALTER TABLE {table} ADD COLUMN pkg_unit TEXT")
            if table == "items":
                _rekey(conn)
    # Every made meal is one meals_cooked row; what it took out of the pantry hangs off it (plan_use.cook_id).
    cols = {r[1] for r in conn.execute("PRAGMA table_info(meals_cooked)")}
    if "day" not in cols:
        for col in ("day TEXT", "meal_id INTEGER", "plan_day INTEGER NOT NULL DEFAULT 0", "made_by TEXT",
                    "auto INTEGER NOT NULL DEFAULT 0", "reviewed_at TEXT", "undone_at TEXT"):
            conn.execute(f"ALTER TABLE meals_cooked ADD COLUMN {col}")
        conn.execute("UPDATE meals_cooked SET reviewed_at=cooked_at")             # history before this counts as checked
    cols = {r[1] for r in conn.execute("PRAGMA table_info(plan_use)")}
    if "cook_id" not in cols:
        conn.execute("ALTER TABLE plan_use ADD COLUMN cook_id INTEGER REFERENCES meals_cooked(id) ON DELETE CASCADE")
        _link_cooked(conn)


def _rekey(conn: sqlite3.Connection) -> None:
    """Keys once dropped accented letters ('Ragú' -> 'rag'); recompute them the new way."""
    from .core import normalize_key
    for table in ("items", "shopping_items", "staples"):
        for r in conn.execute(f"SELECT id, name FROM {table}").fetchall():
            conn.execute(f"UPDATE {table} SET key=? WHERE id=?", (normalize_key(r[1]), r[0]))


def _link_cooked(conn: sqlite3.Connection) -> None:
    """Made plan days from before meals_cooked held them: give each one a row and hang its pantry changes on it."""
    for d in conn.execute("SELECT * FROM plan_days WHERE used_at IS NOT NULL").fetchall():
        hit = conn.execute("SELECT id FROM meals_cooked WHERE day IS NULL AND name=? COLLATE NOCASE AND substr(cooked_at,1,10) "
                           "BETWEEN ? AND date(?, '+1 day') ORDER BY id LIMIT 1", (d["title"], d["day"], d["day"])).fetchone()
        if hit:
            cid = hit[0]
            conn.execute("UPDATE meals_cooked SET day=?, meal_id=?, plan_day=1 WHERE id=?", (d["day"], d["meal_id"], cid))
        else:
            cid = conn.execute("INSERT INTO meals_cooked(name,cooked_at,day,meal_id,plan_day,reviewed_at) VALUES(?,?,?,?,1,?)",
                               (d["title"], d["used_at"], d["day"], d["meal_id"], d["used_at"])).lastrowid
        conn.execute("UPDATE plan_use SET cook_id=? WHERE day=? AND cook_id IS NULL", (cid, d["day"]))
    conn.execute("DELETE FROM plan_use WHERE cook_id IS NULL")                   # left over from days no longer made

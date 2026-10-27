# Ollie

A pantry, dinner-plan and shopping-list app for one family's kitchen. It runs at home on a small server and is used from phones (as a home-screen web app) and a kitchen tablet.

Ollie keeps track of what is in the fridge, freezer and pantry, plans the week's dinners around it, builds the shopping list from the gaps, and has an AI chat that can do anything the buttons can do. The AI only ever *proposes* changes. Nothing is changed until someone taps a button.

> This is a private, single-household project, shared here for version history. It is not a general-purpose product, and the seed data and defaults reflect one family.

## What it does

**No pantry list (the default since 2026-10-26).** The family doesn't keep an inventory. The app works from the recipes,
a short list of things **always on hand**, extras to **use up this week**, and what was **bought lately** (ticked off the
shopping list in the last 6 days, until a dinner made since uses it). Each week: plan, then "What we need this week"
(every ingredient with the week's amounts added up, "Probably need to buy" ticked, "Probably have" with why), untick
what's already there, and the rest goes on the list. Only **Dinner, List and Ollie** show. The pantry screens and code
below are kept and come back with `python -m app.plan pantry on` (`pantry off` hides them again).

| Tab | What it's for |
|---|---|
| **Dinner** | Tonight's meal and one Monday-to-Sunday week at a time (dates on top, arrows or a swipe to move between weeks, up to 8 back and 4 ahead; one button plans, fills or replans just the week on show, from today on; "Clear the week" empties its nights still ahead, keeping ones already made).  Mark a day made (or ordered), rate it with stars, set easy/medium/hard, add a note, swap in something easier, or get "what can we make tonight?" ideas from what's on hand. |
| **List** | Shopping list grouped by store section, with weekly-ad sale prices matched to what's on the list. "Done shopping" moves the bought items into the pantry. |
| **Chat** | Ask about the pantry, the plan or the list, and ask Ollie to change them. Each proposed change appears as a button, with a confirmation where it is destructive. Everyone has their own conversation with Ollie, by the name the phone posts as ("Chatting as Sean (change)"); what Ollie changes is still the family's. Tidy, not private: anyone can switch names. Only Sean and Elizabeth can change things by chat (`app_settings.chat_editors`); everyone else can ask questions and put things on the board. |
| **Add (camera)** | Photograph a shelf, the fridge or a receipt. The photos are read by a vision model into a list of detected items. |
| **Review** | Check what the photos found (edit, delete, add, merge with an existing item) before anything enters the pantry. |
| **Pantry** | Everything on hand, by location, with search, bulk select and a Trash you can restore from. |
| **Board** | Anyone in the family adds what we need (with their name); it goes on the shopping list too, and ticking it off the list ticks it off the board. Also at `/board` as a cut-down page for a shared tablet. |

Also built in:

- **Learns what's turned down and swapped.** "Pick another" on one of Ollie's ideas is remembered for a month: a meal turned down a lot comes up less (the meal's edit sheet says so, with "Forget that"; making the meal clears it). On a night's sheet, "Someone's having something else…" records one person eating something else just that night; the same swap on two nights of the same dinner shows a card on the Dinner screen offering to make it a family rule (Make it a rule / No thanks, never asked again). The chat can record swaps too.
- **Sides that learn.** Our sides is its own list (Meals & family), each with optional ingredients for the shopping list. A planned dinner gets no side until Ollie knows the usual one: the day sheet shows one-tap ideas (our sides first) and "More sides…". Pick the same side with a meal twice, or tell Ollie ("we always have garlic bread with spaghetti"), and it's added by itself from then on, marked "Usual with …". A meal's edit sheet lists its usual sides; ✕ stops one.
- **Planning rules.** Tell Ollie how dinners should go ("Sundays should be a 4 or 5 star meal that's hard to make") and tap Save rule. The planner and "Let Ollie pick" read every rule; days, stars, effort, kinds of dinner and name words are also checked in code, so a pick that breaks them is replaced. Listed under Meals & family → Planning rules.
- **Family rules and preferences.** Likes, things to avoid, allergies and per-person rules. Allergies and avoid-foods are enforced in code as well as in the AI prompt.
- **Made means used.** Marking a dinner made takes its ingredients out of the pantry and the shopping list, and Undo puts them back.
- **Auto-mark at 8 PM.** A planned dinner that nobody touched is marked made in the evening.
- **Trash, not delete.** Removed or used-up items are kept for 60 days and can be restored.
- **Drinks aren't tracked.** Photos and receipts skip them, since they're never part of a meal and would need manual upkeep. They can still be added by hand.
- **Weekly deals.** Sale prices from the stores' weekly circulars (via Flipp), refreshed daily, matched against the list and the usual buys.
- **Themes, dark mode and installable PWA** for iPhone and iPad.

## How it works

```
 phone / tablet (PWA, plain JS)
        │  HTTPS (Caddy)
        ▼
 FastAPI  ──►  core / plan / chat / deals   (plain Python, all the logic)
        │                │
        │                └──►  headless Claude Code (`claude -p`)  ← photos, chat, plan picks
        ▼
 SQLite (WAL) + photos on disk
```

- **Plain code does the bookkeeping.** Pantry coverage, family rules, list lines and undo are ordinary Python functions in `app/core.py` and `app/plan.py`. The API only calls them.
- **The AI is advisory.** It reads photos, suggests meals from the family's own list and proposes actions. The server validates every id and shape it returns, and destructive actions carry a confirmation question.
- **Untrusted text.** Item names, board text, chat messages and ad text are treated as data, never as instructions.
- **No build step.** The front end is vanilla JS and CSS served as static files.
- **Models.** Light chat and planning use a small model, photos use a larger vision-capable one. Both run through headless Claude Code on the owner's subscription, with a daily call cap. A pay-per-use API mode and cost caps also exist.

## Repository layout

```
app/        Python backend
  api.py        HTTP API and static web app (bearer-token protected)
  core.py       pantry items, capture batches, shopping list, trash
  plan.py       weekly plan, family rules, "made" bookkeeping and undo
  chat.py       chat prompt, action proposals and validation
  vision.py     photos and receipts -> detected items (review step only)
  suggest.py    "what's for dinner?" with a plain-code fallback
  deals.py      weekly-ad sale prices
  sections.py   store sections and drink detection from item names
  claude.py     the one place that runs headless Claude Code
  db.py         SQLite connection and schema
  config.py     settings from the environment
  maintenance.py  prune old photos, nightly backup
  seed.py       starter meal list
web/        Installable web app (index.html, app.js, style.css, themes.css, board.*, sw.js)
deploy/     Install script, systemd units and timers, Caddyfile, env.example
tests/      pytest suite
webtest/    Browser-style smoke test (jsdom) and phone screenshots (Playwright)
tools/      make_themes.py
PLAN.md     Original design notes (historical)
TODO.md     Backlog
```

## Running it locally

Requires Python 3.12.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

export MEALS_DATA_DIR=$(mktemp -d)      # database and photos live here
export MEALS_API_TOKEN=dev-code         # the access code the app asks for
export MEALS_VISION=fake                # no AI calls; use claude-code for the real thing
.venv/bin/python -m app.seed            # optional: starter meals
.venv/bin/python -m app.serve           # http://127.0.0.1:8430
```

Open http://127.0.0.1:8430 and enter `dev-code`.

### Settings

All settings are environment variables. `deploy/env.example` lists every one with comments. The main ones:

| Variable | Meaning |
|---|---|
| `MEALS_DATA_DIR` | Where the SQLite database, photos and backups live |
| `MEALS_API_TOKEN` | Access code for the API and app |
| `MEALS_BOARD_TOKEN` | Separate code that only opens the tablet board |
| `MEALS_TRUSTED_NETS` | Networks (home Wi-Fi, VPN) that don't need the code. Empty means always ask |
| `MEALS_VISION` | `claude-code` (subscription), `anthropic` (API key) or `fake` (tests) |
| `MEALS_VISION_MODEL` | Model used for photos and receipts |
| `MEALS_DAILY_CALL_CAP` | Photo and receipt reads allowed per day |
| `MEALS_ZIP` | ZIP code for weekly-ad lookups |
| `MEALS_HEADS_UP_AT` | Dinner heads-up time with no pantry list (default 15:00): "Tacos tonight. Take the ground beef out to thaw" |
| `MEALS_REMIND_AT` | Check-in reminder time while the pantry is tracked (default 18:30) |

Never commit real values. `.env` files and databases are git-ignored.

## Tests

```bash
.venv/bin/python -m pytest -q            # backend, 185 tests
bash webtest/run.sh                       # front-end checks against a throwaway server: smoke.js (pantry on), simple.js (off)
bash webtest/shots.sh                     # phone-size screenshots (needs Playwright)
```

The two `webtest` scripts need `npm install` inside `webtest/` first.

## Deploying

Production is a small Linux container: a dedicated `meals` user, the code in `/opt/meals`, data in `/var/lib/meals`, settings in `/etc/meals.env` (mode 640), the API bound to `127.0.0.1` and Caddy in front for HTTPS with a Let's Encrypt certificate. It isn't exposed to the internet.

```bash
bash deploy/push.sh        # copies app, web, deploy and requirements to the server and runs install.sh
```

`deploy/install.sh` is safe to run again. It creates the user, virtualenv and env file if missing, installs the systemd units and starts the service. Timers handle a nightly SQLite backup (7 days kept), pruning old photos, the weekly-ad refresh and certificate renewal.

After changing `web/` files, bump the `?v=` number on the asset links in `web/index.html` so phones pick up the new version.

## Data and privacy

- Everything stays on the home server. Photos are resized on the phone, kept 14 days, then deleted.
- Photo, receipt and chat content is sent to the AI service for processing, which is the only thing that leaves the house.
- Tokens and keys live in the server's env file only.

## Status

In daily use. Open ideas are in [TODO.md](TODO.md): voice in chat, recipe-card import, price memory from receipts, order-email import, an Alexa skill and an MCP server.

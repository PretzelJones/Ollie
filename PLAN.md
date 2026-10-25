# Family Meal Helper: Phase 1 plan (draft for review)

Written 2026-10-22 by the mobile-ci instance. Nothing is built yet.
Source of truth: ~/meals on mobile-ci. Runs on CT 112 "meals" (192.168.2.11).

## Goal of Phase 1
Sean can walk the kitchen taking photos on his iPhone, review the detected food, and
ask "what can we make tonight?" from a simple page. Elizabeth's app is Phase 2.

## Stack
- Python 3.12, FastAPI, SQLite (WAL), systemd, dedicated `meals` user. Same pattern as dekudeals-backend.
- Caddy in front for HTTPS, with a real Let's Encrypt certificate for
  `meals.pattywagon.duckdns.org` (DNS challenge; DuckDNS token kept in a root-only env file on CT 112).
  AdGuard already resolves that name to 192.168.2.11 inside the LAN / WireGuard.
- Pantry core = plain Python functions. The HTTP API and the MCP server both call them; neither holds logic.
- MCP server: official Python MCP SDK. Used two ways (see "How the MCP is used").
- Models: configurable per task in an env file. Default: Haiku for "what's for dinner", Sonnet for photos/receipts.
  Exact model names and effort settings are verified against current docs at build time.
- Needs an Anthropic API key (separate from the Claude login used for Remote Control) with a spend cap.

## Database (SQLite)
- `items`: id, name, category, qty_num, qty_unit, qty_note, location (fridge/freezer/pantry/counter),
  purchased_at, use_by, confidence (0-1), source (photo/receipt/manual/order), status (active/used/removed).
- `capture_batches`: id, location, created_at, status (processing/review/confirmed/discarded).
- `capture_photos`: id, batch_id, file path, sha256, uploaded_at, processed_at.
- `pending_items`: id, batch_id, photo_id, name, qty, location, unsure_note, merge_with_item_id, decision (keep/edit/delete).
- `meals_cooked`: id, name, cooked_at, rating. `preferences`: id, kind (like/avoid/allergy/note), text.
- `usage_log`: ts, feature, model, input_tokens, output_tokens, est_cost.
- Detected items go to `pending_items` only. They enter `items` after the review step confirms them.
  The suggestion tools never read pending data.

## MCP tools (thin, small, pre-filtered output)
pantry_list(location?, limit), pantry_search(ingredient), pantry_expiring(days),
pantry_add(...), pantry_adjust(id, qty), pantry_remove(id), meal_log(name, ingredients),
meal_history(days), preferences_get(). Capped output length. No reasoning inside tools.

## iPhone capture PWA
- Opens to the camera. One-tap location chips (fridge / freezer / pantry / counter) set the batch location.
- Photo is resized on the phone (about 1600 px long edge, JPEG) and queued in IndexedDB; uploads in the background and retries.
- Server groups photos of the same batch, sends them to the vision model in one request, writes `pending_items`
  (with "unsure" flags instead of guesses), and detects duplicates against existing `items` and earlier photos.
- Review screen: checklist with edit name, edit quantity, delete, add missing, confirm all.
- Original photos kept 14 days, then deleted (a setting). Resized copies are what the model sees.
- Receipt mode reuses the same flow (Phase 3). Barcode scanning is skipped in Phase 1; revisit after the first inventory load.

## "What can we make tonight?" (Phase 1 test page)
Backend calls the Agent SDK with the MCP server attached, tool-call and output caps, Haiku by default.
Returns 2 to 3 ideas: name, one line, time, have vs missing. If the AI or server is down, show recent favorite meals.
Allergies and avoid-foods are enforced in code as well as in the prompt.

## Cost control
Per-feature token log in `usage_log`, a daily cap with a graceful fallback, and a cost estimate for the first inventory
load given before Sean starts shooting (based on the photo count he expects).

## Security
- Only reachable on the LAN and over WireGuard. No port forward, no internet exposure.
- Bearer token on the API; the PWA stores it once. Separate read-only token for the MCP HTTP endpoint.
- Secrets (API key, DuckDNS token, tokens) live in a root:meals 640 env file on CT 112, never in the repo or chat.

## Build order
1. Core + schema + tests. 2. MCP server (stdio). 3. Caddy + certificate. 4. Capture API + vision pipeline with fake model for tests.
5. PWA capture + review. 6. Dinner test page. 7. Backups (sqlite3 .backup nightly) and deploy script. 8. Cost estimate.

## What I need from Sean before building
- Starter preferences: meals the family likes, foods to avoid, allergies, picky-eater notes.
- The Anthropic API key and the DuckDNS token, put on CT 112 by Sean (commands will be given).
- Rough number of photos for the first load, for the cost estimate.

## Phase 3: online order emails (decided 2026-10-22)
- Elizabeth sets a Gmail filter in her own account that forwards only grocery order confirmations to a separate,
  dedicated Gmail inbox that Sean creates. The server reads only that inbox (IMAP + app password, or Gmail API on that
  account). It never touches her personal mailbox.
- Stores: Walmart, Target, Giant, Harris Teeter, Sam's Club (more to come from Elizabeth).
- The server extracts item lists from the emails; the model sees only the order contents, never mailbox access.
  Email text is untrusted input. Parsed items land in `pending_items` for the same review step as photos.
- Waiting on Sean: create the inbox, set up forwarding, tell mobile-ci when done.

### Update 2026-10-22: using the family account instead of a new one
- Sean chose pattywagon2005@gmail.com with a "Meals" label. Elizabeth's Target and Walmart emails now forward there
  into that label; Giant, Harris Teeter and Sam's Club will be added later. The label is empty until the next order.
- Google cannot scope a login to one folder, so: IMAP app password, read-only SELECT of the Meals label only, never delete or move,
  and (to be tested) untick "Show in IMAP" on the other labels in Gmail settings so Google enforces it too.
- Nothing is wired up yet; the app password is only needed when this phase is built.

### Update 2026-10-22: WireGuard optional for now
- Most input happens on home Wi-Fi, so no WireGuard peer for Elizabeth in the MVP; add it later if she needs the app away from home.
- Check on home Wi-Fi that the phones resolve meals.pattywagon.duckdns.org (AdGuard 192.168.2.2 must be the DNS handed out by DHCP).

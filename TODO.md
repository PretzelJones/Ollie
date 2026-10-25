# Meals app to-do

## Waiting on Sean
- [x] HTTPS is live (2026-10-23): https://meals.pattywagon.duckdns.org
- [ ] More shelf photo testing (whenever Sean has photos).

## After HTTPS
- [ ] Phones and the kids' tablet: no code needed at home any more (2026-10-23).
      1. In Safari open https://meals.pattywagon.duckdns.org (tablet: https://meals.pattywagon.duckdns.org/board)
      2. Share > Add to Home Screen. Delete the old Pantry icon.
      Note: the tablet now has full access on the home Wi-Fi (the board page just doesn't show the rest).
- [x] App bound to 127.0.0.1 only; port 8430 closed to the LAN (2026-10-24).
- [x] Photo button on the shopping list (2026-10-24)
- [ ] Voice in Chat: mic button (dictation) and "read replies aloud".
- [ ] Optional: rotate the access code (it was pasted in chat once; it now only matters from outside the house).

## Next
- [x] Deals from weekly ads (2026-10-23): List tab, daily refresh.
- [ ] Price memory from receipt photos (what we actually paid, per store).
- [ ] Price memory from Target/Walmart order emails (Phase 3).
- [ ] Per-store estimates for the whole list ("Giant ~$84, 12 of 14 priced").
- [ ] Split suggestions (max 2 stores, only above a savings threshold; mind $35 delivery minimums).

- [x] Weekly meal plan + family rules + meal ingredients (2026-10-23).
- [ ] Ask Sean: what do Brody and Emma eat on chili nights? (rule saved with nothing decided; plan flags it)
- [ ] Import Elizabeth's written recipes (photo of the recipe card -> meal + ingredients, reviewed).
- [ ] Planner could lean on this week's deals (e.g. ground beef on sale -> tacos).

## Later
- [ ] Alexa skill (private, dev mode). Needs an Alexa-only public path; homelab sets up the router side.
- [ ] MCP server.
- [ ] Phase 3: order emails from the Meals label on pattywagon2005 (IMAP, read-only; app password only when built).
- [ ] WireGuard peer for Elizabeth's phone (homelab), if needed.
- [ ] Barcode scanning; ingredient lists per recipe.

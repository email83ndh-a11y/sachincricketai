# Cricket App — "Missing / Partial" Features Fixed

Drop these two files back into your project (same paths) and you're done:
- `backend/advanced_fantasy.py`  → replaces the existing file
- `frontend/index.html`          → replaces the existing file

No other files were touched. Every backend endpoint these features need
(`/fantasy/captain-suggestions`, `/fantasy/advanced`, `/venues/{v}/stats`,
`/players/{p}/career`, `/players/compare`, `/players/{p}/vs-team`,
`/season/{s}/leaderboard`, `/season/{s}/summary`) **already existed** in
`backend/api.py` — the gap was that the frontend never called them, and one
backend function was missing. Both are fixed now.

## 1. Fantasy Captain Suggestion — API Integration ✅
`screen-fantasy` now has a "🎯 AI Captain Suggestions" card (Team 1 / Team 2 /
Venue / Contest type inputs). It calls `GET /fantasy/captain-suggestions` and
renders the Captain/VC pick plus the ranked suggestion list with predicted
points, ownership % and risk score.

## 2. Advanced Fantasy — New Screen ✅
New screen `screen-advanced-fantasy` (reachable from **More → Advanced Fantasy
Team**). Form for Team 1/2, venue, contest type, must-include/must-exclude →
`POST /fantasy/advanced`.

**Backend bug fixed:** `api.py` imported `get_advanced_team` from
`advanced_fantasy.py`, but that function didn't exist, so the endpoint always
returned "module not available." Added `get_advanced_team()` to
`advanced_fantasy.py`: it resolves both squads, runs `fantasy_team.select_best_xi`
for the base XI, then feeds that XI into `AdvancedFantasyEngine` for
differential picks, GL/H2H captain recommendations, a risk-reward matrix,
stack suggestions and a Monte-Carlo team simulation (floor/mean/ceiling).
The screen renders all of it.

## 3. Venue Statistics — Full Venue Report ✅
The existing "View Full Venue Report" button (previously just a toast) now
opens a new `screen-venue-report`. It calls `GET /venues/{venue}/stats`
(with an editable `last_n`) and shows toss splits, per-innings averages,
pace vs spin wicket %, and pitch/dew factors.

## 4. Player Career — Career Graph ✅
Player detail screen now has a "📊 Full Career Stats" card. It calls
`GET /players/{name}/career` and renders an SVG bar-chart graph (runs,
wickets, 50s, 100s, 3-fers, 5-fers) plus batting/bowling averages, SR,
economy and fantasy-point stats.

## 5. Player Comparison — Compare Players UI ✅
`screen-compare` now has a "⚖️ Compare Real Players" section (two player-name
inputs + last-N) wired to `GET /players/compare`, highlighting whichever
player leads in avg runs, strike rate and fantasy points.

## 6. Player vs Team — New Tab ✅
`screen-history-analysis`'s three tabs ("Team vs Team", "Player vs Team",
"Venue History") were static labels with no click handlers — now they
actually switch panels. "Player vs Team" takes a player + opponent team and
calls `GET /players/{name}/vs-team`, showing the head-to-head record and
match log. "Venue History" also now pulls real venue stats.

## 7. Season Leaderboard — New Screen ✅
New screen `screen-season-leaderboard` (**More → Season Leaderboard**).
Season input + metric tabs (Fantasy Pts / Runs / Wickets) + optional match
type → `GET /season/{season}/leaderboard`, rendered as a ranked list.

## 8. Season Summary — New Screen ✅
New screen `screen-season-summary` (**More → Season Summary**). Season input
→ `GET /season/{season}/summary`, rendering total matches/runs/wickets/
sixes/fours/players plus Orange Cap, Purple Cap, Six King and Fantasy King
cards.

## Notes
- All new screens reuse the app's existing CSS classes (`card`, `stat-grid`,
  `stat-box`, `input-field`, `chip`, etc.) so they match the current look.
- All calls go through the existing `apiFetch()` helper, so auth headers and
  401-refresh already work for these screens.
- Since the mock/demo data (`FORMAT_DATA`) uses fictional team/player names
  that won't exist in your real Postgres DB, these new panels take real
  names as text input rather than assuming the mock names — type actual
  team codes / player names / season strings (e.g. "IPL 2024") that exist in
  your database.
- `historical_analysis.py.bak` and the duplicate `Venue normalize.PY` /
  `Fix venue data.PY` / `apply fixes.py` (space-in-filename duplicates) in
  your `backend/` folder are leftover artifacts — worth deleting, not
  touched here since they weren't part of this request.
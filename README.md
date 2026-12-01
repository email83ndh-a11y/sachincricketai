# 🏏 Cricket AI

An end-to-end AI-powered cricket fantasy assistant for **Dream11** and **MyTeam11**.  
Ingests ball-by-ball Cricsheet data, runs statistical + ML predictions, and exposes a FastAPI REST API for building optimal fantasy XIs (with a static HTML/CSS/JS frontend).

> **Database:** PostgreSQL (connection pooled via `psycopg2.pool.ThreadedConnectionPool`).  
> **ML Engine:** XGBoost v2.0.3 with 40-bat + 35-bowl features.

---

## Quick Start

```bash
# Activate virtual environment
source .venv/bin/activate

# Make sure DATABASE_URL is set (see Environment Variables below)
export DATABASE_URL=postgresql://user:password@localhost:5432/cricket_ai

# Start FastAPI backend
PYTHONPATH=. uvicorn backend.api:app --reload

# Frontend
# Serve frontend/index.html at http://localhost:5500 (see below).
# It calls 127.0.0.1:8000 by default; set window.CRICKET_API_BASE for another backend.
```

**Distribution safety:** Never include `.env`, `.env.backup`, `.env.save`, or `.git` in a shared ZIP. `.gitignore` does not filter files from every ZIP utility; distribute only the source files and `.env.example`.

---

## Features

| Module | What it does |
|---|---|
| **Prediction Engine** | Hybrid rule-based + XGBoost model; tier-gated (Free / Basic / Premium) |
| **Fantasy Team Builder** | Role-aware XI selection with credit budget, captain/VC picks, differential finder |
| **Advanced Fantasy** | Grand League optimizer, Monte Carlo simulation, bankroll manager, exposure tracker |
| **Pitch Intelligence** | Pitch type classification, dew factor, toss impact, phase-wise wicket & boundary analysis |
| **Historical Analysis** | Batsman vs bowler H2H, venue averages, season-wise progression |
| **Stats Engine** | Career, recent form, venue, phase (PP/mid/death), consistency & impact ratings |
| **Team Selector** | Manual playing XI input with Dream11 rules & credit constraints |
| **Subscription System** | Free / Pro / Elite plans with daily team & API call limits |
| **ML Module** | XGBoost bat + bowl models (40 + 35 features), SHAP-compatible, incremental retraining |
| **REST API** | FastAPI backend exposing all modules; PostgreSQL-backed cache, prediction log, admin endpoints |
| **Auth** | Email OTP + password login, JWT sessions, registration flow |
| **Static Frontend** | Vanilla HTML/CSS/JS dashboard: stats, venue, predictions, Fantasy XI, captain picks, Live Match Center, Live Fantasy Tracker, leaderboard, admin |

Admin-published match teams unlock 30 minutes before the scheduled start time (IST). At match start they move to a read-only Past tab, and disappear from the user page 7 days later.

Email notifications for team publication/update, the 30-minute unlock, and the 3-day subscription-expiry reminder are delivered from a durable outbox. Configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `SMTP_FROM`, and `PUBLIC_APP_URL`; notifications are sent only to active users with verified email addresses. Admin match-team publish/edit/delete actions are retained in the audit log. Re-publishing an identical XI for the same match is rejected.

### Live cricket provider integration

The Live Matches page polls the provider feed every 15 seconds. The API accepts
provider-normalized snapshots at `POST /live/provider/updates`; a licensed
provider adapter must map its feed to this contract and send the server-side
`LIVE_FEED_INGEST_TOKEN` in the `X-Live-Feed-Token` header. The browser never
receives this token. Configure `LIVE_FEED_PROVIDER_NAME` for the status label.

Each update is a complete match snapshot (not a delta) with `match_id`, `team1`,
`team2`, `status` (`upcoming`, `live`, `innings_break`, `completed`, or
`abandoned`), and optional `provider_match_id`, `venue`, `match_type`, `score`,
`toss_result`, `updated_at`, `playing_xi`, `injuries`, `replacements`, `balls`,
and `player_stats`. `playing_xi` items have `name`, optional `team`, and
`is_confirmed`; incident items have `player`, optional `team`, `details`, and
`replacement`; ball items have `event_id`, `innings`, `over`, `ball`, `text`,
`runs`, and `wicket`. `player_stats` uses the scoring fields `name`, optional
`team`, `runs`, `balls_faced`, `fours`, `sixes`, `got_out`, `wickets`,
`overs_bowled`, `runs_conceded`, `maidens`, `catches`, `stumpings`, `run_outs`,
and `wicket_kinds`. The payload is validated and persisted; live fantasy points
are calculated with the project's scoring rules. After match start the selected
XI is not automatically changed; only its live points refresh from the feed.

The ingest contract is provider-neutral; it does not itself poll or license an
external data vendor. Configure a vendor adapter to push snapshots before
expecting live scores, toss, confirmed XI, incidents, or ball updates to appear.

---

## Project Structure

```
cricket-ai/
├── backend/
│   ├── api.py                  # FastAPI REST API (all endpoints)
│   ├── database.py             # PostgreSQL layer — connection pool, sqlite-compat query wrapper
│   ├── auth.py                 # Registration/login, JWT, OTP
│   ├── stats.py                # Statistics engine (batting, bowling, venue, matchup)
│   ├── prediction_engine.py    # Hybrid prediction engine v4.0
│   ├── fantasy_team.py         # Fantasy XI selector (Dream11 + MyTeam11 rules)
│   ├── advanced_fantasy.py     # GL optimizer, Monte Carlo, bankroll, exposure tracker
│   ├── pitch_engine.py         # Pitch intelligence & venue analysis
│   ├── historical_analysis.py  # H2H, venue & pitch historical analysis
│   ├── import_data.py          # Cricsheet JSON → PostgreSQL pipeline
│   ├── payment.py              # Razorpay payment integration
│   └── subscription.py         # Subscription plan management
├── ml/
│   ├── model.py                # XGBoost model (train, save, load, predict)
│   ├── features.py             # Feature engineering (40-bat + 35-bowl features)
│   ├── prediction_engine_ml.py # ML prediction interface (squad ranking, Dream11 pick)
│   ├── data/                   # (Optional) local CSVs / feature cache
│   └── saved_models/           # batting_xgb.pkl, bowling_xgb.pkl (auto-generated)
├── frontend/
│   ├── index.html              # Static dashboard (login/register, predictions, Fantasy XI, etc.)
│   ├── script.js                # API calls, dynamic API_BASE for local/deployed envs
│   └── style.css
├── data/
│   └── raw_matches/            # Cricsheet JSON files go here
├── requirements.txt
└── README.md
```

---

## Quick Start (Detailed)

### 1. Prerequisites

- Python 3.10+
- macOS / Linux / Windows
- A running PostgreSQL instance (local, Docker, or hosted — e.g. Supabase, Railway, Render)

### 2. Clone & install dependencies

```bash
git clone <your-repo-url>
cd cricket-ai
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

> **macOS note:** If XGBoost fails with `libomp.dylib` error, use the pinned version:
> ```bash
> pip install xgboost==2.0.3
> ```

### 3. Configure environment variables

Create a `.env` file in the project root:

```bash
# PostgreSQL connection string
DATABASE_URL=postgresql://user:password@localhost:5432/cricket_ai

# Razorpay (for payment integration)
RAZORPAY_KEY_ID=your_key_here
RAZORPAY_KEY_SECRET=your_secret_here
RAZORPAY_WEBHOOK_SECRET=your_webhook_secret_here

# Auth secrets (required in production; generate each separately with
# `openssl rand -hex 32`, then paste the results into these settings)
JWT_SECRET=
ADMIN_TOKEN=

# SMTP (for OTP emails — Gmail App Password recommended)
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USER=your_gmail@gmail.com
SMTP_PASS=your_gmail_app_password
```

### 4. Initialise tables

```bash
PYTHONPATH=. python backend/database.py
```

Creates all tables and seeds venue data.

### 5. Download & import match data

Download Cricsheet IPL JSON data:

```
https://cricsheet.org/downloads/ipl_male_json.zip
```

Unzip into `data/raw_matches/ipl_male_json/`, then run:

```bash
# Import everything
python backend/import_data.py

# Import a specific file
python backend/import_data.py --file data/raw_matches/1234567.json

# Filter by season
python backend/import_data.py --season "IPL 2024"

# Dry run (no DB writes)
python backend/import_data.py --dry-run

# Write a JSON import validation report
python backend/import_data.py --season "Indian Premier League" --report reports/ipl-import-report.json

# Inspect completeness and integrity (schema initialization/migrations run first)
python backend/import_data.py --validate-db --report reports/database-validation.json

# Opt-in: after a sufficiently large successful import, retrain matching models
python backend/import_data.py --season "Indian Premier League" --auto-retrain
```

The validation report lists IPL seasons present, completed matches without
deliveries, repeated delivery coordinates, possible duplicate match metadata,
and player names not linked to the player master. These checks report what is
actually in PostgreSQL; they do not prove that the external source archive is
complete. Download and import the official Cricsheet IPL JSON archive before
using the season coverage report to assess historical coverage. Re-imports
replace match-scoped stats and deliveries in one transaction, and repeated
match IDs within a folder are reported instead of imported twice.

Automatic retraining is disabled by default. To enable it for regular imports,
set `AUTO_RETRAIN_ON_IMPORT=true` and tune `AUTO_RETRAIN_MIN_MATCHES` in `.env`.
The importer evaluates newly trained models on a holdout split and reports any
formats skipped for insufficient training data. A retraining failure returns a
non-zero exit status instead of being silently treated as success.

### 6. Train the ML models (optional — required for Premium predictions)

```bash
python ml/model.py --train
# Train on imported historical match data, including format-specific models:
PYTHONPATH=. python backend/train_real.py --format all --eval
```

Saves `batting_xgb.pkl` and `bowling_xgb.pkl` to `ml/saved_models/`.

### 7. Start the API

```bash
PYTHONPATH=. uvicorn backend.api:app --reload --port 8000
```

Interactive docs: `http://localhost:8000/docs`

### 8. Open the frontend

Serve the `frontend/` directory, for example with `python -m http.server 5500 --directory frontend`, then open `http://localhost:5500`. The static frontend uses `http://127.0.0.1:8000` by default; set `window.CRICKET_API_BASE` before loading `script.js` to point it at another backend. Configure `ALLOWED_ORIGINS` to include the frontend origin.

---

## API Overview

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | DB health check |
| GET | `/stats` | DB summary stats |
| GET | `/players/search?q=Kohli` | Fuzzy player search |
| GET | `/players/{name}/form` | Recent form (last N matches) |
| GET | `/players/{name}/phase` | Phase-wise batting/bowling split |
| GET | `/players/top` | Top performers |
| POST | `/players/upsert` | Add / update a player |
| GET | `/matches` | List matches (filter: season, venue, team) |
| GET | `/matches/{match_id}` | Single match detail |
| POST | `/matches` | Insert a new match |
| GET | `/venues` | All venues |
| GET | `/venues/{name}/stats` | Venue pitch analysis |
| POST | `/venues/upsert` | Add / update a venue |
| POST | `/predict/player` | Single player fantasy score |
| POST | `/predict/team` | Full XI prediction |
| GET | `/predict/history` | Prediction log |
| POST | `/predict/actual` | Update actual points post-match |
| GET | `/predict/accuracy` | Model accuracy report |
| POST | `/fantasy/team` | Optimal fantasy XI |
| POST | `/fantasy/matchup` | Batsman vs bowler H2H |
| POST | `/fantasy/captain-suggestions` | Captain/VC suggestions |
| GET | `/subscription/{user_id}` | User plan & usage |
| POST | `/subscription/activate` | Activate a subscription |
| POST | `/auth/register` | Register (sends OTP) |
| POST | `/auth/login` | Login (password or OTP) |
| POST | `/admin/cache/clear` | Clear API cache |
| POST | `/admin/recalculate-fp` | Recalculate all fantasy points |

Full interactive docs: `http://localhost:8000/docs`

---

## Subscription Plans

### Current plans

| Plan | Teams/day | Price |
|---|---|---|---|
| Free 🆓 | 1 generated team per account per India calendar day | ₹0 |
| Premium 👑 | Up to 999 generated teams per day, with a 40-team request maximum | ₹17 per 30 days |

Team generation requires login. These limits are enforced by the API; other
public statistics and analysis pages remain available without a subscription.

---

## Database Schema (PostgreSQL, 17 tables)

| Table | Purpose |
|---|---|
| `matches` | Match metadata (date, venue, teams, result, toss) |
| `ball_by_ball` | Every delivery — batsman, bowler, runs, extras, wicket |
| `player_match_stats` | Per-match batting, bowling & fielding aggregates + fantasy points |
| `players` | Player master (role, team, credit, batting/bowling style) |
| `venues` | Pitch type, pace/spin/batting factors, average scores |
| `prediction_log` | Predicted vs actual fantasy points, confidence, model version |
| `api_cache` | DB-backed TTL cache for expensive API queries |
| `users` | Account records — username/email/phone, hashed password, OTP |
| `subscriptions` | User plan, daily limits, expiry |
| `model_versions` | ML model registry (MAE, RMSE, R², active flag) |
| `feature_store` | Pre-computed feature vectors for ML training (JSON text) |
| `playing_xi` | Manual playing XI input per match |
| `live_matches` | Live match state & score tracking |
| `player_ownership` | Dream11 contest ownership % per player |
| `match_weather` | Weather & pitch conditions at match time |
| `player_credits` | Dream11 credit values per player per match |
| `payments` | Razorpay payment records & transaction history |

> PostgreSQL connections are pooled via `psycopg2.pool.ThreadedConnectionPool` and shared safely across FastAPI workers. A `_PGCompatConnection` wrapper lets the rest of the codebase keep using sqlite-style `conn.execute(sql, params)` calls with `?` placeholders — these are auto-translated to `%s` under the hood.

---

## ML Models

| Model | Input features | Output |
|---|---|---|
| Batting XGBoost | 40 features (career, form, venue, phase, context, H2H) | Expected Dream11 fantasy pts (0–200) |
| Bowling XGBoost | 35 features | Expected Dream11 fantasy pts (0–200) |
| All-rounder | Weighted blend (bat × 0.55 + bowl × 0.45) | Combined fantasy pts |

```bash
python ml/model.py --train       # Train & save models
python ml/model.py --test        # Run a prediction test
python ml/model.py --importance  # View top SHAP feature weights
python ml/model.py --cv          # k-fold cross-validation
```

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | — | PostgreSQL connection string (required) |
| `RAZORPAY_KEY_ID` | — | Razorpay API key (for payments) |
| `RAZORPAY_KEY_SECRET` | — | Razorpay secret key |
| `RAZORPAY_WEBHOOK_SECRET` | — | Razorpay webhook signing secret |
| `JWT_SECRET` | — | Secret used to sign authentication tokens; required in production |
| `ADMIN_TOKEN` | — | Token protecting admin endpoints; required in production |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASS` | — | SMTP config for OTP emails |
| `COMPANY_NAME` | — | Legal/business operator name shown on the website |
| `SUPPORT_EMAIL` | — | Public support and privacy contact email |
| `PUBLIC_APP_URL` | `http://localhost:5500` | App URL used in notification emails |

---

## Requirements

- Python 3.10+
- PostgreSQL server (local, Docker, or hosted)
- `xgboost==2.0.3` (pinned for macOS libomp compatibility)
- See `requirements.txt` for all Python packages

## Deploy a free Render demo

1. Push this project to a GitHub repository (keep `.env` and all real secrets out of Git).
2. In Render, choose **New → Blueprint**, connect the repository, and review `render.yaml`.
3. Apply the Blueprint. It creates the web service and a free PostgreSQL database in Singapore.
4. Add the required SMTP, Google OAuth, and Razorpay values as Render environment secrets, then redeploy.
5. Test `/ready`, registration/login, email OTP, and test-mode checkout.

The free PostgreSQL database is temporary and expires; use it only for demos.
For a real launch, upgrade to a persistent database, import and validate the
cricket dataset, set production provider credentials and legal details, and
verify backups and restore procedures before accepting users or payments.

---

## License

MIT

## Commercial launch readiness

The app's current subscription model is **Free** (1 generated team per account
per India calendar day) and **Premium** (₹17 for 30 days, up to 999 generated
teams per day; at most 40 per request). Team generation requires an account.
The app provides analysis and suggestions only; it does not operate paid
fantasy contests or promise winnings.

The Terms and Privacy pages in `frontend/` are review drafts, not legal advice.
New account registration requires an explicit agreement, with the accepted
terms version and timestamp saved on the account.
Before accepting live payments:

1. Replace the draft operator details with the registered legal/business name
   and business address; confirm the public support email and phone.
2. Publish a refund, cancellation, and customer-support response policy and
   have counsel review the Terms and Privacy pages for the launch market.
3. Configure and test Razorpay live credentials and webhook signing in the
   provider dashboard; never use live credentials in local development.
4. Set `ENV=production`, strong unique `JWT_SECRET` and `ADMIN_TOKEN`, a
   production-only `ALLOWED_ORIGINS` list, and verified SMTP delivery.
5. Deploy the frontend over HTTPS, test signup/login/email verification and
   paid checkout end-to-end, and verify database backups and restore procedures.
6. Run the relevant test suite against a staging database before deployment.
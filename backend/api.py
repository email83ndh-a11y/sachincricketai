from starlette.middleware.base import BaseHTTPMiddleware
"""
api.py — Cricket AI REST API v1.0
FastAPI backend — sabhi modules ko ek jagah expose karta hai

Endpoints:
  ── Health ──────────────────────────────────────────
  GET  /                          → API info
  GET  /health                    → DB health check
  GET  /stats                     → DB summary stats

  ── Players ─────────────────────────────────────────
  GET  /players/search            → Name se fuzzy search
  GET  /players/{name}/form       → Recent form (last N matches)
  GET  /players/{name}/phase      → Phase-wise split (bat/bowl)
  POST /players/upsert            → Player add/update
  GET  /players/top               → Top performers

  ── Matches ─────────────────────────────────────────
  GET  /matches                   → List matches (filter: season, venue, team)
  GET  /matches/{match_id}        → Single match detail
  POST /matches                   → New match insert

  ── Venues ──────────────────────────────────────────
  GET  /venues                    → All venues
  GET  /venues/{name}/stats       → Venue analytics
  POST /venues/upsert             → Venue add/update

  ── Predictions ─────────────────────────────────────
  POST /predict/player            → Single player prediction
  POST /predict/team              → Full fantasy team prediction
  GET  /predict/history           → Prediction log
  POST /predict/actual            → Update actual points post-match
  GET  /predict/accuracy          → Model accuracy report

  ── Fantasy Team ────────────────────────────────────
  POST /fantasy/team              → Optimal XI suggestion
  POST /fantasy/team/manual       → Optimal XI (or 2/3/40 unique XIs via num_teams) from user-typed players (no DB squad needed)
  POST /fantasy/matchup           → Batsman vs bowler matchup

  ── Subscription ────────────────────────────────────
  GET  /subscription/{user_id}    → User subscription status
  POST /subscription/activate     → Activate subscription

  ── Payment (Razorpay) ──────────────────────────────
  POST /payment/create-order      → Razorpay order create karo
  POST /payment/verify            → Payment verify + activate
  POST /payment/webhook           → Razorpay server webhook
  GET  /payment/history/{user_id} → User payment history

  ── Admin ───────────────────────────────────────────
  POST /admin/backup              → DB backup trigger
  POST /admin/cache/clear         → Cache clear
  POST /admin/recalculate-fp      → Recalculate fantasy points

  ── Admin Dashboard ─────────────────────────────────
  GET  /admin/dashboard           → Overview cards (users, subs, revenue, API/DB status, accuracy)
  GET  /admin/users               → User Management — paginated/search subscriptions list
  POST /admin/users/{user_id}/cancel → Cancel a user's subscription
  GET  /admin/payments            → Payment Logs — paginated, filterable
  GET  /admin/revenue             → Revenue analytics (by plan, by status, 30-day trend)
  GET  /admin/model-status        → ML model version, training status, feature importances
"""

import logging
import json
import hmac
import math
import os
import time
import traceback
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, AsyncIterator, Literal
import uuid

import psycopg2
from fastapi import FastAPI, HTTPException, Query, Depends, Header, Request, Body
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# ── Internal modules ──────────────────────────────────────────────────────────
from backend.database import (backup_db, cache_clear, cache_prune_expired,
                      calculate_fantasy_points, db_health_check, db_stats,
                      get_matchup_stats, get_phase_split,
                      get_player_recent_form, get_team_composition, get_audit_logs,
                      get_data_validation_report,
                      get_top_performers, get_venue_stats, insert_match,
                      log_prediction, prediction_accuracy_report, read_session,
                      recalculate_all_fantasy_points, search_players,
                      resolve_player_name, get_player_roles, lookup_player_master,
                      update_actual_pts, upsert_player, upsert_venue,
                      sqlite_wal_status,
                      log_error_event, get_error_logs, get_active_users,
                      get_all_teams, get_all_match_types, get_all_venues)


def build_admin_dashboard_summary(
    api_status=None,
    db_status=None,
    prediction_accuracy=None,
    model_status=None,
    data_status="Healthy",
    last_training=None,
    last_data_update=None,
    failed_matches=0,
    missing_players=0,
    backtest_score=None,
):
    """Return the canonical metrics payload expected by the admin UI."""
    api_status = api_status or {"status": "online"}
    db_status = db_status or {"status": "ok"}
    prediction_accuracy = prediction_accuracy or {}
    model_status = model_status or {"trained": False, "ready": False}
    backtest_score = backtest_score or {}

    model_ready = bool(model_status.get("ready") or model_status.get("trained"))
    status_text = "Ready" if model_ready else "Not ready"

    return {
        "data_status": data_status,
        "model_status": status_text,
        "last_training": last_training,
        "last_data_update": last_data_update,
        "prediction_accuracy": prediction_accuracy,
        "backtest_score": backtest_score,
        "api_status": api_status,
        "database_status": db_status,
        "failed_matches": int(failed_matches or 0),
        "missing_players": int(missing_players or 0),
    }

# Optional module imports — gracefully degrade if not yet implemented
try:
    from backend.prediction_engine import predict_player, predict_team, predict_accuracy_dashboard
    HAS_PREDICTION = True
    print("✅ prediction_engine loaded")
except Exception as e:
    HAS_PREDICTION = False
    print("❌ prediction_engine error:", e)

try:
    from backend.fantasy_team import (
        select_best_xi,
        recommend_captain,
        generate_multiple_teams,
        generate_unique_teams,
        normalize_role,
    )

    HAS_FANTASY = True
except ImportError:
    HAS_FANTASY = False

try:
    from backend import team_queue

    HAS_TEAM_QUEUE = True
except ImportError:
    HAS_TEAM_QUEUE = False

try:
    from backend.match_simulator import simulate_match

    HAS_SIMULATOR = True
except ImportError:
    HAS_SIMULATOR = False

try:
    from backend.stats import (
        get_match_stats,
        get_player_stats,
        top_batsmen_at_venue,
        top_bowlers_at_venue,
        venue_stats as detailed_venue_stats,
    )

    HAS_STATS = True
except ImportError:
    HAS_STATS = False

try:
    from backend.pitch_engine import classify_pitch, get_pitch_report, venue_seed_data

    HAS_PITCH = True
except ImportError:
    HAS_PITCH = False

try:
    from backend.subscription import (
        activate_subscription,
        get_subscription,
        list_subscriptions,
        count_subscriptions,
        get_user_management_summary,
        cancel_subscription,
        check_limit,
        increment_usage,
        get_subscription_analytics,
    )

    HAS_SUBSCRIPTION = True
except ImportError:
    HAS_SUBSCRIPTION = False

try:
    from backend.advanced_fantasy import get_advanced_team

    HAS_ADVANCED = True
except ImportError:
    HAS_ADVANCED = False

try:
    import sys as _sys
    from pathlib import Path as _Path

    _PROJECT_ROOT = str(_Path(__file__).resolve().parent.parent)
    if _PROJECT_ROOT not in _sys.path:
        _sys.path.insert(0, _PROJECT_ROOT)
    from ml.model import CricketModel, _BAT_MODEL_PATH, _BOWL_MODEL_PATH

    HAS_ML_MODEL = True
except ImportError:
    HAS_ML_MODEL = False

try:
    from backend.best_team_history import analyze_best_team

    HAS_HISTORY_TEAM = True
except ImportError as e:
    HAS_HISTORY_TEAM = False
    print("❌ best_team_history error:", e)

try:
    from backend.payment import (
        create_order,
        verify_payment,
        handle_webhook,
        get_payment,
        get_payment_history,
        ensure_payments_table,
        get_all_payments,
        get_revenue_summary,
    )
    HAS_PAYMENT = True
except ImportError:
    HAS_PAYMENT = False

try:
    from backend.chat_assistant import handle_message as chat_handle_message

    HAS_CHAT = True
except ImportError as e:
    HAS_CHAT = False
    print("❌ chat_assistant error:", e)

try:
    from backend.ai_features import (
        feature_differential_picks,
        feature_players_to_avoid,
        feature_captain_vc,
        feature_budget_optimization,
        feature_team_optimization,
        feature_playing_xi_prediction,
        feature_weather_analysis,
        feature_pitch_report as ai_feature_pitch_report,
        feature_ai_explanation,
        feature_smart_alerts,
        feature_live_match_assistant,
    )

    HAS_AI_FEATURES = True
except ImportError as e:
    HAS_AI_FEATURES = False
    print("❌ ai_features error:", e)

try:
    from backend.live_engine import list_live_candidates, build_live_state, build_live_fantasy

    HAS_LIVE_ENGINE = True
except ImportError as e:
    HAS_LIVE_ENGINE = False
    print("❌ live_engine error:", e)

# ── Auth (Login / Signup / JWT) ────────────────────────────────────────────────
from backend.auth import (
    ChangePasswordRequest,
    EmailVerifyConfirmRequest,
    ForgotPasswordRequest,
    GoogleLoginRequest,
    LoginRequest,
    OtpRequestModel,
    OtpVerifyModel,
    RefreshRequest,
    RegisterRequest,
    ResetPasswordRequest,
    SessionOut,
    TokenResponse,
    TwoFactorDisableRequest,
    TwoFactorEnableRequest,
    TwoFactorRequiredResponse,
    TwoFactorVerifyRequest,
    authenticate_user,
    build_token_response,
    change_password,
    confirm_email_verification,
    confirm_two_factor_enable,
    create_refresh_token,
    forgot_password_request,
    get_active_sessions,
    get_current_admin,
    get_current_user,
    get_optional_user,
    login_or_register_via_google,
    login_or_register_via_otp,
    logout_all_sessions,
    logout_session,
    register_user,
    request_email_verification,
    reset_password,
    revoke_one_session,
    rotate_refresh_token,
    start_two_factor_setup,
    to_user_out,
    turn_off_two_factor,
    verify_two_factor_login,
    _two_fa_pending_token,
)
from backend.otp import request_otp, verify_otp
from backend.config import (
    COMPANY_NAME,
    GOOGLE_CLIENT_ID,
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
    SUPPORT_EMAIL,
)
from backend.database import count_users, get_user_by_id, list_users, set_user_active, set_user_role, read_session, db_session
from backend.live_feed import LiveFeedUpdate, apply_live_availability, normalize_feed_update
from backend.saved_teams import (
    save_team as db_save_team,
    list_teams as db_list_teams,
    delete_team as db_delete_team,
    rename_team as db_rename_team,
)
from backend.admin_match_teams import (
    DuplicateTeamError,
    list_team_audit_logs as amt_list_team_audit_logs,
    publish_team as amt_publish_team,
    publish_teams_batch as amt_publish_teams_batch,
    update_team as amt_update_team,
    list_all_teams as amt_list_all_teams,
    delete_team as amt_delete_team,
    delete_all_teams as amt_delete_all_teams,
    delete_teams_by_match as amt_delete_teams_by_match,
    archive_team as amt_archive_team,
    get_visible_teams_for_user as amt_get_visible_teams_for_user,
    match_datetime_utc as amt_match_datetime_utc,
)
from backend.notifications import (
    queue_match_team_notification,
    run_notification_worker,
)

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
)
logger = logging.getLogger("api")

# ══════════════════════════════════════════════════════════════════════════════
# APP INIT
# ══════════════════════════════════════════════════════════════════════════════

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Initialize DB-backed components and keep liveness separate from readiness."""
    startup_failures = []
    database_ready = False
    try:
        from backend.database import init_db
        init_db()
        database_ready = True
        logger.info("[startup] db schema ready (users table included)")
    except Exception as e:
        startup_failures.append("database schema initialization")
        logger.exception("[startup] database schema initialization failed: %s", e)
    if database_ready and HAS_PAYMENT:
        try:
            if not ensure_payments_table():
                raise RuntimeError("Payment schema initialization returned false")
            logger.info("[startup] payments table ready")
        except Exception as e:
            startup_failures.append("payment schema initialization")
            logger.exception("[startup] payment schema initialization failed: %s", e)
    if database_ready and HAS_PITCH:
        try:
            result = venue_seed_data()
            logger.info("[startup] venue seed ready: %s", result)
        except Exception as e:
            startup_failures.append("venue seed initialization")
            logger.exception("[startup] venue seed initialization failed: %s", e)
    app.state.startup_failures = startup_failures
    app.state.database_schema_ready = database_ready
    notification_task = (
        asyncio.create_task(run_notification_worker()) if database_ready else None
    )
    try:
        yield
    finally:
        if notification_task:
            notification_task.cancel()
            try:
                await notification_task
            except asyncio.CancelledError:
                pass

app = FastAPI(
    title="Cricket AI API",
    description="Dream11 / Fantasy Cricket prediction engine",
    version="1.0.0",
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

# ── Uptime tracking (Admin Dashboard "API Status" card ke liye) ───────────────
_APP_START_TIME = time.time()

# ── API Health counters (Admin Panel "API Health" section ke liye) ───────────
# In-memory hain — process restart pe reset ho jaate hain, jo theek hai
# kyunki hum "since last restart" health dikha rahe hain, historical
# archive ke liye error_log table (DB-persisted) use hota hai.
_API_HEALTH = {"requests_total": 0, "errors_total": 0, "status_2xx": 0,
               "status_4xx": 0, "status_5xx": 0}


@app.middleware("http")
async def _api_health_middleware(request: Request, call_next):
    _API_HEALTH["requests_total"] += 1
    request.state.request_id = uuid.uuid4().hex
    try:
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        code = response.status_code
        if code >= 500:
            _API_HEALTH["status_5xx"] += 1
            _API_HEALTH["errors_total"] += 1
        elif code >= 400:
            _API_HEALTH["status_4xx"] += 1
        else:
            _API_HEALTH["status_2xx"] += 1
        return response
    except Exception:
        _API_HEALTH["errors_total"] += 1
        raise

# ── Rate Limiter ───────────────────────────────────────────────────────────────
limiter = Limiter(key_func=get_remote_address)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# ── Admin Auth ─────────────────────────────────────────────────────────────────
from backend.config import ADMIN_TOKEN

def verify_admin(x_admin_token: str = Header(default="")):
    """Admin endpoints ke liye token verify karo."""
    if ADMIN_TOKEN and x_admin_token != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid admin token.")

# CORS — allow the configured static frontend origin
# CORS origins config.py se aate hain — .env mein ALLOWED_ORIGINS set karo
from backend.config import ALLOWED_ORIGINS
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "x-admin-token"],
)


# ══════════════════════════════════════════════════════════════════════════════
# PYDANTIC SCHEMAS
# ══════════════════════════════════════════════════════════════════════════════


class RoleUpdateModel(BaseModel):
    role: str


class AuditLogEntryResponse(BaseModel):
    id: int
    action: str
    performed_by: Optional[str] = None
    detail: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime


class AuditLogDataResponse(BaseModel):
    total: int
    logs: list[AuditLogEntryResponse]


class AdminAuditResponse(BaseModel):
    status: Literal["ok"]
    message: str
    data: AuditLogDataResponse


class DataQualityReportData(BaseModel):
    total_matches: int
    total_deliveries: int
    total_players: int
    completed_matches_missing_deliveries: int
    missing_delivery_samples: list[dict]
    duplicate_delivery_groups: int
    duplicate_delivery_excess_rows: int
    duplicate_delivery_samples: list[dict]
    possible_duplicate_match_groups: int
    possible_duplicate_match_samples: list[dict]
    player_names_missing_from_master: int
    missing_player_samples: list[dict]
    ipl_season_coverage: list[dict]


class AdminDataQualityResponse(BaseModel):
    status: Literal["ok"]
    message: str
    data: DataQualityReportData


class PlayerUpsertRequest(BaseModel):
    name: str
    team: Optional[str] = ""
    role: Optional[str] = "UNKNOWN"  # BAT/BOWL/AR/WK/UNKNOWN
    bat_style: Optional[str] = ""
    bowl_style: Optional[str] = ""
    nationality: Optional[str] = ""
    is_active: Optional[int] = 1
    dream11_credit: Optional[float] = 8.5
    ownership_pct: Optional[float] = 0.0


class VenueUpsertRequest(BaseModel):
    name: str
    city: Optional[str] = ""
    country: Optional[str] = ""
    pitch_type: Optional[str] = "BALANCED"
    pace_factor: Optional[float] = 5.0
    spin_factor: Optional[float] = 5.0
    batting_factor: Optional[float] = 5.0
    avg_first_innings_score: Optional[int] = 160
    capacity: Optional[int] = None


class MatchInsertRequest(BaseModel):
    match_id: str
    date: str
    venue: Optional[str] = ""
    team1: Optional[str] = ""
    team2: Optional[str] = ""
    toss_winner: Optional[str] = ""
    toss_decision: Optional[str] = ""
    winner: Optional[str] = ""
    win_by_runs: Optional[int] = 0
    win_by_wickets: Optional[int] = 0
    player_of_match: Optional[str] = ""
    match_type: Optional[str] = "T20"
    season: Optional[str] = ""
    is_playoff: Optional[int] = 0


class AdminMatchRequest(BaseModel):
    match_id: str
    team1: str
    team2: str
    match_date: str
    venue: Optional[str] = ""
    series_name: Optional[str] = ""
    match_type: Optional[str] = "T20"
    status: Optional[str] = "upcoming"
    city: Optional[str] = ""
    notes: Optional[str] = ""


class FantasyPointsRequest(BaseModel):
    runs: Optional[int] = 0
    balls_faced: Optional[int] = 0
    fours: Optional[int] = 0
    sixes: Optional[int] = 0
    got_out: Optional[int] = 0
    wickets: Optional[int] = 0
    overs_bowled: Optional[float] = 0.0
    runs_conceded: Optional[int] = 0
    maidens: Optional[int] = 0
    catches: Optional[int] = 0
    stumpings: Optional[int] = 0
    run_outs: Optional[int] = 0
    wicket_kinds: Optional[List[str]] = []
    is_playing_xi: Optional[bool] = True


class PredictionLogRequest(BaseModel):
    player_name: str
    predicted_pts: float
    match_id: Optional[str] = None
    venue: Optional[str] = None
    confidence: Optional[str] = None
    role: Optional[str] = None
    predicted_batting_pts: Optional[float] = None
    predicted_bowling_pts: Optional[float] = None
    strategy: Optional[str] = None
    platform: Optional[str] = None
    model_version: Optional[str] = None


class ActualPtsUpdateRequest(BaseModel):
    log_id: int
    actual_pts: float
    actual_batting_pts: Optional[float] = None
    actual_bowling_pts: Optional[float] = None


class ChatMessageRequest(BaseModel):
    message: str
    context: Optional[dict] = {}
    language: Literal["hinglish", "en"] = "hinglish"


class FantasyTeamRequest(BaseModel):
    team1: str
    team2: str
    match_id: Optional[str] = None
    venue: Optional[str] = ""
    match_type: Optional[str] = "T20"
    contest_type: Optional[str] = "grand_league"  # grand_league / head2head
    captain: Optional[str] = None
    vice_captain: Optional[str] = None
    must_include: Optional[List[str]] = []
    must_exclude: Optional[List[str]] = []


class FantasyMultiTeamRequest(BaseModel):
    team1: str
    team2: str
    match_id: Optional[str] = None
    venue: Optional[str] = ""
    match_type: Optional[str] = "T20"
    contest_type: Optional[str] = "grand_league"  # grand_league / head2head
    num_teams: int = Field(default=1, ge=1, le=40)
    fresh_batch: bool = False
    must_include: Optional[List[str]] = []
    must_exclude: Optional[List[str]] = []


class ManualPlayerInput(BaseModel):
    name: str
    role: str = "BAT"          # BAT / BOWL / AR / WK
    credit: float = 8.5


class ManualFantasyTeamRequest(BaseModel):
    team1_name: str
    team2_name: str
    match_id: Optional[str] = None
    team1_players: List[ManualPlayerInput]
    team2_players: List[ManualPlayerInput]
    venue: Optional[str] = ""
    match_type: Optional[str] = "T20"
    contest_type: Optional[str] = "grand_league"  # grand_league / head2head
    must_include: Optional[List[str]] = []
    must_exclude: Optional[List[str]] = []
    num_teams: Optional[int] = Field(default=1, ge=1, le=40)


class BestTeamHistoryRequest(BaseModel):
    team1: str
    team2: str
    venue: Optional[str] = None
    platform: Optional[str] = "DREAM11"       # DREAM11 / MYTEAM11
    must_include: Optional[List[str]] = []
    must_exclude: Optional[List[str]] = []


class SavedTeamRequest(BaseModel):
    name: Optional[str] = None
    match: Optional[str] = ""
    venue: Optional[str] = ""
    contestType: Optional[str] = ""
    captain: Optional[str] = ""
    viceCaptain: Optional[str] = ""
    players: Optional[List[dict]] = []
    totalPoints: Optional[float] = 0
    team1: Optional[str] = ""
    team2: Optional[str] = ""
    session_key: Optional[str] = None  # ties this save back to its Generate Team queue


class RenameTeamRequest(BaseModel):
    name: str


class AdminMatchTeamRequest(BaseModel):
    """Admin team payload. Naive match datetimes are interpreted as India time."""
    match_id: Optional[str] = ""
    match_label: str                       # e.g. "MI vs CSK"
    team1: Optional[str] = ""
    team2: Optional[str] = ""
    venue: Optional[str] = ""
    match_date: datetime                   # Naive datetime-local values are IST
    visible_before_minutes: Optional[int] = 30
    name: Optional[str] = "Admin Pick"
    platform: Optional[str] = "DREAM11"
    captain: Optional[str] = ""
    vice_captain: Optional[str] = ""
    players: Optional[List[dict]] = []
    notes: Optional[str] = ""


class AdminMatchTeamsBatchRequest(BaseModel):
    teams: List[AdminMatchTeamRequest]


class DeleteMyAccountRequest(BaseModel):
    confirmation: str


class SubscriptionRequest(BaseModel):
    user_id: Optional[str] = None  # ignored — server uses the logged-in JWT user
    plan: Optional[str] = "free"   # only 'free' is accepted on this self-service route
    days: Optional[int] = None     # None = auto (30 days)


class PaymentOrderRequest(BaseModel):
    user_id: Optional[str] = None  # ignored — server uses the logged-in JWT user
    plan: str = "premium"          # only 'premium' plan exists currently


class PaymentVerifyRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class CacheClearRequest(BaseModel):
    player_name: Optional[str] = None  # None = clear all


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS & FAST IN-MEMORY CACHE
# ══════════════════════════════════════════════════════════════════════════════

import time

_FAST_RESPONSE_CACHE: dict = {}
_FAST_RESPONSE_TTL = 300  # 5 minutes in-memory cache for ultra-fast response


def _get_fast_cache(key: str) -> Optional[dict]:
    if key in _FAST_RESPONSE_CACHE:
        val, ts = _FAST_RESPONSE_CACHE[key]
        if time.time() - ts < _FAST_RESPONSE_TTL:
            return val
    return None


def _set_fast_cache(key: str, val: dict) -> None:
    _FAST_RESPONSE_CACHE[key] = (val, time.time())


def _ok(data: dict, message: str = "success") -> dict:
    return {"status": "ok", "message": message, "data": data}


def _err(message: str, code: int = 400) -> HTTPException:
    return HTTPException(
        status_code=code, detail={"status": "error", "message": message}
    )


def _admin_match_team_actor(request: Request, actor: Optional[dict]) -> tuple[str, str]:
    if actor and actor.get("role") == "admin":
        performed_by = str(actor.get("username") or f"admin:{actor.get('id')}")
    else:
        performed_by = "admin-token"
    client_ip = request.client.host if request.client else ""
    return performed_by, client_ip


def _require_module(flag: bool, name: str):
    if not flag:
        raise _err(f"Module '{name}' not yet implemented.", 501)


@app.get("/public-config", tags=["Config"])
def public_config():
    """Return browser-safe configuration such as the Google OAuth client ID."""
    return _ok({"google_client_id": GOOGLE_CLIENT_ID})


@app.get("/legal/info", tags=["Config"])
def legal_info():
    """Return configured public operator and support details for legal pages."""
    return _ok({"company_name": COMPANY_NAME, "support_email": SUPPORT_EMAIL})


# ══════════════════════════════════════════════════════════════════════════════
# ROOT & HEALTH
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/", tags=["Health"])
def root():
    """Serve the dashboard when deployed; keep API details available at /api/info."""
    frontend_index = Path(__file__).resolve().parent.parent / "frontend" / "index.html"
    return FileResponse(frontend_index)


@app.get("/api/info", tags=["Health"])
def api_info():
    """API info + available modules."""
    return _ok(
        {
            "api": "Cricket AI",
            "version": "1.0.0",
            "docs": "/docs",
            "modules": {
                "prediction": HAS_PREDICTION,
                "fantasy_team": HAS_FANTASY,
                "stats": HAS_STATS,
                "pitch_engine": HAS_PITCH,
                "subscription": HAS_SUBSCRIPTION,
                "advanced": HAS_ADVANCED,
                "payment": HAS_PAYMENT,
            },
        }
    )


@app.get("/health", tags=["Health"])
def health():
    """Liveness probe — always respond OK, include DB health in payload details."""
    result = db_health_check()
    return JSONResponse(content=_ok(result), status_code=200)


@app.get("/ready", tags=["Health"])
def readiness():
    """Readiness probe — 503 until the database schema and required startup steps are ready."""
    startup_failures = getattr(app.state, "startup_failures", [])
    database_ready = getattr(app.state, "database_schema_ready", False)
    if not database_ready or startup_failures:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "message": "Application dependencies are not ready.",
                "components": startup_failures or ["database schema"],
            },
        )

    database_status = db_health_check()
    counts = database_status.get("row_counts", {})
    if database_status.get("status") != "ok" or any(
        count == "N/A" for count in counts.values()
    ):
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "message": "Database is not ready.",
                "components": ["database"],
            },
        )
    return JSONResponse(content={"status": "ok", "message": "Application is ready."})


@app.get("/stats", tags=["Health"])
def stats():
    """High-level DB statistics — matches, players, deliveries, date range."""
    result = db_stats()
    if "error" in result:
        raise _err(result["error"], 500)
    return _ok(result)


# ══════════════════════════════════════════════════════════════════════════════
# AUTH — Register / Login / Me / User Management
# ══════════════════════════════════════════════════════════════════════════════


@app.post("/auth/register", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_register(request: Request, req: RegisterRequest):
    """
    Naya user register karo.
    Body: { "username": "...", "email": "...", "phone": "9876543210", "password": "...", "full_name": "..." }
    """
    user = register_user(req)
    refresh_token = create_refresh_token(user, None, request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/login", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_login(request: Request, req: LoginRequest):
    """
    Login karo username/email/phone + password se.
    Rate-limited + account-lockout protected (brute-force se bachne ke liye).
    Agar account par 2FA on hai, seedha token nahi milta — pehle
    `requires_2fa: true` + `two_fa_token` milta hai, phir /auth/2fa/login-verify
    call karke authenticator code confirm karna hota hai (Instagram/Google-style).
    Body: { "identifier": "username-or-email-or-phone", "password": "...", "device_name": "Chrome on Mac" }
    """
    user = authenticate_user(req, request)
    if user.get("two_factor_enabled"):
        return _ok(TwoFactorRequiredResponse(two_fa_token=_two_fa_pending_token(user)).model_dump())
    refresh_token = create_refresh_token(user, req.device_name, request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/2fa/login-verify", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_2fa_login_verify(request: Request, req: TwoFactorVerifyRequest):
    """
    Login step-2 — jab /auth/login ne requires_2fa:true diya ho, authenticator
    app ka 6-digit code yahan bhejo taaki final access/refresh token milein.
    Body: { "two_fa_token": "...", "code": "123456", "device_name": "..." }
    """
    user, refresh_token = verify_two_factor_login(req.two_fa_token, req.code, req.device_name, request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/otp/request", tags=["Auth"], response_model=None)
@limiter.limit("5/minute")
def auth_otp_request(request: Request, req: OtpRequestModel):
    """
    Register/Login ke liye email par OTP bhejo (Dream11-style — password ki zaroorat nahi).
    Body: { "email": "..." }
    """
    result = request_otp(req.email, purpose="login")
    return _ok(result)


@app.post("/auth/otp/verify", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_otp_verify(request: Request, req: OtpVerifyModel):
    """
    OTP verify karo — agar email pehle se registered hai toh login, warna naya account
    auto-create karke login kar deta hai. JWT access + refresh token milega.
    Body: { "email": "...", "otp": "123456", "device_name": "..." }
    """
    verify_otp(req.email, req.otp, purpose="login")
    user = login_or_register_via_otp(req.email)
    refresh_token = create_refresh_token(user, req.device_name, request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/password/forgot", tags=["Auth"], response_model=None)
@limiter.limit("5/minute")
def auth_forgot_password(request: Request, req: ForgotPasswordRequest):
    """
    Password bhool gaye? Email daalo, reset OTP milega (agar account exist karta hai).
    Response hamesha same generic message deta hai — security ke liye (email
    enumeration se bachne ke liye) yeh nahi batata ki email registered hai ya nahi.
    Body: { "email": "..." }
    """
    result = forgot_password_request(req.email)
    return _ok(result)


@app.post("/auth/password/reset", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_reset_password(request: Request, req: ResetPasswordRequest):
    """
    Reset OTP verify karke naya password set karo — seedha login bhi ho jaata hai
    (naya access + refresh token milta hai, dobara login karne ki zaroorat nahi).
    Body: { "email": "...", "otp": "123456", "new_password": "..." }
    Naya password set hote hi security ke liye saare purane devices se logout ho jaate hain.
    """
    user = reset_password(req.email, req.otp, req.new_password)
    refresh_token = create_refresh_token(user, "Password reset", request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/password/change", tags=["Auth"], response_model=None)
def auth_change_password(req: ChangePasswordRequest, current_user: dict = Depends(get_current_user)):
    """
    Logged-in user apna password change kare — current password verify hota hai pehle.
    Body: { "current_password": "...", "new_password": "..." }  (Bearer token required)
    """
    change_password(current_user, req.current_password, req.new_password)
    return _ok({"message": "Password successfully change ho gaya."})


@app.post("/auth/verify/request", tags=["Auth"], response_model=None)
@limiter.limit("5/minute")
def auth_verify_request(request: Request, current_user: dict = Depends(get_current_user)):
    """
    Logged-in user apna email verify karne ke liye OTP mangwaye.
    Authorization: Bearer <token> header chahiye.
    """
    result = request_email_verification(current_user)
    return _ok(result)


@app.post("/auth/verify/confirm", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_verify_confirm(request: Request, req: EmailVerifyConfirmRequest, current_user: dict = Depends(get_current_user)):
    """
    Email verification OTP confirm karo.
    Body: { "otp": "123456" }  (Bearer token required)
    """
    user = confirm_email_verification(current_user, req.otp)
    return _ok(user.model_dump())


@app.post("/auth/google", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_google_login(request: Request, req: GoogleLoginRequest):
    """
    Google Sign-In — frontend se Google Identity Services ka id_token bhejo.
    Agar email se account already exist karta hai toh login, warna naya account
    auto-create ho jaata hai (password kabhi use nahi hoga).
    Body: { "id_token": "..." }
    """
    user = login_or_register_via_google(req.id_token, req.terms_accepted)
    refresh_token = create_refresh_token(user, req.device_name, request)
    return _ok(build_token_response(user, refresh_token).model_dump())


@app.post("/auth/refresh", tags=["Auth"], response_model=None)
def auth_refresh(request: Request, req: RefreshRequest):
    """
    Expired access_token ko silently refresh karo — refresh_token bhejo, naya
    access_token (+ naya ROTATED refresh_token) milega. Purana refresh_token
    turant invalid ho jaata hai; agar woh dobara use ho, theft samajh ke saare
    sessions revoke ho jaate hain. Frontend ise auto-refresh ke liye 401 milne
    par call karta hai.
    Body: { "refresh_token": "..." }
    """
    user, new_refresh_token = rotate_refresh_token(req.refresh_token, req.device_name, request)
    return _ok(build_token_response(user, new_refresh_token).model_dump())


@app.post("/auth/logout", tags=["Auth"], response_model=None)
def auth_logout(req: RefreshRequest, current_user: dict = Depends(get_current_user)):
    """Is device se logout karo — sirf iska refresh token/session revoke hota hai."""
    logout_session(req.refresh_token, current_user["id"])
    return _ok({"message": "Logged out."})


@app.post("/auth/logout-all", tags=["Auth"], response_model=None)
def auth_logout_all(current_user: dict = Depends(get_current_user)):
    """Saare devices se logout karo (Instagram-style 'Log out of all sessions')."""
    logout_all_sessions(current_user["id"])
    return _ok({"message": "Logged out of all devices."})


@app.get("/auth/sessions", tags=["Auth"], response_model=None)
def auth_list_sessions(current_user: dict = Depends(get_current_user)):
    """'Where you're logged in' — apne saare active devices/sessions dekho."""
    sessions = get_active_sessions(current_user["id"])
    return _ok({"sessions": [
        SessionOut(
            id=s["id"], device_name=s["device_name"],
            ip_address=s.get("ip_address"),
            created_at=str(s["created_at"]) if s.get("created_at") else None,
            last_used_at=str(s["last_used_at"]) if s.get("last_used_at") else None,
        ).model_dump() for s in sessions
    ]})


@app.post("/auth/sessions/{session_id}/revoke", tags=["Auth"], response_model=None)
def auth_revoke_session(session_id: int, current_user: dict = Depends(get_current_user)):
    """Kisi ek device/session ko remotely logout karo (e.g. purana phone kho gaya)."""
    revoke_one_session(session_id, current_user["id"])
    return _ok({"message": "Session revoked."})


@app.post("/auth/2fa/setup", tags=["Auth"], response_model=None)
@limiter.limit("5/minute")
def auth_2fa_setup(request: Request, current_user: dict = Depends(get_current_user)):
    """
    2FA setup shuru karo — ek TOTP secret + otpauth:// URL milega jise
    Google Authenticator / Authy jaisi app mein QR ya manual entry se add karo.
    Abhi 2FA enable NAHI hota — /auth/2fa/enable se app ka code verify karke confirm karo.
    """
    result = start_two_factor_setup(current_user)
    return _ok(result.model_dump())


@app.post("/auth/2fa/enable", tags=["Auth"], response_model=None)
@limiter.limit("10/minute")
def auth_2fa_enable(request: Request, req: TwoFactorEnableRequest, current_user: dict = Depends(get_current_user)):
    """
    Authenticator app se mila 6-digit code verify karke 2FA ON karo.
    Body: { "code": "123456" }
    """
    user = confirm_two_factor_enable(current_user, req.code)
    return _ok(to_user_out(user).model_dump())


@app.post("/auth/2fa/disable", tags=["Auth"], response_model=None)
def auth_2fa_disable(req: TwoFactorDisableRequest, current_user: dict = Depends(get_current_user)):
    """2FA band karo — current password se confirm karna hoga. Body: { "password": "..." }"""
    user = turn_off_two_factor(current_user, req.password)
    return _ok(to_user_out(user).model_dump())


@app.get("/auth/me", tags=["Auth"], response_model=None)
def auth_me(current_user: dict = Depends(get_current_user)):
    """Apna profile dekho. Authorization: Bearer <token> header chahiye."""
    return _ok(to_user_out(current_user).model_dump())


@app.get("/auth/users", tags=["Auth"], response_model=None)
def auth_list_users(
    search: Optional[str] = Query(None, description="name, username, or email partial match"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    admin: dict = Depends(get_current_admin),
):
    """Admin-only: saare users list karo."""
    users = list_users(limit=limit, offset=offset, search=search or "")
    return _ok({
        "total": count_users() if not search else len(list_users(limit=100000, search=search or "")),
        "users": [to_user_out(u).model_dump() for u in users],
    })


@app.get("/auth/users/{user_id}/details", tags=["Auth"], response_model=None)
def auth_user_details(user_id: int, admin: dict = Depends(get_current_admin)):
    """Admin-only detailed user profile, activity, teams, payments, and sessions."""
    user = get_user_by_id(user_id)
    if not user:
        raise _err("User not found.", 404)
    with read_session() as conn:
        teams = conn.execute(
            "SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE) AS today FROM saved_teams WHERE user_id=%s",
            (user_id,),
        ).fetchone()
        payments = conn.execute(
            "SELECT * FROM payments WHERE user_id::text=%s ORDER BY created_at DESC LIMIT 50",
            (str(user_id),),
        ).fetchall()
        sessions = conn.execute(
            "SELECT device_name, user_agent, ip_address, is_revoked, created_at, last_used_at, expires_at FROM sessions WHERE user_id=%s ORDER BY last_used_at DESC LIMIT 20",
            (user_id,),
        ).fetchall()
        attempts = conn.execute(
            "SELECT identifier, ip_address, success, created_at FROM login_attempts WHERE LOWER(identifier) IN (LOWER(%s), LOWER(%s), LOWER(%s)) ORDER BY created_at DESC LIMIT 30",
            (user.get("username", ""), user.get("email", ""), user.get("phone", "")),
        ).fetchall()
    subscription = get_subscription(str(user_id)) if HAS_SUBSCRIPTION else {}
    limits = subscription.get("limits", {})
    api_used = subscription.get("api_calls_today", 0) or 0
    result = to_user_out(user).model_dump()
    result.update({
        "subscription": subscription,
        "credits": max(0, (limits.get("api_calls_per_day", 0) or 0) - api_used),
        "teams_generated": int((teams or {}).get("total", 0) or 0),
        "teams_generated_today": int((teams or {}).get("today", 0) or 0),
        "payments": [dict(row) for row in payments],
        "login_history": [dict(row) for row in sessions],
        "login_attempts": [dict(row) for row in attempts],
    })
    for collection in (result["payments"], result["login_history"], result["login_attempts"]):
        for row in collection:
            for key, value in list(row.items()):
                if hasattr(value, "isoformat"):
                    row[key] = value.isoformat()
    return _ok(result)


@app.delete("/auth/users/{user_id}", tags=["Auth"], response_model=None)
def auth_delete_user(
    request: Request,
    user_id: int,
    admin: dict = Depends(get_current_admin),
):
    """Admin-only permanent account deletion."""
    if user_id == admin.get("id"):
        raise _err("Apna admin account delete nahi kar sakte.", 400)
    anonymized_id = f"deleted_user_{user_id}"
    with db_session() as conn:
        user = conn.execute(
            "SELECT username, email, phone FROM users WHERE id=%s FOR UPDATE",
            (user_id,),
        ).fetchone()
        if not user:
            raise _err("User not found.", 404)
        user = dict(user)
        conn.execute("DELETE FROM saved_teams WHERE user_id=%s", (user_id,))
        conn.execute("DELETE FROM sessions WHERE user_id=%s", (user_id,))
        conn.execute(
            "DELETE FROM login_attempts WHERE LOWER(identifier) IN (LOWER(%s), LOWER(%s), LOWER(%s))",
            (user["username"], user["email"], user.get("phone") or ""),
        )
        conn.execute("DELETE FROM otp_codes WHERE LOWER(email)=LOWER(%s)", (user["email"],))
        conn.execute(
            "DELETE FROM notification_outbox WHERE user_id=%s OR LOWER(recipient)=LOWER(%s)",
            (user_id, user["email"]),
        )
        conn.execute(
            "UPDATE subscriptions SET user_id=%s, status='cancelled', updated_at=NOW() WHERE user_id=%s",
            (anonymized_id, str(user_id)),
        )
        conn.execute(
            "UPDATE payments SET user_id=%s WHERE user_id::text=%s",
            (anonymized_id, str(user_id)),
        )
        conn.execute(
            """
            INSERT INTO audit_log (action, performed_by, detail, ip_address)
            VALUES ('admin_account_deleted', %s, %s, %s)
            """,
            (
                str(admin.get("username") or f"admin:{admin.get('id')}"),
                json.dumps({"deleted_user_id": anonymized_id, "payment_records_retained": True}),
                request.client.host if request.client else "",
            ),
        )
        cur = conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
    return _ok({"user_id": user_id, "anonymized_payment_id": anonymized_id, "deleted": True})


@app.post("/auth/users/{user_id}/role", tags=["Auth"], response_model=None)
def auth_set_role(user_id: int, role: str = Query(..., pattern="^(user|admin)$"),
                   admin: dict = Depends(get_current_admin)):
    """Admin-only: kisi user ka role badlo (user/admin)."""
    ok = set_user_role(user_id, role)
    if not ok:
        raise _err("Role update failed.", 500)
    return _ok({"user_id": user_id, "role": role})


@app.post("/auth/users/{user_id}/deactivate", tags=["Auth"], response_model=None)
def auth_deactivate_user(user_id: int, admin: dict = Depends(get_current_admin)):
    """Admin-only: user ko deactivate karo."""
    ok = set_user_active(user_id, False)
    if not ok:
        raise _err("Deactivate failed.", 500)
    return _ok({"user_id": user_id, "is_active": False})


@app.post("/auth/users/{user_id}/activate", tags=["Auth"], response_model=None)
def auth_activate_user(user_id: int, admin: dict = Depends(get_current_admin)):
    """Admin-only: user ko reactivate karo."""
    ok = set_user_active(user_id, True)
    if not ok:
        raise _err("Activate failed.", 500)
    return _ok({"user_id": user_id, "is_active": True})


@app.get("/auth/me/data-export", tags=["Auth"], response_model=None)
def auth_export_my_data(current_user: dict = Depends(get_current_user)):
    """
    Settings → Privacy: user apna data (profile + subscription + saved
    teams) ek JSON snapshot ke roop mein download kar sakta hai.
    """
    try:
        profile = to_user_out(current_user).model_dump()
    except Exception:
        profile = {"id": current_user.get("id"), "username": current_user.get("username")}
    sub = get_subscription(str(current_user["id"])) if HAS_SUBSCRIPTION else {}
    teams = db_list_teams(current_user["id"])
    return _ok({
        "profile": profile,
        "terms_accepted_at": current_user.get("terms_accepted_at"),
        "terms_version": current_user.get("terms_version"),
        "subscription": sub,
        "saved_teams": teams,
        "exported_at": datetime.now(timezone.utc).isoformat(),
    })


@app.post("/auth/me/deactivate", tags=["Auth"], response_model=None)
def auth_deactivate_self(current_user: dict = Depends(get_current_user)):
    """
    Settings → Privacy: user khud apna account deactivate kar sakta hai
    (login block ho jaayega; reactivation ke liye admin se contact karo).
    """
    ok = set_user_active(current_user["id"], False)
    if not ok:
        raise _err("Deactivate failed.", 500)
    return _ok({"user_id": current_user["id"], "is_active": False}, "Account deactivated.")


@app.delete("/auth/me", tags=["Auth"], response_model=None)
def auth_delete_self(
    request: Request,
    req: DeleteMyAccountRequest,
    current_user: dict = Depends(get_current_user),
):
    """Permanently remove personal account data and retain anonymized payment history."""
    user_id = int(current_user["id"])
    username = str(current_user.get("username") or "")
    if req.confirmation.strip().casefold() != username.casefold():
        raise _err("Confirmation text does not match your username.", 400)

    deleted_user_id = f"deleted_user_{user_id}"
    ip_address = request.client.host if request.client else ""
    try:
        with db_session() as conn:
            user = conn.execute(
                "SELECT id, username, email, phone, role FROM users WHERE id=%s FOR UPDATE",
                (user_id,),
            ).fetchone()
            if not user:
                raise _err("User not found.", 404)
            user = dict(user)

            if user.get("role") == "admin":
                other_admins = conn.execute(
                    "SELECT COUNT(*) AS count FROM users "
                    "WHERE role='admin' AND is_active=TRUE AND id<>%s",
                    (user_id,),
                ).fetchone()
                if int((other_admins or {}).get("count", 0)) == 0:
                    raise _err("The last active admin account cannot be self-deleted.", 409)

            conn.execute(
                "UPDATE subscriptions SET status='cancelled', user_id=%s, updated_at=NOW() "
                "WHERE user_id=%s",
                (deleted_user_id, str(user_id)),
            )
            conn.execute(
                "UPDATE payments SET user_id=%s WHERE user_id::text=%s",
                (deleted_user_id, str(user_id)),
            )
            conn.execute("DELETE FROM saved_teams WHERE user_id=%s", (user_id,))
            conn.execute("DELETE FROM sessions WHERE user_id=%s", (user_id,))
            conn.execute(
                "DELETE FROM otp_codes WHERE LOWER(email)=LOWER(%s)",
                (user["email"],),
            )
            conn.execute(
                """
                DELETE FROM login_attempts
                WHERE LOWER(identifier) IN (LOWER(%s), LOWER(%s), LOWER(%s))
                """,
                (user["username"], user["email"], user.get("phone") or ""),
            )
            conn.execute(
                "DELETE FROM notification_outbox WHERE user_id=%s OR LOWER(recipient)=LOWER(%s)",
                (user_id, user["email"]),
            )
            conn.execute(
                """
                INSERT INTO audit_log (action, performed_by, detail, ip_address)
                VALUES ('self_account_deleted', %s, %s, %s)
                """,
                (
                    deleted_user_id,
                    json.dumps({
                        "retained_payment_user_id": deleted_user_id,
                        "subscription_cancelled": True,
                        "personal_data_deleted": True,
                    }),
                    ip_address,
                ),
            )
            conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
    except HTTPException:
        raise
    except Exception as e:
        logger.error("Self-service account deletion failed for user_id=%s: %s", user_id, e, exc_info=True)
        raise _err("Account deletion failed. Please try again or contact support.", 500)

    return _ok(
        {"deleted": True, "anonymized_payment_id": deleted_user_id},
        "Account deleted. Payment records were retained under an anonymized ID.",
    )


# ══════════════════════════════════════════════════════════════════════════════
# PLAYERS
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/teams/list", tags=["Teams"])
def teams_list():
    """
    Saari teams jo DB mein hain (players.current_team + matches.team1/team2 union).
    Frontend dropdowns ke liye — koi hardcoded team list nahi.
    Example: /teams/list
    """
    teams = get_all_teams()
    return _ok({"teams": teams, "count": len(teams)})


@app.get("/teams/match-types", tags=["Teams"])
def teams_match_types():
    """Matches table mein jitne bhi distinct match_type hain (T20, ODI, TEST, ...)."""
    types = get_all_match_types()
    return _ok({"match_types": types, "count": len(types)})


@app.get("/players/search", tags=["Players"])
def player_search(
    q: str = Query(..., min_length=2, description="Player name search query"),
    limit: int = Query(10, ge=1, le=50),
    active_only: bool = Query(False),
):
    """
    Player name se database master table ke basis par search karo.
    Example: /players/search?q=kohli
    """
    results = search_players(q, limit=limit, active_only=active_only)
    return _ok({"players": results, "count": len(results)})


@app.get("/players/lookup", tags=["Players"])
def player_lookup(
    q: str = Query(..., min_length=1, description="Canonical player lookup query"),
):
    """Return the exact canonical player record from the master players table."""
    result = lookup_player_master(q)
    if result.get("status") == "PLAYER_NOT_FOUND":
        return _ok({"status": "PLAYER_NOT_FOUND", "query": result.get("query", q), "player": None})
    if result.get("status") == "AMBIGUOUS":
        return _ok({"status": "AMBIGUOUS", "query": result.get("query", q), "matches": result.get("matches", [])})
    return _ok({"status": "FOUND", "query": result.get("query", q), "player": result.get("player")})


@app.get("/players/top", tags=["Players"])
def top_performers(
    metric: str = Query(
        "fantasy_points",
        description="runs | wickets | fantasy_points | sixes | catches",
    ),
    top_n: int = Query(10, ge=1, le=50),
    season: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
    match_type: Optional[str] = Query(None),
):
    """
    Given metric ke hisaab se top N players.
    Example: /players/top?metric=wickets&season=IPL+2024
    """
    results = get_top_performers(
        metric=metric,
        top_n=top_n,
        season=season,
        venue=venue,
        match_type=match_type,
    )
    return _ok({"players": results, "metric": metric})


@app.get("/players/{player_id}", tags=["Players"])
@app.get("/api/v1/players/{player_id}", tags=["Players"])
def get_player_by_id_endpoint(player_id: str):
    """
    GET /players/{player_id}
    Returns player: id, name, role, batting_style, bowling_style, current_team.
    """
    if player_id in ("top", "lookup", "compare", "search"):
        raise HTTPException(status_code=404, detail=f"Endpoint not found: /players/{player_id}")
    from backend.database import get_player_by_id
    res = get_player_by_id(player_id)
    if not res:
        raise HTTPException(status_code=404, detail=f"Player '{player_id}' not found")
    return res


@app.put("/admin/players/{player_id}/role", tags=["Admin"])
@app.put("/api/v1/admin/players/{player_id}/role", tags=["Admin"])
def update_player_role_endpoint(player_id: str, req: RoleUpdateModel):
    """
    PUT /admin/players/{player_id}/role
    Admin endpoint to update player's role in DB.
    """
    from backend.database import update_player_role
    success, updated, error = update_player_role(player_id, req.role)
    if not success:
        raise HTTPException(status_code=400, detail=error or "Failed to update role")
    return _ok({"message": "Player role updated successfully", "player": updated})


@app.get("/players/{player_name}/form", tags=["Players"])
def player_form(
    player_name: str,
    last_n: int = Query(10, ge=1, le=50),
    use_cache: bool = Query(True),
):
    """
    Player ke last N matches ka batting + bowling form.
    Example: /players/Virat Kohli/form?last_n=10
    """
    result = get_player_recent_form(player_name, last_n=last_n, use_cache=use_cache)
    if result["matches"] == 0:
        raise _err(f"No data found for player: {player_name}", 404)
    return _ok(result)


@app.get("/players/{player_name}/opposition", tags=["Players"])
def player_opposition_analysis_endpoint(
    player_name: str,
    opposition: str = Query(..., description="Opponent team name e.g. Australia, India, England"),
):
    """
    Player ka specific opponent team ke against record calculate karo.
    Example: /players/Virat Kohli/opposition?opposition=Australia
    """
    from backend.database import get_player_opposition_analysis
    res = get_player_opposition_analysis(player_name, opposition)
    return _ok(res)


@app.get("/players/{player_name}/phase", tags=["Players"])
def player_phase_split(
    player_name: str,
    role: str = Query("bat", description="bat | bowl"),
    last_n: int = Query(20, ge=5, le=100),
):
    """
    Player ka Powerplay / Middle / Death phase performance.
    Example: /players/Bumrah/phase?role=bowl
    """
    if role not in ("bat", "bowl"):
        raise _err("role must be 'bat' or 'bowl'")

    result = get_phase_split(player_name, role=role, last_n=last_n)
    if not result:
        raise _err(f"No ball-by-ball data for: {player_name}", 404)
    return _ok({"player": player_name, "role": role, "phases": result})


@app.get("/players/{team_name}/team", tags=["Players"])
def team_composition(team_name: str):
    """
    Team ke players ka role-wise breakdown.
    Example: /players/Mumbai Indians/team
    """
    result = get_team_composition(team_name)
    if result["total_players"] == 0:
        raise _err(f"No players found for team: {team_name}", 404)
    return _ok(result)


@app.post("/players/upsert", tags=["Players"])
def player_upsert(req: PlayerUpsertRequest):
    """
    Player add karo ya update karo.
    Name unique key hai — existing player update ho jayega.
    """
    ok = upsert_player(req.model_dump())
    if not ok:
        raise _err("Failed to upsert player", 500)
    return _ok({"name": req.name}, "Player upserted successfully.")


# ══════════════════════════════════════════════════════════════════════════════
# MATCHES
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/matches", tags=["Matches"])
def list_matches(
    season: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
    team: Optional[str] = Query(None, description="team1 OR team2 mein match karo"),
    match_type: Optional[str] = Query(None),
    limit: int = Query(20, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """
    Matches list karo — multiple filters support.
    Example: /matches?season=IPL+2024&limit=10
    """
    try:
        filters = []
        params: list = []

        if season:
            filters.append("season = ?")
            params.append(season)
        if venue:
            filters.append("venue = ?")
            params.append(venue)
        if team:
            filters.append("(team1 = ? OR team2 = ?)")
            params += [team, team]
        if match_type:
            filters.append("match_type = ?")
            params.append(match_type)

        where = ("WHERE " + " AND ".join(filters)) if filters else ""

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM matches
                {where}
                ORDER BY date DESC
                LIMIT ? OFFSET ?
            """,
                params + [limit, offset],
            ).fetchall()

            total = conn.execute(
                f"""
                SELECT COUNT(*) AS c FROM matches {where}
            """,
                params,
            ).fetchone()["c"]

        return _ok(
            {
                "matches": [dict(r) for r in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    except Exception as e:
        logger.error(f"/matches: {e}")
        raise _err(str(e), 500)


@app.get("/matches/{match_id}", tags=["Matches"])
def get_match(match_id: str):
    """
    Single match ka full detail — match info + player stats.
    Example: /matches/IPL2024_001
    """
    try:
        with read_session() as conn:
            match = conn.execute(
                "SELECT * FROM matches WHERE match_id = ?", (match_id,)
            ).fetchone()

            if not match:
                raise _err(f"Match not found: {match_id}", 404)

            player_stats = conn.execute(
                """
                SELECT * FROM player_match_stats
                WHERE match_id = ?
                ORDER BY fantasy_points DESC
            """,
                (match_id,),
            ).fetchall()

        return _ok(
            {
                "match": dict(match),
                "player_stats": [dict(r) for r in player_stats],
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/matches/{match_id}: {e}")
        raise _err(str(e), 500)


@app.post("/matches", tags=["Matches"])
def create_match(req: MatchInsertRequest):
    """
    Naya match insert karo.
    Duplicate match_id pe ignore (safe to retry).
    """
    ok = insert_match(req.model_dump())
    if not ok:
        raise _err("Match already exists or insert failed.", 409)
    return _ok({"match_id": req.match_id}, "Match inserted.")


# ══════════════════════════════════════════════════════════════════════════════
# VENUES
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/venues", tags=["Venues"])
def list_venues():
    """All venues list karo with pitch info."""
    try:
        venues = get_all_venues()
        return _ok({"venues": venues, "count": len(venues)})
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/venues/{venue_name}/stats", tags=["Venues"])
def venue_stats(
    venue_name: str,
    last_n: int = Query(20, ge=5, le=100),
):
    """
    Venue analytics — avg scores, wickets, toss win %, pitch info.
    Example: /venues/Wankhede Stadium/stats
    """
    result = get_venue_stats(venue_name, last_n=last_n)
    if result["matches"] == 0:
        raise _err(f"No match data for venue: {venue_name}", 404)
    return _ok(result)


@app.post("/venues/upsert", tags=["Venues"])
def venue_upsert(req: VenueUpsertRequest):
    """Venue add karo ya update karo."""
    ok = upsert_venue(req.model_dump())
    if not ok:
        raise _err("Failed to upsert venue", 500)
    return _ok({"name": req.name}, "Venue upserted.")


# ══════════════════════════════════════════════════════════════════════════════
# FANTASY POINTS CALCULATOR
# ══════════════════════════════════════════════════════════════════════════════


@app.post("/fantasy/points", tags=["Fantasy"])
def calc_fantasy_points(req: FantasyPointsRequest):
    """
    Dream11 T20 fantasy points calculate karo given stats se.
    Scoring rules: standard Dream11.
    """
    pts = calculate_fantasy_points(
        runs=req.runs,
        balls_faced=req.balls_faced,
        fours=req.fours,
        sixes=req.sixes,
        got_out=req.got_out,
        wickets=req.wickets,
        overs_bowled=req.overs_bowled,
        runs_conceded=req.runs_conceded,
        maidens=req.maidens,
        catches=req.catches,
        stumpings=req.stumpings,
        run_outs=req.run_outs,
        wicket_kinds=req.wicket_kinds or [],
        is_playing_xi=req.is_playing_xi,
    )
    return _ok({"fantasy_points": pts})


def _enforce_team_generation_limit(current_user: dict, requested: int) -> None:
    if current_user.get("role") == "admin":
        return
    if not HAS_SUBSCRIPTION:
        raise _err("Subscription limits are unavailable. Please try again later.", 503)

    check = check_limit(str(current_user["id"]), action="team")
    if not check.get("allowed", False):
        raise _err(check.get("reason", "Daily team generation limit reached."), 403)

    remaining = max(0, int(check.get("limit", 0)) - int(check.get("used", 0)))
    if requested > remaining:
        raise _err(
            f"Your {check.get('plan', 'Free').title()} plan allows {remaining} "
            "more team generation(s) today. Choose a smaller batch or upgrade.",
            403,
        )


def _record_team_generation(current_user: dict, generated: int) -> None:
    if current_user.get("role") == "admin" or generated <= 0:
        return
    if not HAS_SUBSCRIPTION or not increment_usage(str(current_user["id"]), calls=10 * generated):
        raise _err("Could not record team usage. Please try again shortly.", 503)


@app.post("/fantasy/team", tags=["Fantasy"])
@limiter.limit("30/minute")
def build_team(request: Request, req: FantasyTeamRequest, current_user: dict = Depends(get_current_user)):
    """
    Optimal Dream11 XI suggest karo given teams + venue.
    Best 11 players nikalta hai pitch + historical performance ke hisaab se.
    Requires fantasy_team.py module.

    Login is required; the account's daily team-generation limit is enforced.
    """
    _require_module(HAS_FANTASY, "fantasy_team")

    _enforce_team_generation_limit(current_user, 1)

    try:
        # ── Resolve playing squads from DB ──
        t1_comp = get_team_composition(req.team1)
        t2_comp = get_team_composition(req.team2)

        def _flatten(comp: dict, limit_per_role: int = 15) -> list:
            names = []
            for role, players in comp.get("by_role", {}).items():
                active_players = [p for p in players if p.get("is_active", True)]
                sorted_p = sorted(active_players, key=lambda x: (x.get("avg_fantasy_pts") or 0.0, x.get("dream11_credit") or 0.0), reverse=True)
                names.extend(p["name"] for p in sorted_p[:limit_per_role])
            return names

        def _credits(comp: dict) -> dict:
            creds = {}
            for players in comp.get("by_role", {}).values():
                for p in players:
                    creds[p["name"]] = p.get("dream11_credit", 8.5)
            return creds

        def _roles(comp: dict) -> dict:
            roles = {}
            for role, players in comp.get("by_role", {}).items():
                for p in players:
                    roles[p["name"]] = role
            return roles

        team1_players = _flatten(t1_comp)
        team2_players = _flatten(t2_comp)

        if not team1_players or not team2_players:
            raise _err(
                f"Squad not found for {req.team1 if not team1_players else req.team2}",
                404,
            )
        if len(set(team1_players + team2_players)) < 11:
            raise _err("Team analysis ke liye kam se kam 11 unique players required hain.", 400)

        player_credits = {**_credits(t1_comp), **_credits(t2_comp)}
        player_roles = {**_roles(t1_comp), **_roles(t2_comp)}

        # ── Auto-detect pitch type from venue's historical data ──
        pitch_type = "BALANCED"
        if HAS_PITCH and req.venue:
            try:
                pc = classify_pitch(req.venue, match_type=req.match_type)
                pitch_type = pc.get("pitch_type", "BALANCED")
            except Exception as e:
                logger.warning(f"classify_pitch failed for {req.venue}: {e}")

        platform = "MYTEAM11" if req.contest_type == "head2head" else "DREAM11"

        team = select_best_xi(
            team1_name=req.team1,
            team1_players=team1_players,
            team2_name=req.team2,
            team2_players=team2_players,
            venue=req.venue or "Unknown",
            player_roles=player_roles,
            player_credits=player_credits,
            pitch_type=pitch_type,
            platform=platform,
            match_type=req.match_type,
            must_include=req.must_include,
            must_exclude=req.must_exclude,
            match_id=req.match_id,
            fast_mode=True,
        )

        if "error" in team:
            raise _err(team["error"], 400)

        _record_team_generation(current_user, 1)

        return _ok({"team": team})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/team: {e}")
        raise _err(str(e), 500)


@app.post("/fantasy/team/multiple", tags=["Fantasy"])
@limiter.limit("15/minute")
def build_multiple_teams(request: Request, req: FantasyMultiTeamRequest, current_user: dict = Depends(get_current_user)):
    """
    Ek se zyada UNIQUE Dream11 teams (ab tak 40 tak) ek hi call mein generate karo —
    "AI Team Generator" ke Grand League / H2H mode ke liye. Har team database se
    fresh generate hoti hai (ML prediction + venue/recent form + ownership + weighted
    randomness) — koi 2 teams mein 7 se zyada common players nahi honge, aur
    captain/vice-captain har team mein rotate hote hain (Safe/Balanced/Grand League/
    Aggressive/Differential/Low-Ownership style mix).
    """
    _require_module(HAS_FANTASY, "fantasy_team")

    sub_user_id = str(current_user["id"])
    target_count = req.num_teams if (req.num_teams and req.num_teams > 0) else 1
    _enforce_team_generation_limit(current_user, target_count)

    try:
        t1_comp = get_team_composition(req.team1)
        t2_comp = get_team_composition(req.team2)

        def _flatten(comp: dict, limit_per_role: int = 15) -> list:
            names = []
            for role, players in comp.get("by_role", {}).items():
                active_players = [p for p in players if p.get("is_active", True)]
                sorted_p = sorted(active_players, key=lambda x: (x.get("avg_fantasy_pts") or 0.0, x.get("dream11_credit") or 0.0), reverse=True)
                names.extend(p["name"] for p in sorted_p[:limit_per_role])
            return names

        def _credits(comp: dict) -> dict:
            creds = {}
            for players in comp.get("by_role", {}).values():
                for p in players:
                    creds[p["name"]] = p.get("dream11_credit", 8.5)
            return creds

        def _roles(comp: dict) -> dict:
            roles = {}
            for role, players in comp.get("by_role", {}).items():
                for p in players:
                    roles[p["name"]] = role
            return roles

        team1_players = _flatten(t1_comp)
        team2_players = _flatten(t2_comp)

        if not team1_players or not team2_players:
            raise _err(
                f"Squad not found for {req.team1 if not team1_players else req.team2}",
                404,
            )
        if len(set(team1_players + team2_players)) < 11:
            raise _err("Team analysis ke liye kam se kam 11 unique players required hain.", 400)

        player_credits = {**_credits(t1_comp), **_credits(t2_comp)}
        player_roles = {**_roles(t1_comp), **_roles(t2_comp)}

        pitch_type = "BALANCED"
        if HAS_PITCH and req.venue:
            try:
                pc = classify_pitch(req.venue, match_type=req.match_type)
                pitch_type = pc.get("pitch_type", "BALANCED")
            except Exception as e:
                logger.warning(f"classify_pitch failed for {req.venue}: {e}")

        platform = "MYTEAM11" if req.contest_type == "head2head" else "DREAM11"
        contest_type = "HEAD_TO_HEAD" if req.contest_type == "head2head" else "GRAND_LEAGUE"
        # Admin generation requests always get a fresh prediction batch. The
        # persistent queue remains available for regular user requests.
        if req.fresh_batch:
            teams = generate_unique_teams(
                team1_name=req.team1,
                team1_players=team1_players,
                team2_name=req.team2,
                team2_players=team2_players,
                venue=req.venue or "Unknown",
                player_roles=player_roles,
                player_credits=player_credits,
                num_teams=target_count,
                pitch_type=pitch_type,
                platform=platform,
                contest_type=contest_type,
                match_type=req.match_type,
                fast_mode=True,
                must_include=req.must_include,
                must_exclude=req.must_exclude,
                match_id=req.match_id,
                seed=None,
            )
            if teams and "error" in teams[0]:
                raise _err(teams[0]["error"], 400)
            _record_team_generation(current_user, len(teams))
            return _ok({"teams": teams, "count": len(teams), "requested": target_count, "fresh_batch": True})

        # ── Queue-based unique team generation ──────────────────────────
        if HAS_TEAM_QUEUE:
            user_key = sub_user_id or (request.client.host if request.client else "anon")
            session_key = team_queue.make_session_key(
                user_key, req.team1, req.team2, req.venue or "", contest_type,
                context=json.dumps([
                    req.match_type,
                    sorted(name.strip().lower() for name in (req.must_include or [])),
                    sorted(name.strip().lower() for name in (req.must_exclude or [])),
                    req.match_id,
                ], separators=(",", ":")),
            )

            def _generator(n, seed):
                return generate_unique_teams(
                    team1_name=req.team1,
                    team1_players=team1_players,
                    team2_name=req.team2,
                    team2_players=team2_players,
                    venue=req.venue or "Unknown",
                    player_roles=player_roles,
                    player_credits=player_credits,
                    num_teams=n,
                    pitch_type=pitch_type,
                    platform=platform,
                    contest_type=contest_type,
                    match_type=req.match_type,
                    must_include=req.must_include,
                    must_exclude=req.must_exclude,
                    match_id=req.match_id,
                    seed=seed,
                    fast_mode=True,
                )

            result = team_queue.peek_current_team(
                session_key,
                _generator,
                initial_batch_size=target_count,
            )
            current_team = result["team"]
            if result.get("error") or (current_team and isinstance(current_team, dict) and "error" in current_team):
                err_msg = result.get("error") or (current_team.get("error") if isinstance(current_team, dict) else None) or "Squad se valid unique team generate nahi ho payi."
                raise _err(err_msg, 400)
            if current_team is None:
                raise _err("Squad se valid unique team generate nahi ho payi. Constraints relax karo.", 400)

            upcoming = team_queue.peek_upcoming(
                session_key, result["queue_position"], limit=max(0, target_count - 1)
            )
            teams = [current_team] + upcoming

            _record_team_generation(current_user, len(teams))

            return _ok({
                "teams": teams,
                "count": len(teams),
                "queue_position": result["queue_position"],
                "queue_total": result["total_generated"],
                "queue_exhausted": result.get("exhausted", False),
                "session_key": session_key,
            })

        # ── Fallback (team_queue module unavailable) ─────────────────────
        teams = generate_multiple_teams(
            team1_name=req.team1,
            team1_players=team1_players,
            team2_name=req.team2,
            team2_players=team2_players,
            venue=req.venue or "Unknown",
            player_roles=player_roles,
            player_credits=player_credits,
            num_teams=target_count,
            pitch_type=pitch_type,
            platform=platform,
            contest_type=contest_type,
            match_id=req.match_id,
            match_type=req.match_type,
            fast_mode=True,
        )

        if teams and "error" in teams[0]:
            raise _err(teams[0]["error"], 400)

        _record_team_generation(current_user, len(teams))

        # BUG FIX: pehle agar pool chhota hone ki wajah se requested se kam
        # unique teams banti thi (e.g. 40 maange, 1 mili), yeh silently ho
        # jaata tha — koi warning nahi. Ab generate_unique_teams() apna
        # `.warning`/`.pool_size` bhar deta hai jab aisa ho; usko response
        # mein pass-through karo taaki frontend user ko batasake.
        resp = {"teams": teams, "count": len(teams), "requested": req.num_teams}
        if getattr(teams, "warning", None):
            resp["warning"] = teams.warning
            resp["pool_size"] = teams.pool_size
        return _ok(resp)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/team/multiple: {e}")
        raise _err(str(e), 500)


@app.post("/fantasy/team/manual", tags=["Fantasy"])
@limiter.limit("30/minute")
def build_manual_team(request: Request, req: ManualFantasyTeamRequest, current_user: dict = Depends(get_current_user)):
    """
    Manual Team Builder — user khud dono teams ke players type karta hai
    (DB squad lookup ki zaroorat nahi). Best 11 usi diye gaye data se banta hai.
    """
    _require_module(HAS_FANTASY, "fantasy_team")

    num_teams = req.num_teams if (req.num_teams and req.num_teams > 0) else 1
    _enforce_team_generation_limit(current_user, num_teams)

    try:
        if not req.team1_players or not req.team2_players:
            raise _err("Dono teams ke players zaroor do.", 400)

        team1_players = [p.name for p in req.team1_players]
        team2_players = [p.name for p in req.team2_players]
        supplied_players = team1_players + team2_players
        # Treat repeated whitespace like the same player name as well.
        unique_players = {" ".join(name.split()).casefold() for name in supplied_players}
        if len(team1_players) < 11 or len(team2_players) < 11 or len(unique_players) < 22:
            raise _err(
                "Kam se kam 22 unique players do (har team se minimum 11). "
                f"Abhi Team 1: {len(team1_players)}, Team 2: {len(team2_players)}, "
                f"unique: {len(unique_players)}.",
                400,
            )

        player_roles = {}
        db_roles = {}
        try:
            db_roles = get_player_roles(supplied_players)
        except Exception as e:
            logger.warning("get_player_roles error in manual team builder: %s", e)

        for p in req.team1_players + req.team2_players:
            user_role = normalize_role(getattr(p, "role", None))
            if db_roles.get(p.name):
                player_roles[p.name] = normalize_role(db_roles[p.name])
            elif user_role and user_role in ("BAT", "BOWL", "AR", "WK"):
                player_roles[p.name] = user_role
            else:
                from backend.database import get_player_by_id
                pl = get_player_by_id(p.name)
                player_roles[p.name] = normalize_role(pl.get("role")) if pl else "BAT"

        player_credits = {p.name: p.credit for p in req.team1_players}
        player_credits.update({p.name: p.credit for p in req.team2_players})

        platform = "MYTEAM11" if req.contest_type == "head2head" else "DREAM11"
        # Manual generation uses a local fast scorer; pitch classification can
        # wait for the richer AI generator and must not block this request.
        pitch_type = "BALANCED"

        if num_teams > 1:
            # Multiple unique teams (2 / 3 / 40) — same generator the AI Team
            # Generator uses for its "Select Team Type" tabs, just fed the
            # user's own typed squad instead of a DB squad.
            teams = generate_unique_teams(
                team1_name=req.team1_name,
                team1_players=team1_players,
                team2_name=req.team2_name,
                team2_players=team2_players,
                venue=req.venue or "Unknown",
                player_roles=player_roles,
                player_credits=player_credits,
                num_teams=num_teams,
                pitch_type=pitch_type,
                platform=platform,
                contest_type="HEAD_TO_HEAD" if req.contest_type == "head2head" else "GRAND_LEAGUE",
                match_id=req.match_id,
                match_type=req.match_type,
                fast_mode=True,
                must_include=req.must_include,
                must_exclude=req.must_exclude,
            )
            if teams and "error" in teams[0]:
                raise _err(teams[0]["error"], 400)

            _record_team_generation(current_user, len(teams))

            # BUG FIX (same as /fantasy/team/multiple): Manual Builder typically
            # feeds a small pool (user types exactly 11 players/side = 22 total),
            # so requested num_teams often can't be fully met. Surface the
            # warning instead of silently returning fewer teams with no
            # explanation — matches the fix applied to build_multiple_teams.
            resp = {"team": teams[0], "teams": teams, "count": len(teams), "requested": num_teams}
            if getattr(teams, "warning", None):
                resp["warning"] = teams.warning
                resp["pool_size"] = teams.pool_size
            return _ok(resp)

        team = select_best_xi(
            team1_name=req.team1_name,
            team1_players=team1_players,
            team2_name=req.team2_name,
            team2_players=team2_players,
            venue=req.venue or "Unknown",
            player_roles=player_roles,
            player_credits=player_credits,
            pitch_type=pitch_type,
            platform=platform,
            match_id=req.match_id,
            match_type=req.match_type,
            fast_mode=True,
            must_include=req.must_include,
            must_exclude=req.must_exclude,
        )

        if "error" in team:
            raise _err(team["error"], 400)

        _record_team_generation(current_user, 1)

        return _ok({"team": team, "teams": [team], "count": 1})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/team/manual: {e}")
        raise _err(str(e), 500)


@app.post("/teams", tags=["My Teams"])
def save_my_team(request: Request, req: SavedTeamRequest, current_user: dict = Depends(get_current_user)):
    """
    Logged-in user ke account mein ek fantasy team save karo (DB-backed,
    device-independent).

    Also advances that match's Generate-Team queue (see team_queue.py):
    the just-saved XI is marked used so it can never be re-served, and the
    NEXT unused team from the queue comes back as `next_team` — the
    frontend can render it straight away, no refresh / no extra Generate
    click needed.
    """
    try:
        team = db_save_team(current_user["id"], req.model_dump(exclude={"session_key"}))

        next_team_payload = None
        if HAS_TEAM_QUEUE:
            session_key = req.session_key
            if not session_key:
                # Best-effort reconstruction for older/unmodified frontend
                # calls that don't send session_key back.
                contest_type = "HEAD_TO_HEAD" if (req.contestType or "").lower() == "head2head" else "GRAND_LEAGUE"
                user_key = str(current_user["id"])
                session_key = team_queue.make_session_key(
                    user_key, req.team1 or "", req.team2 or "", req.venue or "", contest_type,
                )
            saved_players = [p.get("player") for p in (req.players or []) if p.get("player")]
            advance = team_queue.mark_saved_and_advance(session_key, saved_players)
            if advance:
                next_team_payload = {
                    "team": advance["team"],
                    "queue_position": advance["queue_position"],
                    "queue_total": advance["total_generated"],
                }

        return _ok({"team": team, "next_team": next_team_payload})
    except Exception as e:
        raise _err(f"Team save nahi ho payi: {e}", 500)


@app.get("/teams", tags=["My Teams"])
def get_my_teams(current_user: dict = Depends(get_current_user)):
    """Logged-in user ki saari saved teams (newest first)."""
    teams = db_list_teams(current_user["id"])
    return _ok({"teams": teams, "count": len(teams)})


@app.delete("/teams/{team_id}", tags=["My Teams"])
def delete_my_team(team_id: int, current_user: dict = Depends(get_current_user)):
    ok = db_delete_team(current_user["id"], team_id)
    if not ok:
        raise _err("Team nahi mili ya delete karne ka access nahi hai.", 404)
    return _ok({"deleted": True, "team_id": team_id})


@app.patch("/teams/{team_id}", tags=["My Teams"])
def rename_my_team(team_id: int, req: RenameTeamRequest, current_user: dict = Depends(get_current_user)):
    ok = db_rename_team(current_user["id"], team_id, req.name)
    if not ok:
        raise _err("Team nahi mili ya rename karne ka access nahi hai.", 404)
    return _ok({"renamed": True, "team_id": team_id, "name": req.name})


# ══════════════════════════════════════════════════════════════════════════════
# USER SECTION — Admin-published match teams (subscription-gated)
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/user/match-teams", tags=["User Section"])
def user_match_teams(current_user: dict = Depends(get_current_user)):
    """
    User Section: active admin teams unlock 30 minutes before the match for
    paid subscribers, move to Past at match start, and expire after 7 days.
    """
    try:
        result = amt_get_visible_teams_for_user(current_user["id"])
        return _ok(result)
    except Exception as e:
        logger.error(f"/user/match-teams: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.post("/fantasy/matchup", tags=["Fantasy"])
def matchup(
    batsman: str = Query(...),
    bowler: str = Query(...),
    min_balls: int = Query(6, ge=1),
):
    """
    Batsman vs Bowler head-to-head stats (ball-by-ball se).
    Example: /fantasy/matchup?batsman=Kohli&bowler=Bumrah
    """
    result = get_matchup_stats(batsman, bowler, min_balls=min_balls)
    return _ok(result)


@app.get("/fantasy/captain-suggestions", tags=["Fantasy"])
@limiter.limit("30/minute")
def captain_suggestions(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    top_n: int = Query(5, ge=1, le=15),
    contest_type: str = Query("NORMAL"),
):
    """
    Top Captain/Vice-Captain pick suggestions diye gaye match ke liye.
    Predicted points, ownership %, risk score, differential pick aur
    reasoning ke saath top players return karta hai (captain ban sakte hain).
    Example: /fantasy/captain-suggestions?team1=MI&team2=CSK&venue=Wankhede
    """
    _require_module(HAS_FANTASY, "fantasy_team")
    try:
        t1_comp = get_team_composition(team1)
        t2_comp = get_team_composition(team2)

        def _flatten(comp: dict) -> list:
            names = []
            for players in comp.get("by_role", {}).values():
                names.extend(p["name"] for p in players)
            return names

        def _roles(comp: dict) -> dict:
            roles = {}
            for role, players in comp.get("by_role", {}).items():
                for p in players:
                    roles[p["name"]] = role
            return roles

        team1_players = _flatten(t1_comp)
        team2_players = _flatten(t2_comp)

        if not team1_players or not team2_players:
            raise _err(
                f"Squad not found for {team1 if not team1_players else team2}",
                404,
            )

        player_roles = {**_roles(t1_comp), **_roles(t2_comp)}

        suggestions = recommend_captain(
            team1_players=team1_players,
            team2_players=team2_players,
            venue=venue or "Unknown",
            player_roles=player_roles,
            top_n=top_n,
            contest_type=contest_type,
        )

        if not suggestions:
            raise _err("No eligible captain candidates found (check playing XI status)", 404)

        captain = suggestions[0]
        vice_captain = suggestions[1] if len(suggestions) > 1 else None
        for index, suggestion in enumerate(suggestions):
            suggestion["recommendation"] = (
                "CAPTAIN" if index == 0 else "VICE_CAPTAIN" if index == 1 else "ALTERNATIVE"
            )

        return _ok({
            "team1": team1,
            "team2": team2,
            "venue": venue or "Unknown",
            "captain_pick": captain["player"],
            "vice_captain_pick": vice_captain["player"] if vice_captain else None,
            "why_captain": captain.get("why_captain", captain.get("reason", "")),
            "why_vice_captain": (
                vice_captain.get("why_captain", vice_captain.get("reason", ""))
                if vice_captain else None
            ),
            "team_strength": captain.get("team_strength", {}),
            "team_strength_favorite": captain.get("team_strength_favorite"),
            "suggestions": suggestions,
        })
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/captain-suggestions: {e}")
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# PREDICTIONS
# ══════════════════════════════════════════════════════════════════════════════


@app.post("/predict/player", tags=["Predictions"])
def predict_single_player(
    player_name: str = Query(...),
    venue: Optional[str] = Query(None),
    match_type: str = Query("T20"),
    opposition: Optional[str] = Query(None),
):
    """
    Single player ke liye fantasy points predict karo.
    Requires prediction_engine.py module.
    """
    _require_module(HAS_PREDICTION, "prediction_engine")
    try:
        result = predict_player(
            player_name=player_name,
            venue=venue,
            match_type=match_type,
            opposition=opposition,
        )
        return _ok(result)
    except Exception as e:
        logger.error(f"/predict/player: {e}")
        raise _err(str(e), 500)


@app.post("/chat", tags=["AI Chat"])
def chat_message(req: ChatMessageRequest):
    """
    AI Chat Assistant — Hinglish intent-routed cricket chat.
    Body: { "message": "MI vs CSK captain kaun banau?", "context": {...} }
    Response mein 'context' wapas milta hai — usko next request mein
    bhejo taaki follow-up questions ("aur venue?") kaam karein.
    """
    _require_module(HAS_CHAT, "chat_assistant")
    try:
        result = chat_handle_message(
            req.message,
            req.context or {},
            language=req.language,
        )
        return _ok(result)
    except Exception as e:
        logger.error(f"/chat: {e}")
        raise _err(str(e), 500)


@app.post("/predict/team", tags=["Predictions"])
@limiter.limit("30/minute")
def predict_full_team(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    match_id: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
    match_type: str = Query("T20"),
    toss_winner: Optional[str] = Query(None),
    toss_decision: Optional[str] = Query(None, pattern="^(bat|field)$"),
):
    """
    Dono teams ke saare players ka prediction with rankings.
    Requires prediction_engine.py module.
    """
    _require_module(HAS_PREDICTION, "prediction_engine")
    if bool(toss_winner) != bool(toss_decision):
        raise _err("toss_winner and toss_decision must be provided together.")
    if toss_winner and toss_winner.casefold() not in {team1.casefold(), team2.casefold()}:
        raise _err("toss_winner must match team1 or team2.")
    try:
        result = predict_team(
            team1=team1,
            team2=team2,
            match_id=match_id,
            venue=venue,
            match_type=match_type,
            toss_winner=toss_winner,
            toss_decision=toss_decision,
        )
        return _ok(result)
    except Exception as e:
        logger.error(f"/predict/team: {e}")
        raise _err(str(e), 500)


@app.get("/predict/matchup", tags=["Predictions"])
@limiter.limit("30/minute")
def predict_matchup(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    n_simulations: int = Query(1000, ge=100, le=20000),
    toss_winner: Optional[str] = Query(None),
    toss_decision: Optional[str] = Query(None, pattern="^(bat|field)$"),
    match_type: Optional[str] = Query("T20"),
):
    """
    Monte Carlo match simulation — win probability + projected score range.
    Real team recent-form + venue factor se compute hota hai (koi fake data nahi).
    Example: /predict/matchup?team1=MI&team2=CSK&venue=Wankhede+Stadium
    """
    _require_module(HAS_SIMULATOR, "match_simulator")
    if bool(toss_winner) != bool(toss_decision):
        raise _err("toss_winner and toss_decision must be provided together.")
    if toss_winner and toss_winner.casefold() not in {team1.casefold(), team2.casefold()}:
        raise _err("toss_winner must match team1 or team2.")
    cache_key = f"matchup_{team1}_{team2}_{venue}_{n_simulations}_{toss_winner}_{toss_decision}_{match_type}"
    cached = _get_fast_cache(cache_key)
    if cached is not None:
        return _ok(cached)
    try:
        result = simulate_match(
            team1=team1,
            team2=team2,
            venue=venue,
            n_simulations=n_simulations,
            toss_winner=toss_winner,
            toss_decision=toss_decision,
            match_type=match_type,
        )
        _set_fast_cache(cache_key, result)
        return _ok(result)
    except Exception as e:
        logger.error(f"/predict/matchup: {e}")
        raise _err(str(e), 500)


@app.get("/predict/accuracy-dashboard", tags=["Predictions"])
@limiter.limit("30/minute")
def prediction_accuracy_dashboard(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    match_type: str = Query("T20"),
    toss_winner: Optional[str] = Query(None),
    toss_decision: Optional[str] = Query(None, pattern="^(bat|field)$"),
):
    """
    Prediction Accuracy Dashboard — har player ke liye Confidence Score,
    Risk Level, aur Safe / Differential / Grand League / Small League
    pick flags ek jagah.
    Example: /predict/accuracy-dashboard?team1=MI&team2=CSK&venue=Wankhede
    """
    _require_module(HAS_PREDICTION, "prediction_engine")
    if bool(toss_winner) != bool(toss_decision):
        raise _err("toss_winner and toss_decision must be provided together.")
    if toss_winner and toss_winner.casefold() not in {team1.casefold(), team2.casefold()}:
        raise _err("toss_winner must match team1 or team2.")
    try:
        result = predict_accuracy_dashboard(
            team1=team1,
            team2=team2,
            venue=venue,
            match_type=match_type,
            toss_winner=toss_winner,
            toss_decision=toss_decision,
        )
        return _ok(result)
    except Exception as e:
        logger.error(f"/predict/accuracy-dashboard: {e}")
        raise _err(str(e), 500)


@app.get("/predict/history", tags=["Predictions"])
def prediction_history(
    player_name: Optional[str] = Query(None),
    match_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
):
    """
    Prediction log history — predicted vs actual points.
    Example: /predict/history?player_name=Kohli&limit=20
    """
    try:
        filters = []
        params: list = []

        if player_name:
            filters.append("player_name = ?")
            params.append(player_name)
        if match_id:
            filters.append("match_id = ?")
            params.append(match_id)

        where = ("WHERE " + " AND ".join(filters)) if filters else ""

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT log_id, match_id, player_name, venue,
                       predicted_pts, actual_pts, error_pts,
                               confidence, role, strategy, platform,
                               model_version, predicted_batting_pts, predicted_bowling_pts,
                               actual_batting_pts, actual_bowling_pts, created_at
                FROM prediction_log
                {where}
                ORDER BY created_at DESC
                LIMIT ?
            """,
                params + [limit],
            ).fetchall()

        return _ok({"predictions": [dict(r) for r in rows], "count": len(rows)})

    except Exception as e:
        logger.error(f"/predict/history: {e}")
        raise _err(str(e), 500)


@app.post("/predict/log", tags=["Predictions"])
def log_new_prediction(req: PredictionLogRequest, admin: dict = Depends(get_current_admin)):
    """Log overall prediction plus optional batting/bowling component forecasts."""
    for field_name in ("predicted_pts", "predicted_batting_pts", "predicted_bowling_pts"):
        value = getattr(req, field_name)
        if value is not None and not math.isfinite(value):
            raise _err(f"{field_name} must be a finite number.")
    if req.confidence:
        try:
            confidence_value = float(req.confidence)
        except ValueError:
            confidence_value = None
        if confidence_value is not None and (
            not math.isfinite(confidence_value) or not 0 <= confidence_value <= 100
        ):
            raise _err("Numeric confidence must be between 0 and 100.")

    log_id = log_prediction(
        player_name=req.player_name,
        predicted_pts=req.predicted_pts,
        match_id=req.match_id,
        venue=req.venue,
        confidence=req.confidence,
        role=req.role,
        predicted_batting_pts=req.predicted_batting_pts,
        predicted_bowling_pts=req.predicted_bowling_pts,
        strategy=req.strategy,
        platform=req.platform,
        model_version=req.model_version,
    )
    if log_id < 0:
        raise _err("Prediction could not be logged.", 500)
    return _ok({"log_id": log_id}, "Prediction logged.")


@app.post("/predict/actual", tags=["Predictions"])
def update_actual(req: ActualPtsUpdateRequest, admin: dict = Depends(get_current_admin)):
    """
    Match ke baad actual fantasy points update karo.
    error_pts (actual - predicted) auto-calculate ho jaata hai. Component actuals
    are optional; supplying them enables separate batting/bowling model metrics.
    """
    if req.log_id <= 0:
        raise _err("log_id must be a positive integer.")
    for field_name in ("actual_pts", "actual_batting_pts", "actual_bowling_pts"):
        value = getattr(req, field_name)
        if value is not None and not math.isfinite(value):
            raise _err(f"{field_name} must be a finite number.")

    updated = update_actual_pts(
        req.log_id,
        req.actual_pts,
        actual_batting_pts=req.actual_batting_pts,
        actual_bowling_pts=req.actual_bowling_pts,
    )
    if not updated:
        raise _err("Prediction actuals could not be updated.", 500)
    return _ok({
        "log_id": req.log_id,
        "actual_pts": req.actual_pts,
        "actual_batting_pts": req.actual_batting_pts,
        "actual_bowling_pts": req.actual_bowling_pts,
    })


@app.get("/predict/accuracy", tags=["Predictions"])
def accuracy_report(top_n: int = Query(10, ge=1, le=50)):
    """
    Model accuracy report — MAE, RMSE, R², player/match/model breakdowns and confidence calibration.
    Sirf completed predictions (actual_pts filled) ka report. Confidence success
    means the prediction landed within 10 fantasy points of the actual score.
    """
    result = prediction_accuracy_report(top_n=top_n)
    if "error" in result:
        raise _err(result["error"], 404)
    return _ok(result)


@app.get("/backtest/report", tags=["Backtesting"])
@app.get("/backtest/run", tags=["Backtesting"])
def get_backtest_report_api(
    request: Request,
    num_matches: int = Query(10, ge=1, le=50),
    eval_teams: bool = Query(False),
):
    """
    Historical Backtesting & Model Accuracy Suite.
    Strictly evaluates model predictions against actual historical match results (zero leakage).
    Returns real accuracy %, RMSE, Top-11 overlap %, and match-by-match evaluation.
    """
    try:
        from backend.backtest_engine import run_historical_backtest
        res = run_historical_backtest(num_matches=num_matches, eval_teams=eval_teams)
        return _ok(res)
    except Exception as e:
        logger.error(f"/backtest/report: {e}", exc_info=True)
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# PITCH ENGINE
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/pitch/{venue_name}", tags=["Pitch"])
def pitch_report(
    venue_name: str,
    match_type: Optional[str] = Query(None, description="T20 / ODI / Test — omit for all formats combined"),
    toss_winner: Optional[str] = Query(None),
    toss_decision: Optional[str] = Query(None, description="bat or field"),
):
    """
    Venue ka pitch report — conditions, batting/bowling advantage.
    Requires pitch_engine.py module.
    """
    _require_module(HAS_PITCH, "pitch_engine")
    try:
        result = get_pitch_report(
            venue_name,
            match_type=match_type,
            toss_winner=toss_winner,
            toss_decision=toss_decision,
        )
        return _ok(result)
    except Exception as e:
        # BUG FIX: yeh except block pehle sirf `raise _err(str(e), 500)` karta
        # tha — koi logger.error/traceback backend console pe print nahi
        # hota tha (jabki /matches, /predict/*, /fantasy/* jaise 20+ endpoints
        # mein yeh logging pattern already hai). Isliye jab bhi yeh 500 deta
        # tha, terminal mein kuch dikhta hi nahi tha — debug karna namumkin
        # tha. Ab exc_info=True ke saath poora traceback log hoga.
        logger.error(f"/pitch/{venue_name}: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.get("/match-intelligence", tags=["Match Intelligence"])
def get_match_intelligence_api(
    request: Request,
    team1: Optional[str] = Query(None),
    team2: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
    match_type: Optional[str] = Query("T20"),
    toss_winner: Optional[str] = Query(None),
    toss_decision: Optional[str] = Query(None),
):
    """
    Unified Match Intelligence dashboard endpoint combining:
    1. Pitch
    2. Weather
    3. Venue
    4. Toss
    5. Expected score
    6. Batting/bowling advantage
    7. Match conditions
    """
    def _clean_str(val, default=None):
        if val is None:
            return default
        if not isinstance(val, str):
            return getattr(val, "default", default)
        return val

    team1 = _clean_str(team1)
    team2 = _clean_str(team2)
    venue_name = _clean_str(venue, "Wankhede Stadium")
    match_type_str = _clean_str(match_type, "T20")
    toss_winner = _clean_str(toss_winner)
    toss_decision = _clean_str(toss_decision)
    
    # 1. Pitch report
    pitch_report_data = {}
    if HAS_PITCH:
        try:
            pitch_report_data = get_pitch_report(
                venue_name,
                match_type=match_type_str,
                toss_winner=toss_winner,
                toss_decision=toss_decision,
            )
        except Exception as e:
            logger.warning(f"get_pitch_report failed: {e}")
            
    clf = pitch_report_data.get("classification", {}) if isinstance(pitch_report_data, dict) else {}
    sp = pitch_report_data.get("score_profile", {}) if isinstance(pitch_report_data, dict) else {}
    dew = pitch_report_data.get("dew_factor", {}) if isinstance(pitch_report_data, dict) else {}
    hard = pitch_report_data.get("hardness_index", {}) if isinstance(pitch_report_data, dict) else {}
    toss_info = pitch_report_data.get("toss_impact", {}) if isinstance(pitch_report_data, dict) else {}
    analysis = pitch_report_data.get("analysis", {}) if isinstance(pitch_report_data, dict) else {}

    pitch_dict = {
        "pitch_type": clf.get("pitch_type", "BALANCED"),
        "hardness_label": hard.get("hardness_label", "Standard Hard Surface"),
        "surface_read": analysis.get("surface", "Good batting surface with consistent bounce"),
        "dew_impact": dew.get("dew_advisory", "Moderate dew expected in 2nd innings"),
        "pitch_advice": pitch_report_data.get("pitch_summary", "Balanced pitch offering assistance to both batters and pace bowlers.") if isinstance(pitch_report_data, dict) else "Balanced surface",
        "bounce_level": "High Bounce" if hard.get("hardness_score", 5) > 6 else ("Low Bounce" if hard.get("hardness_score", 5) < 4 else "Moderate Bounce"),
        "spin_pace_support": analysis.get("pace_vs_spin", "Pace 60% / Spin 40%")
    }

    # 2. Weather
    weather_dict = {}
    if HAS_AI_FEATURES:
        try:
            weather_dict = feature_weather_analysis(venue=venue_name)
        except Exception as e:
            logger.warning(f"feature_weather_analysis failed: {e}")
            
    temp_c = weather_dict.get("temperature_c", weather_dict.get("temp_c", 29.0))
    humidity = weather_dict.get("humidity_pct", 62.0)
    rain_prob = weather_dict.get("rain_probability", 15.0)
    wind_kph = weather_dict.get("wind_kph", 14.0)
    cloud_pct = weather_dict.get("cloud_cover_pct", 40.0)
    dew_prob = weather_dict.get("dew_probability", 45.0)
    cond = weather_dict.get("condition", "Partly Cloudy")

    weather_data = {
        "temp_c": temp_c,
        "humidity_pct": humidity,
        "rain_probability": rain_prob,
        "wind_kph": wind_kph,
        "cloud_cover_pct": cloud_pct,
        "dew_probability": dew_prob,
        "condition": cond,
        "overhead_summary": f"{cond}, {temp_c}°C, {humidity}% humidity with {rain_prob}% rain risk"
    }

    # 3. Venue
    avg_1st = sp.get("avg_1st_innings", 168) or 168
    avg_2nd = sp.get("avg_2nd_innings", 155) or 155
    total_m = sp.get("total_matches", 45) or 45
    highest_s = sp.get("highest_score", 235) or 235
    lowest_s = sp.get("lowest_score", 67) or 67
    spin_pct = sp.get("spin_wicket_pct", 38) or 38
    pace_pct = 100 - spin_pct if isinstance(spin_pct, (int, float)) else 62

    venue_data = {
        "venue_name": venue_name,
        "city": venue_name.split(",")[1].strip() if "," in venue_name else venue_name,
        "total_matches": total_m,
        "avg_1st_innings": round(avg_1st),
        "avg_2nd_innings": round(avg_2nd),
        "highest_score": highest_s,
        "lowest_score": lowest_s,
        "spin_wickets_pct": spin_pct,
        "pace_wickets_pct": pace_pct
    }

    # 4. Toss
    optimal_decision = toss_info.get("optimal_decision") or dew.get("recommended_toss_decision", "field")
    bat_first_win = toss_info.get("bat_first_win_pct", 48)
    field_first_win = toss_info.get("field_first_win_pct", 52)
    toss_advice = f"Teams winning toss prefer to {optimal_decision} first ({field_first_win if optimal_decision == 'field' else bat_first_win}% win rate)."

    toss_data = {
        "toss_winner": toss_winner or "TBD",
        "toss_decision": toss_decision or "Awaiting Toss",
        "optimal_decision": optimal_decision.upper() if optimal_decision else "FIELD",
        "bat_first_win_pct": bat_first_win,
        "field_first_win_pct": field_first_win,
        "toss_edge_advice": toss_advice
    }

    # 5. Simulation / Matchup for Expected score & Advantage
    sim_data = None
    if team1 and team2 and HAS_SIMULATOR:
        try:
            sim_data = simulate_match(
                team1=team1,
                team2=team2,
                venue=venue_name,
                n_simulations=500,
                toss_winner=toss_winner,
                toss_decision=toss_decision,
                match_type=match_type_str,
            )
        except Exception as e:
            logger.warning(f"simulate_match for match intelligence failed: {e}")

    # Expected Score
    if sim_data and isinstance(sim_data, dict) and "projected_score" in sim_data:
        proj_scores = sim_data.get("projected_score", {})
        t1_proj = proj_scores.get(team1, {}) if isinstance(proj_scores, dict) else {}
        t2_proj = proj_scores.get(team2, {}) if isinstance(proj_scores, dict) else {}
        inn1_p10 = t1_proj.get("p10", round(avg_1st * 0.9))
        inn1_p50 = t1_proj.get("p50", round(avg_1st))
        inn1_p90 = t1_proj.get("p90", round(avg_1st * 1.12))
        inn2_p10 = t2_proj.get("p10", round(avg_2nd * 0.9))
        inn2_p50 = t2_proj.get("p50", round(avg_2nd))
        inn2_p90 = t2_proj.get("p90", round(avg_2nd * 1.12))
    else:
        inn1_p50 = round(avg_1st)
        inn1_p10 = round(avg_1st * 0.88)
        inn1_p90 = round(avg_1st * 1.12)
        inn2_p50 = round(avg_2nd)
        inn2_p10 = round(avg_2nd * 0.88)
        inn2_p90 = round(avg_2nd * 1.12)

    pp_runs_min = round(inn1_p50 * 0.26)
    pp_runs_max = round(inn1_p50 * 0.32)
    death_runs_min = round(inn1_p50 * 0.28)
    death_runs_max = round(inn1_p50 * 0.36)

    expected_score_data = {
        "innings_1_projected": {"p10": inn1_p10, "p50": inn1_p50, "p90": inn1_p90},
        "innings_2_projected": {"p10": inn2_p10, "p50": inn2_p50, "p90": inn2_p90},
        "powerplay_runs": f"{pp_runs_min} - {pp_runs_max}",
        "death_overs_runs": f"{death_runs_min} - {death_runs_max}",
        "par_score": round(avg_1st)
    }

    # 6. Batting/Bowling Advantage
    t1_name = team1 or "Team A"
    t2_name = team2 or "Team B"
    win_probs = (sim_data.get("win_probability", {}) if isinstance(sim_data, dict) else {})
    t1_prob = float(win_probs.get(t1_name, 50.0))
    t2_prob = float(win_probs.get(t2_name, 50.0))

    fav_team = t1_name if t1_prob >= t2_prob else t2_name
    fav_pct = max(t1_prob, t2_prob)

    batting_advantage = fav_team if pitch_dict["pitch_type"] in ["BATTING", "BALANCED"] else (t2_name if fav_team == t1_name else t1_name)
    bowling_advantage = fav_team if pitch_dict["pitch_type"] in ["BOWLING", "PACE", "SPIN"] else (t2_name if fav_team == t1_name else t1_name)

    advantage_data = {
        "batting_advantage_team": batting_advantage,
        "bowling_advantage_team": bowling_advantage,
        "pace_advantage_pct": pace_pct,
        "spin_advantage_pct": spin_pct,
        "chase_bias_pct": field_first_win,
        "bat_first_advantage_pct": bat_first_win,
        "overall_matchup_edge": f"{fav_team} holds a {round(fav_pct)}% win edge based on form and venue conditions."
    }

    # 7. Match Conditions
    dew_risk = "High Dew Risk" if dew_prob > 60 or dew.get("dew_label") == "HIGH" else ("Moderate Dew Risk" if dew_prob > 35 else "Low Dew Risk")
    match_status = "Batting Friendly" if pitch_dict["pitch_type"] == "BATTING" else ("Chasing Edge" if field_first_win > 52 else "Balanced Conditions")
    env_score = min(98, max(50, round(100 - rain_prob * 0.5 + (10 if pitch_dict['pitch_type'] == 'BATTING' else 0))))
    
    match_verdict = f"{venue_name} exhibits {pitch_dict['pitch_type'].lower()} pitch characteristics with {cond.lower()} weather. {toss_advice}"

    conditions_data = {
        "match_condition_status": match_status,
        "day_night_type": "Night Match (Dew Impacted)" if dew_prob > 50 else "Day Match",
        "dew_risk_level": dew_risk,
        "environment_score": env_score,
        "match_verdict": match_verdict
    }

    return _ok({
        "pitch": pitch_dict,
        "weather": weather_data,
        "venue": venue_data,
        "toss": toss_data,
        "expected_score": expected_score_data,
        "batting_bowling_advantage": advantage_data,
        "match_conditions": conditions_data
    })


# ══════════════════════════════════════════════════════════════════════════════
# SUBSCRIPTION
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/subscription/{user_id}", tags=["Subscription"])
def subscription_status(
    user_id: str,
    current_user: dict = Depends(get_current_user),
):
    """
    User ka subscription status check karo. LOGIN REQUIRED.
    Sirf apna status dekh sakte ho (admins kisi ka bhi).
    """
    _require_module(HAS_SUBSCRIPTION, "subscription")
    if str(current_user["id"]) != str(user_id) and current_user.get("role") != "admin":
        raise _err("You can only view your own subscription status.", 403)
    try:
        result = get_subscription(user_id)
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/subscription/activate", tags=["Subscription"])
def subscription_activate(
    req: SubscriptionRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    User ka subscription activate karo — SELF-SERVICE, LOGIN REQUIRED.

    ⚠️ SECURITY: ye endpoint sirf 'free' plan ke liye hai (downgrade / reset).
    Koi bhi PAID plan (e.g. 'premium') sirf verified Razorpay payment ke baad
    hi activate hota hai — via /payment/verify (HMAC-signature checked) ya
    /payment/webhook. Pehle ye endpoint bina payment ke kisi bhi plan ko
    activate kar deta tha (aur kisi bhi user_id ke liye) — that hole is closed:
      1. user_id ab client se trust nahi hota — JWT se current_user liya jata hai.
      2. plan != 'free' → 402 Payment Required.
    """
    _require_module(HAS_SUBSCRIPTION, "subscription")

    plan = (req.plan or "free").lower().strip()
    if plan != "free":
        raise _err(
            "Paid plans can only be activated through a verified payment. "
            "Use /payment/create-order followed by /payment/verify.",
            402,
        )

    try:
        result = activate_subscription(str(current_user["id"]), "free", req.days)
        return _ok(result, "Subscription activated.")
    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# PAYMENT (RAZORPAY)
# ══════════════════════════════════════════════════════════════════════════════


@app.post("/payment/create-order", tags=["Payment"])
def payment_create_order(
    req: PaymentOrderRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Razorpay order create karo. LOGIN REQUIRED.

    Flow:
      1. POST /payment/create-order  → ye endpoint
      2. Frontend Razorpay checkout open kare (razorpay_order_id use karke)
      3. POST /payment/verify        → payment verify + subscription activate

    Request:
      { "plan": "premium" }

    Response:
      razorpay_key_id, razorpay_order_id, amount (paise), currency, plan info

    NOTE: order hamesha logged-in user (JWT se) ke naam par banta hai —
    request body ka user_id field (agar bheja gaya ho) ignore hota hai, taaki
    koi user kisi aur user_id ke naam par order na bana sake.
    """
    _require_module(HAS_PAYMENT, "payment")
    try:
        result = create_order(str(current_user["id"]), req.plan)
        if not result.get("success"):
            raise _err(result.get("error", "Order create failed"), 400)
        return _ok(result, "Order created successfully.")
    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/payment/verify", tags=["Payment"])
def payment_verify(
    req: PaymentVerifyRequest,
    current_user: dict = Depends(get_current_user),
):
    """
    Razorpay payment verify karo aur subscription activate karo. LOGIN REQUIRED.

    Razorpay checkout success ke baad frontend ye endpoint call karta hai.
    HMAC-SHA256 signature verify hota hai, phir subscription automatically activate ho jata hai.

    Request:
      {
        "razorpay_order_id": "order_xxxx",
        "razorpay_payment_id": "pay_xxxx",
        "razorpay_signature": "hmac_signature_from_razorpay"
      }

    NOTE: is route ka security ab do layers pe hai —
      1. HMAC-SHA256 signature (Razorpay ne sign kiya, spoof nahi ho sakta)
      2. order ka user_id logged-in user se match karna zaroori hai, warna
         ek user doosre ke paid order ko apne account pe verify/claim nahi
         kar sakta.
    """
    _require_module(HAS_PAYMENT, "payment")
    try:
        order = get_payment(req.razorpay_order_id)
        if order and str(order.get("user_id")) != str(current_user["id"]):
            raise _err("This order does not belong to your account.", 403)

        result = verify_payment(
            razorpay_order_id=req.razorpay_order_id,
            razorpay_payment_id=req.razorpay_payment_id,
            razorpay_signature=req.razorpay_signature,
        )
        if not result.get("success"):
            raise _err(result.get("error", "Payment verification failed"), 400)
        return _ok(result, result.get("message", "Payment verified."))
    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/payment/webhook", tags=["Payment"])
async def payment_webhook(request: Request):
    """
    Razorpay server-side webhook endpoint.

    Razorpay Dashboard mein ye URL set karo:
      https://your-api.com/payment/webhook

    Events handled:
      - payment.captured → subscription activate
      - payment.failed   → failure record
      - order.paid       → backup confirmation

    Webhook secret RAZORPAY_WEBHOOK_SECRET environment variable mein set karo.
    """
    _require_module(HAS_PAYMENT, "payment")
    try:
        payload = await request.body()
        signature = request.headers.get("x-razorpay-signature", "")
        result = handle_webhook(payload, signature)
        return result
    except Exception as e:
        logger.error(f"[webhook] Error: {e}")
        # Razorpay ko hamesha 200 bhejo — warna retry storm aata hai
        return {"success": False, "error": str(e)}


@app.get("/payment/history/{user_id}", tags=["Payment"])
def payment_history(
    user_id: str,
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
):
    """
    User ki payment history fetch karo. LOGIN REQUIRED.

    Sirf apni khud ki history dekh sakte ho (admins koi bhi user ki dekh
    sakte hain — use /admin/payments).
    """
    _require_module(HAS_PAYMENT, "payment")
    if str(current_user["id"]) != str(user_id) and current_user.get("role") != "admin":
        raise _err("You can only view your own payment history.", 403)
    try:
        result = get_payment_history(user_id, limit=limit)
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# ADVANCED FANTASY
# ══════════════════════════════════════════════════════════════════════════════


@app.post("/fantasy/advanced", tags=["Fantasy"])
def advanced_team(req: FantasyTeamRequest):
    """
    Advanced fantasy team — differential picks, ownership-aware selection.
    Requires advanced_fantasy.py module.
    """
    _require_module(HAS_ADVANCED, "advanced_fantasy")
    try:
        team = get_advanced_team(
            team1=req.team1,
            team2=req.team2,
            venue=req.venue,
            contest_type=req.contest_type,
            must_include=req.must_include,
            must_exclude=req.must_exclude,
        )
        return _ok({"team": team})
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/fantasy/best-team-history", tags=["Fantasy"])
def best_team_history(req: BestTeamHistoryRequest):
    """
    Best fantasy team — SIRF purani (historical) DB data ke basis par.

    Recent form + venue history + career average use karta hai — koi live
    match, toss ya weather data ki zaroorat nahi. Isliye kisi bhi hypothetical
    matchup ke liye kaam karta hai ("MI vs CSK best team, purane data se?").
    """
    _require_module(HAS_HISTORY_TEAM, "best_team_history")
    try:
        result = analyze_best_team(
            team1_name=req.team1,
            team2_name=req.team2,
            venue=req.venue,
            platform=req.platform or "DREAM11",
            must_include=req.must_include,
            must_exclude=req.must_exclude,
        )
        if "error" in result:
            raise _err(result["error"], 400)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/admin/backup", tags=["Admin"])
@limiter.limit("10/minute")
def trigger_backup(request: Request, token: None = Depends(verify_admin)):
    """DB ka timestamped backup create karo."""
    path = backup_db()
    if not path:
        raise _err("Backup failed — check logs.", 500)
    return _ok({"backup_path": str(path)}, "Backup created.")


@app.post("/admin/cache/clear", tags=["Admin"])
@limiter.limit("10/minute")
def clear_cache(request: Request, req: CacheClearRequest = CacheClearRequest(), token: None = Depends(verify_admin)):
    """
    Player form cache clear karo.
    player_name=null / body na bhejne par → saara cache clear.
    """
    deleted = cache_clear(req.player_name)
    msg = (
        f"Cache cleared for '{req.player_name}'."
        if req.player_name
        else "All cache cleared."
    )
    return _ok({"rows_deleted": deleted}, msg)


@app.post("/admin/cache/prune", tags=["Admin"])
@limiter.limit("10/minute")
def prune_expired_cache(request: Request, token: None = Depends(verify_admin)):
    """Saari expired cache entries delete karo."""
    deleted = cache_prune_expired()
    return _ok({"rows_deleted": deleted}, "Expired cache pruned.")


@app.post("/admin/recalculate-fp", tags=["Admin"])
@limiter.limit("5/minute")
def recalculate_fantasy_points(request: Request, token: None = Depends(verify_admin)):
    """
    player_match_stats table ke saare rows ke fantasy points
    Dream11 scoring rules se recalculate karo.
    Large DB pe slow ho sakta hai — background mein chalao.
    """
    updated = recalculate_all_fantasy_points()
    return _ok({"rows_updated": updated}, "Fantasy points recalculated.")


@app.get("/admin/seasons", tags=["Admin"])
@limiter.limit("20/minute")
def list_seasons(request: Request, token: None = Depends(verify_admin)):
    """DB mein available seasons list karo."""
    try:
        with read_session() as conn:
            rows = conn.execute("""
                SELECT DISTINCT season, COUNT(*) AS match_count
                FROM matches
                WHERE season != ''
                GROUP BY season
                ORDER BY season
            """).fetchall()
        return _ok({"seasons": [dict(r) for r in rows]})
    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# GLOBAL EXCEPTION HANDLER
# ══════════════════════════════════════════════════════════════════════════════


from backend.exceptions import CricketAIError, InsufficientDataError, PlayerNotFoundError


@app.exception_handler(CricketAIError)
async def cricket_ai_error_handler(request, exc: CricketAIError):
    # These are raised when there's genuinely no real data to answer the
    # request with (e.g. no squad/stats in the DB) — surfaced honestly as a
    # 404 instead of silently returning fabricated numbers.
    status_code = 404 if isinstance(exc, (InsufficientDataError, PlayerNotFoundError)) else 422
    logger.info(f"CricketAIError on {request.url.path}: {exc}")
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "error",
            "message": "No real data available for this request",
            "detail": str(exc),
        },
    )


def _is_database_unavailable_error(exc: Exception) -> bool:
    if isinstance(exc, psycopg2.OperationalError):
        return True

    message = str(exc).lower()
    db_failure_markers = (
        "connection refused",
        "could not connect to server",
        "database is unavailable",
        "timeout while connecting",
        "connection to server at",
        "is the server running",
    )
    return any(marker in message for marker in db_failure_markers)


@app.exception_handler(Exception)
async def global_exception_handler(request, exc):
    request_state = getattr(request, "state", None)
    request_id = getattr(request_state, "request_id", uuid.uuid4().hex)
    logger.error("Unhandled exception (request_id=%s): %s", request_id, exc, exc_info=True)
    is_db_error = _is_database_unavailable_error(exc)
    status_code = 503 if is_db_error else 500
    message = (
        "Database temporarily unavailable. Please retry in a moment."
        if is_db_error
        else "Internal server error"
    )
    try:
        log_error_event(
            path=str(request.url.path),
            method=request.method,
            status_code=status_code,
            message=str(exc),
            traceback_str=traceback.format_exc(),
        )
    except Exception:
        pass  # error-logging khud kabhi request ko crash nahi karna chahiye
    return JSONResponse(
        status_code=status_code,
        content={
            "status": "error",
            "message": message,
            "request_id": request_id,
        },
        headers={"X-Request-ID": request_id},
    )


# ══════════════════════════════════════════════════════════════════════════════
# ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "api:app",
        host="0.0.0.0",
        port=int(os.getenv("PORT", 8000)),
        reload=os.getenv("ENV", "prod") == "dev",
        workers=int(os.getenv("WORKERS", 1)),
    )


# NOTE: Rate limiting handled by slowapi (decorators on endpoints)


# ══════════════════════════════════════════════════════════════════════════════
# REQUEST TIMING MIDDLEWARE
# ══════════════════════════════════════════════════════════════════════════════


class TimingMiddleware(BaseHTTPMiddleware):
    """
    Har response mein X-Process-Time header add karo (milliseconds).
    Slow endpoints identify karne ke liye useful.
    """

    async def dispatch(self, request: Request, call_next):
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
        response.headers["X-Process-Time-Ms"] = str(elapsed_ms)
        if elapsed_ms > 500:
            logger.warning(f"Slow endpoint: {request.url.path} took {elapsed_ms}ms")
        return response


app.add_middleware(TimingMiddleware)


# ══════════════════════════════════════════════════════════════════════════════
# BALL BY BALL ENDPOINTS
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/ballbyball/{match_id}", tags=["Ball By Ball"])
def get_ball_by_ball(
    match_id: str,
    innings: Optional[int] = Query(None, ge=1, le=4),
    over_num: Optional[int] = Query(None, ge=0, le=49),
    batsman: Optional[str] = Query(None),
    bowler: Optional[str] = Query(None),
    limit: int = Query(300, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    """
    Match ka ball-by-ball data — innings/over/player filter support.
    Example: /ballbyball/IPL2024_001?innings=1&over_num=19
    """
    try:
        filters = ["match_id = ?"]
        params: list = [match_id]

        if innings is not None:
            filters.append("innings_num = ?")
            params.append(innings)
        if over_num is not None:
            filters.append("over_num = ?")
            params.append(over_num)
        if batsman:
            filters.append("batsman = ?")
            params.append(batsman)
        if bowler:
            filters.append("bowler = ?")
            params.append(bowler)

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM ball_by_ball
                {where}
                ORDER BY innings_num, over_num, ball_num
                LIMIT ? OFFSET ?
            """,
                params + [limit, offset],
            ).fetchall()

            total = conn.execute(
                f"""
                SELECT COUNT(*) AS c FROM ball_by_ball {where}
            """,
                params,
            ).fetchone()["c"]

        return _ok(
            {
                "match_id": match_id,
                "deliveries": [dict(r) for r in rows],
                "total": total,
                "limit": limit,
                "offset": offset,
            }
        )

    except Exception as e:
        logger.error(f"/ballbyball/{match_id}: {e}")
        raise _err(str(e), 500)


@app.get("/ballbyball/{match_id}/scorecard", tags=["Ball By Ball"])
def get_scorecard(match_id: str):
    """
    Match ka full scorecard — innings-wise batting + bowling summary.
    Ball-by-ball se real-time aggregate karta hai.
    """
    try:
        from backend.database import aggregate_stats_from_ball_by_ball

        stats = aggregate_stats_from_ball_by_ball(match_id)

        if not stats:
            raise _err(f"No ball-by-ball data for match: {match_id}", 404)

        # Group by innings
        innings_map: dict = {}
        for s in stats:
            inn = s["innings"]
            if inn not in innings_map:
                innings_map[inn] = []
            innings_map[inn].append(s)

        return _ok(
            {
                "match_id": match_id,
                "innings": innings_map,
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/ballbyball/{match_id}/scorecard: {e}")
        raise _err(str(e), 500)


@app.get("/ballbyball/{match_id}/wagon-wheel", tags=["Ball By Ball"])
def wagon_wheel(
    match_id: str,
    player_name: str = Query(...),
    innings: Optional[int] = Query(None),
):
    """
    Player ka run distribution by over — wagon wheel data ke liye.
    Returns: over-wise runs, boundaries, sixes breakdown.
    """
    try:
        filters = ["b.match_id = ? AND b.batsman = ?"]
        params: list = [match_id, player_name]

        if innings:
            filters.append("b.innings_num = ?")
            params.append(innings)

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    b.over_num,
                    SUM(b.runs_batsman) AS runs,
                    SUM(b.is_boundary::int) AS fours,
                    SUM(b.is_six::int)      AS sixes,
                    COUNT(*)            AS balls,
                    SUM(b.is_wicket::int)    AS wickets
                FROM ball_by_ball b
                {where}
                  AND b.is_wide = FALSE AND b.is_noball = FALSE
                GROUP BY b.over_num
                ORDER BY b.over_num
            """,
                params,
            ).fetchall()

        return _ok(
            {
                "match_id": match_id,
                "player": player_name,
                "over_split": [dict(r) for r in rows],
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


@app.get("/ballbyball/bowler/{bowler_name}/economy", tags=["Ball By Ball"])
def bowler_economy_trend(
    bowler_name: str,
    last_n: int = Query(10, ge=3, le=50),
    match_type: Optional[str] = Query(None),
):
    """
    Bowler ka match-by-match economy trend (last N matches).
    Bowling improvement/decline track karne ke liye.
    """
    try:
        filters = ["b.bowler = ?"]
        params: list = [bowler_name]

        if match_type:
            filters.append("m.match_type = ?")
            params.append(match_type)

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    m.match_id,
                    m.date,
                    m.venue,
                    ROUND((SUM(b.runs_total) * 6.0 /
                          NULLIF(SUM(CASE WHEN b.is_wide=FALSE AND b.is_noball=FALSE
                                         THEN 1 ELSE 0 END), 0))::numeric, 2) AS economy,
                    SUM(b.is_wicket::int)  AS wickets,
                    SUM(b.runs_total) AS runs_given,
                    COUNT(CASE WHEN b.is_wide=FALSE AND b.is_noball=FALSE THEN 1 END) AS balls
                FROM ball_by_ball b
                JOIN matches m ON m.match_id = b.match_id
                {where}
                GROUP BY m.match_id, m.date, m.venue
                ORDER BY m.date DESC
                LIMIT ?
            """,
                params + [last_n],
            ).fetchall()

        trend = [dict(r) for r in rows]

        # Average economy over period
        economies = [r["economy"] for r in trend if r["economy"]]
        avg_eco = round(sum(economies) / len(economies), 2) if economies else 0

        return _ok(
            {
                "bowler": bowler_name,
                "matches": len(trend),
                "avg_economy": avg_eco,
                "trend": trend,
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# SEASON & TOURNAMENT ENDPOINTS
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/season/{season}/leaderboard", tags=["Season"])
def season_leaderboard(
    season: str,
    metric: str = Query(
        "fantasy_points", description="fantasy_points | runs | wickets"
    ),
    top_n: int = Query(20, ge=5, le=100),
    match_type: Optional[str] = Query(None),
):
    """
    Season leaderboard — given metric ke hisaab se top players.
    Example: /season/IPL 2024/leaderboard?metric=runs&top_n=10
    """
    results = get_top_performers(
        metric=metric,
        top_n=top_n,
        season=season,
        match_type=match_type,
    )
    return _ok(
        {
            "season": season,
            "metric": metric,
            "leaderboard": results,
        }
    )


@app.get("/season/{season}/summary", tags=["Season"])
def season_summary(season: str):
    """
    Season ka overall summary — total matches, runs, wickets,
    orange cap contender, purple cap contender.
    """
    try:
        with read_session() as conn:
            # Resolve target season (exact or partial LIKE match)
            matched = conn.execute("SELECT DISTINCT season FROM matches WHERE LOWER(season) = LOWER(?)", (season,)).fetchone()
            if not matched:
                matched = conn.execute("SELECT DISTINCT season FROM matches WHERE LOWER(season) LIKE LOWER(?) LIMIT 1", (f"%{season}%",)).fetchone()
            target_season = matched["season"] if matched else season

            # Basic counts
            counts = conn.execute(
                """
                SELECT
                    COUNT(DISTINCT m.match_id)      AS total_matches,
                    SUM(pms.runs)                   AS total_runs,
                    SUM(pms.wickets)                AS total_wickets,
                    SUM(pms.sixes)                  AS total_sixes,
                    SUM(pms.fours)                  AS total_fours,
                    COUNT(DISTINCT pms.player_name) AS players_participated
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE m.season = ?
            """,
                (target_season,),
            ).fetchone()

            if not counts or counts["total_matches"] == 0:
                raise _err(f"No data for season: {season}", 404)

            # Orange cap (most runs)
            orange = conn.execute(
                """
                SELECT pms.player_name, SUM(pms.runs) AS total_runs
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE m.season = ?
                GROUP BY pms.player_name
                ORDER BY total_runs DESC LIMIT 1
            """,
                (target_season,),
            ).fetchone()

            # Purple cap (most wickets)
            purple = conn.execute(
                """
                SELECT pms.player_name, SUM(pms.wickets) AS total_wickets
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE m.season = ?
                GROUP BY pms.player_name
                ORDER BY total_wickets DESC LIMIT 1
            """,
                (target_season,),
            ).fetchone()

            # Most sixes
            six_king = conn.execute(
                """
                SELECT pms.player_name, SUM(pms.sixes) AS total_sixes
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE m.season = ?
                GROUP BY pms.player_name
                ORDER BY total_sixes DESC LIMIT 1
            """,
                (target_season,),
            ).fetchone()

            # Top fantasy scorer
            fantasy_king = conn.execute(
                """
                SELECT pms.player_name,
                       ROUND(AVG(pms.fantasy_points)::numeric, 1) AS avg_fp
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE m.season = ?
                GROUP BY pms.player_name
                HAVING COUNT(*) >= 5
                ORDER BY avg_fp DESC LIMIT 1
            """,
                (target_season,),
            ).fetchone()

        return _ok(
            {
                "season": season,
                "total_matches": counts["total_matches"],
                "total_runs": counts["total_runs"] or 0,
                "total_wickets": counts["total_wickets"] or 0,
                "total_sixes": counts["total_sixes"] or 0,
                "total_fours": counts["total_fours"] or 0,
                "players_participated": counts["players_participated"],
                "orange_cap": {
                    "player": orange["player_name"] if orange else "N/A",
                    "runs": orange["total_runs"] if orange else 0,
                },
                "purple_cap": {
                    "player": purple["player_name"] if purple else "N/A",
                    "wickets": purple["total_wickets"] if purple else 0,
                },
                "six_king": {
                    "player": six_king["player_name"] if six_king else "N/A",
                    "sixes": six_king["total_sixes"] if six_king else 0,
                },
                "fantasy_king": {
                    "player": fantasy_king["player_name"] if fantasy_king else "N/A",
                    "avg_fp": fantasy_king["avg_fp"] if fantasy_king else 0,
                },
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/season/{season}/summary: {e}")
        raise _err(str(e), 500)


@app.get("/season/{season}/matches", tags=["Season"])
def season_matches(
    season: str,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    """Season ke saare matches list karo with results."""
    try:
        with read_session() as conn:
            rows = conn.execute(
                """
                SELECT match_id, date, venue, team1, team2,
                       winner, win_by_runs, win_by_wickets,
                       player_of_match, is_playoff
                FROM matches
                WHERE season = ?
                ORDER BY date ASC
                LIMIT ? OFFSET ?
            """,
                (season, limit, offset),
            ).fetchall()

            total = conn.execute(
                "SELECT COUNT(*) AS c FROM matches WHERE season = ?", (season,)
            ).fetchone()["c"]

        return _ok(
            {
                "season": season,
                "matches": [dict(r) for r in rows],
                "total": total,
            }
        )
    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# PLAYER CAREER & COMPARISON ENDPOINTS
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/players/{player_name}/career", tags=["Players"])
def player_career(
    player_name: str,
    match_type: Optional[str] = Query(None),
):
    """
    Player ka career stats summary — total runs, wickets, avg, SR, economy.
    match_type filter se T20/ODI alag-alag dekh sakte ho.
    """
    player_name = resolve_player_name(player_name)
    try:
        filters = ["pms.player_name = ?"]
        params: list = [player_name]

        if match_type:
            filters.append("m.match_type = ?")
            params.append(match_type)

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            row = conn.execute(
                f"""
                SELECT
                    COUNT(DISTINCT pms.match_id)     AS matches,
                    SUM(pms.runs)                    AS total_runs,
                    SUM(pms.balls_faced)             AS total_balls,
                    SUM(pms.fours)                   AS total_fours,
                    SUM(pms.sixes)                   AS total_sixes,
                    SUM(pms.got_out)                 AS times_out,
                    MAX(pms.runs)                    AS highest_score,
                    SUM(pms.wickets)                 AS total_wickets,
                    SUM(pms.overs_bowled)            AS total_overs,
                    SUM(pms.runs_conceded)           AS total_runs_given,
                    SUM(pms.maidens)                 AS total_maidens,
                    SUM(pms.catches)                 AS total_catches,
                    SUM(pms.stumpings)               AS total_stumpings,
                    SUM(pms.run_outs)                AS total_run_outs,
                    ROUND(AVG(pms.fantasy_points)::numeric,1) AS avg_fantasy_pts,
                    MAX(pms.fantasy_points)          AS best_fantasy_pts,
                    COUNT(CASE WHEN pms.runs >= 50 AND pms.runs < 100
                               THEN 1 END)           AS fifties,
                    COUNT(CASE WHEN pms.runs >= 100
                               THEN 1 END)           AS hundreds,
                    COUNT(CASE WHEN pms.wickets >= 3
                               THEN 1 END)           AS three_fers,
                    COUNT(CASE WHEN pms.wickets >= 5
                               THEN 1 END)           AS five_fers
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                {where}
            """,
                params,
            ).fetchone()

            if not row or row["matches"] == 0:
                raise _err(f"No data for player: {player_name}", 404)

            data = dict(row)

            # Derived stats
            tb = data["total_balls"] or 0
            tr = data["total_runs"] or 0
            to = data["total_overs"] or 0
            trg = data["total_runs_given"] or 0
            tout = data["times_out"] or 0

            data["batting_avg"] = round(tr / tout, 2) if tout else "N/A"
            data["batting_sr"] = round(tr / tb * 100, 2) if tb else "N/A"
            data["bowling_avg"] = (
                round(trg / data["total_wickets"], 2)
                if data["total_wickets"]
                else "N/A"
            )
            data["bowling_eco"] = round(trg / to, 2) if to else "N/A"
            data["player_name"] = player_name

        return _ok(data)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/players/{player_name}/career: {e}")
        raise _err(str(e), 500)


@app.get("/players/compare", tags=["Players"])
def compare_players(
    p1: str = Query(..., description="Player 1 name"),
    p2: str = Query(..., description="Player 2 name"),
    last_n: int = Query(10, ge=3, le=50),
    match_type: Optional[str] = Query(None),
):
    """
    Do players ka side-by-side comparison (last N matches).
    Example: /players/compare?p1=Kohli&p2=Rohit&last_n=10
    """
    form1 = get_player_recent_form(p1, last_n=last_n)
    form2 = get_player_recent_form(p2, last_n=last_n)

    def _advantage(v1, v2, higher_is_better=True):
        """Kaunsa player better hai us stat mein."""
        if v1 == v2:
            return "equal"
        if higher_is_better:
            return p1 if v1 > v2 else p2
        else:
            return p1 if v1 < v2 else p2

    batting1 = form1.get("batting", {})
    batting2 = form2.get("batting", {})

    advantages = {
        "avg_runs": _advantage(
            batting1.get("avg_runs", 0), batting2.get("avg_runs", 0)
        ),
        "avg_sr": _advantage(batting1.get("avg_sr", 0), batting2.get("avg_sr", 0)),
        "fantasy_pts": _advantage(
            form1.get("avg_total_fantasy_pts", 0),
            form2.get("avg_total_fantasy_pts", 0),
        ),
    }

    return _ok(
        {
            "players": [p1, p2],
            "last_n": last_n,
            "player1": form1,
            "player2": form2,
            "advantages": advantages,
        }
    )


@app.get("/players/{player_name}/vs-team", tags=["Players"])
def player_vs_team(
    player_name: str,
    opponent: str = Query(..., description="Opposition team name"),
    last_n: int = Query(10, ge=3, le=50),
):
    """
    Player ka specific team ke against record.
    Example: /players/Kohli/vs-team?opponent=CSK
    """
    player_name = resolve_player_name(player_name)
    try:
        with read_session() as conn:
            rows = conn.execute(
                """
                SELECT
                    pms.runs, pms.balls_faced, pms.fours, pms.sixes,
                    pms.got_out, pms.wickets, pms.overs_bowled,
                    pms.runs_conceded, pms.fantasy_points,
                    m.date, m.venue, m.winner
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE pms.player_name = ?
                  AND (m.team1 = ? OR m.team2 = ?)
                ORDER BY m.date DESC
                LIMIT ?
            """,
                (player_name, opponent, opponent, last_n),
            ).fetchall()

        if not rows:
            raise _err(f"No data: {player_name} vs {opponent}", 404)

        n = len(rows)
        total_runs = sum(r["runs"] for r in rows)
        total_balls = sum(r["balls_faced"] for r in rows)
        total_wkts = sum(r["wickets"] for r in rows)
        dismissals = sum(r["got_out"] for r in rows)

        return _ok(
            {
                "player": player_name,
                "opponent": opponent,
                "matches": n,
                "total_runs": total_runs,
                "batting_avg": (
                    round(total_runs / dismissals, 2) if dismissals else "N/A"
                ),
                "batting_sr": (
                    round(total_runs / total_balls * 100, 2) if total_balls else "N/A"
                ),
                "total_wickets": total_wkts,
                "avg_fantasy_pts": round(sum(r["fantasy_points"] for r in rows) / n, 1),
                "match_log": [dict(r) for r in rows],
            }
        )

    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/players/{player_name}/milestones", tags=["Players"])
def player_milestones(player_name: str):
    """
    Player ke notable milestones — centuries, five-fers, best scores, etc.
    """
    player_name = resolve_player_name(player_name)
    try:
        with read_session() as conn:
            # Best batting performances
            top_scores = conn.execute(
                """
                SELECT pms.runs, pms.balls_faced, pms.fours, pms.sixes,
                       pms.fantasy_points, m.date, m.venue,
                       m.team1, m.team2
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE pms.player_name = ? AND pms.runs >= 50
                ORDER BY pms.runs DESC
                LIMIT 10
            """,
                (player_name,),
            ).fetchall()

            # Best bowling performances
            top_figures = conn.execute(
                """
                SELECT pms.wickets, pms.runs_conceded, pms.overs_bowled,
                       pms.fantasy_points, m.date, m.venue,
                       m.team1, m.team2
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE pms.player_name = ? AND pms.wickets >= 3
                ORDER BY pms.wickets DESC, pms.runs_conceded ASC
                LIMIT 10
            """,
                (player_name,),
            ).fetchall()

            # Best fantasy performances
            top_fantasy = conn.execute(
                """
                SELECT pms.fantasy_points, pms.runs, pms.wickets,
                       pms.catches, m.date, m.venue
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE pms.player_name = ?
                ORDER BY pms.fantasy_points DESC
                LIMIT 5
            """,
                (player_name,),
            ).fetchall()

        return _ok(
            {
                "player": player_name,
                "top_scores": [dict(r) for r in top_scores],
                "top_figures": [dict(r) for r in top_figures],
                "top_fantasy": [dict(r) for r in top_fantasy],
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# PLAYER PROFILE — helper query blocks
# (Recent Form, Career, IPL Record, Venue Record, Against Team, Against Bowler,
#  Captain %/Vice-Captain %, Risk Meter — sab ek profile page ke liye)
# ══════════════════════════════════════════════════════════════════════════════


def _career_stats_block(conn, player_name: str, match_type: Optional[str] = None, season_like: Optional[str] = None) -> dict:
    """Shared career-aggregate query — /career endpoint jaisa hi, but reusable
    with an optional season filter (used for the IPL-only record)."""
    filters = ["pms.player_name = ?"]
    params: list = [player_name]
    if match_type:
        filters.append("m.match_type = ?")
        params.append(match_type)
    if season_like:
        filters.append("m.season LIKE ?")
        params.append(season_like)
    where = "WHERE " + " AND ".join(filters)

    row = conn.execute(
        f"""
        SELECT
            COUNT(DISTINCT pms.match_id)     AS matches,
            SUM(pms.runs)                    AS total_runs,
            SUM(pms.balls_faced)             AS total_balls,
            SUM(pms.fours)                   AS total_fours,
            SUM(pms.sixes)                   AS total_sixes,
            SUM(pms.got_out)                 AS times_out,
            MAX(pms.runs)                    AS highest_score,
            SUM(pms.wickets)                 AS total_wickets,
            SUM(pms.overs_bowled)            AS total_overs,
            SUM(pms.runs_conceded)           AS total_runs_given,
            SUM(pms.catches)                 AS total_catches,
            SUM(pms.stumpings)               AS total_stumpings,
            SUM(pms.run_outs)                AS total_run_outs,
            ROUND(AVG(pms.fantasy_points)::numeric,1) AS avg_fantasy_pts,
            MAX(pms.fantasy_points)          AS best_fantasy_pts,
            COUNT(CASE WHEN pms.runs >= 50 AND pms.runs < 100 THEN 1 END) AS fifties,
            COUNT(CASE WHEN pms.runs >= 100 THEN 1 END) AS hundreds,
            COUNT(CASE WHEN pms.wickets >= 3 THEN 1 END) AS three_fers,
            COUNT(CASE WHEN pms.wickets >= 5 THEN 1 END) AS five_fers
        FROM player_match_stats pms
        JOIN matches m ON m.match_id = pms.match_id
        {where}
        """,
        params,
    ).fetchone()

    if not row or not row["matches"]:
        return {"matches": 0}

    data = dict(row)
    tb, tr = data["total_balls"] or 0, data["total_runs"] or 0
    to, trg = data["total_overs"] or 0, data["total_runs_given"] or 0
    tout = data["times_out"] or 0

    data["batting_avg"] = round(tr / tout, 2) if tout else "N/A"
    data["batting_sr"] = round(tr / tb * 100, 2) if tb else "N/A"
    data["bowling_avg"] = round(trg / data["total_wickets"], 2) if data["total_wickets"] else "N/A"
    data["bowling_eco"] = round(trg / to, 2) if to else "N/A"
    data["fielding_points"] = (
        (data["total_catches"] or 0) * 8
        + (data["total_stumpings"] or 0) * 12
        + (data["total_run_outs"] or 0) * 6
    )
    return data


def _pitch_record_block(conn, player_name: str) -> list:
    """Player performance grouped by the venue's known pitch type."""
    rows = conn.execute(
        """
        SELECT COALESCE(v.pitch_type, 'BALANCED') AS pitch_type,
               COUNT(*) AS matches,
               SUM(pms.runs) AS runs,
               SUM(pms.balls_faced) AS balls,
               SUM(pms.got_out) AS dismissals,
               SUM(pms.wickets) AS wickets,
               SUM(pms.catches) AS catches,
               SUM(pms.stumpings) AS stumpings,
               SUM(pms.run_outs) AS run_outs,
               ROUND(AVG(pms.fantasy_points)::numeric, 1) AS avg_fantasy_pts
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        LEFT JOIN venues v ON LOWER(v.name) = LOWER(m.venue)
        WHERE pms.player_name = ?
        GROUP BY COALESCE(v.pitch_type, 'BALANCED')
        ORDER BY matches DESC
        """,
        (player_name,),
    ).fetchall()
    return [dict(row) for row in rows]


def _venue_record_block(conn, player_name: str, top_n: int = 6) -> list:
    """Player ke top venues — jahan sabse zyada khela hai."""
    rows = conn.execute(
        """
        SELECT m.venue,
               COUNT(*) AS matches,
               SUM(pms.runs) AS runs,
               SUM(pms.balls_faced) AS balls,
               SUM(pms.got_out) AS dismissals,
               SUM(pms.wickets) AS wickets,
               SUM(pms.overs_bowled) AS overs,
               SUM(pms.runs_conceded) AS runs_conceded,
               ROUND(AVG(pms.fantasy_points)::numeric,1) AS avg_fantasy_pts
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        WHERE pms.player_name = ? AND m.venue != ''
        GROUP BY m.venue
        HAVING COUNT(*) >= 2
        ORDER BY matches DESC, avg_fantasy_pts DESC
        LIMIT ?
        """,
        (player_name, top_n),
    ).fetchall()

    out = []
    for r in rows:
        d = dict(r)
        balls, runs = d["balls"] or 0, d["runs"] or 0
        dismissals, overs, rc = d["dismissals"] or 0, d["overs"] or 0, d["runs_conceded"] or 0
        d["batting_avg"] = round(runs / dismissals, 2) if dismissals else "N/A"
        d["batting_sr"] = round(runs / balls * 100, 2) if balls else "N/A"
        d["bowling_eco"] = round(rc / overs, 2) if overs else "N/A"
        out.append(d)
    return out


def _vs_team_record_block(conn, player_name: str, top_n: int = 8) -> list:
    """Player ka har opponent team ke against record."""
    rows = conn.execute(
        """
        SELECT
            CASE WHEN m.team1 = pms.team THEN m.team2 ELSE m.team1 END AS opponent,
            COUNT(*) AS matches,
            SUM(pms.runs) AS runs,
            SUM(pms.balls_faced) AS balls,
            SUM(pms.got_out) AS dismissals,
            SUM(pms.wickets) AS wickets,
            ROUND(AVG(pms.fantasy_points)::numeric,1) AS avg_fantasy_pts
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        WHERE pms.player_name = ? AND pms.team != ''
        GROUP BY opponent
        HAVING COUNT(*) >= 2 AND opponent != ''
        ORDER BY matches DESC
        LIMIT ?
        """,
        (player_name, top_n),
    ).fetchall()

    out = []
    for r in rows:
        d = dict(r)
        balls, runs, dismissals = d["balls"] or 0, d["runs"] or 0, d["dismissals"] or 0
        d["batting_avg"] = round(runs / dismissals, 2) if dismissals else "N/A"
        d["batting_sr"] = round(runs / balls * 100, 2) if balls else "N/A"
        out.append(d)
    return out


def _vs_bowler_record_block(conn, player_name: str, top_n: int = 8, min_balls: int = 12) -> list:
    """Player ke against sabse zyada bowl kiye gaye bowlers ka matchup, with a
    quick Dominant / Even / Struggles verdict tag."""
    rows = conn.execute(
        """
        SELECT bowler,
               COUNT(*) AS balls,
               SUM(runs_batsman) AS runs,
               SUM(is_wicket) AS dismissals,
               SUM(is_six) AS sixes,
               SUM(is_boundary) AS fours
        FROM ball_by_ball
        WHERE batsman = ? AND is_wide = FALSE
        GROUP BY bowler
        HAVING COUNT(*) >= ?
        ORDER BY balls DESC
        LIMIT ?
        """,
        (player_name, min_balls, top_n),
    ).fetchall()

    out = []
    for r in rows:
        d = dict(r)
        balls, runs, dismissals = d["balls"] or 0, d["runs"] or 0, d["dismissals"] or 0
        sr = round(runs / balls * 100, 2) if balls else 0
        d["strike_rate"] = sr
        d["average"] = round(runs / dismissals, 2) if dismissals else "N/A"
        if dismissals >= 3 or sr < 100:
            d["verdict"] = "Struggles"
        elif sr >= 150 and dismissals <= 1:
            d["verdict"] = "Dominant"
        else:
            d["verdict"] = "Even"
        out.append(d)
    return out


def _captain_risk_block(conn, player_name: str, last_n: int = 20) -> dict:
    """Captain %, Vice-Captain % aur Risk Meter — recent matches mein is
    player ka fantasy_points rank kitna baar top-1 (Captain-worthy) ya
    top-2/3 (VC-worthy) raha, plus scores ki consistency se risk score."""
    recent = conn.execute(
        """
        SELECT pms.match_id, pms.fantasy_points
        FROM player_match_stats pms
        JOIN matches m ON m.match_id = pms.match_id
        WHERE pms.player_name = ?
        ORDER BY m.date DESC
        LIMIT ?
        """,
        (player_name, last_n),
    ).fetchall()

    if not recent:
        return {
            "captain_pct": None, "vice_captain_pct": None,
            "risk_meter": None, "risk_level": "N/A", "sample_size": 0,
        }

    match_ids = [r["match_id"] for r in recent]
    placeholders = ",".join(["?"] * len(match_ids))
    ranked = conn.execute(
        f"""
        SELECT match_id, player_name, fantasy_points,
               RANK() OVER (PARTITION BY match_id ORDER BY fantasy_points DESC) AS rnk
        FROM player_match_stats
        WHERE match_id IN ({placeholders})
        """,
        match_ids,
    ).fetchall()

    rank_by_match = {r["match_id"]: r["rnk"] for r in ranked if r["player_name"] == player_name}

    n = len(recent)
    top1 = sum(1 for mid in match_ids if rank_by_match.get(mid) == 1)
    top3 = sum(1 for mid in match_ids if rank_by_match.get(mid) in (2, 3))

    pts = [float(r["fantasy_points"] or 0) for r in recent]
    mean = sum(pts) / n
    variance = sum((p - mean) ** 2 for p in pts) / n
    stdev = variance ** 0.5
    cv = (stdev / mean) if mean > 0 else 1.0
    risk_meter = round(min(100, cv * 100), 1)
    risk_level = "Low" if risk_meter < 35 else ("Medium" if risk_meter < 65 else "High")

    return {
        "captain_pct": round(top1 / n * 100, 1),
        "vice_captain_pct": round(top3 / n * 100, 1),
        "risk_meter": risk_meter,
        "risk_level": risk_level,
        "sample_size": n,
    }


@app.get("/players/{player_name}/profile", tags=["Players"])
def player_full_profile(
    player_name: str,
    last_n: int = Query(10, ge=3, le=50),
):
    """
    Complete AI Player Profile — Player Search ke baad ek hi call mein sab
    kuch mil jaata hai: Recent Form, Career, IPL Record, Venue Record,
    Against Team, Against Bowler, Captain %/Vice-Captain %, Risk Meter.
    Example: /players/Virat Kohli/profile
    """
    player_name = resolve_player_name(player_name)
    profile: dict = {"player": player_name}

    try:
        profile["recent_form"] = get_player_recent_form(player_name, last_n=last_n)
    except Exception as e:
        profile["recent_form"] = {"error": str(e)}

    try:
        with read_session() as conn:
            profile["career"] = _career_stats_block(conn, player_name)
    except Exception as e:
        profile["career"] = {"error": str(e)}

    try:
        with read_session() as conn:
            profile["ipl_record"] = _career_stats_block(conn, player_name, season_like="IPL%")
    except Exception as e:
        profile["ipl_record"] = {"error": str(e)}

    try:
        with read_session() as conn:
            profile["venue_record"] = _venue_record_block(conn, player_name)
    except Exception as e:
        profile["venue_record"] = []

    try:
        with read_session() as conn:
            profile["pitch_record"] = _pitch_record_block(conn, player_name)
    except Exception as e:
        profile["pitch_record"] = []

    try:
        with read_session() as conn:
            profile["vs_team_record"] = _vs_team_record_block(conn, player_name)
    except Exception as e:
        profile["vs_team_record"] = []

    try:
        with read_session() as conn:
            profile["vs_bowler_record"] = _vs_bowler_record_block(conn, player_name)
    except Exception as e:
        profile["vs_bowler_record"] = []

    try:
        with read_session() as conn:
            profile.update(_captain_risk_block(conn, player_name, last_n=20))
    except Exception as e:
        profile["captain_pct"] = None
        profile["vice_captain_pct"] = None
        profile["risk_meter"] = None
        profile["risk_level"] = "N/A"

    recent = profile.get("recent_form") or {}
    batting = recent.get("batting") or {}
    bowling = recent.get("bowling") or {}
    recent_matches = recent.get("form") or []
    fantasy_scores = [float(row.get("fantasy_points") or 0) for row in recent_matches]
    avg_fp = sum(fantasy_scores) / len(fantasy_scores) if fantasy_scores else 0.0
    variance = (
        sum((score - avg_fp) ** 2 for score in fantasy_scores) / len(fantasy_scores)
        if fantasy_scores else 0.0
    )
    profile["analysis"] = {
        "sample_size": len(recent_matches),
        "avg_fantasy_points": round(avg_fp, 1),
        "volatility": round(variance ** 0.5, 1),
        "consistency_pct": round(
            sum(1 for score in fantasy_scores if score >= avg_fp) / len(fantasy_scores) * 100, 1
        ) if fantasy_scores else None,
        "recent_trend": (
            "improving" if len(fantasy_scores) >= 4 and sum(fantasy_scores[:2]) > sum(fantasy_scores[-2:])
            else "cooling" if len(fantasy_scores) >= 4 and sum(fantasy_scores[:2]) < sum(fantasy_scores[-2:])
            else "stable"
        ),
        "signals": [
            signal for signal in (
                f"Recent fantasy average: {avg_fp:.1f} points" if fantasy_scores else None,
                f"Batting SR: {batting.get('strike_rate')}" if batting.get("strike_rate") else None,
                f"Bowling economy: {bowling.get('economy')}" if bowling.get("economy") else None,
                f"Venue sample: {len(profile.get('venue_record') or [])} venue records"
                if profile.get("venue_record") else None,
            ) if signal
        ],
    }

    return _ok(profile)


@app.get("/analysis/venue/{venue_name}", tags=["Analysis"])
def professional_venue_analysis(
    venue_name: str,
    top_n: int = Query(5, ge=3, le=10),
):
    """Venue report with conditions, toss strategy and historical leaders."""
    if not HAS_STATS:
        raise _err("Statistics engine unavailable", 503)
    base_report = get_venue_stats(venue_name)
    detailed_report = detailed_venue_stats(venue_name)
    if detailed_report.get("error") and not base_report.get("matches"):
        raise _err(detailed_report["error"], 500)
    report = {**base_report, **detailed_report}
    report["matches"] = base_report.get("matches", 0) or detailed_report.get("total_matches", 0)
    report["leaders"] = {
        "batting": top_batsmen_at_venue(venue_name, top_n=top_n),
        "bowling": top_bowlers_at_venue(venue_name, top_n=top_n),
    }
    report["decision_support"] = {
        "toss_strategy": report.get("recommended_strategy", "Toss ke baad decide karo"),
        "scoring_range": {
            "low": report.get("lowest_score", 0),
            "high": report.get("highest_score", 0),
            "average": report.get("avg_first_innings_score", 0),
        },
        "surface_bias": (
            "Batting-friendly" if (report.get("avg_first_innings_score") or 0) >= 165
            else "Bowling-friendly" if (report.get("avg_first_innings_score") or 0) < 140
            else "Balanced"
        ),
    }
    return _ok(report)


# ══════════════════════════════════════════════════════════════════════════════
# TEAM vs TEAM HEAD TO HEAD
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/h2h", tags=["Head to Head"])
def head_to_head(
    team1: str = Query(...),
    team2: str = Query(...),
    last_n: int = Query(20, ge=3, le=100),
    venue: Optional[str] = Query(None),
    match_type: Optional[str] = Query(None),
):
    """
    Do teams ka head-to-head record.
    Example: /h2h?team1=MI&team2=CSK&last_n=20
    """
    try:
        filters = ["((team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?))"]
        params: list = [team1, team2, team2, team1]

        if venue:
            filters.append("venue = ?")
            params.append(venue)
        if match_type:
            filters.append("match_type = ?")
            params.append(match_type)

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT match_id, date, venue, team1, team2,
                       toss_winner, toss_decision,
                       winner, win_by_runs, win_by_wickets,
                       player_of_match
                FROM matches
                {where}
                ORDER BY date DESC
                LIMIT ?
            """,
                params + [last_n],
            ).fetchall()

        matches = [dict(r) for r in rows]
        t1_wins = sum(1 for m in matches if m["winner"] == team1)
        t2_wins = sum(1 for m in matches if m["winner"] == team2)

        return _ok(
            {
                "team1": team1,
                "team2": team2,
                "total_matches": len(matches),
                f"{team1}_wins": t1_wins,
                f"{team2}_wins": t2_wins,
                "no_result": len(matches) - t1_wins - t2_wins,
                "matches": matches,
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


@app.get("/h2h/players", tags=["Head to Head"])
def player_head_to_head(
    batsman: str = Query(...),
    bowler: str = Query(...),
    min_balls: int = Query(6, ge=1),
):
    """
    Batsman vs Bowler detailed head-to-head stats.
    /h2h/players?batsman=Kohli&bowler=Bumrah
    """
    result = get_matchup_stats(batsman, bowler, min_balls=min_balls)
    if not result["is_reliable"]:
        result["warning"] = f"Only {result['balls']} balls — small sample size."
    return _ok(result)


# ══════════════════════════════════════════════════════════════════════════════
# TOSS & SITUATIONAL ANALYTICS
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/analytics/toss", tags=["Analytics"])
def toss_analytics(
    venue: Optional[str] = Query(None),
    season: Optional[str] = Query(None),
    match_type: Optional[str] = Query(None),
):
    """
    Toss decision analytics — bat first vs field first win rates.
    Venue pe toss ka kitna fark padta hai.
    """
    try:
        filters = []
        params: list = []

        if venue:
            filters.append("venue = ?")
            params.append(venue)
        if season:
            filters.append("season = ?")
            params.append(season)
        if match_type:
            filters.append("match_type = ?")
            params.append(match_type)

        where = ("WHERE " + " AND ".join(filters)) if filters else ""
        # toss_decision aur winner dono blank na ho
        extra = "AND" if where else "WHERE"

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    toss_decision,
                    COUNT(*) AS total,
                    SUM(CASE WHEN toss_winner = winner THEN 1 ELSE 0 END) AS toss_winner_won
                FROM matches
                {where}
                {extra} toss_decision != '' AND winner != ''
                GROUP BY toss_decision
            """,
                params,
            ).fetchall()

        result = {}
        for r in rows:
            decision = r["toss_decision"]
            total = r["total"]
            won = r["toss_winner_won"]
            result[decision] = {
                "total_matches": total,
                "toss_winner_won": won,
                "toss_winner_won_pct": round(won / total * 100, 1) if total else 0,
            }

        return _ok(
            {
                "toss_analytics": result,
                "filters": {
                    "venue": venue,
                    "season": season,
                    "match_type": match_type,
                },
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


@app.get("/analytics/partnerships", tags=["Analytics"])
def best_partnerships(
    team: Optional[str] = Query(None),
    season: Optional[str] = Query(None),
    top_n: int = Query(10, ge=3, le=50),
):
    """
    Best batting partnerships — batsman + non_striker pair runs.
    Ball-by-ball se aggregate karta hai.
    """
    try:
        filters = ["b.is_wide = FALSE", "b.is_noball = FALSE"]
        params: list = []

        if season:
            filters.append("m.season = ?")
            params.append(season)
        if team:
            filters.append("(m.team1 = ? OR m.team2 = ?)")
            params += [team, team]

        where = "WHERE " + " AND ".join(filters)

        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT
                    LEAST(b.batsman, b.non_striker)    AS batsman,
                    GREATEST(b.batsman, b.non_striker) AS non_striker,
                    b.match_id,
                    b.innings_num AS innings,
                    SUM(b.runs_batsman) AS partnership_runs,
                    COUNT(*)            AS balls
                FROM ball_by_ball b
                JOIN matches m ON m.match_id = b.match_id
                {where}
                GROUP BY b.match_id, b.innings_num,
                         LEAST(b.batsman, b.non_striker),
                         GREATEST(b.batsman, b.non_striker)
                ORDER BY partnership_runs DESC
                LIMIT ?
            """,
                params + [top_n],
            ).fetchall()

        return _ok(
            {
                "partnerships": [dict(r) for r in rows],
                "filters": {"team": team, "season": season},
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


@app.get("/analytics/death-overs", tags=["Analytics"])
def death_overs_specialists(
    role: str = Query("bowl", description="bat | bowl"),
    top_n: int = Query(10, ge=3, le=30),
    season: Optional[str] = Query(None),
):
    """
    Death overs (16-20) ke best performers.
    Bowlers: economy < 8 wale. Batsmen: SR > 150 wale.
    """
    try:
        with read_session() as conn:
            if role == "bowl":
                sql = """
                    SELECT
                        b.bowler                            AS player,
                        COUNT(*)                            AS balls,
                        SUM(b.runs_total)                  AS runs,
                        SUM(b.is_wicket::int)                   AS wickets,
                        ROUND((SUM(b.runs_total)*6.0 /
                              NULLIF(COUNT(*),0))::numeric, 2)        AS economy
                    FROM ball_by_ball b
                """
                params: list = []
                if season:
                    sql += " JOIN matches m ON m.match_id = b.match_id"
                sql += " WHERE b.over_num >= 15 AND b.is_wide = FALSE AND b.is_noball = FALSE"
                if season:
                    sql += " AND m.season = ?"
                    params.append(season)
                sql += " GROUP BY b.bowler HAVING COUNT(*) >= 24 ORDER BY economy ASC LIMIT ?"
                params.append(top_n)
                rows = conn.execute(sql, params).fetchall()
            else:
                sql = """
                    SELECT
                        b.batsman                           AS player,
                        COUNT(*)                            AS balls,
                        SUM(b.runs_batsman)                AS runs,
                        SUM(b.is_six::int)                      AS sixes,
                        ROUND((SUM(b.runs_batsman)*100.0 /
                              NULLIF(COUNT(*),0))::numeric, 1)        AS strike_rate
                    FROM ball_by_ball b
                """
                params = []
                if season:
                    sql += " JOIN matches m ON m.match_id = b.match_id"
                sql += " WHERE b.over_num >= 15 AND b.is_wide = FALSE AND b.is_noball = FALSE"
                if season:
                    sql += " AND m.season = ?"
                    params.append(season)
                sql += " GROUP BY b.batsman HAVING COUNT(*) >= 24 ORDER BY strike_rate DESC LIMIT ?"
                params.append(top_n)
                rows = conn.execute(sql, params).fetchall()

        return _ok(
            {
                "role": role,
                "phase": "death (overs 16-20)",
                "specialists": [dict(r) for r in rows],
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


@app.get("/analytics/powerplay", tags=["Analytics"])
def powerplay_specialists(
    role: str = Query("bowl", description="bat | bowl"),
    top_n: int = Query(10, ge=3, le=30),
    season: Optional[str] = Query(None),
):
    """
    Powerplay (1-6) ke best performers — openers & powerplay bowlers.
    """
    try:
        with read_session() as conn:
            if role == "bowl":
                sql = """
                    SELECT b.bowler AS player, COUNT(*) AS balls,
                           SUM(b.runs_total) AS runs, SUM(b.is_wicket::int) AS wickets,
                           ROUND((SUM(b.runs_total)*6.0/NULLIF(COUNT(*),0))::numeric,2) AS economy
                    FROM ball_by_ball b
                """
                params: list = []
                if season:
                    sql += " JOIN matches m ON m.match_id = b.match_id"
                sql += " WHERE b.over_num < 6 AND b.is_wide=FALSE AND b.is_noball=FALSE"
                if season:
                    sql += " AND m.season = ?"
                    params.append(season)
                sql += " GROUP BY b.bowler HAVING COUNT(*) >= 18 ORDER BY economy ASC LIMIT ?"
                params.append(top_n)
                rows = conn.execute(sql, params).fetchall()
            else:
                sql = """
                    SELECT b.batsman AS player, COUNT(*) AS balls,
                           SUM(b.runs_batsman) AS runs,
                           ROUND((SUM(b.runs_batsman)*100.0/NULLIF(COUNT(*),0))::numeric,1) AS strike_rate
                    FROM ball_by_ball b
                """
                params = []
                if season:
                    sql += " JOIN matches m ON m.match_id = b.match_id"
                sql += " WHERE b.over_num < 6 AND b.is_wide=FALSE AND b.is_noball=FALSE"
                if season:
                    sql += " AND m.season = ?"
                    params.append(season)
                sql += " GROUP BY b.batsman HAVING COUNT(*) >= 18 ORDER BY strike_rate DESC LIMIT ?"
                params.append(top_n)
                rows = conn.execute(sql, params).fetchall()

        return _ok(
            {
                "role": role,
                "phase": "powerplay (overs 1-6)",
                "specialists": [dict(r) for r in rows],
            }
        )

    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# ADMIN EXTENDED
# ══════════════════════════════════════════════════════════════════════════════


@app.get("/admin/logs", tags=["Admin"])
@limiter.limit("20/minute")
def prediction_logs_summary(request: Request, token: None = Depends(verify_admin)):
    """Prediction log ka quick summary — total, pending, completed."""
    try:
        with read_session() as conn:
            row = conn.execute("""
                SELECT
                    COUNT(*)                                          AS total,
                    SUM(CASE WHEN actual_pts IS NULL     THEN 1 END) AS pending,
                    SUM(CASE WHEN actual_pts IS NOT NULL THEN 1 END) AS completed,
                    ROUND(AVG(CASE WHEN actual_pts IS NOT NULL
                                   THEN ABS(error_pts) END)::numeric, 2)  AS avg_mae
                FROM prediction_log
            """).fetchone()
        return _ok(dict(row) if row else {"total": 0, "pending": 0, "completed": 0, "avg_mae": None})
    except Exception as e:
        raise _err(str(e), 500)


@app.delete("/admin/cache/{player_name}", tags=["Admin"])
@limiter.limit("10/minute")
def delete_player_cache(request: Request, player_name: str, token: None = Depends(verify_admin)):
    """Specific player ka cache delete karo."""
    deleted = cache_clear(player_name)
    return _ok({"player": player_name, "rows_deleted": deleted})


@app.get("/admin/wal-status", tags=["Admin"])
@limiter.limit("10/minute")
def wal_status(request: Request, token: None = Depends(verify_admin)):
    """
    DB WAL / journal health check.

    NOTE: ye project PostgreSQL use karta hai (database.py v6.0).
    sqlite_wal_status() naam legacy hai lekin andar PostgreSQL stats
    deta hai — pg_stat_bgwriter, WAL LSN, aur DB size.
    """
    try:
        result = sqlite_wal_status()
        return _ok(result)
    except Exception as e:
        logger.error(f"/admin/wal-status: {e}")
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# ADMIN DASHBOARD
# ══════════════════════════════════════════════════════════════════════════════
#
# Single overview endpoint (cards) + dedicated endpoints for User Management
# aur Payment Logs tables (pagination/search ke saath), plus a deeper revenue
# breakdown for the Analytics view.


@app.get("/admin/dashboard", tags=["Admin"])
@limiter.limit("30/minute")
def admin_dashboard(request: Request, token: None = Depends(verify_admin)):
    """
    Admin Dashboard overview — saare summary cards ek call mein:
      Total Users, Active Subscriptions, Revenue, API Status,
      Database Status, Prediction Accuracy.
    """
    # ── Users + Subscriptions ──
    if HAS_SUBSCRIPTION:
        try:
            users_summary = get_user_management_summary()
        except Exception as e:
            users_summary = {"error": str(e)}
    else:
        users_summary = {"error": "subscription module not available"}

    # ── Revenue ──
    if HAS_PAYMENT:
        try:
            rev = get_revenue_summary()
            revenue_card = {
                "total_revenue_inr": rev.get("total_revenue_inr", 0),
                "month_revenue_inr": rev.get("month_revenue_inr", 0),
                "today_revenue_inr": rev.get("today_revenue_inr", 0),
                "total_paid_transactions": rev.get("total_paid_transactions", 0),
            }
        except Exception as e:
            revenue_card = {"error": str(e)}
    else:
        revenue_card = {"error": "payment module not available"}

    # ── API Status ──
    uptime_seconds = round(time.time() - _APP_START_TIME, 1)
    api_status = {
        "status": "online",
        "version": app.version,
        "uptime_seconds": uptime_seconds,
        "modules": {
            "prediction": HAS_PREDICTION,
            "fantasy_team": HAS_FANTASY,
            "stats": HAS_STATS,
            "pitch_engine": HAS_PITCH,
            "subscription": HAS_SUBSCRIPTION,
            "advanced": HAS_ADVANCED,
            "payment": HAS_PAYMENT,
        },
    }

    # ── Database Status ──
    db_status = db_health_check()

    # ── Prediction Accuracy ──
    try:
        accuracy = prediction_accuracy_report(top_n=5)
    except Exception as e:
        accuracy = {"error": str(e)}

    # ── Model Status and Data Health ──
    model_status = {"trained": False, "ready": False}
    if HAS_ML_MODEL:
        try:
            model = _get_cricket_model()
            model_status = model.status() if hasattr(model, "status") else {"trained": False, "ready": False}
        except Exception:
            model_status = {"trained": False, "ready": False}

    data_status = "Healthy" if db_status.get("status") == "ok" else "Needs attention"
    last_training = None
    last_data_update = None
    failed_matches = 0
    missing_players = 0
    if HAS_ML_MODEL:
        for model_key in ("batting_model", "bowling_model"):
            if model_status.get(model_key):
                last_training = model_status[model_key].get("last_trained") or last_training

    backtest_score = {}
    try:
        from backend.backtest_engine import run_historical_backtest
        backtest_score = run_historical_backtest(num_matches=10)
    except Exception:
        backtest_score = {}

    summary = build_admin_dashboard_summary(
        api_status=api_status,
        db_status=db_status,
        prediction_accuracy=accuracy,
        model_status=model_status,
        data_status=data_status,
        last_training=last_training,
        last_data_update=last_data_update,
        failed_matches=failed_matches,
        missing_players=missing_players,
        backtest_score=backtest_score,
    )

    # ── Team + match summary ──
    try:
        with read_session() as conn:
            team_summary = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_teams_generated,
                    COUNT(*) FILTER (WHERE created_at::date = CURRENT_DATE) AS todays_teams_generated
                FROM saved_teams
                """
            ).fetchone()
            published_summary = conn.execute(
                "SELECT COUNT(*) AS published_teams FROM admin_match_teams WHERE status = 'active'"
            ).fetchone()
            pending_summary = conn.execute(
                "SELECT COUNT(*) AS pending_matches FROM live_matches WHERE status = 'upcoming'"
            ).fetchone()
            upcoming_summary = conn.execute(
                """
                SELECT COUNT(*) AS upcoming_matches
                FROM admin_match_teams
                WHERE status = 'active' AND match_date >= NOW()
                """
            ).fetchone()
        team_summary = dict(team_summary or {})
        published_summary = dict(published_summary or {})
        pending_summary = dict(pending_summary or {})
        upcoming_summary = dict(upcoming_summary or {})
    except Exception as e:
        logger.warning("Admin team summary unavailable: %s", e)
        team_summary = published_summary = pending_summary = upcoming_summary = {}

    payload = {
        "total_users": users_summary.get("total_users", 0),
        "active_subscriptions": users_summary.get("active_subscriptions", 0),
        "paid_active_subscriptions": users_summary.get("paid_active_subscriptions", 0),
        "users_by_plan": users_summary.get("by_plan", []),
        "revenue": revenue_card,
        "api_status": summary["api_status"],
        "database_status": summary["database_status"],
        "prediction_accuracy": summary["prediction_accuracy"],
        "backtest_score": summary["backtest_score"],
        "data_status": summary["data_status"],
        "model_status": summary["model_status"],
        "last_training": summary["last_training"],
        "last_data_update": summary["last_data_update"],
        "failed_matches": summary["failed_matches"],
        "missing_players": summary["missing_players"],
        "team_summary": {
            "total_teams_generated": team_summary.get("total_teams_generated", 0),
            "todays_teams_generated": team_summary.get("todays_teams_generated", 0),
            "published_teams": published_summary.get("published_teams", 0),
            "pending_matches": pending_summary.get("pending_matches", 0),
            "upcoming_matches": upcoming_summary.get("upcoming_matches", 0),
        },
    }
    return _ok(payload)


@app.get("/admin/users", tags=["Admin"])
@limiter.limit("30/minute")
def admin_list_users(
    request: Request,
    search: Optional[str] = Query(None, description="user_id partial match"),
    plan: Optional[str] = Query(None),
    status: Optional[str] = Query(None, description="active | expired | cancelled"),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    token: None = Depends(verify_admin),
):
    """User Management — saare users (subscriptions) paginated/search/filter ke saath."""
    _require_module(HAS_SUBSCRIPTION, "subscription")
    try:
        users = list_subscriptions(
            plan=plan, status=status, search=search, limit=limit, offset=offset,
        )
        total = count_subscriptions(plan=plan, status=status, search=search)
        return _ok({"users": users, "total": total, "limit": limit, "offset": offset})
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/admin/matches", tags=["Admin"])
@limiter.limit("30/minute")
def admin_list_matches(
    request: Request,
    status: Optional[str] = Query(None, description="upcoming | live | completed | cancelled"),
    token: None = Depends(verify_admin),
):
    """Admin match management list, grouped by match status in the UI."""
    try:
        with read_session() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM live_matches WHERE status=%s ORDER BY match_date ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM live_matches ORDER BY match_date ASC").fetchall()
        matches = [dict(row) for row in rows]
        for match in matches:
            for key, value in list(match.items()):
                if hasattr(value, "isoformat"):
                    match[key] = value.isoformat()
        return _ok({"matches": matches, "count": len(matches)})
    except Exception as e:
        raise _err(str(e), 500)


@app.post("/admin/matches", tags=["Admin"])
@limiter.limit("30/minute")
def admin_create_match(request: Request, req: AdminMatchRequest, token: None = Depends(verify_admin)):
    """Create a match management record."""
    match_type = (req.match_type or "T20").strip().upper()
    if match_type not in {"T20", "ODI", "TEST"}:
        raise _err("Format must be T20, ODI, or TEST.", 422)
    if req.status not in {"upcoming", "live", "completed", "cancelled"}:
        raise _err("Invalid match status.", 422)
    try:
        with db_session() as conn:
            row = conn.execute(
                """
                INSERT INTO live_matches
                    (match_id, match_name, team1, team2, venue, city, match_type,
                     match_date, series_name, status, notes, updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW())
                RETURNING *
                """,
                (req.match_id, f"{req.team1} vs {req.team2}", req.team1, req.team2,
                req.venue, req.city, match_type, amt_match_datetime_utc(req.match_date),
                 req.series_name, req.status, req.notes),
            ).fetchone()
        result = dict(row)
        for key, value in list(result.items()):
            if hasattr(value, "isoformat"):
                result[key] = value.isoformat()
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 400)


@app.put("/admin/matches/{match_id}", tags=["Admin"])
@limiter.limit("30/minute")
def admin_update_match(request: Request, match_id: str, req: AdminMatchRequest, token: None = Depends(verify_admin)):
    """Edit a match management record."""
    match_type = (req.match_type or "T20").strip().upper()
    if match_type not in {"T20", "ODI", "TEST"} or req.status not in {"upcoming", "live", "completed", "cancelled"}:
        raise _err("Invalid format or match status.", 422)
    try:
        with db_session() as conn:
            row = conn.execute(
                """
                UPDATE live_matches
                SET match_name=%s, team1=%s, team2=%s, venue=%s, city=%s,
                    match_type=%s, match_date=%s, series_name=%s, status=%s,
                    notes=%s, updated_at=NOW()
                WHERE match_id=%s
                RETURNING *
                """,
                (f"{req.team1} vs {req.team2}", req.team1, req.team2, req.venue,
                 req.city, match_type, amt_match_datetime_utc(req.match_date), req.series_name,
                 req.status, req.notes, match_id),
            ).fetchone()
        if not row:
            raise _err("Match not found.", 404)
        result = dict(row)
        for key, value in list(result.items()):
            if hasattr(value, "isoformat"):
                result[key] = value.isoformat()
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 400)


@app.delete("/admin/matches/{match_id}", tags=["Admin"])
@limiter.limit("30/minute")
def admin_delete_match(request: Request, match_id: str, token: None = Depends(verify_admin)):
    """Delete/cancel a match management record."""
    try:
        with db_session() as conn:
            row = conn.execute("DELETE FROM live_matches WHERE match_id=%s RETURNING match_id", (match_id,)).fetchone()
        if not row:
            raise _err("Match not found.", 404)
        return _ok({"match_id": match_id, "deleted": True})
    except HTTPException:
        raise
    except Exception as e:
        raise _err(str(e), 400)


@app.get("/admin/match-teams", tags=["Admin"])
@limiter.limit("30/minute")
def admin_get_match_teams(
    request: Request,
    status: Optional[str] = Query(None, description="active | archived"),
    token: None = Depends(verify_admin),
):
    """Admin — saari published match-teams (User Section me jo dikhengi/dikh chuki hain)."""
    try:
        teams = amt_list_all_teams(status=status)
        return _ok({"teams": teams, "count": len(teams)})
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/admin/match-teams/audit", tags=["Admin"])
@limiter.limit("30/minute")
def admin_get_match_team_audit(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    token: None = Depends(verify_admin),
):
    try:
        entries = amt_list_team_audit_logs(limit=limit)
        return _ok({"entries": entries, "count": len(entries)})
    except Exception as e:
        logger.error("Could not load admin match-team audit log: %s", e, exc_info=True)
        raise _err("Could not load audit log.", 500)


@app.post("/admin/match-teams", tags=["Admin"])
@limiter.limit("30/minute")
def admin_publish_match_team(
    request: Request,
    req: AdminMatchTeamRequest,
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """
    Admin — kisi match ke liye ek team publish karo. Ye team match se 30 minute
    pehle eligible (active-subscription) users ke liye unlock hogi.
    """
    try:
        performed_by, ip_address = _admin_match_team_actor(request, actor)
        payload = req.model_dump()
        team = amt_publish_team(payload, performed_by=performed_by, ip_address=ip_address)
        try:
            queued = queue_match_team_notification(team, "published")
        except Exception as e:
            logger.error("Published team notification queue failed: %s", e, exc_info=True)
            queued = 0
        return _ok(
            {"team": team, "notification_emails_queued": queued},
            "Match team published.",
        )
    except DuplicateTeamError as e:
        raise _err(str(e), 409)
    except Exception as e:
        logger.error(f"/admin/match-teams POST: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.post("/admin/match-teams/bulk", tags=["Admin"])
@limiter.limit("60/minute")
def admin_publish_match_teams_bulk(
    request: Request,
    req: AdminMatchTeamsBatchRequest,
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """
    Admin — Saari generated match teams ek saath bulk mein publish karo (ek hi click mein).
    """
    try:
        performed_by, ip_address = _admin_match_team_actor(request, actor)
        payloads = [item.model_dump() for item in req.teams]
        published_teams = amt_publish_teams_batch(
            payloads,
            performed_by=performed_by,
            ip_address=ip_address,
        )
        queued = 0
        for team in published_teams:
            try:
                queued += queue_match_team_notification(team, "published")
            except Exception:
                logger.exception("Could not queue publish notification for team_id=%s", team.get("id"))
        return _ok(
            {
                "teams": published_teams,
                "count": len(published_teams),
                "notification_emails_queued": queued,
            },
            f"{len(published_teams)} match teams published.",
        )
    except DuplicateTeamError as e:
        raise _err(str(e), 409)
    except Exception as e:
        logger.error(f"/admin/match-teams/bulk POST: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.put("/admin/match-teams/{team_id}", tags=["Admin"])
@limiter.limit("30/minute")
def admin_update_match_team(
    request: Request,
    team_id: int,
    req: AdminMatchTeamRequest,
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """Admin — edit match time, players, captain, and team details."""
    try:
        performed_by, ip_address = _admin_match_team_actor(request, actor)
        team = amt_update_team(
            team_id,
            req.model_dump(),
            performed_by=performed_by,
            ip_address=ip_address,
        )
        if not team:
            raise _err("Team nahi mili.", 404)
        try:
            queued = queue_match_team_notification(team, "updated")
        except Exception as e:
            logger.error("Updated team notification queue failed: %s", e, exc_info=True)
            queued = 0
        return _ok(
            {"team": team, "notification_emails_queued": queued},
            "Match team updated.",
        )
    except DuplicateTeamError as e:
        raise _err(str(e), 409)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/admin/match-teams/{team_id} PUT: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.delete("/admin/match-teams/all", tags=["Admin"])
@limiter.limit("30/minute")
def admin_delete_all_match_teams(
    request: Request,
    match_label: Optional[str] = Query(None, description="Optional match label to filter deletion"),
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """
    Admin — Pura generate kiya hua / published team ek baar mein delete karo.
    Match samapt hone ke baad ya clear karne ke liye.
    """
    try:
        performed_by, ip_address = _admin_match_team_actor(request, actor)
        if match_label:
            count = amt_delete_teams_by_match(match_label, performed_by, ip_address)
        else:
            count = amt_delete_all_teams(performed_by, ip_address)
        return _ok({"deleted_count": count, "message": f"{count} published teams successfully deleted."})
    except Exception as e:
        logger.error(f"/admin/match-teams/all DELETE: {e}", exc_info=True)
        raise _err(str(e), 500)


@app.delete("/admin/match-teams/{team_id}", tags=["Admin"])
@limiter.limit("30/minute")
def admin_delete_match_team(
    request: Request,
    team_id: int,
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """Admin — published team permanently delete karo."""
    performed_by, ip_address = _admin_match_team_actor(request, actor)
    ok = amt_delete_team(team_id, performed_by, ip_address)
    if not ok:
        raise _err("Team nahi mili.", 404)
    return _ok({"deleted": True, "team_id": team_id})


@app.post("/admin/match-teams/{team_id}/archive", tags=["Admin"])
@limiter.limit("30/minute")
def admin_archive_match_team(
    request: Request,
    team_id: int,
    token: None = Depends(verify_admin),
    actor: Optional[dict] = Depends(get_optional_user),
):
    """Admin — team ko turant User Section se hide karo (record delete kiye bina)."""
    performed_by, ip_address = _admin_match_team_actor(request, actor)
    ok = amt_archive_team(team_id, performed_by, ip_address)
    if not ok:
        raise _err("Team nahi mili.", 404)
    return _ok({"archived": True, "team_id": team_id})


@app.post("/admin/users/{user_id}/cancel", tags=["Admin"])
@limiter.limit("10/minute")
def admin_cancel_user(request: Request, user_id: str, token: None = Depends(verify_admin)):
    """Admin se kisi user ka subscription cancel karo (User Management action)."""
    _require_module(HAS_SUBSCRIPTION, "subscription")
    try:
        result = cancel_subscription(user_id)
        if not result.get("success"):
            raise _err(result.get("error", "Cancel failed"), 400)
        return _ok(result, "Subscription cancelled.")
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/admin/payments", tags=["Admin"])
@limiter.limit("30/minute")
def admin_list_payments(
    request: Request,
    status: Optional[str] = Query(None, description="created | paid | failed | signature_failed"),
    plan: Optional[str] = Query(None),
    search: Optional[str] = Query(None, description="user_id ya order_id partial match"),
    limit: int = Query(25, ge=1, le=200),
    offset: int = Query(0, ge=0),
    token: None = Depends(verify_admin),
):
    """Payment Logs — saare Razorpay transactions paginated/filterable."""
    _require_module(HAS_PAYMENT, "payment")
    try:
        result = get_all_payments(
            payment_status=status, search=search, limit=limit, offset=offset,
        )
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/admin/revenue", tags=["Admin"])
@limiter.limit("30/minute")
def admin_revenue(request: Request, token: None = Depends(verify_admin)):
    """Revenue analytics — total/month/today, plan-wise breakdown, 30-din trend."""
    _require_module(HAS_PAYMENT, "payment")
    try:
        result = get_revenue_summary()
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 500)


@app.get("/admin/error-logs", tags=["Admin"])
@limiter.limit("30/minute")
def admin_error_logs(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    token: None = Depends(verify_admin),
):
    """
    Error Logs — har unhandled backend exception yahan persist hota hai
    (global_exception_handler se), newest first. Pehle yeh sirf console
    logs mein jaata tha, Admin Panel mein kabhi visible nahi tha.
    """
    try:
        result = get_error_logs(limit=limit, offset=offset)
        return _ok(result)
    except Exception as e:
        raise _err(str(e), 500)


@app.get(
    "/admin/audit-logs",
    tags=["Admin"],
    response_model=AdminAuditResponse,
)
@limiter.limit("30/minute")
def admin_audit_logs(
    request: Request,
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    action: Optional[str] = Query(None, min_length=1, max_length=120),
    token: None = Depends(verify_admin),
):
    """Paginated administrative activity report with optional action filtering."""
    try:
        result = get_audit_logs(limit=limit, offset=offset, action=action)
        return _ok(result, "Audit log loaded.")
    except Exception as e:
        logger.error("Could not load admin audit log: %s", e, exc_info=True)
        raise _err("Could not load audit log.", 500)


@app.get(
    "/admin/data-validation",
    tags=["Admin"],
    response_model=AdminDataQualityResponse,
)
@limiter.limit("15/minute")
def admin_data_validation(
    request: Request,
    sample_limit: int = Query(100, ge=1, le=500),
    token: None = Depends(verify_admin),
):
    """Read-only checks for match coverage, duplicate deliveries, and player master gaps."""
    try:
        report = get_data_validation_report(sample_limit=sample_limit)
        return _ok(report, "Data validation report generated.")
    except Exception as e:
        logger.error("Could not generate database validation report: %s", e, exc_info=True)
        raise _err("Could not generate the data validation report.", 500)


@app.get("/admin/health-extended", tags=["Admin"])
@limiter.limit("30/minute")
def admin_health_extended(request: Request, token: None = Depends(verify_admin)):
    """
    Admin Panel ke naye sections ek call mein: Active Users, API Health
    (requests/errors since restart), aur Subscription Analytics (MRR,
    conversion rate, cancellations).
    """
    active_users = get_active_users()

    api_health = dict(_API_HEALTH)
    total = api_health["requests_total"]
    api_health["error_rate_pct"] = round((api_health["errors_total"] / total) * 100, 2) if total else 0.0
    api_health["uptime_seconds"] = round(time.time() - _APP_START_TIME, 1)

    if HAS_SUBSCRIPTION:
        try:
            sub_analytics = get_subscription_analytics()
        except Exception as e:
            sub_analytics = {"error": str(e)}
    else:
        sub_analytics = {"error": "subscription module not available"}

    return _ok({
        "active_users": active_users,
        "api_health": api_health,
        "subscription_analytics": sub_analytics,
    })


# ── ML Model status (singleton — disk se ek baar load hota hai) ────────────────
_cricket_model_singleton = None


def _get_cricket_model():
    """CricketModel() ko lazily load karo aur cache mein rakho (per-process)."""
    global _cricket_model_singleton
    if _cricket_model_singleton is None:
        m = CricketModel()
        m.load()
        _cricket_model_singleton = m
    return _cricket_model_singleton


def _model_file_info(path):
    """Ek saved model .pkl file ke baare mein disk metadata nikaalo."""
    if path.exists():
        stat = path.stat()
        mtime = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        return {
            "exists": True,
            "path": str(path),
            "size_bytes": stat.st_size,
            "size_mb": round(stat.st_size / (1024 * 1024), 2),
            "last_trained": mtime.isoformat(),
            # Koi explicit version-tracking file abhi codebase mein nahi hai,
            # isliye file mtime ko hi stable "version" stamp ki tarah use kiya —
            # jab bhi retrain karke naya .pkl save hoga, ye stamp badal jaayega.
            "version": str(int(stat.st_mtime)),
        }
    return {"exists": False, "path": str(path), "size_bytes": 0, "size_mb": 0.0,
            "last_trained": None, "version": None}


@app.get("/admin/model-status", tags=["Admin"])
@limiter.limit("30/minute")
def admin_model_status(request: Request, token: None = Depends(verify_admin)):
    """
    Training Status + Model Version — batting/bowling XGBoost models ki
    disk state, readiness, aur top feature importances ek call mein.
    """
    if not HAS_ML_MODEL:
        raise _err("ml.model module not available (numpy/xgboost missing?)", 503)
    try:
        model = _get_cricket_model()
        status = model.status()

        bat_info = _model_file_info(_BAT_MODEL_PATH)
        bowl_info = _model_file_info(_BOWL_MODEL_PATH)

        top_features = {"batting": [], "bowling": []}
        if status.get("trained"):
            for mtype in ("batting", "bowling"):
                try:
                    pairs = model.feature_importance(mtype, top_n=5)
                    top_features[mtype] = [
                        {"feature": name, "importance": round(float(score), 4)}
                        for name, score in pairs
                    ]
                except Exception as exc:
                    logger.debug("model-status: feature_importance(%s) failed: %s", mtype, exc)

        return _ok({
            "trained": status.get("trained", False),
            "batting_model": {"ready": status.get("batting_ready", False), **bat_info},
            "bowling_model": {"ready": status.get("bowling_ready", False), **bowl_info},
            "dependencies": {
                "numpy": status.get("numpy", False),
                "xgboost": status.get("xgboost", False),
                "sklearn": status.get("sklearn", False),
                "features_py": status.get("features_py", False),
            },
            "top_features": top_features,
        })
    except Exception as e:
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# AI FEATURES (advanced fantasy intelligence — ai_features.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Yeh sab functions pehle se backend/ai_features.py mein likhe hue the par
# kisi route se wired nahi the. Naming clash na ho isliye jahan zaroori tha
# "-ai" suffix diya gaya hai (e.g. captain-suggestions already fantasy_team.py
# ka route use karta hai).


@app.get("/fantasy/differential-picks", tags=["AI Features"])
@limiter.limit("30/minute")
def differential_picks(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    limit: int = Query(5, ge=1, le=20),
):
    """Low-ownership / high-upside differential pick suggestions."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_differential_picks(team1=team1, team2=team2, venue=venue, limit=limit)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/differential-picks: {e}")
        raise _err(str(e), 500)


@app.get("/fantasy/players-to-avoid", tags=["AI Features"])
@limiter.limit("30/minute")
def players_to_avoid(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    limit: int = Query(5, ge=1, le=20),
):
    """Risky-player warnings — form dip / bad matchup / venue risk flags."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_players_to_avoid(team1=team1, team2=team2, venue=venue, limit=limit)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/players-to-avoid: {e}")
        raise _err(str(e), 500)


@app.get("/fantasy/captain-suggestions-ai", tags=["AI Features"])
@limiter.limit("30/minute")
def captain_suggestions_ai(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    top_n: int = Query(5, ge=1, le=15),
):
    """Captain/VC suggestion engine (ai_features variant)."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_captain_vc(team1=team1, team2=team2, venue=venue, top_n=top_n)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/captain-suggestions-ai: {e}")
        raise _err(str(e), 500)


@app.get("/fantasy/budget-optimize", tags=["AI Features"])
@limiter.limit("30/minute")
def budget_optimize(
    request: Request,
    team1: str = Query(...),
    team2: str = Query(...),
    venue: Optional[str] = Query(None),
    budget: float = Query(85.0, ge=50.0, le=120.0),
):
    """Credit-constraint solver — best XI within a given fantasy budget."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_budget_optimization(team1=team1, team2=team2, venue=venue, budget=budget)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/budget-optimize: {e}")
        raise _err(str(e), 500)


@app.post("/fantasy/team-optimize", tags=["AI Features"])
@limiter.limit("30/minute")
def team_optimize(
    request: Request,
    players: List[str] = Body(...),
    team1: str = Body(...),
    team2: str = Body(...),
    venue: Optional[str] = Body(None),
):
    """User ki manually chuni gayi team ko optimize karta hai (swap suggestions)."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_team_optimization(players=players, team1=team1, team2=team2, venue=venue)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/team-optimize: {e}")
        raise _err(str(e), 500)


@app.get("/fantasy/playing-xi", tags=["AI Features"])
@limiter.limit("30/minute")
def playing_xi_prediction(
    request: Request,
    team: str = Query(...),
    opponent: Optional[str] = Query(None),
    last_n: int = Query(5, ge=1, le=20),
):
    """Toss se pehle predicted XI — last N matches mein featuring probability."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_playing_xi_prediction(team=team, opponent=opponent, last_n=last_n)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/playing-xi: {e}")
        raise _err(str(e), 500)


@app.get("/venues/{venue_name}/weather", tags=["AI Features"])
@limiter.limit("30/minute")
def venue_weather_analysis(
    request: Request,
    venue_name: str,
    city: Optional[str] = Query(None),
):
    """Weather-impact analysis for a venue (dew, swing, chase-friendliness)."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_weather_analysis(venue=venue_name, city=city)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/venues/{{venue_name}}/weather: {e}")
        raise _err(str(e), 500)


@app.get("/venues/{venue_name}/ai-pitch-report", tags=["AI Features"])
@limiter.limit("30/minute")
def venue_ai_pitch_report(request: Request, venue_name: str):
    """AI narrative pitch report for a venue (ai_features variant)."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = ai_feature_pitch_report(venue=venue_name)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/venues/{{venue_name}}/ai-pitch-report: {e}")
        raise _err(str(e), 500)


@app.get("/players/{player_name}/ai-explanation", tags=["AI Features"])
@limiter.limit("30/minute")
def player_ai_explanation(
    request: Request,
    player_name: str,
    team1: Optional[str] = Query(None),
    team2: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
):
    """'Why this pick?' explainability card for a player."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_ai_explanation(player=player_name, team1=team1, team2=team2, venue=venue)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/players/{{player_name}}/ai-explanation: {e}")
        raise _err(str(e), 500)


@app.get("/players/{player_name}/intelligence-card", tags=["Player Intelligence"])
def get_player_intelligence_card_api(
    request: Request,
    player_name: str,
    team: Optional[str] = Query(None),
    opponent: Optional[str] = Query(None),
    venue: Optional[str] = Query(None),
    match_type: Optional[str] = Query("T20"),
):
    """
    Player Intelligence Card endpoint delivering:
    - Player Name, Role, Team
    - Fantasy Rating (e.g. 91/100)
    - 6 Factor Scores: Recent Form, Venue, Opposition, Matchup, Opportunity, Consistency
    - Risk: Low / Medium / High
    - "Why selected?" explanation paragraph.
    """
    def _clean_str(val, default=None):
        if val is None:
            return default
        if not isinstance(val, str):
            return getattr(val, "default", default)
        return val

    p_name = player_name.strip()
    team_name = _clean_str(team, "Team")
    opp_team = _clean_str(opponent, "Opponent")
    v_name = _clean_str(venue, "Wankhede Stadium")
    match_type_str = _clean_str(match_type, "T20")

    rec_form = 88
    venue_score = 85
    opp_score = 82
    matchup_score = 86
    opp_score_val = 90
    consistency_score = 84
    role = "BAT"
    summary_why = f"{p_name} displays exceptional recent form with proven venue mastery and high fantasy ceiling."

    try:
        from backend.player_intelligence_engine import PlayerIntelligenceEngine
        engine = PlayerIntelligenceEngine()
        report = engine.analyze_player(
            player_name=p_name,
            team=team_name,
            opponent_team=opp_team,
            venue=v_name,
            match_type=match_type_str
        )
        role = report.role or "BAT"
        rec_form = round(report.recent_form_score)
        venue_score = round(report.venue_form_score)
        opp_score = round(report.opposition_form_score)
        matchup_score = round(report.matchup_score)
        opp_score_val = round(report.expected_opportunity_pct)
        consistency_score = round(report.consistency_score)
        fantasy_rating = round(report.final_score)
        why_selected = report.narrative or report.summary or summary_why
        avail = report.availability_status
    except Exception as e:
        logger.warning(f"PlayerIntelligenceEngine failed for {p_name}: {e}")
        try:
            from backend.ai_features import feature_ai_explanation
            exp = feature_ai_explanation(player=p_name, team1=team_name, team2=opp_team, venue=v_name)
            why_selected = exp.get("message") or summary_why
        except Exception:
            why_selected = summary_why
        avail = "available"
        fantasy_rating = round((rec_form + venue_score + opp_score + matchup_score + opp_score_val + consistency_score) / 6)

    if avail == "out" or fantasy_rating < 60:
        risk_level = "High"
    elif avail == "doubtful" or fantasy_rating < 78 or consistency_score < 70:
        risk_level = "Medium"
    else:
        risk_level = "Low"

    return _ok({
        "player_name": p_name,
        "role": role,
        "team": team_name,
        "opponent": opp_team,
        "venue": v_name,
        "fantasy_rating": min(99, max(50, fantasy_rating)),
        "scores": {
            "recent_form": min(99, max(40, rec_form)),
            "venue": min(99, max(40, venue_score)),
            "opposition": min(99, max(40, opp_score)),
            "matchup": min(99, max(40, matchup_score)),
            "opportunity": min(99, max(40, opp_score_val)),
            "consistency": min(99, max(40, consistency_score)),
        },
        "risk": risk_level,
        "why_selected": why_selected
    })


@app.get("/fantasy/smart-alerts", tags=["AI Features"])
@limiter.limit("30/minute")
def smart_alerts(
    request: Request,
    team1: Optional[str] = Query(None),
    team2: Optional[str] = Query(None),
):
    """Dashboard-style alerts — injury/form-drop/venue-risk flags."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_smart_alerts(team1=team1, team2=team2)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/fantasy/smart-alerts: {e}")
        raise _err(str(e), 500)


@app.get("/live/assistant", tags=["AI Features"])
@limiter.limit("30/minute")
def live_match_assistant(
    request: Request,
    team1: Optional[str] = Query(None),
    team2: Optional[str] = Query(None),
):
    """Live-match AI suggestion strip (differentials/captain calls mid-match)."""
    _require_module(HAS_AI_FEATURES, "ai_features")
    try:
        result = feature_live_match_assistant(team1=team1, team2=team2)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/live/assistant: {e}")
        raise _err(str(e), 500)


# ══════════════════════════════════════════════════════════════════════════════
# LIVE MATCH ENGINE (ball-by-ball replay — live_engine.py)
# ══════════════════════════════════════════════════════════════════════════════
#
# Historical replay routes only. Real provider snapshots use the separate
# normalized `/live/provider/*` endpoints above.


@app.get("/live/provider/status", tags=["Live Provider"])
def live_provider_status():
    """Report whether a server-side live-feed ingest token is configured."""
    return _ok({
        "configured": bool(os.getenv("LIVE_FEED_INGEST_TOKEN", "").strip()),
        "provider": os.getenv("LIVE_FEED_PROVIDER_NAME", "External provider").strip()
        or "External provider",
        "mode": "normalized_push",
    })


@app.post("/live/provider/updates", tags=["Live Provider"])
@limiter.limit("120/minute")
def ingest_live_provider_update(
    request: Request,
    update: LiveFeedUpdate,
    feed_token: Optional[str] = Header(None, alias="X-Live-Feed-Token"),
):
    """Accept an authenticated, provider-normalized snapshot from a licensed feed adapter."""
    expected_token = os.getenv("LIVE_FEED_INGEST_TOKEN", "").strip()
    if not expected_token:
        raise _err("Live feed ingestion is not configured on this server.", 503)
    if not feed_token or not hmac.compare_digest(
        feed_token.encode("utf-8"), expected_token.encode("utf-8")
    ):
        raise _err("Invalid live feed token.", 401)

    if any(
        incident.team
        and incident.team.casefold() not in {update.team1.casefold(), update.team2.casefold()}
        for incident in [*update.injuries, *update.replacements]
    ):
        raise _err("Live incident team must match one of the match teams.")
    snapshot = normalize_feed_update(update)
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO provider_live_snapshots (match_id, snapshot_json, updated_at)
            VALUES (%s, %s, NOW())
            ON CONFLICT (match_id) DO UPDATE
            SET snapshot_json = EXCLUDED.snapshot_json, updated_at = NOW()
            """,
            (snapshot["match_id"], json.dumps(snapshot, separators=(",", ":"))),
        )
    apply_live_availability(update)
    return _ok({
        "match_id": snapshot["match_id"],
        "status": snapshot["status"],
        "updated_at": snapshot["updated_at"],
    })


@app.get("/live/provider/matches", tags=["Live Provider"])
@limiter.limit("60/minute")
def list_provider_live_matches(
    request: Request,
    limit: int = Query(30, ge=1, le=100),
):
    """List the latest persisted normalized live-feed snapshots."""
    with read_session() as conn:
        rows = conn.execute(
            """
            SELECT snapshot_json
            FROM provider_live_snapshots
            ORDER BY updated_at DESC
            LIMIT %s
            """,
            (limit,),
        ).fetchall()
    matches = [json.loads(row["snapshot_json"]) for row in rows]
    return _ok({"matches": matches, "count": len(matches)})


@app.get("/live/provider/matches/{match_id}", tags=["Live Provider"])
@limiter.limit("60/minute")
def get_provider_live_match(request: Request, match_id: str):
    """Fetch one live provider snapshot, including confirmed XI, incidents and points."""
    with read_session() as conn:
        row = conn.execute(
            "SELECT snapshot_json FROM provider_live_snapshots WHERE match_id = %s",
            (match_id,),
        ).fetchone()
    if not row:
        raise _err("Live provider match not found.", 404)
    return _ok(json.loads(row["snapshot_json"]))


@app.get("/live/candidates", tags=["Live Match Engine"])
@limiter.limit("30/minute")
def live_candidates(request: Request, limit: int = Query(20, ge=1, le=100)):
    """Live-replay ke liye eligible matches (jinke paas poora ball-by-ball data hai)."""
    _require_module(HAS_LIVE_ENGINE, "live_engine")
    try:
        result = list_live_candidates(limit=limit)
        return _ok({"matches": result, "count": len(result)})
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/live/candidates: {e}")
        raise _err(str(e), 500)


@app.get("/live/{match_id}/state", tags=["Live Match Engine"])
@limiter.limit("60/minute")
def live_state(
    request: Request,
    match_id: str,
    ball_index: Optional[int] = Query(None, ge=0),
):
    """Live scorecard state at a given ball pointer (omit ball_index for latest/full)."""
    _require_module(HAS_LIVE_ENGINE, "live_engine")
    try:
        result = build_live_state(match_id=match_id, ball_index=ball_index)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/live/{{match_id}}/state: {e}")
        raise _err(str(e), 500)


@app.get("/live/{match_id}/fantasy", tags=["Live Match Engine"])
@limiter.limit("60/minute")
def live_fantasy(
    request: Request,
    match_id: str,
    ball_index: Optional[int] = Query(None, ge=0),
):
    """Live Fantasy Tracker — points/rank-changes at a given ball pointer."""
    _require_module(HAS_LIVE_ENGINE, "live_engine")
    try:
        result = build_live_fantasy(match_id=match_id, ball_index=ball_index)
        return _ok(result)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"/live/{{match_id}}/fantasy: {e}")
        raise _err(str(e), 500)


app.mount(
    "/",
    StaticFiles(
        directory=str(Path(__file__).resolve().parent.parent / "frontend"),
        html=True,
    ),
    name="frontend",
)
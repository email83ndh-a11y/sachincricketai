"""
config.py — Central Configuration & Constants
Cricket AI Project

Saare magic numbers aur constants ek jagah.
Prediction engine, fantasy team, aur API sab yahan se import karo.
"""

import logging
import os
from typing import Dict
from dotenv import load_dotenv

load_dotenv()

# ─────────────────────────────────────────────────────────────────────────────
# SERVER
# ─────────────────────────────────────────────────────────────────────────────

PORT = int(os.getenv("PORT", 8000))
WORKERS = int(os.getenv("WORKERS", 4))
ENV = os.getenv("ENV", "development").strip().lower()
IS_PRODUCTION = ENV == "production"

# ─────────────────────────────────────────────────────────────────────────────
# CORS — allowed origins
# ─────────────────────────────────────────────────────────────────────────────

# .env mein ALLOWED_ORIGINS=http://localhost:5500,https://yourdomain.com set karo
# NOTE: 5500 add kiya hai kyunki frontend usually VS Code "Live Server" (port 5500) se
# serve hota hai. Pehle yeh missing tha isliye saari fetch() calls browser mein CORS
# se silently block ho rahi thi aur frontend "API offline" dikhata tha — even though
# backend actually chal raha tha.
_raw_origins = os.getenv(
    "ALLOWED_ORIGINS",
    "http://localhost:5500,http://127.0.0.1:5500,"
    "http://localhost:8501,http://127.0.0.1:8501,"
    "http://localhost:3000,http://127.0.0.1:3000,"
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:8080,http://127.0.0.1:8080,"
    "http://localhost:8001,http://127.0.0.1:8001,http://[::1]:3000",
)
ALLOWED_ORIGINS: list[str] = [o.strip() for o in _raw_origins.split(",") if o.strip()]

# ─────────────────────────────────────────────────────────────────────────────
# RATE LIMITING
# ─────────────────────────────────────────────────────────────────────────────

RATE_LIMIT_CALLS = int(os.getenv("RATE_LIMIT_CALLS", 100))
RATE_LIMIT_WINDOW = int(os.getenv("RATE_LIMIT_WINDOW", 60))  # seconds

# Per-endpoint limits
RATE_PREDICT = f"{RATE_LIMIT_CALLS}/minute"
RATE_FANTASY = "30/minute"
RATE_ADMIN = "10/minute"

# ─────────────────────────────────────────────────────────────────────────────
# ADMIN AUTH
# ─────────────────────────────────────────────────────────────────────────────

ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()  # empty = disabled outside production
if ADMIN_TOKEN == "your_strong_random_token_here":
    ADMIN_TOKEN = ""
if IS_PRODUCTION and not ADMIN_TOKEN:
    # Production mein ADMIN_TOKEN empty hone ka matlab hai verify_admin() ka check
    # bypass ho jaata hai (dekho api.py verify_admin) — saare /admin/* routes khul jaate
    # hain. Isliye production mein isse mandatory bana diya.
    raise RuntimeError(
        "ADMIN_TOKEN is not set in the environment. In production this would "
        "leave all /admin/* routes unprotected. Set ADMIN_TOKEN in your .env "
        "(e.g. `openssl rand -hex 32`) and restart."
    )
if IS_PRODUCTION and len(ADMIN_TOKEN) < 32:
    raise RuntimeError(
        "ADMIN_TOKEN must be at least 32 characters in production. "
        "Generate one with `openssl rand -hex 32` and restart."
    )

# ─────────────────────────────────────────────────────────────────────────────
# JWT AUTH (Login / Signup)
# ─────────────────────────────────────────────────────────────────────────────

JWT_SECRET = os.getenv("JWT_SECRET", "").strip()  # .env mein PRODUCTION ke liye zaroor set karo!
_INSECURE_JWT_DEFAULT = "dev-insecure-secret-change-me"
if JWT_SECRET in {"generate_a_long_random_secret_here", "your_secret_key_here"}:
    JWT_SECRET = ""
if not JWT_SECRET:
    if IS_PRODUCTION:
        # Production mein insecure default silently use karna bahut risky hai —
        # isse koi bhi attacker apna khud ka valid JWT bana sakta hai. Hard-fail karo.
        raise RuntimeError(
            "JWT_SECRET is not set in the environment. Refusing to start in "
            "production with an insecure default. Set JWT_SECRET in your .env "
            "(e.g. `openssl rand -hex 32`) and restart."
        )
    # Dev-only fallback — production mein .env me JWT_SECRET zaroor set karo
    JWT_SECRET = _INSECURE_JWT_DEFAULT
elif JWT_SECRET == _INSECURE_JWT_DEFAULT and IS_PRODUCTION:
    # Kisi ne .env mein literally yehi default value copy-paste kar di ho, tab bhi block karo
    raise RuntimeError(
        "JWT_SECRET is still set to the insecure default value in production. "
        "Generate a real secret (e.g. `openssl rand -hex 32`) and update .env."
    )
elif IS_PRODUCTION and len(JWT_SECRET) < 32:
    raise RuntimeError(
        "JWT_SECRET must be at least 32 characters in production. "
        "Generate one with `openssl rand -hex 32` and restart."
    )
JWT_ALGORITHM = "HS256"
# Instagram-style split: short-lived access token (agar chori bhi ho jaaye,
# jaldi expire ho jaata hai) + long-lived refresh token jo ek "session"
# (device) se bandha hota hai aur DB mein rotate/revoke ho sakta hai.
JWT_ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("JWT_ACCESS_TOKEN_EXPIRE_MINUTES", 30))  # 30 min
JWT_REFRESH_TOKEN_EXPIRE_DAYS = int(os.getenv("JWT_REFRESH_TOKEN_EXPIRE_DAYS", 30))  # 30 din
TWO_FA_TOKEN_EXPIRE_MINUTES = int(os.getenv("TWO_FA_TOKEN_EXPIRE_MINUTES", 10))  # 2FA-pending token
BCRYPT_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", 12))

# ─────────────────────────────────────────────────────────────────────────────
# LOGIN SECURITY — rate limiting / account lockout (brute-force protection)
# ─────────────────────────────────────────────────────────────────────────────
# Instagram-style: kuch galat attempts ke baad thodi der ke liye login block
# ho jaata hai — password guess karna bahut slow/expensive ho jaata hai.
LOGIN_MAX_ATTEMPTS = int(os.getenv("LOGIN_MAX_ATTEMPTS", 5))
LOGIN_LOCKOUT_MINUTES = int(os.getenv("LOGIN_LOCKOUT_MINUTES", 15))
LOGIN_ATTEMPT_WINDOW_MINUTES = int(os.getenv("LOGIN_ATTEMPT_WINDOW_MINUTES", 15))

# ─────────────────────────────────────────────────────────────────────────────
# TWO-FACTOR AUTHENTICATION (TOTP — Google Authenticator / Authy compatible)
# ─────────────────────────────────────────────────────────────────────────────
TOTP_ISSUER = os.getenv("TOTP_ISSUER", "CricketAI")

# ─────────────────────────────────────────────────────────────────────────────
# GOOGLE LOGIN — "Sign in with Google" (Google Identity Services)
# ─────────────────────────────────────────────────────────────────────────────
# .env mein GOOGLE_CLIENT_ID=xxxx.apps.googleusercontent.com set karo.
# https://console.cloud.google.com/apis/credentials se OAuth 2.0 Client ID
# (type "Web application") banao — authorized origin mein apna frontend URL
# add karna hoga (e.g. http://localhost:5500).
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
if IS_PRODUCTION and not GOOGLE_CLIENT_ID:
    logging.getLogger("config").warning(
        "GOOGLE_CLIENT_ID is not set — /auth/google will reject all requests. "
        "Set it in .env if you want Google Login enabled."
    )

# ─────────────────────────────────────────────────────────────────────────────
# DATABASE CONNECTION POOL
# ─────────────────────────────────────────────────────────────────────────────

DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", 2))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", 20))

# ─────────────────────────────────────────────────────────────────────────────
# OTP LOGIN — Email-based (Dream11-style mobile/email OTP login)
# ─────────────────────────────────────────────────────────────────────────────

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", 587))
SMTP_USER = os.getenv("SMTP_USER", "")          # tumhara gmail/SMTP email
SMTP_PASS = os.getenv("SMTP_PASS", "")          # gmail app-password (16 char), normal password nahi
SMTP_FROM = os.getenv("SMTP_FROM") or SMTP_USER  # "From" header me jo email dikhega
OTP_EXPIRE_MINUTES = int(os.getenv("OTP_EXPIRE_MINUTES", 10))
OTP_LENGTH = int(os.getenv("OTP_LENGTH", 6))
OTP_MAX_ATTEMPTS = int(os.getenv("OTP_MAX_ATTEMPTS", 5))
OTP_RESEND_COOLDOWN_SECONDS = int(os.getenv("OTP_RESEND_COOLDOWN_SECONDS", 30))

# ─────────────────────────────────────────────────────────────────────────────
# LEGAL / SUPPORT CONTACT
# ─────────────────────────────────────────────────────────────────────────────

COMPANY_NAME = os.getenv("COMPANY_NAME", "").strip()
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "").strip()
PUBLIC_APP_URL = os.getenv("PUBLIC_APP_URL", "http://localhost:5500").strip().rstrip("/")

# ─────────────────────────────────────────────────────────────────────────────
# PREDICTION ENGINE — weights & thresholds
# ─────────────────────────────────────────────────────────────────────────────

# ML vs rule-based hybrid weight
ML_WEIGHT = float(os.getenv("ML_WEIGHT", 0.55))
RULE_WEIGHT = 1.0 - ML_WEIGHT

# Minimum matches required for a reliable prediction
MIN_MATCHES_FOR_PREDICTION = 5
MIN_MATCHES_RELIABLE = 10

# Confidence thresholds
CONFIDENCE_HIGH = 75.0    # % — strong prediction
CONFIDENCE_MID = 50.0     # % — medium prediction
CONFIDENCE_LOW = 25.0     # % — weak prediction

# Score bonuses
BATTING_BONUS_AVG_THRESHOLD = 50.0    # avg >= 50 → bonus
BATTING_BONUS_SR_THRESHOLD = 150.0    # SR >= 150 → bonus
CONSISTENCY_BONUS_WEIGHT = 0.35

# ─────────────────────────────────────────────────────────────────────────────
# PITCH MULTIPLIERS — batting vs bowling advantage
# ─────────────────────────────────────────────────────────────────────────────

PITCH_MULTIPLIERS = {
    "BATTING": {"BAT": 1.30, "WK": 1.20, "AR": 1.10, "BOWL": 0.80},
    "BOWLING": {"BAT": 0.80, "WK": 0.85, "AR": 0.95, "BOWL": 1.30},
    "SPIN":    {"BAT": 0.90, "WK": 0.95, "AR": 1.05, "BOWL": 1.25},
    "PACE":    {"BAT": 0.90, "WK": 0.90, "AR": 1.05, "BOWL": 1.25},
    "NEUTRAL": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
}

WEATHER_MULTIPLIERS = {
    "OVERCAST": {"BAT": 0.90, "WK": 0.95, "AR": 1.00, "BOWL": 1.20},
    "DRY":      {"BAT": 1.10, "WK": 1.05, "AR": 1.00, "BOWL": 0.95},
    "HUMID":    {"BAT": 0.95, "WK": 1.00, "AR": 1.00, "BOWL": 1.10},
    "NORMAL":   {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
}

# ─────────────────────────────────────────────────────────────────────────────
# DREAM11 SCORING RULES
# ─────────────────────────────────────────────────────────────────────────────

D11_BATTING = {
    "run":          0.5,
    "four_bonus":   1.0,
    "six_bonus":    2.0,
    "half_century": 8.0,
    "century":      16.0,
    "duck":         -2.0,
    "sr_above_150": 4.0,
    "sr_above_170": 6.0,
    "sr_below_50":  -6.0,
    "sr_below_60":  -4.0,
    "sr_below_70":  -2.0,
}

# ODI strike-rate bands are lower than T20 (Dream11 uses different SR bonus/
# penalty thresholds per format — a 90 SR ODI knock is good, a 90 SR T20
# knock is a liability). Minimum-balls qualifier is also higher (20 vs 10).
D11_BATTING_ODI = {
    **D11_BATTING,
    "sr_above_150": 6.0,
    "sr_above_170": 0.0,   # not a distinct ODI band
    "sr_below_50":  -3.0,
    "sr_below_60":  -3.0,
    "sr_below_70":  0.0,   # 70 SR is unremarkable in ODIs, not penalised
}

# Test cricket has no Dream11 strike-rate bonus/penalty at all — survival
# and milestones matter, not tempo.
D11_BATTING_TEST = {
    **D11_BATTING,
    "sr_above_150": 0.0,
    "sr_above_170": 0.0,
    "sr_below_50":  0.0,
    "sr_below_60":  0.0,
    "sr_below_70":  0.0,
}

D11_BOWLING = {
    "wicket":         25.0,
    "lbw_bowled":      8.0,
    "three_wickets":   4.0,
    "four_wickets":    8.0,
    "five_wickets":   16.0,
    "maiden":          4.0,
    "er_below_5":      6.0,
    "er_below_6":      4.0,
    "er_above_9":     -4.0,
    "er_above_10":    -6.0,
    "er_above_11":    -8.0,
    "dot_ball":        0.5,
}

# ODI economy bands run ~1.5-2 higher than T20 (10 overs vs 4, more setup
# overs). Applying T20 bands here would falsely flag most ODI bowlers as
# "expensive".
D11_BOWLING_ODI = {
    **D11_BOWLING,
    "er_below_5":   6.0,
    "er_below_6":   4.0,
    "er_above_9":   0.0,   # unremarkable in ODIs
    "er_above_10": -4.0,
    "er_above_11": -6.0,
}

# Test bowling is scored on overall match figures, not per-over economy —
# no economy bonus/penalty bands apply.
D11_BOWLING_TEST = {
    **D11_BOWLING,
    "er_below_5":  0.0,
    "er_below_6":  0.0,
    "er_above_9":  0.0,
    "er_above_10": 0.0,
    "er_above_11": 0.0,
}

# Minimum balls-faced / overs-bowled before SR/economy bonuses apply,
# per format (T20 rewards/punishes tempo fast; ODI and Test need a longer
# sample before penalising or rewarding strike rate).
SR_QUALIFY_BALLS = {"T20": 10, "IT20": 10, "ODI": 20, "ODM": 20, "TEST": 0, "MDM": 0}
ECON_QUALIFY_OVERS = {"T20": 2, "IT20": 2, "ODI": 5, "ODM": 5, "TEST": 0, "MDM": 0}


def batting_rules_for_format(match_type: str) -> Dict[str, float]:
    """Return the correct D11 batting rule dict for a Cricsheet match_type."""
    mt = (match_type or "T20").upper()
    if mt in ("ODI", "ODM"):
        return D11_BATTING_ODI
    if mt in ("TEST", "MDM"):
        return D11_BATTING_TEST
    return D11_BATTING


def bowling_rules_for_format(match_type: str) -> Dict[str, float]:
    """Return the correct D11 bowling rule dict for a Cricsheet match_type."""
    mt = (match_type or "T20").upper()
    if mt in ("ODI", "ODM"):
        return D11_BOWLING_ODI
    if mt in ("TEST", "MDM"):
        return D11_BOWLING_TEST
    return D11_BOWLING

D11_FIELDING = {
    "catch":       8.0,
    "stump":      12.0,
    "run_out_direct": 12.0,
    "run_out_throw":   6.0,
}

# ─────────────────────────────────────────────────────────────────────────────
# FANTASY TEAM SELECTION
# ─────────────────────────────────────────────────────────────────────────────

TEAM_SIZE = 11
MAX_FROM_ONE_TEAM = 7
MIN_PLAYERS_PER_ROLE = {"BAT": 1, "BOWL": 3, "AR": 2, "WK": 1}
MAX_PLAYERS_PER_ROLE = {"BAT": 5, "BOWL": 5, "AR": 5, "WK": 2}
BUDGET_LIMIT = 100.0       # Dream11 credits
CAPTAIN_MULTIPLIER = 2.0
VICE_CAPTAIN_MULTIPLIER = 1.5

# Differential pick threshold — <50 ownership = differential
DIFFERENTIAL_OWNERSHIP_THRESHOLD = 50.0
DIFFERENTIAL_BONUS = 1.15   # 15% pts boost for low-ownership picks

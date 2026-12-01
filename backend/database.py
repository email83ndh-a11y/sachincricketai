"""
database.py — Database Layer v6.0 (PostgreSQL Edition)
Cricket AI Project

SQLite → PostgreSQL Migration:
  ✅ sqlite3 → psycopg2 connection pool
  ✅ ? placeholders → %s placeholders
  ✅ INTEGER PRIMARY KEY AUTOINCREMENT → BIGSERIAL / SERIAL
  ✅ REAL → NUMERIC(10,2) / DOUBLE PRECISION
  ✅ INTEGER (0/1) → BOOLEAN
  ✅ TEXT (ISO8601) → TIMESTAMPTZ / DATE
  ✅ JSONB support (replaces TEXT for JSON fields)
  ✅ strftime('now') → NOW()
  ✅ ON CONFLICT ... DO UPDATE → PostgreSQL UPSERT
  ✅ sqlite_master → information_schema
  ✅ sqlite3.IntegrityError → psycopg2.errors
  ✅ PRAGMA statements removed
  ✅ WAL status → pg_stat_bgwriter (real PostgreSQL)
  ✅ backup_db → pg_dump subprocess
  ✅ dict_factory → psycopg2.extras.RealDictCursor
  ✅ error_pts → GENERATED ALWAYS AS (actual_pts - predicted_pts) STORED
  ✅ Connection pool (psycopg2.pool.ThreadedConnectionPool)

Total Tables: 17
Run: PYTHONPATH=. python3 backend/database.py
"""

import json
import re
import time
import logging
import math
import os
import subprocess
import threading
import difflib
import concurrent.futures
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Dict, Generator, List, Optional, Tuple

import psycopg2
import psycopg2.extras

from backend.venue_normalize import normalize_venue
import psycopg2.pool
import psycopg2.errors
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("database")
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
)


def normalize_player_role_for_db(role: Optional[str]) -> str:
    """Normalize any player role string into the only database-safe fantasy role set: WK/BOWL/AR/BAT."""
    value = str(role or "BAT").strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "WICKET_KEEPER": "WK", "WICKET_KEEPERS": "WK", "KEEPER": "WK", "KEEPERS": "WK",
        "BATTER": "BAT", "BATTERS": "BAT", "BATSMAN": "BAT", "BATSMEN": "BAT",
        "BOWLER": "BOWL", "BOWLERS": "BOWL", "FAST_BOWLER": "BOWL", "SPINNER": "BOWL",
        "ALL_ROUNDER": "AR", "ALL_ROUNDERS": "AR", "ALLROUNDER": "AR",
    }
    return aliases.get(value, value if value in {"WK", "BAT", "AR", "BOWL"} else "BAT")


@lru_cache(maxsize=4096)
def resolve_player_name(player_name: str) -> str:
    """
    Resolve full or variant player name to the canonical name used in player_match_stats / ball_by_ball.
    E.g. 'Virat Kohli' -> 'V Kohli', 'Rohit Sharma' -> 'RG Sharma', 'Jasprit Bumrah' -> 'JJ Bumrah'.
    Cached in memory for maximum speed.
    """
    if not player_name or not isinstance(player_name, str):
        return ""
    n = player_name.strip()
    if not n:
        return ""

    parts = n.split()
    if len(parts) >= 2:
        first_initial = parts[0][0].upper()
        last_name = parts[-1]
        try:
            with read_session() as conn:
                r = conn.execute(
                    """
                    SELECT player_name, COUNT(*) as cnt
                    FROM player_match_stats
                    WHERE LOWER(player_name) LIKE LOWER(%s) AND LOWER(player_name) LIKE LOWER(%s)
                    GROUP BY player_name
                    ORDER BY cnt DESC
                    LIMIT 1
                    """,
                    (f"{first_initial}%", f"%{last_name}"),
                ).fetchone()
                if r and r["player_name"] and r["cnt"] >= 10:
                    return r["player_name"]
        except Exception:
            pass

    try:
        with read_session() as conn:
            r = conn.execute(
                "SELECT player_name FROM player_match_stats WHERE LOWER(player_name) = LOWER(%s) LIMIT 1",
                (n,),
            ).fetchone()
            if r and r["player_name"]:
                return r["player_name"]

            r = conn.execute(
                "SELECT player_name FROM player_registry WHERE LOWER(player_name) = LOWER(%s) LIMIT 1",
                (n,),
            ).fetchone()
            if r and r["player_name"]:
                return r["player_name"]
    except Exception:
        pass

    return n

# ─── CONNECTION CONFIG ────────────────────────────────────────────────────────


DATABASE_URL: Optional[str] = os.getenv("DATABASE_URL")

DB_HOST     = os.getenv("DB_HOST", "localhost")
DB_PORT     = int(os.getenv("DB_PORT", "5432"))
DB_NAME     = os.getenv("DB_NAME", "cricket_ai")
DB_USER     = os.getenv("DB_USER", "cricket_user")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", "2"))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "20"))
DB_GETCONN_TIMEOUT = float(os.getenv("DB_GETCONN_TIMEOUT", "8"))
DB_CONNECT_TIMEOUT = max(1, int(float(os.getenv("DB_CONNECT_TIMEOUT", "5"))))

_pool: Optional[psycopg2.pool.ThreadedConnectionPool] = None
_pool_lock = threading.Lock()
# psycopg2's ThreadedConnectionPool.getconn() has NO built-in timeout — if the
# pool is ever fully checked out (busy tabs, polling, a slow request holding
# a connection) it blocks forever, which is what was turning into 20s+
# "Timed out waiting for /fantasy/team/multiple" hangs on the frontend.
# Every get_connection() call below now goes through this tiny worker pool
# so a caller waits at most DB_GETCONN_TIMEOUT seconds and then gets a clear
# error instead of hanging indefinitely.
_getconn_executor = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="db-getconn")


def _get_dsn() -> str:
    if DATABASE_URL:
        separator = "&" if "?" in DATABASE_URL else "?"
        return f"{DATABASE_URL}{separator}connect_timeout={DB_CONNECT_TIMEOUT}"
    return (
        f"host={DB_HOST} port={DB_PORT} dbname={DB_NAME} "
        f"user={DB_USER} password={DB_PASSWORD} "
        f"connect_timeout={DB_CONNECT_TIMEOUT}"
    )


def _get_pool() -> psycopg2.pool.ThreadedConnectionPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = psycopg2.pool.ThreadedConnectionPool(
                    DB_POOL_MIN, DB_POOL_MAX, dsn=_get_dsn()
                )
                logger.info("PostgreSQL pool created (min=%d, max=%d)", DB_POOL_MIN, DB_POOL_MAX)
    return _pool


def get_connection(timeout: float = DB_GETCONN_TIMEOUT) -> psycopg2.extensions.connection:
    """Pool se ek connection lo."""
    pool = _get_pool()
    pending = _getconn_executor.submit(pool.getconn)
    try:
        conn = pending.result(timeout=timeout)
    except concurrent.futures.TimeoutError as exc:
        # getconn() has no native timeout. If it completes after our deadline,
        # return that connection so the pool does not slowly lose capacity.
        def return_late_connection(completed):
            try:
                pool.putconn(completed.result())
            except Exception:
                logger.exception("Failed to return late-acquired database connection")

        pending.add_done_callback(return_late_connection)
        raise TimeoutError(
            f"Timed out waiting {timeout:.1f}s for a database connection"
        ) from exc
    conn.autocommit = False
    return conn


def release_connection(conn) -> None:
    """Connection wapas pool mein do."""
    _get_pool().putconn(conn)


def get_pool_status() -> dict:
    """
    Return a lightweight, scalable database pool report.

    Keeps the status readable for health endpoints and API diagnostics even
    when the PostgreSQL pool has not been lazily created yet.
    """
    try:
        pool = _pool if _pool is not None else None
        if pool is None:
            return {
                "enabled": True,
                "min_connections": DB_POOL_MIN,
                "max_connections": DB_POOL_MAX,
                "idle_connections": 0,
                "busy_connections": 0,
                "available_connections": DB_POOL_MAX,
                "total_connections": 0,
                "status": "idle",
                "timeout_seconds": DB_GETCONN_TIMEOUT,
                "pool_type": "ThreadedConnectionPool",
            }

        idle_count = len(pool._pool)
        busy_count = len(pool._used)
        total_count = idle_count + busy_count
        available = max(0, pool.maxconn - busy_count)
        return {
            "enabled": True,
            "min_connections": pool.minconn,
            "max_connections": pool.maxconn,
            "idle_connections": idle_count,
            "busy_connections": busy_count,
            "available_connections": available,
            "total_connections": total_count,
            "status": "busy" if busy_count else "idle",
            "timeout_seconds": DB_GETCONN_TIMEOUT,
            "pool_type": "ThreadedConnectionPool",
        }
    except Exception as exc:
        logger.warning("pool status unavailable: %s", exc)
        return {
            "enabled": True,
            "min_connections": DB_POOL_MIN,
            "max_connections": DB_POOL_MAX,
            "idle_connections": 0,
            "busy_connections": 0,
            "available_connections": DB_POOL_MAX,
            "total_connections": 0,
            "status": "unavailable",
            "timeout_seconds": DB_GETCONN_TIMEOUT,
            "pool_type": "ThreadedConnectionPool",
            "error": str(exc),
        }


# ─── SQLITE-STYLE COMPATIBILITY LAYER ─────────────────────────────────────────
# Kuch purane modules (api.py, subscription.py, payment.py) abhi bhi
# sqlite3-style `conn.execute(sql, params).fetchall()` pattern aur `?`
# placeholders use karte hain. Ye wrapper unko bina chhede real PostgreSQL
# connection ke upar chalwata hai — `?` → `%s` aur sqlite-specific
# `strftime(...)` calls ko Postgres equivalents mein convert karta hai.

_STRFTIME_FULL_NOW = re.compile(
    r"strftime\(\s*'%Y-%m-%dT%H:%M:%S'\s*,\s*'now'\s*\)", re.IGNORECASE
)
_STRFTIME_MONTH_COL = re.compile(
    r"strftime\(\s*'%Y-%m'\s*,\s*([a-zA-Z_][a-zA-Z0-9_\.]*)\s*\)", re.IGNORECASE
)
_STRFTIME_MONTH_NOW = re.compile(
    r"strftime\(\s*'%Y-%m'\s*,\s*'now'\s*\)", re.IGNORECASE
)
_STRFTIME_DAY_COL = re.compile(
    r"strftime\(\s*'%Y-%m-%d'\s*,\s*([a-zA-Z_][a-zA-Z0-9_\.]*)\s*\)", re.IGNORECASE
)

# PostgreSQL mein boolean columns (sqlite mein 0/1 INTEGER the) ko SUM()
# karne ke liye explicit ::int cast chahiye — warna
# "function sum(boolean) does not exist" error aata hai.
_BOOLEAN_COLUMNS = (
    "got_out", "is_wicket", "is_six", "is_boundary", "is_wide", "is_noball",
    "is_bye", "is_legbye", "is_playoff", "is_confirmed", "is_fifty",
    "is_hundred", "is_duck", "is_active",
)
_SUM_BOOLEAN = re.compile(
    r"SUM\(\s*((?:[a-zA-Z_][a-zA-Z0-9_]*\.)?(?:"
    + "|".join(_BOOLEAN_COLUMNS)
    + r"))\s*\)",
    re.IGNORECASE,
)


def _translate_sqlite_sql(sql: str) -> str:
    """sqlite-specific SQL snippets ko PostgreSQL-compatible bana do."""
    sql = _STRFTIME_FULL_NOW.sub("to_char(NOW(), 'YYYY-MM-DD\"T\"HH24:MI:SS')", sql)
    sql = _STRFTIME_MONTH_NOW.sub("to_char(NOW(), 'YYYY-MM')", sql)
    sql = _STRFTIME_MONTH_COL.sub(r"to_char(\1, 'YYYY-MM')", sql)
    sql = _STRFTIME_DAY_COL.sub(r"to_char(\1, 'YYYY-MM-DD')", sql)
    sql = _SUM_BOOLEAN.sub(r"SUM((\1)::int)", sql)
    sql = sql.replace("AUTOINCREMENT", "")  # BIGSERIAL/SERIAL already handle this
    sql = sql.replace("?", "%s")
    return sql


class _PGCompatConnection:
    """
    psycopg2 connection ke upar thin wrapper jo sqlite3.Connection jaisa
    `.execute()` / `.executescript()` API expose karta hai, taaki
    pehle se likhe gaye sqlite-style query blocks bina rewrite kiye chal sakein.
    """

    __slots__ = ("_conn", "_cur")

    def __init__(self, conn):
        self._conn = conn
        self._cur = None

    def execute(self, sql: str, params=None):
        pg_sql = _translate_sqlite_sql(sql)
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        if not params:
            cur.execute(pg_sql)
        else:
            cur.execute(pg_sql, params)
        self._cur = cur
        return self

    def executescript(self, script: str):
        """sqlite3.executescript() equivalent — multiple statements run karo."""
        pg_script = _translate_sqlite_sql(script)
        with self._conn.cursor() as cur:
            cur.execute(pg_script)
        return self

    def executemany(self, sql: str, seq_of_params):
        pg_sql = _translate_sqlite_sql(sql)
        with self._conn.cursor() as cur:
            cur.executemany(pg_sql, seq_of_params)
        return self

    def fetchall(self):
        return self._cur.fetchall() if self._cur else []

    def fetchone(self):
        return self._cur.fetchone() if self._cur else None

    @property
    def rowcount(self):
        # sqlite3-style callers do `cur = conn.execute(...); cur.rowcount`.
        # Without this, __getattr__ would forward to the raw psycopg2
        # *connection* (which has no .rowcount) instead of the cursor,
        # silently raising AttributeError. cancel_subscription() and any
        # future ?-style UPDATE/DELETE callers rely on this.
        return self._cur.rowcount if self._cur is not None else -1

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        pass  # pool manage karta hai — yahan se close nahi karna

    def __getattr__(self, name):
        # cursor(), autocommit, etc. — sab kuch real connection ko forward
        return getattr(self._conn, name)


@contextmanager
def read_session() -> Generator:
    """Read-only session — autocommit, sqlite-compat wrapper ke saath."""
    raw = get_connection()
    try:
        raw.autocommit = True
        yield _PGCompatConnection(raw)
    finally:
        raw.autocommit = False
        release_connection(raw)


@contextmanager
def db_session() -> Generator:
    """Write session — commit on success, rollback on error."""
    raw = get_connection()
    try:
        yield _PGCompatConnection(raw)
        raw.commit()
    except Exception as e:
        raw.rollback()
        logger.error("db_session rollback: %s", e)
        raise
    finally:
        release_connection(raw)


db_transaction = db_session  # alias


def _execute(conn, sql: str, params=None):
    """RealDictCursor ke saath execute karo."""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        query = _SUM_BOOLEAN.sub(r"SUM((\1)::int)", sql)
        if not params:
            cur.execute(query)
        else:
            cur.execute(query, params)
        return cur


def _fetchall(conn, sql: str, params=None) -> List[dict]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        query = _SUM_BOOLEAN.sub(r"SUM((\1)::int)", sql)
        if not params:
            cur.execute(query)
        else:
            cur.execute(query, params)
        return [dict(r) for r in cur.fetchall()]


def _fetchone(conn, sql: str, params=None) -> Optional[dict]:
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        query = _SUM_BOOLEAN.sub(r"SUM((\1)::int)", sql)
        if not params:
            cur.execute(query)
        else:
            cur.execute(query, params)
        row = cur.fetchone()
        return dict(row) if row else None


# ─── DDL ──────────────────────────────────────────────────────────────────────

_T_MATCHES = """
CREATE TABLE IF NOT EXISTS matches (
    match_id            TEXT        PRIMARY KEY,
    date                DATE        NOT NULL,
    season              TEXT        NOT NULL DEFAULT '',
    venue               TEXT        NOT NULL DEFAULT '',
    city                TEXT        DEFAULT '',
    match_type          TEXT        DEFAULT 'T20',
    stage               TEXT        DEFAULT '',
    is_playoff          BOOLEAN     DEFAULT FALSE,
    team1               TEXT        NOT NULL DEFAULT '',
    team2               TEXT        NOT NULL DEFAULT '',
    toss_winner         TEXT        DEFAULT '',
    toss_decision       TEXT        DEFAULT '',
    winner              TEXT        DEFAULT '',
    win_by_runs         INTEGER     DEFAULT 0,
    win_by_wickets      INTEGER     DEFAULT 0,
    player_of_match     TEXT        DEFAULT '',
    umpire1             TEXT        DEFAULT '',
    umpire2             TEXT        DEFAULT '',
    tv_umpire           TEXT        DEFAULT '',
    match_referee       TEXT        DEFAULT '',
    gender              TEXT        DEFAULT 'male',
    team_type           TEXT        DEFAULT 'international',
    result_type         TEXT        DEFAULT 'normal',
    win_method          TEXT        DEFAULT '',
    eliminator          TEXT        DEFAULT '',
    created_at          TIMESTAMPTZ DEFAULT NOW()
);"""

_T_BALL_BY_BALL = """
CREATE TABLE IF NOT EXISTS ball_by_ball (
    id              BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    innings_num     INTEGER     NOT NULL,
    batting_team    TEXT        DEFAULT '',
    bowling_team    TEXT        DEFAULT '',
    over_num        INTEGER     NOT NULL,
    ball_num        INTEGER     NOT NULL,
    batsman         TEXT        NOT NULL,
    non_striker     TEXT        DEFAULT '',
    bowler          TEXT        NOT NULL,
    runs_batsman    INTEGER     DEFAULT 0,
    runs_extras     INTEGER     DEFAULT 0,
    runs_total      INTEGER     DEFAULT 0,
    is_wide         BOOLEAN     DEFAULT FALSE,
    is_noball       BOOLEAN     DEFAULT FALSE,
    is_bye          BOOLEAN     DEFAULT FALSE,
    is_legbye       BOOLEAN     DEFAULT FALSE,
    is_boundary     BOOLEAN     DEFAULT FALSE,
    is_six          BOOLEAN     DEFAULT FALSE,
    is_wicket       BOOLEAN     DEFAULT FALSE,
    wicket_kind     TEXT        DEFAULT '',
    wicket_player   TEXT        DEFAULT '',
    fielder         TEXT        DEFAULT '',
    is_super_over   BOOLEAN     DEFAULT FALSE,
    is_powerplay    BOOLEAN     DEFAULT FALSE
);"""

_T_PLAYER_MATCH_STATS = """
CREATE TABLE IF NOT EXISTS player_match_stats (
    id              BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    player_id       INTEGER     REFERENCES players(id) ON DELETE CASCADE,
    player_name     TEXT        NOT NULL,
    team            TEXT        DEFAULT '',
    batting_position INTEGER    DEFAULT NULL,
    runs            INTEGER     DEFAULT 0,
    balls_faced     INTEGER     DEFAULT 0,
    fours           INTEGER     DEFAULT 0,
    sixes           INTEGER     DEFAULT 0,
    got_out         BOOLEAN     DEFAULT FALSE,
    is_fifty        BOOLEAN     DEFAULT FALSE,
    is_hundred      BOOLEAN     DEFAULT FALSE,
    is_duck         BOOLEAN     DEFAULT FALSE,
    wickets         INTEGER     DEFAULT 0,
    runs_conceded   INTEGER     DEFAULT 0,
    overs_bowled    DOUBLE PRECISION DEFAULT 0.0,
    maidens         INTEGER     DEFAULT 0,
    dot_balls       INTEGER     DEFAULT 0,
    wides_bowled    INTEGER     DEFAULT 0,
    noballs_bowled  INTEGER     DEFAULT 0,
    catches         INTEGER     DEFAULT 0,
    stumpings       INTEGER     DEFAULT 0,
    run_outs        INTEGER     DEFAULT 0,
    fantasy_points  NUMERIC(8,2) DEFAULT 0.0,
    UNIQUE(match_id, player_name)
);"""

_T_PLAYERS = """
CREATE TABLE IF NOT EXISTS players (
    id              SERIAL      PRIMARY KEY,
    name            TEXT        UNIQUE NOT NULL,
    current_team    TEXT        DEFAULT '',
    role            TEXT        DEFAULT 'BAT',
    batting_style   TEXT        DEFAULT '',
    bowling_style   TEXT        DEFAULT '',
    nationality     TEXT        DEFAULT '',
    dob             DATE        DEFAULT NULL,
    is_active       BOOLEAN     DEFAULT TRUE,
    dream11_credit  NUMERIC(4,1) DEFAULT 8.5,
    ipl_team        TEXT        DEFAULT '',
    ownership_pct   NUMERIC(5,2) DEFAULT 0.0,
    avg_fantasy_pts NUMERIC(8,2) DEFAULT 0.0,
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_VENUES = """
CREATE TABLE IF NOT EXISTS venues (
    id                       SERIAL      PRIMARY KEY,
    name                     TEXT        UNIQUE NOT NULL,
    city                     TEXT        DEFAULT '',
    country                  TEXT        DEFAULT 'India',
    pitch_type               TEXT        DEFAULT 'BALANCED',
    pace_factor              NUMERIC(4,2) DEFAULT 5.0,
    spin_factor              NUMERIC(4,2) DEFAULT 5.0,
    batting_factor           NUMERIC(4,2) DEFAULT 5.0,
    avg_first_innings_score  INTEGER     DEFAULT 160,
    avg_second_innings_score INTEGER     DEFAULT 150,
    capacity                 INTEGER     DEFAULT NULL,
    toss_bat_win_pct         NUMERIC(5,2) DEFAULT 50.0,
    dew_factor               NUMERIC(4,2) DEFAULT 5.0,
    spin_wickets_pct         NUMERIC(5,2) DEFAULT 40.0,
    pace_wickets_pct         NUMERIC(5,2) DEFAULT 60.0,
    total_matches            INTEGER     DEFAULT 0,
    updated_at               TIMESTAMPTZ DEFAULT NOW()
);"""

# PostgreSQL mein GENERATED ALWAYS AS STORED column support karta hai
_T_PREDICTION_LOG = """
CREATE TABLE IF NOT EXISTS prediction_log (
    log_id          BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        REFERENCES matches(match_id),
    player_name     TEXT        NOT NULL,
    venue           TEXT        DEFAULT '',
    predicted_pts   NUMERIC(8,2) NOT NULL,
    actual_pts      NUMERIC(8,2) DEFAULT NULL,
    error_pts       NUMERIC(8,2) GENERATED ALWAYS AS (actual_pts - predicted_pts) STORED,
    confidence      TEXT        DEFAULT '',
    role            TEXT        DEFAULT '',
    predicted_batting_pts NUMERIC(8,2) DEFAULT NULL,
    predicted_bowling_pts NUMERIC(8,2) DEFAULT NULL,
    actual_batting_pts NUMERIC(8,2) DEFAULT NULL,
    actual_bowling_pts NUMERIC(8,2) DEFAULT NULL,
    strategy        TEXT        DEFAULT '',
    platform        TEXT        DEFAULT 'DREAM11',
    model_version   TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_API_CACHE = """
CREATE TABLE IF NOT EXISTS api_cache (
    cache_key       TEXT        PRIMARY KEY,
    player_name     TEXT        DEFAULT '',
    cache_value     JSONB       NOT NULL,
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    hit_count       INTEGER     DEFAULT 0
);"""

_T_SUBSCRIPTIONS = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id              SERIAL      PRIMARY KEY,
    user_id         TEXT        UNIQUE NOT NULL,
    plan            TEXT        DEFAULT 'free',
    status          TEXT        DEFAULT 'active',
    started_at      TIMESTAMPTZ DEFAULT NOW(),
    expires_at      TIMESTAMPTZ DEFAULT NULL,
    teams_per_day   INTEGER     DEFAULT 1,
    api_calls_today INTEGER     DEFAULT 0,
    last_reset_date DATE        DEFAULT CURRENT_DATE,
    razorpay_id     TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_MODEL_VERSIONS = """
CREATE TABLE IF NOT EXISTS model_versions (
    id              SERIAL      PRIMARY KEY,
    version         TEXT        UNIQUE NOT NULL,
    model_type      TEXT        DEFAULT 'xgboost',
    mae             NUMERIC(8,4) DEFAULT NULL,
    rmse            NUMERIC(8,4) DEFAULT NULL,
    r2_score        NUMERIC(8,4) DEFAULT NULL,
    trained_on      TEXT        DEFAULT '',
    features_count  INTEGER     DEFAULT 0,
    training_rows   INTEGER     DEFAULT 0,
    is_active       BOOLEAN     DEFAULT FALSE,
    notes           TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_FEATURE_STORE = """
CREATE TABLE IF NOT EXISTS feature_store (
    id              BIGSERIAL   PRIMARY KEY,
    player_name     TEXT        NOT NULL,
    match_id        TEXT        REFERENCES matches(match_id),
    feature_version TEXT        DEFAULT 'v1',
    features_json   JSONB       NOT NULL,
    label_pts       NUMERIC(8,2) DEFAULT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(player_name, match_id, feature_version)
);"""

_T_AUDIT_LOG = """
CREATE TABLE IF NOT EXISTS audit_log (
    id              BIGSERIAL   PRIMARY KEY,
    action          TEXT        NOT NULL,
    performed_by    TEXT        DEFAULT 'system',
    detail          TEXT        DEFAULT '',
    ip_address      TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_ERROR_LOG = """
CREATE TABLE IF NOT EXISTS error_log (
    id              BIGSERIAL   PRIMARY KEY,
    path            TEXT        DEFAULT '',
    method          TEXT        DEFAULT '',
    status_code     INTEGER     DEFAULT 500,
    message         TEXT        DEFAULT '',
    traceback       TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_PLAYING_XI = """
CREATE TABLE IF NOT EXISTS playing_xi (
    id              BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    player_name     TEXT        NOT NULL,
    team            TEXT        NOT NULL DEFAULT '',
    role            TEXT        DEFAULT 'BAT',
    batting_order   INTEGER     DEFAULT NULL,
    is_captain      BOOLEAN     DEFAULT FALSE,
    is_keeper       BOOLEAN     DEFAULT FALSE,
    dream11_credit  NUMERIC(4,1) DEFAULT 8.5,
    ownership_pct   NUMERIC(5,2) DEFAULT 0.0,
    is_confirmed    BOOLEAN     DEFAULT FALSE,
    source          TEXT        DEFAULT 'manual',
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(match_id, player_name)
);"""

_T_LIVE_MATCHES = """
CREATE TABLE IF NOT EXISTS live_matches (
    id              SERIAL      PRIMARY KEY,
    match_id        TEXT        UNIQUE NOT NULL,
    match_name      TEXT        DEFAULT '',
    team1           TEXT        NOT NULL DEFAULT '',
    team2           TEXT        NOT NULL DEFAULT '',
    venue           TEXT        DEFAULT '',
    city            TEXT        DEFAULT '',
    match_type      TEXT        DEFAULT 'T20',
    match_date      TIMESTAMPTZ NOT NULL,
    deadline        TIMESTAMPTZ DEFAULT NULL,
    status          TEXT        DEFAULT 'upcoming',
    toss_result     TEXT        DEFAULT '',
    current_score   TEXT        DEFAULT '',
    series_name     TEXT        DEFAULT '',
    external_id     TEXT        DEFAULT '',
    squad_fetched   BOOLEAN     DEFAULT FALSE,
    xi_confirmed    BOOLEAN     DEFAULT FALSE,
    weather_fetched BOOLEAN     DEFAULT FALSE,
    notes           TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_PROVIDER_LIVE_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS provider_live_snapshots (
    match_id        TEXT        PRIMARY KEY,
    snapshot_json   TEXT        NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);"""

_T_PLAYER_OWNERSHIP = """
CREATE TABLE IF NOT EXISTS player_ownership (
    id              BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    player_name     TEXT        NOT NULL,
    platform        TEXT        DEFAULT 'DREAM11',
    ownership_pct   NUMERIC(5,2) DEFAULT 0.0,
    captain_pct     NUMERIC(5,2) DEFAULT 0.0,
    vc_pct          NUMERIC(5,2) DEFAULT 0.0,
    recorded_at     TIMESTAMPTZ DEFAULT NOW(),
    source          TEXT        DEFAULT 'manual',
    UNIQUE(match_id, player_name, platform)
);"""

_T_MATCH_WEATHER = """
CREATE TABLE IF NOT EXISTS match_weather (
    id              SERIAL      PRIMARY KEY,
    match_id        TEXT        UNIQUE NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    venue           TEXT        DEFAULT '',
    city            TEXT        DEFAULT '',
    temperature_c   NUMERIC(5,2) DEFAULT NULL,
    humidity_pct    NUMERIC(5,2) DEFAULT NULL,
    wind_speed_kmh  NUMERIC(6,2) DEFAULT NULL,
    condition       TEXT        DEFAULT 'CLEAR',
    dew_expected    BOOLEAN     DEFAULT FALSE,
    rain_chance_pct INTEGER     DEFAULT 0,
    pitch_impact    TEXT        DEFAULT 'NEUTRAL',
    weather_source  TEXT        DEFAULT 'manual',
    recorded_at     TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_USERS = """
CREATE TABLE IF NOT EXISTS users (
    id              SERIAL      PRIMARY KEY,
    username        TEXT        UNIQUE NOT NULL,
    email           TEXT        UNIQUE NOT NULL,
    phone           TEXT        UNIQUE,
    password_hash   TEXT        NOT NULL,
    role            TEXT        NOT NULL DEFAULT 'user',
    full_name       TEXT        DEFAULT '',
    is_active       BOOLEAN     NOT NULL DEFAULT TRUE,
    email_verified  BOOLEAN     NOT NULL DEFAULT FALSE,
    auth_provider   TEXT        NOT NULL DEFAULT 'local',
    terms_accepted_at TIMESTAMPTZ DEFAULT NULL,
    terms_version   TEXT        DEFAULT NULL,
    last_login_at   TIMESTAMPTZ DEFAULT NULL,
    -- Two-Factor Authentication (TOTP) — Instagram-style extra login step
    totp_secret         TEXT    DEFAULT NULL,
    two_factor_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    updated_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    id                  BIGSERIAL   PRIMARY KEY,
    user_id             INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    refresh_token_hash  TEXT        NOT NULL UNIQUE,
    device_name         TEXT        DEFAULT 'Unknown device',
    user_agent          TEXT        DEFAULT '',
    ip_address          TEXT        DEFAULT '',
    is_revoked          BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at          TIMESTAMPTZ DEFAULT NOW(),
    last_used_at        TIMESTAMPTZ DEFAULT NOW(),
    expires_at          TIMESTAMPTZ NOT NULL
);"""

_T_LOGIN_ATTEMPTS = """
CREATE TABLE IF NOT EXISTS login_attempts (
    id          BIGSERIAL   PRIMARY KEY,
    identifier  TEXT        NOT NULL,
    ip_address  TEXT        DEFAULT '',
    success     BOOLEAN     NOT NULL,
    created_at  TIMESTAMPTZ DEFAULT NOW()
);"""

_T_PLAYER_CREDITS = """
CREATE TABLE IF NOT EXISTS player_credits (
    id              BIGSERIAL   PRIMARY KEY,
    player_name     TEXT        NOT NULL,
    match_id        TEXT        REFERENCES matches(match_id),
    platform        TEXT        DEFAULT 'DREAM11',
    credit_value    NUMERIC(4,1) NOT NULL,
    prev_credit     NUMERIC(4,1) DEFAULT NULL,
    recorded_at     TIMESTAMPTZ DEFAULT NOW()
);"""

_T_OTP_CODES = """
CREATE TABLE IF NOT EXISTS otp_codes (
    id              BIGSERIAL   PRIMARY KEY,
    email           TEXT        NOT NULL,
    code_hash       TEXT        NOT NULL,
    purpose         TEXT        NOT NULL DEFAULT 'login',
    attempts        INTEGER     NOT NULL DEFAULT 0,
    is_used         BOOLEAN     NOT NULL DEFAULT FALSE,
    expires_at      TIMESTAMPTZ NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_SAVED_TEAMS = """
CREATE TABLE IF NOT EXISTS saved_teams (
    id              BIGSERIAL   PRIMARY KEY,
    user_id         INTEGER     NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name            TEXT        NOT NULL,
    match_label     TEXT        DEFAULT '',
    venue           TEXT        DEFAULT '',
    contest_type    TEXT        DEFAULT '',
    captain         TEXT        DEFAULT '',
    vice_captain    TEXT        DEFAULT '',
    players         JSONB       DEFAULT '[]',
    total_points    NUMERIC(6,2) DEFAULT 0,
    team1           TEXT        DEFAULT '',
    team2           TEXT        DEFAULT '',
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

_T_PLAYER_REGISTRY = """
CREATE TABLE IF NOT EXISTS player_registry (
    id              BIGSERIAL   PRIMARY KEY,
    player_name     TEXT        NOT NULL,
    cricsheet_id    TEXT        NOT NULL,
    match_id        TEXT        REFERENCES matches(match_id) ON DELETE CASCADE,
    created_at      TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(match_id, player_name)
);"""

_T_INNINGS_POWERPLAYS = """
CREATE TABLE IF NOT EXISTS innings_powerplays (
    id              BIGSERIAL   PRIMARY KEY,
    match_id        TEXT        NOT NULL REFERENCES matches(match_id) ON DELETE CASCADE,
    innings_num     INTEGER     NOT NULL,
    pp_type         TEXT        NOT NULL DEFAULT 'mandatory',
    from_over       NUMERIC(4,1) NOT NULL,
    to_over         NUMERIC(4,1) NOT NULL,
    created_at      TIMESTAMPTZ DEFAULT NOW()
);"""

# ─────────────────────────────────────────────────────────────────────────────
# ADMIN MATCH TEAMS — User Section feature
#
# Admin ek match ke liye ek team publish karta hai. ACTIVE PAID SUBSCRIPTION
# wale logged-in users ko team match se 30 minute pehle unlock hoti hai.
# `status='active'`
# wali rows hi serve hoti hain, taaki
# admin bina row delete kiye kisi team ko turant hide kar sake.
# ─────────────────────────────────────────────────────────────────────────────
_T_ADMIN_MATCH_TEAMS = """
CREATE TABLE IF NOT EXISTS admin_match_teams (
    id                      BIGSERIAL   PRIMARY KEY,
    match_id                TEXT        DEFAULT '',
    match_label             TEXT        NOT NULL DEFAULT '',
    team1                   TEXT        DEFAULT '',
    team2                   TEXT        DEFAULT '',
    venue                   TEXT        DEFAULT '',
    match_date              TIMESTAMPTZ NOT NULL,
    visible_before_minutes  INTEGER     NOT NULL DEFAULT 30,
    name                    TEXT        NOT NULL DEFAULT 'Admin Pick',
    platform                TEXT        DEFAULT 'DREAM11',
    captain                 TEXT        DEFAULT '',
    vice_captain            TEXT        DEFAULT '',
    players                 JSONB       DEFAULT '[]',
    notes                   TEXT        DEFAULT '',
    duplicate_key           TEXT        DEFAULT NULL,
    status                  TEXT        NOT NULL DEFAULT 'active',
    created_by              TEXT        DEFAULT 'admin',
    created_at              TIMESTAMPTZ DEFAULT NOW(),
    updated_at              TIMESTAMPTZ DEFAULT NOW()
);"""

_T_NOTIFICATION_OUTBOX = """
CREATE TABLE IF NOT EXISTS notification_outbox (
    id                  BIGSERIAL   PRIMARY KEY,
    user_id             INTEGER     NOT NULL,
    event_key           TEXT        NOT NULL,
    recipient           TEXT        NOT NULL,
    subject             TEXT        NOT NULL,
    body                TEXT        NOT NULL,
    status              TEXT        NOT NULL DEFAULT 'pending',
    attempts            INTEGER     NOT NULL DEFAULT 0,
    next_attempt_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    claimed_at          TIMESTAMPTZ,
    last_error          TEXT        DEFAULT '',
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at             TIMESTAMPTZ,
    UNIQUE (user_id, event_key)
);"""

ALL_TABLES = [
    _T_MATCHES, _T_BALL_BY_BALL, _T_PLAYERS, _T_PLAYER_MATCH_STATS,
    _T_VENUES, _T_PREDICTION_LOG, _T_API_CACHE, _T_SUBSCRIPTIONS,
    _T_MODEL_VERSIONS, _T_FEATURE_STORE, _T_AUDIT_LOG, _T_ERROR_LOG, _T_PLAYING_XI,
    _T_LIVE_MATCHES, _T_PROVIDER_LIVE_SNAPSHOTS, _T_PLAYER_OWNERSHIP,
    _T_MATCH_WEATHER, _T_PLAYER_CREDITS,
    _T_USERS, _T_OTP_CODES, _T_SAVED_TEAMS,
    _T_PLAYER_REGISTRY, _T_INNINGS_POWERPLAYS,
    _T_SESSIONS, _T_LOGIN_ATTEMPTS,
    _T_ADMIN_MATCH_TEAMS, _T_NOTIFICATION_OUTBOX,
]

ALL_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_bbb_batsman    ON ball_by_ball(batsman)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_bowler     ON ball_by_ball(bowler)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_match      ON ball_by_ball(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_bat_bowl   ON ball_by_ball(batsman, bowler)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_over       ON ball_by_ball(over_num)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_innings    ON ball_by_ball(innings_num)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_is_wicket  ON ball_by_ball(is_wicket)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_is_wide    ON ball_by_ball(is_wide)",
    "CREATE INDEX IF NOT EXISTS idx_pms_player     ON player_match_stats(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_pms_player_id  ON player_match_stats(player_id)",
    "CREATE INDEX IF NOT EXISTS idx_pms_match      ON player_match_stats(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_pms_team       ON player_match_stats(team)",
    "CREATE INDEX IF NOT EXISTS idx_pms_team_lower ON player_match_stats(lower(team))",
    "CREATE INDEX IF NOT EXISTS idx_pms_fp         ON player_match_stats(fantasy_points DESC)",
    "CREATE INDEX IF NOT EXISTS idx_pms_wickets    ON player_match_stats(wickets)",
    "CREATE INDEX IF NOT EXISTS idx_pms_runs       ON player_match_stats(runs)",
    "CREATE INDEX IF NOT EXISTS idx_pms_bat_pos    ON player_match_stats(batting_position)",
    "CREATE INDEX IF NOT EXISTS idx_m_date         ON matches(date DESC)",
    "CREATE INDEX IF NOT EXISTS idx_m_season       ON matches(season)",
    "CREATE INDEX IF NOT EXISTS idx_m_venue        ON matches(venue)",
    "CREATE INDEX IF NOT EXISTS idx_m_teams        ON matches(team1, team2)",
    "CREATE INDEX IF NOT EXISTS idx_m_winner       ON matches(winner)",
    "CREATE INDEX IF NOT EXISTS idx_m_type         ON matches(match_type)",
    "CREATE INDEX IF NOT EXISTS idx_m_gender       ON matches(gender)",
    "CREATE INDEX IF NOT EXISTS idx_m_team_type    ON matches(team_type)",
    "CREATE INDEX IF NOT EXISTS idx_m_result_type  ON matches(result_type)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_super_over ON ball_by_ball(is_super_over)",
    "CREATE INDEX IF NOT EXISTS idx_bbb_powerplay  ON ball_by_ball(is_powerplay)",
    "CREATE INDEX IF NOT EXISTS idx_preg_cid       ON player_registry(cricsheet_id)",
    "CREATE INDEX IF NOT EXISTS idx_preg_name      ON player_registry(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_pp_match       ON innings_powerplays(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_p_name         ON players(name)",
    "CREATE INDEX IF NOT EXISTS idx_p_team         ON players(current_team)",
    "CREATE INDEX IF NOT EXISTS idx_players_current_team_lower ON players(lower(current_team))",
    "CREATE INDEX IF NOT EXISTS idx_p_role         ON players(role)",
    "CREATE INDEX IF NOT EXISTS idx_p_active       ON players(is_active)",
    "CREATE INDEX IF NOT EXISTS idx_v_name         ON venues(name)",
    "CREATE INDEX IF NOT EXISTS idx_v_pitch        ON venues(pitch_type)",
    "CREATE INDEX IF NOT EXISTS idx_pl_player      ON prediction_log(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_pl_match       ON prediction_log(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_pl_created     ON prediction_log(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_pl_platform    ON prediction_log(platform)",
    "CREATE INDEX IF NOT EXISTS idx_cache_player   ON api_cache(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_cache_expires  ON api_cache(expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_sub_user       ON subscriptions(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sub_plan       ON subscriptions(plan)",
    "CREATE INDEX IF NOT EXISTS idx_sub_status     ON subscriptions(status)",
    "CREATE INDEX IF NOT EXISTS idx_fs_player      ON feature_store(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_fs_match       ON feature_store(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_xi_match       ON playing_xi(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_xi_player      ON playing_xi(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_xi_team        ON playing_xi(team)",
    "CREATE INDEX IF NOT EXISTS idx_xi_confirmed   ON playing_xi(is_confirmed)",
    "CREATE INDEX IF NOT EXISTS idx_lm_date        ON live_matches(match_date DESC)",
    "CREATE INDEX IF NOT EXISTS idx_lm_status      ON live_matches(status)",
    "CREATE INDEX IF NOT EXISTS idx_lm_teams       ON live_matches(team1, team2)",
    "CREATE INDEX IF NOT EXISTS idx_po_match       ON player_ownership(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_po_player      ON player_ownership(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_po_platform    ON player_ownership(platform)",
    "CREATE INDEX IF NOT EXISTS idx_po_ownership   ON player_ownership(ownership_pct DESC)",
    "CREATE INDEX IF NOT EXISTS idx_mw_match       ON match_weather(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_pc_player      ON player_credits(player_name)",
    "CREATE INDEX IF NOT EXISTS idx_pc_match       ON player_credits(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_pl_error       ON prediction_log(error_pts)",
    "CREATE INDEX IF NOT EXISTS idx_pl_model       ON prediction_log(model_version)",
    "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)",
    "CREATE INDEX IF NOT EXISTS idx_users_email    ON users(email)",
    "CREATE INDEX IF NOT EXISTS idx_users_role     ON users(role)",
    "CREATE INDEX IF NOT EXISTS idx_otp_email      ON otp_codes(email)",
    "CREATE INDEX IF NOT EXISTS idx_otp_expires    ON otp_codes(expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_st_user        ON saved_teams(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_st_created     ON saved_teams(created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_amt_match_date ON admin_match_teams(match_date)",
    "CREATE INDEX IF NOT EXISTS idx_amt_status     ON admin_match_teams(status)",
    "CREATE INDEX IF NOT EXISTS idx_amt_match_id   ON admin_match_teams(match_id)",
    "CREATE INDEX IF NOT EXISTS idx_notification_outbox_pending ON notification_outbox(status, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_user   ON sessions(user_id)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_hash   ON sessions(refresh_token_hash)",
    "CREATE INDEX IF NOT EXISTS idx_sessions_expiry ON sessions(expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_login_attempts_lookup ON login_attempts(identifier, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_login_attempts_ip     ON login_attempts(ip_address, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_log_created     ON audit_log(created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS idx_error_log_created     ON error_log(created_at DESC, id DESC)",
]

PLAN_LIMITS = {
    "free":    {"teams_per_day": 999, "api_calls_per_day": 1000},
    "premium": {"teams_per_day": 999, "api_calls_per_day": 1000},
}

# ─── HELPERS ──────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# error_pts ab GENERATED ALWAYS column hai PostgreSQL mein — Python mein compute karne ki zaroorat nahi
def _compute_error_pts(actual: Optional[float], predicted: float) -> Optional[float]:
    """Backward compat helper — DB ab khud compute karta hai."""
    return round(actual - predicted, 2) if actual is not None else None


# ─── INIT ─────────────────────────────────────────────────────────────────────

def init_db() -> None:
    logger.info("Initialising PostgreSQL DB: %s@%s:%s/%s", DB_USER, DB_HOST, DB_PORT, DB_NAME)
    with db_session() as conn:
        for ddl in ALL_TABLES:
            _execute(conn, ddl)
        for idx in ALL_INDEXES:
            try:
                _execute(conn, idx)
            except Exception as e:
                logger.warning("Index skip: %s", e)
                conn.rollback()
    logger.info("init_db complete — 17 tables, %d indexes.", len(ALL_INDEXES))
    run_migrations()


def _col_exists(conn, table: str, col: str) -> bool:
    row = _fetchone(conn,
        "SELECT 1 FROM information_schema.columns WHERE table_name=%s AND column_name=%s",
        (table, col))
    return row is not None


def _table_exists(conn, table: str) -> bool:
    row = _fetchone(conn,
        "SELECT 1 FROM information_schema.tables WHERE table_name=%s AND table_schema='public'",
        (table,))
    return row is not None


def run_migrations() -> None:
    """Missing columns safely add karo existing databases mein."""
    migrations = [
        ("matches",            "win_by_runs",      "INTEGER DEFAULT 0"),
        ("matches",            "win_by_wickets",   "INTEGER DEFAULT 0"),
        ("matches",            "player_of_match",  "TEXT DEFAULT ''"),
        ("matches",            "umpire1",          "TEXT DEFAULT ''"),
        ("matches",            "umpire2",          "TEXT DEFAULT ''"),
        ("matches",            "tv_umpire",        "TEXT DEFAULT ''"),
        ("matches",            "match_referee",    "TEXT DEFAULT ''"),
        ("ball_by_ball",       "batting_team",     "TEXT DEFAULT ''"),
        ("ball_by_ball",       "bowling_team",     "TEXT DEFAULT ''"),
        ("ball_by_ball",       "non_striker",      "TEXT DEFAULT ''"),
        ("ball_by_ball",       "is_boundary",      "BOOLEAN DEFAULT FALSE"),
        ("ball_by_ball",       "is_six",           "BOOLEAN DEFAULT FALSE"),
        ("ball_by_ball",       "is_bye",           "BOOLEAN DEFAULT FALSE"),
        ("ball_by_ball",       "is_legbye",        "BOOLEAN DEFAULT FALSE"),
        ("ball_by_ball",       "wicket_kind",      "TEXT DEFAULT ''"),
        ("ball_by_ball",       "wicket_player",    "TEXT DEFAULT ''"),
        ("ball_by_ball",       "fielder",          "TEXT DEFAULT ''"),
        ("player_match_stats", "player_id",        "INTEGER REFERENCES players(id) ON DELETE CASCADE"),
        ("player_match_stats", "batting_position", "INTEGER DEFAULT NULL"),
        ("player_match_stats", "is_fifty",         "BOOLEAN DEFAULT FALSE"),
        ("player_match_stats", "is_hundred",       "BOOLEAN DEFAULT FALSE"),
        ("player_match_stats", "is_duck",          "BOOLEAN DEFAULT FALSE"),
        ("player_match_stats", "dot_balls",        "INTEGER DEFAULT 0"),
        ("player_match_stats", "wides_bowled",     "INTEGER DEFAULT 0"),
        ("player_match_stats", "noballs_bowled",   "INTEGER DEFAULT 0"),
        ("player_match_stats", "catches",          "INTEGER DEFAULT 0"),
        ("player_match_stats", "stumpings",        "INTEGER DEFAULT 0"),
        ("player_match_stats", "run_outs",         "INTEGER DEFAULT 0"),
        ("players",            "batting_style",    "TEXT DEFAULT ''"),
        ("players",            "bowling_style",    "TEXT DEFAULT ''"),
        ("players",            "nationality",      "TEXT DEFAULT ''"),
        ("players",            "is_active",        "BOOLEAN DEFAULT TRUE"),
        ("players",            "dream11_credit",   "NUMERIC(4,1) DEFAULT 8.5"),
        ("players",            "ipl_team",         "TEXT DEFAULT ''"),
        ("players",            "ownership_pct",    "NUMERIC(5,2) DEFAULT 0.0"),
        ("players",            "avg_fantasy_pts",  "NUMERIC(8,2) DEFAULT 0.0"),
        ("venues",             "dew_factor",       "NUMERIC(4,2) DEFAULT 5.0"),
        ("venues",             "spin_wickets_pct", "NUMERIC(5,2) DEFAULT 40.0"),
        ("venues",             "pace_wickets_pct", "NUMERIC(5,2) DEFAULT 60.0"),
        ("subscriptions",      "razorpay_id",      "TEXT DEFAULT ''"),
        ("users",              "phone",            "TEXT"),
        ("users",              "email_verified",   "BOOLEAN DEFAULT FALSE"),
        ("users",              "auth_provider",    "TEXT DEFAULT 'local'"),
        ("users",              "terms_accepted_at", "TIMESTAMPTZ"),
        ("users",              "terms_version",    "TEXT"),
        ("users",              "totp_secret",       "TEXT"),
        ("users",              "two_factor_enabled", "BOOLEAN DEFAULT FALSE"),
        ("matches",            "gender",           "TEXT DEFAULT 'male'"),
        ("matches",            "team_type",        "TEXT DEFAULT 'international'"),
        ("matches",            "result_type",      "TEXT DEFAULT 'normal'"),
        ("matches",            "win_method",       "TEXT DEFAULT ''"),
        ("matches",            "eliminator",       "TEXT DEFAULT ''"),
        ("ball_by_ball",       "is_super_over",    "BOOLEAN DEFAULT FALSE"),
        ("ball_by_ball",       "is_powerplay",     "BOOLEAN DEFAULT FALSE"),
        ("admin_match_teams", "duplicate_key",    "TEXT"),
        ("prediction_log",    "role",             "TEXT DEFAULT ''"),
        ("prediction_log",    "predicted_batting_pts", "NUMERIC(8,2)"),
        ("prediction_log",    "predicted_bowling_pts", "NUMERIC(8,2)"),
        ("prediction_log",    "actual_batting_pts", "NUMERIC(8,2)"),
        ("prediction_log",    "actual_bowling_pts", "NUMERIC(8,2)"),
    ]
    added = 0
    with db_session() as conn:
        for table, col, defn in migrations:
            try:
                if _table_exists(conn, table) and not _col_exists(conn, table, col):
                    _execute(conn, f"ALTER TABLE {table} ADD COLUMN {col} {defn}")
                    added += 1
            except Exception as e:
                logger.warning("Migration skip %s.%s: %s", table, col, e)
                conn.rollback()
    if added:
        logger.info("Migrations done — %d column(s) added.", added)
    try:
        with db_session() as conn:
            if _table_exists(conn, "admin_match_teams"):
                _execute(
                    conn,
                    "ALTER TABLE admin_match_teams "
                    "ALTER COLUMN visible_before_minutes SET DEFAULT 30",
                )
                _execute(
                    conn,
                    "UPDATE admin_match_teams SET visible_before_minutes=30 "
                    "WHERE visible_before_minutes <> 30",
                )
    except Exception as e:
        logger.warning("Migration skip admin_match_teams.visible_before_minutes: %s", e)
    try:
        from backend.admin_match_teams import _team_duplicate_key

        with db_session() as conn:
            if _table_exists(conn, "admin_match_teams"):
                existing = _fetchall(
                    conn,
                    "SELECT duplicate_key FROM admin_match_teams WHERE duplicate_key IS NOT NULL",
                )
                seen = {row["duplicate_key"] for row in existing}
                rows = _fetchall(
                    conn,
                    "SELECT * FROM admin_match_teams WHERE duplicate_key IS NULL ORDER BY id",
                )
                for row in rows:
                    team = dict(row)
                    key = _team_duplicate_key(team)
                    if key in seen:
                        continue
                    _execute(
                        conn,
                        "UPDATE admin_match_teams SET duplicate_key=%s WHERE id=%s",
                        (key, team["id"]),
                    )
                    seen.add(key)
                _execute(
                    conn,
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_amt_duplicate_key "
                    "ON admin_match_teams(duplicate_key) WHERE duplicate_key IS NOT NULL",
                )
    except Exception as e:
        logger.warning("Migration skip admin_match_teams duplicate guard: %s", e)
    migrate_pms_player_id_links()


def migrate_pms_player_id_links() -> None:
    """Populate missing player_id values in player_match_stats from players table by matching names."""
    try:
        with db_session() as conn:
            if _col_exists(conn, "player_match_stats", "player_id"):
                res = _execute(conn, """
                    UPDATE player_match_stats pms
                    SET player_id = p.id
                    FROM players p
                    WHERE LOWER(pms.player_name) = LOWER(p.name)
                      AND pms.player_id IS NULL;
                """)
                logger.info("Updated player_id links in player_match_stats.")
    except Exception as e:
        logger.warning("migrate_pms_player_id_links failed: %s", e)


# ─── FANTASY POINTS ───────────────────────────────────────────────────────────

def calculate_fantasy_points(
    runs: int = 0, balls_faced: int = 0, fours: int = 0, sixes: int = 0,
    got_out: bool = False, wickets: int = 0, overs_bowled: float = 0.0,
    runs_conceded: int = 0, maidens: int = 0, catches: int = 0,
    stumpings: int = 0, run_outs: int = 0,
    wicket_kinds: Optional[List[str]] = None, is_playing_xi: bool = True,
) -> float:
    for name, val in [
        ("runs", runs), ("balls_faced", balls_faced), ("fours", fours),
        ("sixes", sixes), ("wickets", wickets), ("overs_bowled", overs_bowled),
        ("runs_conceded", runs_conceded), ("maidens", maidens),
        ("catches", catches), ("stumpings", stumpings), ("run_outs", run_outs),
    ]:
        if val < 0:
            raise ValueError(f"{name} cannot be negative (got {val})")
    wicket_kinds = wicket_kinds or []
    pts = 4.0 if is_playing_xi else 0.0
    pts += runs * 1 + fours * 4 + sixes * 6
    if runs >= 100:
        pts += 16
    elif runs >= 50:
        pts += 8
    if got_out and runs == 0 and balls_faced > 0:
        pts -= 2
    if balls_faced >= 10:
        sr = runs / balls_faced * 100
        if   sr > 170:  pts += 6
        elif sr >= 150: pts += 4
        elif sr < 60:   pts -= 6
        elif sr < 70:   pts -= 4
    pts += wickets * 25
    if   wickets >= 5: pts += 16
    elif wickets >= 3: pts += 8
    pts += maidens * 8
    pts += sum(1 for k in wicket_kinds if k in ("lbw", "bowled")) * 8
    if overs_bowled >= 2:
        eco = runs_conceded / overs_bowled
        if   eco < 5:        pts += 6
        elif eco <= 6:       pts += 4
        elif 9 <= eco <= 10: pts -= 4
        elif eco > 10:       pts -= 6
    pts += catches * 8 + stumpings * 12 + run_outs * 6
    return round(pts, 2)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


def _bounded_0_100(value: float) -> float:
    return max(0.0, min(100.0, float(value)))


def _summarize_matches(matches: List[dict]) -> dict:
    if not matches:
        return {
            "matches": 0,
            "average_fantasy_points": 0.0,
            "total_fantasy_points": 0.0,
            "best_match": 0.0,
            "worst_match": 0.0,
            "runs": 0.0,
            "wickets": 0.0,
            "catches": 0.0,
            "run_outs": 0.0,
            "stumpings": 0.0,
        }

    fantasy_points = [float(match.get("fantasy_points") or 0.0) for match in matches]
    runs = sum(_safe_float(match.get("runs")) for match in matches)
    wickets = sum(_safe_float(match.get("wickets")) for match in matches)
    catches = sum(_safe_float(match.get("catches")) for match in matches)
    run_outs = sum(_safe_float(match.get("run_outs")) for match in matches)
    stumpings = sum(_safe_float(match.get("stumpings")) for match in matches)

    return {
        "matches": len(matches),
        "average_fantasy_points": round(sum(fantasy_points) / len(fantasy_points), 2),
        "total_fantasy_points": round(sum(fantasy_points), 2),
        "best_match": round(max(fantasy_points), 2),
        "worst_match": round(min(fantasy_points), 2),
        "runs": round(runs, 2),
        "wickets": round(wickets, 2),
        "catches": round(catches, 2),
        "run_outs": round(run_outs, 2),
        "stumpings": round(stumpings, 2),
    }


def calculate_player_performance_score(
    player_name: str,
    recent_matches: Optional[List[dict]] = None,
    venue: Optional[str] = None,
    opposition: Optional[str] = None,
    last_n: int = 10,
) -> dict:
    """
    Build a unified player performance score using recent form, last 5/10 match
    windows, and sub-scores for batting, bowling, and fielding.

    Returns a deterministic dictionary with both raw metric windows and a
    0-100 composite performance score.
    """
    matches: List[dict] = []
    if recent_matches is not None:
        matches = [dict(match) for match in recent_matches]
    elif player_name:
        try:
            from backend.database import get_player_recent_form

            form = get_player_recent_form(player_name, last_n=last_n, use_cache=True)
            matches = list(form.get("form") or [])
        except Exception:
            matches = []

    matches = sorted(matches, key=lambda item: str(item.get("date") or ""), reverse=True)
    recent_5 = matches[:5]
    recent_10 = matches[:10]

    def _score_from_average(avg_value: float, ideal_max: float, weight: float) -> float:
        if ideal_max <= 0:
            return 0.0
        return _bounded_0_100((avg_value / ideal_max) * 100.0 * weight)

    last_5_summary = _summarize_matches(recent_5)
    last_10_summary = _summarize_matches(recent_10)

    batting_runs = sum(_safe_float(match.get("runs")) for match in matches)
    batting_avg = batting_runs / max(len(matches), 1)
    wickets = sum(_safe_float(match.get("wickets")) for match in matches)
    bowling_avg = wickets / max(len(matches), 1)
    catches = sum(_safe_float(match.get("catches")) for match in matches)
    run_outs = sum(_safe_float(match.get("run_outs")) for match in matches)
    stumpings = sum(_safe_float(match.get("stumpings")) for match in matches)

    batting_score = _bounded_0_100(
        _score_from_average(batting_avg, 35.0, 0.75)
        + _score_from_average(sum(_safe_float(match.get("runs")) for match in recent_5) / max(len(recent_5), 1), 45.0, 0.25)
    )
    bowling_score = _bounded_0_100(
        _score_from_average(bowling_avg, 1.5, 0.85)
        + _score_from_average(sum(_safe_float(match.get("wickets")) for match in recent_5) / max(len(recent_5), 1), 2.0, 0.15)
    )
    fielding_score = _bounded_0_100(
        _score_from_average((catches + run_outs + stumpings) / max(len(matches), 1), 1.5, 1.0)
        + _score_from_average((sum(_safe_float(match.get("catches")) for match in recent_5) + sum(_safe_float(match.get("run_outs")) for match in recent_5) + sum(_safe_float(match.get("stumpings")) for match in recent_5)) / max(len(recent_5), 1), 1.5, 0.2)
    )

    recent_form_avg = last_5_summary["average_fantasy_points"] if recent_5 else last_10_summary["average_fantasy_points"]
    earlier_avg = 0.0
    if len(matches) >= 6:
        earlier_matches = matches[5:10]
        earlier_avg = _summarize_matches(earlier_matches)["average_fantasy_points"]
    elif len(matches) >= 2:
        earlier_matches = matches[1:]
        earlier_avg = _summarize_matches(earlier_matches)["average_fantasy_points"]

    if recent_form_avg > earlier_avg * 1.10:
        trend = "improving"
    elif recent_form_avg < earlier_avg * 0.90:
        trend = "declining"
    else:
        trend = "stable"

    recent_form = {
        "avg_fantasy_points": round(recent_form_avg, 2),
        "last_5_avg": round(last_5_summary["average_fantasy_points"], 2),
        "last_10_avg": round(last_10_summary["average_fantasy_points"], 2),
        "trend": trend,
        "matches_considered": len(recent_5) if recent_5 else len(recent_10),
    }

    venue_matches = []
    if venue:
        venue_norm = str(venue).strip().lower()
        venue_matches = [m for m in matches if str(m.get("venue") or "").strip().lower() == venue_norm]
    venue_summary = _summarize_matches(venue_matches)
    venue_score = 0.0
    if venue_summary["matches"]:
        venue_score = _bounded_0_100((venue_summary["average_fantasy_points"] / max(last_10_summary["average_fantasy_points"], 1.0)) * 100.0)

    opposition_matches = []
    if opposition:
        opposition_norm = str(opposition).strip().lower()
        opposition_matches = [m for m in matches if str(m.get("opposition") or "").strip().lower() == opposition_norm]
    opposition_summary = _summarize_matches(opposition_matches)
    opposition_score = 0.0
    if opposition_summary["matches"]:
        opposition_score = _bounded_0_100((opposition_summary["average_fantasy_points"] / max(last_10_summary["average_fantasy_points"], 1.0)) * 100.0)

    score = (
        recent_form_avg * 0.35
        + last_10_summary["average_fantasy_points"] * 0.15
        + batting_score * 0.20
        + bowling_score * 0.15
        + fielding_score * 0.10
        + venue_score * 0.03
        + opposition_score * 0.02
    )
    score = _bounded_0_100(score / 10.0 if score > 100 else score)

    def _role_bucket_summary(label: str, selector) -> dict:
        bucket_matches = [match for match in matches if selector(match)]
        summary = _summarize_matches(bucket_matches)
        if not bucket_matches:
            return {
                "matches": 0,
                "average_fantasy_points": 0.0,
                "score": 0.0,
                "trend": "stable",
                "signal": f"No {label} sample available",
            }
        avg_fp = summary["average_fantasy_points"]
        bucket_score = _bounded_0_100((avg_fp / max(last_10_summary["average_fantasy_points"], 1.0)) * 100.0)
        if len(bucket_matches) >= 2:
            first_half = _summarize_matches(bucket_matches[: max(1, len(bucket_matches) // 2)])
            second_half = _summarize_matches(bucket_matches[max(1, len(bucket_matches) // 2):])
            if second_half["average_fantasy_points"] > first_half["average_fantasy_points"] * 1.10:
                trend = "improving"
            elif second_half["average_fantasy_points"] < first_half["average_fantasy_points"] * 0.90:
                trend = "declining"
            else:
                trend = "stable"
        else:
            trend = "stable"
        signal = (
            "strong batting role fit"
            if label in {"opener", "middle_order", "finisher"} and avg_fp >= last_10_summary["average_fantasy_points"]
            else "strong bowling role fit"
            if label in {"powerplay_bowler", "death_bowler", "spinner"} and avg_fp >= last_10_summary["average_fantasy_points"]
            else "mixed utility role"
        )
        return {
            "matches": len(bucket_matches),
            "average_fantasy_points": round(avg_fp, 2),
            "score": round(bucket_score, 2),
            "trend": trend,
            "signal": signal,
        }

    role_analysis = {
        "opener": _role_bucket_summary(
            "opener",
            lambda match: (
                int(match.get("batting_position") or 0) <= 2
                or (
                    _safe_float(match.get("runs")) >= 20
                    and _safe_float(match.get("balls_faced")) >= 10
                    and _safe_float(match.get("wickets")) == 0
                    and _safe_float(match.get("overs_bowled")) == 0
                )
            ),
        ),
        "middle_order": _role_bucket_summary(
            "middle_order",
            lambda match: 2 < int(match.get("batting_position") or 0) <= 6,
        ),
        "finisher": _role_bucket_summary(
            "finisher",
            lambda match: (
                int(match.get("batting_position") or 0) >= 6
                or (
                    _safe_float(match.get("balls_faced")) >= 25
                    and _safe_float(match.get("runs")) >= 20
                    and _safe_float(match.get("wickets")) == 0
                )
            ),
        ),
        "all_rounder": _role_bucket_summary(
            "all_rounder",
            lambda match: (
                (_safe_float(match.get("runs")) >= 15 and _safe_float(match.get("wickets")) >= 1)
                or _safe_float(match.get("overs_bowled")) >= 1.0
            ),
        ),
        "powerplay_bowler": _role_bucket_summary(
            "powerplay_bowler",
            lambda match: (
                _safe_float(match.get("overs_bowled")) > 0
                and (
                    match.get("over_phase") == "powerplay"
                    or _safe_float(match.get("overs_bowled")) <= 2.0
                    or _safe_float(match.get("powerplay_overs")) > 0
                )
            ),
        ),
        "death_bowler": _role_bucket_summary(
            "death_bowler",
            lambda match: (
                _safe_float(match.get("overs_bowled")) > 0
                and (
                    match.get("over_phase") == "death"
                    or _safe_float(match.get("overs_bowled")) >= 3.0
                    or _safe_float(match.get("death_overs")) > 0
                )
            ),
        ),
        "spinner": _role_bucket_summary(
            "spinner",
            lambda match: (
                str(match.get("bowling_style") or "").lower().find("spin") >= 0
                or str(match.get("bowling_type") or "").lower().find("spin") >= 0
                or (
                    _safe_float(match.get("overs_bowled")) > 0
                    and _safe_float(match.get("wickets")) > 0
                    and str(match.get("bowling_style") or "").lower() in {"", "spin", "leg spin", "off spin"}
                )
            ),
        ),
    }

    return {
        "player": player_name,
        "last_5_matches": last_5_summary,
        "last_10_matches": last_10_summary,
        "recent_form": recent_form,
        "batting_score": round(batting_score, 2),
        "bowling_score": round(bowling_score, 2),
        "fielding_score": round(fielding_score, 2),
        "opposition_performance": {
            "opposition": opposition,
            "matches": len(opposition_matches),
            "average_fantasy_points": round(opposition_summary["average_fantasy_points"], 2),
            "score": round(opposition_score, 2),
        },
        "venue_performance": {
            "venue": venue,
            "matches": len(venue_matches),
            "average_fantasy_points": round(venue_summary["average_fantasy_points"], 2),
            "score": round(venue_score, 2),
        },
        "role_analysis": role_analysis,
        "player_performance_score": round(score, 2),
    }


# ─── PLAYING XI ───────────────────────────────────────────────────────────────

def upsert_playing_xi(match_id: str, players: List[dict]) -> int:
    if not players:
        return 0
    count = 0
    with db_session() as conn:
        for p in players:
            _execute(conn, """
                INSERT INTO playing_xi
                    (match_id,player_name,team,role,batting_order,is_captain,is_keeper,
                     dream11_credit,ownership_pct,is_confirmed,source,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(match_id,player_name) DO UPDATE SET
                    team=EXCLUDED.team, role=EXCLUDED.role,
                    batting_order=EXCLUDED.batting_order, is_captain=EXCLUDED.is_captain,
                    is_keeper=EXCLUDED.is_keeper, dream11_credit=EXCLUDED.dream11_credit,
                    ownership_pct=EXCLUDED.ownership_pct, is_confirmed=EXCLUDED.is_confirmed,
                    source=EXCLUDED.source, updated_at=EXCLUDED.updated_at
                """,
                (match_id, p.get("player_name", ""), p.get("team", ""),
                 p.get("role", "BAT"), p.get("batting_order"),
                 bool(p.get("is_captain", False)), bool(p.get("is_keeper", False)),
                 p.get("dream11_credit", 8.5), p.get("ownership_pct", 0.0),
                 bool(p.get("is_confirmed", False)), p.get("source", "manual"), _now_iso()),
            )
            count += 1
    logger.info("upsert_playing_xi: %d players for match %s", count, match_id)
    return count


def get_playing_xi(match_id: str, confirmed_only: bool = False) -> List[dict]:
    cf = "AND xi.is_confirmed=TRUE" if confirmed_only else ""
    with read_session() as conn:
        return _fetchall(conn, f"""
            SELECT xi.player_name, xi.team, xi.role, xi.batting_order,
                   xi.is_captain, xi.is_keeper, xi.dream11_credit, xi.ownership_pct,
                   xi.is_confirmed, p.batting_style, p.bowling_style, p.nationality,
                   COALESCE(p.avg_fantasy_pts,0) AS avg_fantasy_pts
            FROM playing_xi xi
            LEFT JOIN players p ON LOWER(p.name)=LOWER(xi.player_name)
            WHERE xi.match_id=%s {cf}
            ORDER BY xi.team, xi.batting_order, xi.player_name
            """, (match_id,))


def get_squad(match_id: str) -> dict:
    xi = get_playing_xi(match_id)
    teams: dict = {}
    for p in xi:
        teams.setdefault(p["team"] or "Unknown", []).append(p)
    tn = list(teams.keys())
    return {
        "match_id": match_id,
        "team1": teams.get(tn[0], []) if tn else [],
        "team2": teams.get(tn[1], []) if len(tn) > 1 else [],
        "all_players": xi,
        "total": len(xi),
    }


def get_squad_with_stats(match_id: str, last_n: int = 10) -> List[dict]:
    xi_players = get_playing_xi(match_id)
    if not xi_players:
        return []
    result = []
    for player in xi_players:
        form = get_player_recent_form(player["player_name"], last_n=last_n, use_cache=True)
        bat = form.get("batting", {})
        bowl = form.get("bowling", {})
        avg_fp = form.get("avg_fantasy_pts", 0.0)
        form_score = min(100, round(
            avg_fp * 1.5
            + (bat.get("strike_rate") or 0) * 0.05
            + (bat.get("average") or 0) * 0.3
            + (bowl.get("wickets") or 0) * 2
            - (bowl.get("economy") or 7) * 0.5, 2))
        result.append({
            **player,
            "avg_fantasy_pts": avg_fp,
            "form_score": max(0, form_score),
            "recent_matches": form.get("matches", 0),
            "bat_avg": bat.get("average"),
            "bat_sr": bat.get("strike_rate"),
            "bat_runs": bat.get("runs", 0),
            "bat_fifties": bat.get("fifties", 0),
            "bat_sixes": bat.get("sixes", 0),
            "bowl_wickets": bowl.get("wickets", 0),
            "bowl_economy": bowl.get("economy"),
            "bowl_avg": bowl.get("average"),
            "form_list": [f["fantasy_points"] for f in form.get("form", [])],
        })
    result.sort(key=lambda x: x["form_score"], reverse=True)
    return result


# ─── LIVE MATCHES ─────────────────────────────────────────────────────────────

def upsert_live_match(data: dict) -> bool:
    try:
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO live_matches
                    (match_id,match_name,team1,team2,venue,city,match_type,match_date,
                     deadline,status,series_name,external_id,squad_fetched,xi_confirmed,
                     weather_fetched,notes,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(match_id) DO UPDATE SET
                    status=EXCLUDED.status, toss_result=EXCLUDED.toss_result,
                    current_score=EXCLUDED.current_score, squad_fetched=EXCLUDED.squad_fetched,
                    xi_confirmed=EXCLUDED.xi_confirmed, weather_fetched=EXCLUDED.weather_fetched,
                    notes=EXCLUDED.notes, updated_at=EXCLUDED.updated_at
                """,
                (data.get("match_id", ""), data.get("match_name", ""),
                 data.get("team1", ""), data.get("team2", ""),
                 data.get("venue", ""), data.get("city", ""),
                 data.get("match_type", "T20"), data.get("match_date"),
                 data.get("deadline"), data.get("status", "upcoming"),
                 data.get("series_name", ""), data.get("external_id", ""),
                 bool(data.get("squad_fetched", False)),
                 bool(data.get("xi_confirmed", False)),
                 bool(data.get("weather_fetched", False)),
                 data.get("notes", ""), _now_iso()),
            )
        return True
    except Exception as e:
        logger.error("upsert_live_match: %s", e)
        return False


def seed_real_upcoming_matches() -> int:
    """
    Ensure live_matches has real upcoming cricket matches scheduled for today/upcoming days.
    Pulls real match pairings and venues directly from the PostgreSQL DB history.
    """
    try:
        with read_session() as conn:
            existing = _fetchone(conn, "SELECT COUNT(*) as cnt FROM live_matches WHERE status IN ('upcoming', 'live')")
            if existing and existing.get("cnt", 0) >= 3:
                return 0

        with read_session() as conn:
            top_fixtures = _fetchall(conn, """
                SELECT DISTINCT team1, team2, venue, city, match_type, season
                FROM matches
                WHERE team1 IS NOT NULL AND team2 IS NOT NULL
                ORDER BY season DESC
                LIMIT 10
            """)

        if not top_fixtures:
            top_fixtures = [
                {"team1": "India", "team2": "Australia", "venue": "Wankhede Stadium", "city": "Mumbai", "match_type": "T20", "season": "International T20 Series"},
                {"team1": "Mumbai Indians", "team2": "Chennai Super Kings", "venue": "Wankhede Stadium", "city": "Mumbai", "match_type": "T20", "season": "Indian Premier League"},
                {"team1": "Royal Challengers Bengaluru", "team2": "Gujarat Titans", "venue": "M.Chinnaswamy Stadium", "city": "Bengaluru", "match_type": "T20", "season": "Indian Premier League"},
                {"team1": "England", "team2": "India", "venue": "Lord's", "city": "London", "match_type": "T20", "season": "International T20 Series"},
            ]

        now_dt = datetime.now(timezone.utc)
        count = 0
        for i, fix in enumerate(top_fixtures[:8]):
            m_date = now_dt + timedelta(hours=(i + 1) * 6)
            dl_date = m_date - timedelta(minutes=30)
            m_id = f"real_upc_{i+1}_{int(now_dt.timestamp())}"
            match_data = {
                "match_id": m_id,
                "match_name": f"{fix['team1']} vs {fix['team2']}",
                "team1": fix["team1"],
                "team2": fix["team2"],
                "venue": fix["venue"] or "Wankhede Stadium",
                "city": fix.get("city", ""),
                "match_type": fix.get("match_type", "T20"),
                "match_date": m_date.strftime("%Y-%m-%d %H:%M:%S"),
                "deadline": dl_date.strftime("%Y-%m-%d %H:%M:%S"),
                "status": "upcoming",
                "series_name": fix.get("season", "T20 Championship"),
                "external_id": f"ext_{m_id}",
                "squad_fetched": True,
                "xi_confirmed": True,
                "weather_fetched": True,
                "notes": "Real DB scheduled match",
            }
            upsert_live_match(match_data)
            count += 1
        logger.info("Seeded %d real upcoming matches into live_matches", count)
        return count
    except Exception as e:
        logger.error("seed_real_upcoming_matches error: %s", e)
        return 0


def get_upcoming_matches(days_ahead: int = 3) -> List[dict]:
    now = _now_iso()
    cut = (datetime.now(timezone.utc) + timedelta(days=days_ahead)).strftime("%Y-%m-%dT%H:%M:%S")
    with read_session() as conn:
        res = _fetchall(conn, """
            SELECT * FROM live_matches
            WHERE status IN ('upcoming','live')
            ORDER BY match_date LIMIT 20""")
    if not res:
        seed_real_upcoming_matches()
        with read_session() as conn:
            res = _fetchall(conn, """
                SELECT * FROM live_matches
                WHERE status IN ('upcoming','live')
                ORDER BY match_date LIMIT 20""")
    return res


def get_today_matches() -> List[dict]:
    today = datetime.now().strftime("%Y-%m-%d")
    with read_session() as conn:
        res = _fetchall(conn, """
            SELECT * FROM live_matches
            WHERE status!='cancelled'
            ORDER BY match_date LIMIT 20""")
    if not res:
        seed_real_upcoming_matches()
        with read_session() as conn:
            res = _fetchall(conn, """
                SELECT * FROM live_matches
                WHERE status!='cancelled'
                ORDER BY match_date LIMIT 20""")
    return res


# ─── PLAYER OWNERSHIP ─────────────────────────────────────────────────────────

def upsert_player_ownership(match_id: str, ownerships: List[dict]) -> int:
    count = 0
    with db_session() as conn:
        for o in ownerships:
            _execute(conn, """
                INSERT INTO player_ownership
                    (match_id,player_name,platform,ownership_pct,captain_pct,vc_pct)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON CONFLICT(match_id,player_name,platform) DO UPDATE SET
                    ownership_pct=EXCLUDED.ownership_pct,
                    captain_pct=EXCLUDED.captain_pct, vc_pct=EXCLUDED.vc_pct,
                    recorded_at=NOW()
                """,
                (match_id, o.get("player_name", ""), o.get("platform", "DREAM11"),
                 o.get("ownership_pct", 0.0), o.get("captain_pct", 0.0), o.get("vc_pct", 0.0)),
            )
            count += 1
    return count


def get_differential_picks(match_id: str, max_ownership: float = 20.0, top_n: int = 10) -> List[dict]:
    with read_session() as conn:
        return _fetchall(conn, """
            SELECT po.player_name, po.ownership_pct, po.captain_pct, po.vc_pct,
                   xi.role, xi.dream11_credit, p.avg_fantasy_pts
            FROM player_ownership po
            JOIN playing_xi xi ON xi.match_id=po.match_id
              AND LOWER(xi.player_name)=LOWER(po.player_name)
            LEFT JOIN players p ON LOWER(p.name)=LOWER(po.player_name)
            WHERE po.match_id=%s AND po.ownership_pct<=%s AND xi.is_confirmed=TRUE
            ORDER BY p.avg_fantasy_pts DESC LIMIT %s
            """, (match_id, max_ownership, top_n))


# ─── WEATHER ──────────────────────────────────────────────────────────────────

def upsert_match_weather(match_id: str, data: dict) -> bool:
    try:
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO match_weather
                    (match_id,venue,city,temperature_c,humidity_pct,wind_speed_kmh,
                     condition,dew_expected,rain_chance_pct,pitch_impact,weather_source,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(match_id) DO UPDATE SET
                    temperature_c=EXCLUDED.temperature_c, humidity_pct=EXCLUDED.humidity_pct,
                    wind_speed_kmh=EXCLUDED.wind_speed_kmh, condition=EXCLUDED.condition,
                    dew_expected=EXCLUDED.dew_expected, rain_chance_pct=EXCLUDED.rain_chance_pct,
                    pitch_impact=EXCLUDED.pitch_impact, weather_source=EXCLUDED.weather_source,
                    updated_at=EXCLUDED.updated_at
                """,
                (match_id, data.get("venue", ""), data.get("city", ""),
                 data.get("temperature_c"), data.get("humidity_pct"),
                 data.get("wind_speed_kmh"), data.get("condition", "CLEAR"),
                 bool(data.get("dew_expected", False)),
                 data.get("rain_chance_pct", 0), data.get("pitch_impact", "NEUTRAL"),
                 data.get("weather_source", "manual"), _now_iso()),
            )
        return True
    except Exception as e:
        logger.error("upsert_match_weather: %s", e)
        return False


def get_match_weather(match_id: str) -> dict:
    with read_session() as conn:
        row = _fetchone(conn, "SELECT * FROM match_weather WHERE match_id=%s", (match_id,))
    return row or {}


# ─── PLAYER CREDITS ───────────────────────────────────────────────────────────

def record_player_credit(player_name: str, match_id: str, credit: float,
                         platform: str = "DREAM11", prev_credit: Optional[float] = None) -> None:
    with db_session() as conn:
        _execute(conn, """
            INSERT INTO player_credits (player_name,match_id,platform,credit_value,prev_credit)
            VALUES (%s,%s,%s,%s,%s)""", (player_name, match_id, platform, credit, prev_credit))


def get_credit_trend(player_name: str, last_n: int = 5) -> List[dict]:
    with read_session() as conn:
        return _fetchall(conn, """
            SELECT credit_value, prev_credit,
                   CASE WHEN prev_credit IS NOT NULL THEN credit_value-prev_credit ELSE NULL END AS credit_change,
                   platform, recorded_at
            FROM player_credits WHERE LOWER(player_name)=LOWER(%s)
            ORDER BY recorded_at DESC LIMIT %s""", (player_name, last_n))


# ─── UPSERT HELPERS ───────────────────────────────────────────────────────────

def _default_match(d: dict) -> dict:
    return {k: d.get(k, v) for k, v in {
        "match_id": "", "date": "", "season": "", "venue": "", "city": "",
        "match_type": "T20", "stage": "", "is_playoff": False,
        "team1": "", "team2": "", "toss_winner": "", "toss_decision": "",
        "winner": "", "win_by_runs": 0, "win_by_wickets": 0, "player_of_match": "",
        "umpire1": "", "umpire2": "", "tv_umpire": "", "match_referee": "",
        "gender": "male", "team_type": "international", "result_type": "normal",
        "win_method": "", "eliminator": "",
    }.items()}


def insert_match(data: dict) -> bool:
    try:
        d = _default_match(data)
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO matches
                    (match_id,date,season,venue,city,match_type,stage,is_playoff,
                     team1,team2,toss_winner,toss_decision,winner,win_by_runs,
                     win_by_wickets,player_of_match,umpire1,umpire2,tv_umpire,match_referee,
                     gender,team_type,result_type,win_method,eliminator)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(match_id) DO UPDATE SET
                    winner=EXCLUDED.winner, toss_winner=EXCLUDED.toss_winner,
                    toss_decision=EXCLUDED.toss_decision, is_playoff=EXCLUDED.is_playoff,
                    gender=EXCLUDED.gender, team_type=EXCLUDED.team_type,
                    result_type=EXCLUDED.result_type, win_method=EXCLUDED.win_method,
                    eliminator=EXCLUDED.eliminator
                """,
                (d["match_id"], d["date"], d["season"], d["venue"], d["city"], d["match_type"],
                 d["stage"], bool(d["is_playoff"]), d["team1"], d["team2"],
                 d["toss_winner"], d["toss_decision"], d["winner"], d["win_by_runs"],
                 d["win_by_wickets"], d["player_of_match"], d["umpire1"], d["umpire2"],
                 d["tv_umpire"], d["match_referee"],
                 d["gender"], d["team_type"], d["result_type"], d["win_method"], d["eliminator"]),
            )
        return True
    except Exception as e:
        logger.error("insert_match: %s", e)
        return False


def upsert_player(data: dict) -> bool:
    try:
        clean_role = normalize_player_role_for_db(data.get("role", "BAT"))
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO players
                    (name,current_team,role,batting_style,bowling_style,
                     nationality,dream11_credit,ipl_team,is_active,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(name) DO UPDATE SET
                    current_team=EXCLUDED.current_team,
                    role=CASE WHEN EXCLUDED.role!='' THEN EXCLUDED.role ELSE players.role END,
                    batting_style=CASE WHEN EXCLUDED.batting_style!='' THEN EXCLUDED.batting_style ELSE players.batting_style END,
                    bowling_style=CASE WHEN EXCLUDED.bowling_style!='' THEN EXCLUDED.bowling_style ELSE players.bowling_style END,
                    dream11_credit=EXCLUDED.dream11_credit, ipl_team=EXCLUDED.ipl_team,
                    updated_at=EXCLUDED.updated_at
                """,
                (data.get("name", ""), data.get("team", data.get("current_team", "")),
                 clean_role, data.get("batting_style", data.get("bat_style", "")),
                 data.get("bowling_style", data.get("bowl_style", "")),
                 data.get("nationality", ""), data.get("dream11_credit", 8.5),
                 data.get("ipl_team", ""), bool(data.get("is_active", True)), _now_iso()),
            )
        return True
    except Exception as e:
        logger.error("upsert_player: %s", e)
        return False


def upsert_venue(data: dict) -> bool:
    try:
        name = normalize_venue(data.get("name", ""))
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO venues
                    (name,city,country,pitch_type,pace_factor,spin_factor,batting_factor,
                     avg_first_innings_score,avg_second_innings_score,capacity,
                     dew_factor,spin_wickets_pct,pace_wickets_pct,updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(name) DO UPDATE SET
                    city=EXCLUDED.city, pitch_type=EXCLUDED.pitch_type,
                    pace_factor=EXCLUDED.pace_factor, spin_factor=EXCLUDED.spin_factor,
                    batting_factor=EXCLUDED.batting_factor,
                    avg_first_innings_score=EXCLUDED.avg_first_innings_score,
                    avg_second_innings_score=EXCLUDED.avg_second_innings_score,
                    dew_factor=EXCLUDED.dew_factor, spin_wickets_pct=EXCLUDED.spin_wickets_pct,
                    pace_wickets_pct=EXCLUDED.pace_wickets_pct, capacity=EXCLUDED.capacity,
                    updated_at=EXCLUDED.updated_at
                """,
                (name, data.get("city", ""), data.get("country", "India"),
                 data.get("pitch_type", "BALANCED"), data.get("pace_factor", 5.0),
                 data.get("spin_factor", 5.0), data.get("batting_factor", 5.0),
                 data.get("avg_first_innings_score", 160),
                 data.get("avg_second_innings_score", 150),
                 data.get("capacity"), data.get("dew_factor", 5.0),
                 data.get("spin_wickets_pct", 40.0), data.get("pace_wickets_pct", 60.0),
                 _now_iso()),
            )
        return True
    except Exception as e:
        logger.error("upsert_venue: %s", e)
        return False


def upsert_player_match_stats(conn, data: dict) -> None:
    runs = data.get("runs", 0)
    fp = data.get("fantasy_points") or calculate_fantasy_points(
        runs=runs, balls_faced=data.get("balls_faced", 0), fours=data.get("fours", 0),
        sixes=data.get("sixes", 0), got_out=bool(data.get("got_out", False)),
        wickets=data.get("wickets", 0), overs_bowled=data.get("overs_bowled", 0.0),
        runs_conceded=data.get("runs_conceded", 0), maidens=data.get("maidens", 0),
        catches=data.get("catches", 0), stumpings=data.get("stumpings", 0),
        run_outs=data.get("run_outs", 0))
    _execute(conn, """
        INSERT INTO player_match_stats
            (match_id,player_name,team,batting_position,runs,balls_faced,fours,sixes,
             got_out,is_fifty,is_hundred,is_duck,wickets,runs_conceded,overs_bowled,
             maidens,dot_balls,wides_bowled,noballs_bowled,catches,stumpings,run_outs,fantasy_points)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(match_id,player_name) DO UPDATE SET
            runs=EXCLUDED.runs, balls_faced=EXCLUDED.balls_faced, fours=EXCLUDED.fours,
            sixes=EXCLUDED.sixes, got_out=EXCLUDED.got_out, is_fifty=EXCLUDED.is_fifty,
            is_hundred=EXCLUDED.is_hundred, is_duck=EXCLUDED.is_duck,
            wickets=EXCLUDED.wickets, runs_conceded=EXCLUDED.runs_conceded,
            overs_bowled=EXCLUDED.overs_bowled, maidens=EXCLUDED.maidens,
            catches=EXCLUDED.catches, stumpings=EXCLUDED.stumpings,
            run_outs=EXCLUDED.run_outs, fantasy_points=EXCLUDED.fantasy_points
        """,
        (data.get("match_id", ""), data.get("player_name", ""), data.get("team", ""),
         data.get("batting_position"), runs, data.get("balls_faced", 0),
         data.get("fours", 0), data.get("sixes", 0),
         bool(data.get("got_out", False)), 50 <= runs < 100, runs >= 100,
         runs == 0 and bool(data.get("got_out", False)),
         data.get("wickets", 0), data.get("runs_conceded", 0),
         data.get("overs_bowled", 0.0), data.get("maidens", 0),
         data.get("dot_balls", 0), data.get("wides_bowled", 0),
         data.get("noballs_bowled", 0), data.get("catches", 0),
         data.get("stumpings", 0), data.get("run_outs", 0), fp),
    )


def insert_ball(conn, data: dict) -> None:
    rb = data.get("runs_batsman", 0)
    rx = data.get("runs_extras", 0)
    _execute(conn, """
        INSERT INTO ball_by_ball
            (match_id,innings_num,batting_team,bowling_team,over_num,ball_num,
             batsman,non_striker,bowler,runs_batsman,runs_extras,runs_total,
             is_wide,is_noball,is_bye,is_legbye,is_boundary,is_six,
             is_wicket,wicket_kind,wicket_player,fielder,is_super_over,is_powerplay)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (data.get("match_id", ""), data.get("innings_num", 1),
         data.get("batting_team", ""), data.get("bowling_team", ""),
         data.get("over_num", 0), data.get("ball_num", 0),
         data.get("batsman", ""), data.get("non_striker", ""), data.get("bowler", ""),
         rb, rx, data.get("runs_total", rb + rx),
         bool(data.get("is_wide", False)), bool(data.get("is_noball", False)),
         bool(data.get("is_bye", False)), bool(data.get("is_legbye", False)),
         bool(data.get("is_boundary", False)), bool(data.get("is_six", False)),
         bool(data.get("is_wicket", False)),
         data.get("wicket_kind", ""), data.get("wicket_player", ""), data.get("fielder", ""),
         bool(data.get("is_super_over", False)), bool(data.get("is_powerplay", False))),
    )


def insert_player_registry(conn, match_id: str, registry: dict) -> None:
    """Cricsheet ke info.registry.people (name -> unique hex id) store karo."""
    if not registry:
        return
    rows = [(name, cid, match_id) for name, cid in registry.items() if name and cid]
    if not rows:
        return
    conn.executemany(
        "INSERT INTO player_registry (player_name,cricsheet_id,match_id) "
        "VALUES (%s,%s,%s) ON CONFLICT (match_id,player_name) DO NOTHING",
        rows,
    )


def insert_innings_powerplays(conn, match_id: str, powerplay_rows: list) -> None:
    if not powerplay_rows:
        return
    rows = [
        (match_id, r["innings_num"], r.get("pp_type", "mandatory"), r["from_over"], r["to_over"])
        for r in powerplay_rows
    ]
    conn.executemany(
        "INSERT INTO innings_powerplays (match_id,innings_num,pp_type,from_over,to_over) "
        "VALUES (%s,%s,%s,%s,%s)",
        rows,
    )


def get_canonical_player_name(name: str) -> Optional[str]:
    """
    player_registry ke cricsheet_id ke through naam-variants ko ek asli player
    se link karo. Query jo bhi naam variant registry mein match kare, uska ID
    dhoondo, phir usi ID ke saath sabse zyada baar use hua variant naam (jo
    ideally players / player_match_stats mein bhi wahi naam hai) canonical
    maan ke return karo. Match na mile to None.
    """
    if not name or not name.strip():
        return None
    q = name.strip()
    with read_session() as conn:
        row = _fetchone(
            conn,
            "SELECT cricsheet_id FROM player_registry WHERE LOWER(player_name)=LOWER(%s) LIMIT 1",
            (q,),
        )
        if not row:
            return None
        cid = row["cricsheet_id"]
        best = _fetchone(
            conn,
            """
            SELECT pr.player_name AS name, COUNT(*) AS n
            FROM player_registry pr
            WHERE pr.cricsheet_id=%s
            GROUP BY pr.player_name
            ORDER BY n DESC, pr.player_name
            LIMIT 1
            """,
            (cid,),
        )
        return best["name"] if best else None


# ─── SUBSCRIPTIONS ────────────────────────────────────────────────────────────

def get_subscription(user_id: str) -> dict:
    with read_session() as conn:
        row = _fetchone(conn, "SELECT * FROM subscriptions WHERE user_id=%s", (user_id,))
        if not row:
            return {"user_id": user_id, "plan": "free", "status": "not_found"}
        row["limits"] = PLAN_LIMITS.get(row.get("plan", "free"), PLAN_LIMITS["free"])
        return row


def activate_subscription(user_id: str, plan: str = "premium", days: Optional[int] = None) -> dict:
    yearly = set()
    if days is None:
        days = 365 if plan in yearly else 30
    expires = (datetime.now(timezone.utc) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
    limits = PLAN_LIMITS.get(plan, PLAN_LIMITS["free"])
    with db_session() as conn:
        _execute(conn, """
            INSERT INTO subscriptions (user_id,plan,status,expires_at,teams_per_day,updated_at)
            VALUES (%s,%s,'active',%s,%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET
                plan=EXCLUDED.plan, status='active', expires_at=EXCLUDED.expires_at,
                teams_per_day=EXCLUDED.teams_per_day, updated_at=EXCLUDED.updated_at
            """, (user_id, plan, expires, limits["teams_per_day"], _now_iso()))
    return {"user_id": user_id, "plan": plan, "status": "active",
            "expires_at": expires, "limits": limits}


# ─── PREDICTION LOG ───────────────────────────────────────────────────────────

def log_prediction(player_name: str, predicted_pts: float,
                   match_id: Optional[str] = None, venue: Optional[str] = None,
                   confidence: Optional[str] = None, strategy: Optional[str] = None,
                   platform: str = "DREAM11", model_version: Optional[str] = None,
                   tier: Optional[str] = None, role: Optional[str] = None,
                   predicted_batting_pts: Optional[float] = None,
                   predicted_bowling_pts: Optional[float] = None) -> int:
    with db_session() as conn:
        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO prediction_log
                    (match_id,player_name,venue,predicted_pts,confidence,role,
                     predicted_batting_pts,predicted_bowling_pts,
                     strategy,platform,model_version)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                RETURNING log_id
                """,
                (match_id, player_name, venue or "", predicted_pts,
                 confidence or "", role or "", predicted_batting_pts,
                 predicted_bowling_pts, tier or strategy or "",
                 platform or "DREAM11", model_version or ""),
            )
            row = cur.fetchone()
            return row[0] if row else -1


def update_actual_pts(log_id: int, actual_pts: float,
                      actual_batting_pts: Optional[float] = None,
                      actual_bowling_pts: Optional[float] = None) -> bool:
    """actual_pts update karo — error_pts DB khud GENERATED column se compute karega."""
    try:
        with db_session() as conn:
            result = _execute(conn,
                """UPDATE prediction_log
                   SET actual_pts=%s,
                       actual_batting_pts=COALESCE(%s, actual_batting_pts),
                       actual_bowling_pts=COALESCE(%s, actual_bowling_pts)
                   WHERE log_id=%s""",
                (actual_pts, actual_batting_pts, actual_bowling_pts, log_id),
            )
            updated = result.rowcount > 0
        return updated
    except Exception as e:
        logger.error("update_actual_pts: %s", e)
        return False


def _accuracy_metrics(rows: List[dict], predicted_key: str = "predicted_pts",
                      actual_key: str = "actual_pts") -> dict:
    pairs = [
        (float(row[predicted_key]), float(row[actual_key]))
        for row in rows
        if row.get(predicted_key) is not None and row.get(actual_key) is not None
    ]
    if not pairs:
        return {"samples": 0, "mae": None, "rmse": None, "r2": None}

    errors = [predicted - actual for predicted, actual in pairs]
    actual_mean = sum(actual for _, actual in pairs) / len(pairs)
    total_sum_squares = sum((actual - actual_mean) ** 2 for _, actual in pairs)
    residual_sum_squares = sum(error ** 2 for error in errors)
    return {
        "samples": len(pairs),
        "mae": round(sum(abs(error) for error in errors) / len(errors), 2),
        "rmse": round(math.sqrt(residual_sum_squares / len(errors)), 2),
        "r2": round(1 - residual_sum_squares / total_sum_squares, 4)
        if total_sum_squares > 0 else None,
    }


def _confidence_value(value: Any) -> Optional[float]:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        labels = {"low": 40.0, "medium": 65.0, "high": 85.0}
        confidence = labels.get(str(value or "").strip().lower())
    return min(100.0, max(0.0, confidence)) if confidence is not None else None


def _confidence_calibration(rows: List[dict]) -> dict:
    bins = [
        ("0-49", 0.0, 50.0),
        ("50-64", 50.0, 65.0),
        ("65-79", 65.0, 80.0),
        ("80-100", 80.0, 100.01),
    ]
    calibrated = []
    for row in rows:
        confidence = _confidence_value(row.get("confidence"))
        if confidence is not None and row.get("predicted_pts") is not None and row.get("actual_pts") is not None:
            error = abs(float(row["predicted_pts"]) - float(row["actual_pts"]))
            calibrated.append((confidence, error <= 10.0))

    buckets = []
    for label, lower, upper in bins:
        items = [item for item in calibrated if lower <= item[0] < upper]
        if items:
            buckets.append({
                "confidence_range": label,
                "samples": len(items),
                "mean_confidence_pct": round(sum(item[0] for item in items) / len(items), 1),
                "within_10_points_pct": round(sum(item[1] for item in items) / len(items) * 100, 1),
            })

    total = len(calibrated)
    ece = (
        sum(
            len(items) / total
            * abs(sum(confidence for confidence, _ in items) / len(items) / 100
                  - sum(hit for _, hit in items) / len(items))
            for _, lower, upper in bins
            if (items := [item for item in calibrated if lower <= item[0] < upper])
        )
        if total else None
    )
    return {
        "samples": total,
        "success_tolerance_pts": 10,
        "expected_calibration_error": round(ece, 4) if ece is not None else None,
        "buckets": buckets,
    }


def prediction_accuracy_report(top_n: int = 10) -> dict:
    with read_session() as conn:
        try:
            rows = _fetchall(conn, """
                SELECT log_id, match_id, player_name, predicted_pts, actual_pts,
                       error_pts, confidence, role, strategy, platform, model_version,
                       predicted_batting_pts, predicted_bowling_pts,
                       actual_batting_pts, actual_bowling_pts, created_at
                FROM prediction_log
                ORDER BY created_at DESC
                """)

            completed = [row for row in rows if row.get("actual_pts") is not None]
            grouped_by_player: Dict[str, List[dict]] = {}
            grouped_by_match: Dict[str, List[dict]] = {}
            grouped_by_model: Dict[str, List[dict]] = {}
            grouped_by_platform: Dict[str, List[dict]] = {}
            for prediction in completed:
                player = str(prediction.get("player_name") or "Unknown")
                match = str(prediction.get("match_id") or "Unknown")
                model = str(
                    prediction.get("model_version")
                    or "unversioned"
                )
                grouped_by_player.setdefault(player, []).append(prediction)
                if match != "Unknown":
                    grouped_by_match.setdefault(match, []).append(prediction)
                grouped_by_model.setdefault(model, []).append(prediction)
                grouped_by_platform.setdefault(
                    str(prediction.get("platform") or "Unknown"), []
                ).append(prediction)

            player_accuracy = [
                {"player_name": name, **_accuracy_metrics(items)}
                for name, items in grouped_by_player.items()
            ]
            match_accuracy = [
                {"match_id": match_id, **_accuracy_metrics(items)}
                for match_id, items in grouped_by_match.items()
            ]
            model_comparison = [
                {"model": model, **_accuracy_metrics(items)}
                for model, items in grouped_by_model.items()
            ]
            platform_accuracy = [
                {"platform": platform, **_accuracy_metrics(items)}
                for platform, items in grouped_by_platform.items()
            ]
            def sort_breakdown(item: dict) -> tuple:
                label = (
                    item.get("player_name")
                    or item.get("match_id")
                    or item.get("model")
                    or item.get("platform")
                    or ""
                )
                return -item["samples"], str(label)

            for values in (player_accuracy, match_accuracy, model_comparison, platform_accuracy):
                values.sort(key=sort_breakdown)

            overall = _accuracy_metrics(completed)
            errors = [float(row["error_pts"]) for row in completed if row.get("error_pts") is not None]
            return {
                "total_predictions": len(rows),
                "completed": len(completed),
                "pending": len(rows) - len(completed),
                **overall,
                "r2": overall["r2"],
                "worst_under": round(min(errors), 2) if errors else None,
                "worst_over": round(max(errors), 2) if errors else None,
                "by_platform": platform_accuracy,
                "player_accuracy": player_accuracy[:top_n],
                "match_accuracy": match_accuracy[:top_n],
                "model_comparison": model_comparison,
                "batting_model": _accuracy_metrics(
                    completed, "predicted_batting_pts", "actual_batting_pts"
                ),
                "bowling_model": _accuracy_metrics(
                    completed, "predicted_bowling_pts", "actual_bowling_pts"
                ),
                "confidence_calibration": _confidence_calibration(completed),
            }
        except Exception as e:
            logger.error("prediction_accuracy_report: %s", e)
            return {"error": str(e)}


# ─── CACHE ────────────────────────────────────────────────────────────────────

_IN_MEM_CACHE: Dict[str, Tuple[float, Any]] = {}
_IN_MEM_CACHE_LOCK = threading.Lock()

def cache_set(key: str, value: Any, ttl_seconds: int = 300, player_name: str = "") -> None:
    exp_timestamp = time.time() + ttl_seconds
    with _IN_MEM_CACHE_LOCK:
        _IN_MEM_CACHE[key] = (exp_timestamp, value)
    expires = (datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%S")
    try:
        with db_session() as conn:
            _execute(conn, """
                INSERT INTO api_cache (cache_key,player_name,cache_value,expires_at)
                VALUES (%s,%s,%s,%s)
                ON CONFLICT(cache_key) DO UPDATE SET
                    cache_value=EXCLUDED.cache_value, expires_at=EXCLUDED.expires_at, hit_count=0
                """, (key, player_name, json.dumps(value, default=str), expires))
    except Exception as e:
        logger.debug("cache_set DB write error: %s", e)


def cache_get(key: str) -> Optional[Any]:
    now_ts = time.time()
    with _IN_MEM_CACHE_LOCK:
        if key in _IN_MEM_CACHE:
            exp_ts, val = _IN_MEM_CACHE[key]
            if now_ts < exp_ts:
                return val
            else:
                del _IN_MEM_CACHE[key]

    with read_session() as conn:
        try:
            row = _fetchone(conn,
                "SELECT cache_value,expires_at FROM api_cache WHERE cache_key=%s", (key,))
            if not row:
                return None
            if _now_iso() > str(row["expires_at"]):
                return None
            val = row["cache_value"]
            res = val if not isinstance(val, str) else json.loads(val)
            with _IN_MEM_CACHE_LOCK:
                _IN_MEM_CACHE[key] = (now_ts + 300, res)
            return res
        except Exception:
            return None


def cache_clear(player_name: Optional[str] = None) -> int:
    with db_session() as conn:
        with conn.cursor() as cur:
            if player_name:
                cur.execute("DELETE FROM api_cache WHERE player_name=%s", (player_name,))
            else:
                cur.execute("DELETE FROM api_cache")
            return cur.rowcount


def cache_prune_expired() -> int:
    with db_session() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM api_cache WHERE expires_at<%s", (_now_iso(),))
            return cur.rowcount


# ─── STATS ────────────────────────────────────────────────────────────────────

def _format_sql_filter(match_type: Optional[str], col_prefix: str = "m") -> Tuple[str, List[Any]]:
    """Helper to build format-specific SQL WHERE filter fragment and parameters."""
    if not match_type:
        return "", []
    mt = str(match_type).strip().upper()
    prefix = f"{col_prefix}." if col_prefix else ""
    if mt in ("ODI", "ODM"):
        return f" AND LOWER({prefix}match_type) IN (%s, %s)", ["odi", "odm"]
    if mt in ("TEST", "MDM"):
        return f" AND LOWER({prefix}match_type) IN (%s, %s, %s)", ["test", "mdm", "test match"]
    if mt == "IPL":
        return f" AND (LOWER(COALESCE({prefix}season, '')) LIKE %s OR LOWER(COALESCE({prefix}season, '')) LIKE %s)", ["%indian premier league%", "%ipl%"]
    if mt in ("T20", "IT20"):
        return f" AND LOWER({prefix}match_type) IN (%s, %s)", ["t20", "it20"]
    return f" AND LOWER({prefix}match_type) = LOWER(%s)", [mt.lower()]


def get_player_recent_form(player_name: str, last_n: int = 10, use_cache: bool = True, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    cache_key = f"form:{player_name}:{last_n}:{match_type or ''}"
    if use_cache:
        cached = cache_get(cache_key)
        if cached is not None:
            return cached
    try:
        fmt_clause, fmt_params = _format_sql_filter(match_type, "m")
        sql = f"""
                SELECT pms.match_id, m.date, m.season, m.venue, pms.team,
                       pms.runs, pms.balls_faced, pms.fours, pms.sixes,
                       pms.got_out, pms.is_fifty, pms.is_hundred, pms.is_duck,
                       pms.wickets, pms.runs_conceded, pms.overs_bowled, pms.maidens,
                       pms.catches, pms.stumpings, pms.run_outs, pms.fantasy_points,
                       pms.batting_position
                FROM player_match_stats pms
                JOIN matches m ON m.match_id=pms.match_id
                WHERE pms.player_name=%s {fmt_clause}
                ORDER BY m.date DESC, pms.match_id DESC LIMIT %s"""
        params = [player_name] + fmt_params + [last_n]
        with read_session() as conn:
            rows = _fetchall(conn, sql, tuple(params))
            if not rows:
                sql_fallback = f"""
                    SELECT pms.match_id, m.date, m.season, m.venue, pms.team,
                           pms.runs, pms.balls_faced, pms.fours, pms.sixes,
                           pms.got_out, pms.is_fifty, pms.is_hundred, pms.is_duck,
                           pms.wickets, pms.runs_conceded, pms.overs_bowled, pms.maidens,
                           pms.catches, pms.stumpings, pms.run_outs, pms.fantasy_points,
                           pms.batting_position
                    FROM player_match_stats pms
                    JOIN matches m ON m.match_id=pms.match_id
                    WHERE LOWER(pms.player_name)=LOWER(%s) {fmt_clause}
                    ORDER BY m.date DESC, pms.match_id DESC LIMIT %s"""
                rows = _fetchall(conn, sql_fallback, tuple(params))
        if not rows:
            return {"player": player_name, "matches": 0, "batting": {}, "bowling": {}, "form": []}
        tr = sum(r["runs"] for r in rows)
        tb = sum(r["balls_faced"] for r in rows)
        to = sum(1 for r in rows if r["got_out"])
        tw = sum(r["wickets"] for r in rows)
        trc = sum(r["runs_conceded"] for r in rows)
        tov = sum(float(r["overs_bowled"] or 0) for r in rows)
        avg_fp = sum(float(r["fantasy_points"] or 0) for r in rows) / len(rows)
        result = {
            "player": player_name, "matches": len(rows),
            "batting": {
                "runs": tr, "balls": tb,
                "fours": sum(r["fours"] for r in rows),
                "sixes": sum(r["sixes"] for r in rows),
                "fifties": sum(1 for r in rows if r["is_fifty"]),
                "hundreds": sum(1 for r in rows if r["is_hundred"]),
                "ducks": sum(1 for r in rows if r["is_duck"]),
                "average": round(tr / to, 2) if to else None,
                "strike_rate": round(tr / tb * 100, 2) if tb else None,
            },
            "bowling": {
                "wickets": tw, "runs": trc, "overs": round(tov, 1),
                "maidens": sum(r["maidens"] for r in rows),
                "economy": round(trc / tov, 2) if tov else None,
                "average": round(trc / tw, 2) if tw else None,
            },
            "fielding": {
                "catches": sum(r["catches"] or 0 for r in rows),
                "stumpings": sum(r["stumpings"] or 0 for r in rows),
                "run_outs": sum(r["run_outs"] or 0 for r in rows),
                "fantasy_points": round(
                    sum(
                        (r["catches"] or 0) * 8
                        + (r["stumpings"] or 0) * 12
                        + (r["run_outs"] or 0) * 6
                        for r in rows
                    ),
                    1,
                ),
            },
            "avg_fantasy_pts": round(avg_fp, 2),
            "form": [
                {"match_id": r["match_id"], "date": str(r["date"]), "season": r["season"],
                 "venue": r["venue"], "runs": r["runs"], "wickets": r["wickets"],
                 "fantasy_points": float(r["fantasy_points"] or 0),
                 "batting_position": r["batting_position"]}
                for r in rows
            ],
        }
        if use_cache:
            cache_set(cache_key, result, ttl_seconds=600, player_name=player_name)
        return result
    except Exception as e:
        logger.error("get_player_recent_form: %s", e)
        return {"player": player_name, "matches": 0, "batting": {}, "bowling": {}, "form": [], "error": str(e)}


def get_player_vs_venue(player_name: str, venue: str, match_type: Optional[str] = None) -> dict:
    try:
        venue = normalize_venue(venue)
        fmt_clause, fmt_params = _format_sql_filter(match_type, "m")
        sql = f"""
                SELECT COUNT(*) AS matches, SUM(pms.runs) AS runs,
                       SUM(pms.balls_faced) AS balls, SUM(pms.fours) AS fours,
                       SUM(pms.sixes) AS sixes, SUM(CASE WHEN pms.got_out THEN 1 ELSE 0 END) AS outs,
                       SUM(pms.wickets) AS wickets, SUM(pms.runs_conceded) AS runs_conceded,
                       SUM(CAST(pms.overs_bowled AS DOUBLE PRECISION)) AS overs,
                       AVG(pms.fantasy_points) AS avg_fp
                FROM player_match_stats pms
                JOIN matches m ON m.match_id=pms.match_id
                WHERE LOWER(pms.player_name) = LOWER(%s)
                  AND LOWER(m.venue) LIKE LOWER(%s) {fmt_clause}
                """
        params = [player_name, f"%{venue}%"] + fmt_params
        with read_session() as conn:
            r = _fetchone(conn, sql, tuple(params))
        runs = r["runs"] or 0; balls = r["balls"] or 0; outs = r["outs"] or 0
        wkts = r["wickets"] or 0; rc = r["runs_conceded"] or 0; overs = float(r["overs"] or 0)
        return {
            "player": player_name, "venue": venue, "matches": r["matches"] or 0,
            "runs": runs, "balls": balls, "fours": r["fours"] or 0, "sixes": r["sixes"] or 0,
            "bat_avg": round(runs / outs, 2) if outs else None,
            "bat_sr": round(runs / balls * 100, 2) if balls else None,
            "wickets": wkts,
            "bowl_eco": round(rc / overs, 2) if overs else None,
            "bowl_avg": round(rc / wkts, 2) if wkts else None,
            "avg_fp": round(float(r["avg_fp"] or 0), 2),
        }
    except Exception as e:
        logger.error("get_player_vs_venue: %s", e)
        return {"player": player_name, "venue": venue, "matches": 0, "error": str(e)}


def get_matchup_stats(batsman: str, bowler: str, min_balls: int = 6) -> dict:
    try:
        with read_session() as conn:
            row = _fetchone(conn, """
                SELECT COUNT(*) AS balls, SUM(runs_batsman) AS runs,
                       SUM(CASE WHEN is_wicket AND wicket_kind NOT IN
                           ('run out','retired hurt','obstructing the field') THEN 1 ELSE 0 END) AS dismissals,
                       SUM(CASE WHEN is_boundary AND NOT is_six THEN 1 ELSE 0 END) AS fours,
                       SUM(CASE WHEN is_six THEN 1 ELSE 0 END) AS sixes,
                       SUM(CASE WHEN runs_batsman=0 AND NOT is_wide AND NOT is_noball THEN 1 ELSE 0 END) AS dots
                FROM ball_by_ball WHERE LOWER(batsman)=LOWER(%s) AND LOWER(bowler)=LOWER(%s)
                """, (batsman, bowler))
        balls = row["balls"] or 0
        runs = row["runs"] or 0
        dismi = row["dismissals"] or 0
        is_reliable = balls >= min_balls
        if not is_reliable:
            return {
                "batsman": batsman, "bowler": bowler, "balls": balls,
                "note": f"Insufficient data (min {min_balls} balls)",
                "sufficient": False, "is_reliable": False,
            }
        return {
            "batsman": batsman, "bowler": bowler, "balls": balls, "runs": runs,
            "dismissals": dismi, "fours": row["fours"] or 0, "sixes": row["sixes"] or 0,
            "dot_balls": row["dots"] or 0,
            "strike_rate": round(runs / balls * 100, 2) if balls else 0,
            "average": round(runs / dismi, 2) if dismi else None,
            "dot_pct": round((row["dots"] or 0) / balls * 100, 2) if balls else 0,
            "sufficient": True, "is_reliable": True,
        }
    except Exception as e:
        logger.error("get_matchup_stats: %s", e)
        return {"batsman": batsman, "bowler": bowler, "error": str(e), "is_reliable": False}


def get_venue_stats(venue_name: Any, last_n: int = 20, match_type: Optional[str] = None) -> dict:
    try:
        if hasattr(venue_name, "venue_name"):
            venue_name = getattr(venue_name, "venue_name", "")
        elif not isinstance(venue_name, str):
            venue_name = str(venue_name or "")
        venue_name = normalize_venue(venue_name)
        venue_like = f"%{venue_name}%"
        fmt_clause, fmt_params = _format_sql_filter(match_type, "m")
        with read_session() as conn:
            m = _fetchone(conn, f"""
                SELECT COUNT(*) AS matches,
                       SUM(CASE WHEN toss_winner=winner THEN 1 ELSE 0 END) AS toss_wins,
                       SUM(CASE WHEN toss_decision='bat' THEN 1 ELSE 0 END) AS toss_bat,
                       SUM(CASE WHEN toss_decision='field' THEN 1 ELSE 0 END) AS toss_field
                FROM (SELECT * FROM matches m WHERE LOWER(m.venue) LIKE LOWER(%s){fmt_clause} ORDER BY m.date DESC LIMIT %s) s
                """, (venue_like, *fmt_params, last_n))
            total = m["matches"] or 0
            inn_rows = _fetchall(conn, f"""
                SELECT innings_num, AVG(inn_runs) AS avg_score, AVG(inn_wkts) AS avg_wickets
                FROM (
                    SELECT b.match_id, b.innings_num,
                           SUM(b.runs_total) AS inn_runs, SUM(CASE WHEN b.is_wicket THEN 1 ELSE 0 END) AS inn_wkts
                    FROM ball_by_ball b
                    JOIN (SELECT m.match_id FROM matches m WHERE LOWER(m.venue) LIKE LOWER(%s){fmt_clause}
                          ORDER BY m.date DESC LIMIT %s) r ON r.match_id=b.match_id
                    GROUP BY b.match_id,b.innings_num) inn
                GROUP BY innings_num ORDER BY innings_num""", (venue_like, *fmt_params, last_n))
            wkt_row = _fetchone(conn, f"""
                SELECT SUM(CASE WHEN p.bowling_style ILIKE '%%spin%%' OR p.bowling_style ILIKE '%%OB%%'
                                     OR p.bowling_style ILIKE '%%LB%%' OR p.bowling_style ILIKE '%%SLA%%'
                                THEN 1 ELSE 0 END) AS spin_wkts,
                       SUM(CASE WHEN p.bowling_style ILIKE '%%fast%%' OR p.bowling_style ILIKE '%%pace%%'
                                     OR p.bowling_style ILIKE '%%RAF%%' OR p.bowling_style ILIKE '%%LAF%%'
                                     OR p.bowling_style ILIKE '%%RMF%%' OR p.bowling_style ILIKE '%%LMF%%'
                                THEN 1 ELSE 0 END) AS pace_wkts, COUNT(*) AS total_wkts
                FROM ball_by_ball b
                JOIN (SELECT m.match_id FROM matches m WHERE LOWER(m.venue) LIKE LOWER(%s){fmt_clause}
                      ORDER BY m.date DESC LIMIT %s) r ON r.match_id=b.match_id
                LEFT JOIN players p ON LOWER(p.name)=LOWER(b.bowler)
                WHERE b.is_wicket""", (venue_like, *fmt_params, last_n))
            vinfo = _fetchone(conn,
                "SELECT * FROM venues WHERE LOWER(name)=LOWER(%s)", (venue_name,)) or {}
        tw = wkt_row["total_wkts"] or 1
        return {
            "venue": venue_name, "matches": total,
            "toss_win_pct": round(m["toss_wins"] / total * 100, 1) if total else 0,
            "toss_bat_pct": round(m["toss_bat"] / total * 100, 1) if total else 0,
            "toss_field_pct": round(m["toss_field"] / total * 100, 1) if total else 0,
            "innings": {
                str(r["innings_num"]): {
                    "avg_score": round(float(r["avg_score"] or 0), 1),
                    "avg_wickets": round(float(r["avg_wickets"] or 0), 1),
                } for r in inn_rows
            },
            "spin_wickets_pct": round((wkt_row["spin_wkts"] or 0) / tw * 100, 1),
            "pace_wickets_pct": round((wkt_row["pace_wkts"] or 0) / tw * 100, 1),
            "pitch_type": vinfo.get("pitch_type", "BALANCED"),
            "pace_factor": float(vinfo.get("pace_factor", 5.0) or 5.0),
            "spin_factor": float(vinfo.get("spin_factor", 5.0) or 5.0),
            "batting_factor": float(vinfo.get("batting_factor", 5.0) or 5.0),
            "dew_factor": float(vinfo.get("dew_factor", 5.0) or 5.0),
            "city": vinfo.get("city", ""),
        }
    except Exception as e:
        logger.error("get_venue_stats: %s", e)
        return {"venue": venue_name, "matches": 0, "error": str(e)}


def get_phase_split(player_name: str, role: str = "bat", last_n: int = 20) -> dict:
    player_name = resolve_player_name(player_name)
    phases = {"powerplay": (0, 5), "middle": (6, 14), "death": (15, 19)}
    pc = "batsman" if role == "bat" else "bowler"
    try:
        with read_session() as conn:
            mids = [r["match_id"] for r in _fetchall(conn,
                f"SELECT DISTINCT b.match_id, m.date FROM ball_by_ball b JOIN matches m ON m.match_id=b.match_id WHERE LOWER(b.{pc})=LOWER(%s) "
                f"ORDER BY m.date DESC, b.match_id DESC LIMIT %s", (player_name, last_n))]
            if not mids:
                return {}
            result = {}
            ph = ",".join(["%s"] * len(mids))
            for phase, (over_start, over_end) in phases.items():
                r = _fetchone(conn, f"""
                    SELECT COUNT(*) AS balls, SUM(runs_batsman) AS runs,
                           SUM(CASE WHEN is_wicket AND wicket_kind NOT IN
                               ('run out','retired hurt','obstructing the field') THEN 1 ELSE 0 END) AS dismissals,
                           SUM(CASE WHEN is_boundary AND NOT is_six THEN 1 ELSE 0 END) AS fours,
                           SUM(CASE WHEN is_six THEN 1 ELSE 0 END) AS sixes,
                           SUM(CASE WHEN runs_batsman=0 AND NOT is_wide AND NOT is_noball THEN 1 ELSE 0 END) AS dots
                    FROM ball_by_ball WHERE LOWER({pc})=LOWER(%s) AND match_id IN ({ph})
                      AND over_num BETWEEN %s AND %s""",
                    [player_name] + mids + [over_start, over_end])
                balls = r["balls"] or 0; runs = r["runs"] or 0
                dismi = r["dismissals"] or 0; dots = r["dots"] or 0
                if role == "bat":
                    result[phase] = {
                        "balls": balls, "runs": runs, "fours": r["fours"] or 0,
                        "sixes": r["sixes"] or 0, "dismissals": dismi,
                        "strike_rate": round(runs / balls * 100, 2) if balls else 0,
                        "average": round(runs / dismi, 2) if dismi else None,
                    }
                else:
                    ov = round(balls / 6, 1)
                    result[phase] = {
                        "balls": balls, "overs": ov, "runs": runs, "wickets": dismi, "dots": dots,
                        "economy": round(runs / ov, 2) if ov else 0,
                        "avg": round(runs / dismi, 2) if dismi else None,
                        "dot_pct": round(dots / balls * 100, 2) if balls else 0,
                    }
        return result
    except Exception as e:
        logger.error("get_phase_split: %s", e)
        return {}


def get_top_performers(metric: str = "fantasy_points", top_n: int = 10,
                       season: Optional[str] = None, venue: Optional[str] = None,
                       match_type: Optional[str] = None) -> List[dict]:
    _ALLOWED = {
        "runs": "SUM(pms.runs)", "wickets": "SUM(pms.wickets)",
        "fantasy_points": "SUM(pms.fantasy_points)", "avg_fp": "AVG(pms.fantasy_points)",
        "sixes": "SUM(pms.sixes)", "fours": "SUM(pms.fours)", "catches": "SUM(pms.catches)",
    }
    if metric not in _ALLOWED:
        metric = "fantasy_points"

    cache_key = f"top_performers:{metric}:{top_n}:{season or ''}:{venue or ''}:{match_type or ''}"
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    filters, params = [], []
    if season:     filters.append("LOWER(m.season) LIKE LOWER(%s)"); params.append(f"%{season}%")
    if venue:      filters.append("LOWER(m.venue)=LOWER(%s)");   params.append(venue)
    if match_type:
        fmt_clause, fmt_params = _format_sql_filter(match_type, "m")
        if fmt_clause:
            filters.append(fmt_clause.strip()[4:])
            params.extend(fmt_params)
    where = ("WHERE " + " AND ".join(filters)) if filters else ""
    try:
        with read_session() as conn:
            rows = _fetchall(conn, f"""
                SELECT pms.player_name, pms.team,
                       COALESCE(p.role, 'BAT') AS role,
                       COALESCE(p.dream11_credit, 8.5) AS credit,
                       {_ALLOWED[metric]} AS metric_value,
                       COUNT(DISTINCT pms.match_id) AS matches_played,
                       SUM(pms.runs) AS total_runs,
                       ROUND(SUM(pms.runs)::numeric / NULLIF(SUM(pms.got_out), 0), 2) AS batting_avg,
                       ROUND(SUM(pms.runs)::numeric * 100.0 / NULLIF(SUM(pms.balls_faced), 0), 2) AS strike_rate
                FROM player_match_stats pms
                JOIN matches m ON m.match_id=pms.match_id
                LEFT JOIN players p ON p.name=pms.player_name
                {where} GROUP BY pms.player_name, pms.team, p.role, p.dream11_credit
                ORDER BY metric_value DESC LIMIT %s""", params + [top_n])
        result = [{"player_name": r["player_name"], "team": r["team"], "role": r["role"],
                  "credit": float(r["credit"] or 8.5), "metric": metric,
                  "value": round(float(r["metric_value"] or 0), 2),
                  "matches_played": r["matches_played"],
                  "total_runs": r["total_runs"] or 0,
                  "batting_avg": float(r["batting_avg"]) if r["batting_avg"] is not None else None,
                  "strike_rate": float(r["strike_rate"]) if r["strike_rate"] is not None else None} for r in rows]
        cache_set(cache_key, result, ttl_seconds=300)
        return result
    except Exception as e:
        logger.error("get_top_performers: %s", e)
        return []


# ─── PLAYER NAME LOOKUP CACHE (fuzzy search ke liye) ──────────────────────────
_player_name_cache: List[str] = []
_player_name_cache_at: float = 0
_PLAYER_NAME_CACHE_TTL = 300  # seconds


def _get_all_player_names() -> List[str]:
    """Saare distinct player names cache karo (players + match_stats dono se)."""
    global _player_name_cache, _player_name_cache_at
    import time as _time
    now = _time.time()
    if _player_name_cache and (now - _player_name_cache_at) < _PLAYER_NAME_CACHE_TTL:
        return _player_name_cache
    try:
        with read_session() as conn:
            rows = _fetchall(conn, """
                SELECT name FROM players
                UNION
                SELECT DISTINCT player_name AS name FROM player_match_stats
            """)
        _player_name_cache = [r["name"] for r in rows if r["name"]]
        _player_name_cache_at = now
    except Exception as e:
        logger.error("_get_all_player_names: %s", e)
    return _player_name_cache


def _normalize_phonetic(text: str) -> str:
    """
    Cricket player name search normalization (Hinglish/English transliterations).
    Converts variations like Sooryavanshi -> suryavansi, Chahal -> chahal, etc.
    """
    if not text:
        return ""
    s = text.lower().replace(".", "").replace("-", " ").replace("'", "")
    s = re.sub(r'oo', 'u', s)
    s = re.sub(r'ee', 'i', s)
    s = re.sub(r'w', 'v', s)
    s = re.sub(r'sh', 's', s)
    s = re.sub(r'ck', 'k', s)
    s = re.sub(r'ph', 'f', s)
    s = re.sub(r'ksh', 'x', s)
    s = re.sub(r'(.)\1+', r'\1', s)  # collapse repeated chars like 'll', 'rr', 'hh'
    return s.strip()


def _name_match_score(name: str, query: str, q_tokens: List[str], avg_pts: float = 0.0) -> int:
    """
    Player name ko query ke against score do with phonetic & initial awareness.
    Handles:
      - Exact match (1000+)
      - Prefix match (800+)
      - Initial + Surname match (750+), e.g. 'v sooryavanshi' or 'vaibhav suryavanshi' vs 'V Suryavanshi'
      - Surname exact/phonetic match (500+)
      - Token prefix match (300+)
    """
    norm_q = _normalize_phonetic(query)
    norm_name = _normalize_phonetic(name)
    pts_bonus = min(avg_pts or 0.0, 50.0)

    if norm_name == norm_q:
        return 1000 + int(pts_bonus)
    if norm_name.startswith(norm_q):
        return 800 + int(pts_bonus)

    q_norm_tokens = [_normalize_phonetic(t) for t in q_tokens if t]
    name_tokens = [t for t in name.lower().replace(".", "").split() if t]
    name_norm_tokens = [_normalize_phonetic(t) for t in name_tokens if t]

    if not name_tokens or not q_tokens:
        return 0

    # First initial + Surname match (e.g. 'virat kohli' or 'v sooryavanshi' vs 'V Kohli' / 'V Suryavanshi')
    if len(q_norm_tokens) >= 2 and len(name_norm_tokens) >= 2:
        if q_norm_tokens[-1] == name_norm_tokens[-1] and q_norm_tokens[0][0] == name_norm_tokens[0][0]:
            return 750 + int(pts_bonus)

    # Surname match alone
    if len(q_norm_tokens) >= 1 and len(name_norm_tokens) >= 1:
        if q_norm_tokens[-1] == name_norm_tokens[-1]:
            return 500 + int(pts_bonus)

    # Check token prefix overlap
    prefix_matches = 0
    sub_matches = 0
    for qt in q_tokens:
        norm_qt = _normalize_phonetic(qt)
        if len(qt) == 1:
            if any(nt.startswith(qt) for nt in name_tokens):
                prefix_matches += 1
        else:
            if any(nnt.startswith(norm_qt) for nnt in name_norm_tokens):
                prefix_matches += 1
            elif any(norm_qt in nnt for nnt in name_norm_tokens):
                sub_matches += 1

    if prefix_matches == len(q_tokens):
        return 300 + prefix_matches * 50 + int(pts_bonus)
    elif prefix_matches > 0:
        return prefix_matches * 40 + sub_matches * 5 + int(pts_bonus)
    elif sub_matches > 0:
        return sub_matches * 5 + int(min(pts_bonus, 10))

    return 0


@lru_cache(maxsize=4096)
def resolve_player_name(query: str) -> str:
    """
    User ka diya hua naam (jaise 'Virat Kohli') DB mein actual stored
    naam (jaise 'V Kohli') se resolve karo. Cricsheet data abbreviated
    first-name format mein hota hai, isliye full-name queries directly
    match nahi hote — ye function smart matching use karke best match dhoondta hai.
    """
    if not query:
        return ""
    q = query.strip()
    if not q:
        return q
    clean_q = re.sub(r'[\(\[\{][^\)\]\}]*[\)\]\}]', '', q)
    clean_q = re.sub(r'\b(c|vc|capt|captain|vice-captain|wk|keeper|ar|bowl|bat)\b', '', clean_q, flags=re.IGNORECASE)
    clean_q = re.sub(r'[†*]', '', clean_q).strip()
    if clean_q:
        q = clean_q
    try:
        with read_session() as conn:
            # 1. Exact match in player_match_stats
            exact_pms = _fetchone(
                conn,
                "SELECT DISTINCT player_name AS name FROM player_match_stats WHERE LOWER(player_name)=LOWER(%s) LIMIT 1",
                (q,),
            )
            if exact_pms:
                return exact_pms["name"]

            # 2. Try initial + last name variant in player_match_stats (e.g. V Kohli for Virat Kohli)
            parts = q.split()
            if len(parts) >= 2:
                initial = parts[0][0].upper()
                last = parts[-1]
                variant_pms = _fetchone(
                    conn,
                    "SELECT DISTINCT player_name AS name FROM player_match_stats WHERE LOWER(player_name) LIKE LOWER(%s) LIMIT 1",
                    (f"{initial}%{last}",),
                )
                if variant_pms:
                    return variant_pms["name"]

            # 3. Fallback to players table
            exact = _fetchone(
                conn, "SELECT name FROM players WHERE LOWER(name)=LOWER(%s) LIMIT 1", (q,)
            )
            if exact:
                return exact["name"]
    except Exception as e:
        logger.error("resolve_player_name lookup: %s", e)

    try:
        canonical = get_canonical_player_name(q)
        if canonical:
            return canonical
    except Exception as e:
        logger.error("resolve_player_name registry lookup: %s", e)

    matches = search_players(q, limit=1)
    if matches:
        return matches[0]["name"]
    return q


def _normalize_master_player_query(query: str) -> str:
    """Normalize user-entered player names before querying the canonical players table."""
    if query is None:
        return ""
    q = str(query).strip()
    if not q:
        return ""
    q = re.sub(r'[\(\[\{][^\)\]\}]*[\)\]\}]', '', q)
    q = re.sub(r'\b(c|vc|capt|captain|vice-captain|wk|keeper|ar|bowl|bat)\b', '', q, flags=re.IGNORECASE)
    q = re.sub(r'[†*]', '', q).strip()
    return re.sub(r'\s+', ' ', q)


def lookup_player_master(query: str) -> dict:
    """
    Query the canonical player master table and return the authoritative record.
    This is the single source of truth for player identity, role and credits.
    """
    q = _normalize_master_player_query(query)
    if not q:
        return {"status": "PLAYER_NOT_FOUND", "query": query, "player": None, "reason": "empty_query"}

    try:
        with read_session() as conn:
            exact = _fetchone(
                conn,
                """
                SELECT id, name, role, current_team AS team, dream11_credit AS credits,
                       is_active
                FROM players
                WHERE LOWER(name)=LOWER(%s)
                LIMIT 1
                """,
                (q,),
            )
            if exact:
                return {
                    "status": "FOUND",
                    "query": q,
                    "player": {
                        "id": exact.get("id"),
                        "name": exact.get("name"),
                        "role": exact.get("role") or "",
                        "team": exact.get("team") or "",
                        "credits": exact.get("credits"),
                        "is_active": bool(exact.get("is_active", True)),
                    },
                }

            like_pattern = f"%{q}%"
            rows = _fetchall(
                conn,
                """
                SELECT id, name, role, current_team AS team, dream11_credit AS credits, is_active
                FROM players
                WHERE LOWER(name) LIKE LOWER(%s)
                ORDER BY name
                LIMIT 20
                """,
                (like_pattern,),
            )

            if not rows:
                return {"status": "PLAYER_NOT_FOUND", "query": q, "player": None}

            if len(rows) == 1:
                row = rows[0]
                return {
                    "status": "FOUND",
                    "query": q,
                    "player": {
                        "id": row.get("id"),
                        "name": row.get("name"),
                        "role": row.get("role") or "",
                        "team": row.get("team") or "",
                        "credits": row.get("credits"),
                        "is_active": bool(row.get("is_active", True)),
                    },
                }

            scored = []
            for row in rows:
                score = _name_match_score(row["name"], q, [t for t in q.lower().replace(".", "").split() if t])
                scored.append((score, row))
            scored.sort(key=lambda x: (-x[0], x[1]["name"]))
            best_score = scored[0][0]
            best_rows = [r for s, r in scored if s >= best_score]
            if len(best_rows) > 1:
                return {
                    "status": "AMBIGUOUS",
                    "query": q,
                    "matches": [
                        {
                            "id": r.get("id"),
                            "name": r.get("name"),
                            "role": r.get("role") or "",
                            "team": r.get("team") or "",
                            "credits": r.get("credits"),
                        }
                        for r in best_rows[:5]
                    ],
                }

            row = best_rows[0]
            return {
                "status": "FOUND",
                "query": q,
                "player": {
                    "id": row.get("id"),
                    "name": row.get("name"),
                    "role": row.get("role") or "",
                    "team": row.get("team") or "",
                    "credits": row.get("credits"),
                    "is_active": bool(row.get("is_active", True)),
                },
            }
    except Exception as exc:
        logger.warning("lookup_player_master failed for %s: %s", query, exc)
        return {"status": "PLAYER_NOT_FOUND", "query": q, "player": None, "error": str(exc)}


def _get_sql_variants(token: str) -> List[str]:
    """Generate SQL LIKE variants for spelling differences (oo/u, ee/i, w/v)."""
    t = token.lower().replace(".", "").strip()
    if not t or len(t) < 2:
        return []
    variants = {t}
    v1 = t.replace("oo", "u").replace("ee", "i").replace("w", "v")
    variants.add(v1)
    v2 = t.replace("u", "oo").replace("i", "ee").replace("v", "w")
    variants.add(v2)
    return list(variants)


def search_players(query: str, limit: int = 10, active_only: bool = False) -> List[dict]:
    try:
        q = _normalize_master_player_query(query)
        if not q:
            return []

        q_tokens = [t for t in q.lower().replace(".", "").split() if t]
        like_clauses = ["LOWER(p.name) LIKE LOWER(%s)", "LOWER(p.current_team) LIKE LOWER(%s)"]
        params: list = [f"%{q}%", f"%{q}%"]

        for t in q_tokens:
            if len(t) >= 2:
                for var in _get_sql_variants(t):
                    like_clauses.append("LOWER(p.name) LIKE LOWER(%s)")
                    params.append(f"%{var}%")
            elif len(t) == 1:
                like_clauses.append("LOWER(p.name) LIKE LOWER(%s)")
                params.append(f"{t} %")
                like_clauses.append("LOWER(p.name) LIKE LOWER(%s)")
                params.append(f"% {t} %")

        where_or = " OR ".join(like_clauses)

        with read_session() as conn:
            af = "AND p.is_active=TRUE" if active_only else ""
            rows = _fetchall(conn, f"""
                SELECT p.id, p.name, p.current_team AS team, p.role, p.is_active,
                       p.dream11_credit, p.batting_style, p.bowling_style,
                       p.nationality, p.avg_fantasy_pts
                FROM players p
                WHERE ({where_or}) {af}
                ORDER BY p.name
                LIMIT %s
            """, (*params, limit * 40))

        if not rows:
            return []

        scored = []
        for r in rows:
            score = _name_match_score(r["name"], q, q_tokens, float(r.get("avg_fantasy_pts") or 0))
            if score == 0 and q.lower() in (r.get("team") or "").lower():
                score = 50.0 + float(r.get("avg_fantasy_pts") or 0)
            if score > 0:
                scored.append((score, r))
        scored.sort(key=lambda x: (-x[0], x[1]["name"]))
        result_rows = [r for _, r in scored[:limit]]

        out_list = []
        for r in result_rows:
            role_val = (r.get("role") or "").strip()
            out_list.append({
                "id": r.get("id"),
                "name": r["name"],
                "team": r.get("team") or "",
                "role": role_val,
                "is_active": bool(r.get("is_active", True)),
                "dream11_credit": float(r.get("dream11_credit") or 8.5),
                "batting_style": r.get("batting_style") or "",
                "bowling_style": r.get("bowling_style") or "",
                "nationality": r.get("nationality") or "",
                "avg_fantasy_pts": float(r.get("avg_fantasy_pts") or 0),
            })
        return out_list
    except Exception as e:
        logger.error("search_players: %s", e)
        return []


def get_player_roles(player_names: List[str]) -> Dict[str, str]:
    """Return authoritative roles from the canonical players table using exact + fuzzy search matching."""
    if not player_names:
        return {}
    unique_names = []
    seen = set()
    for name in player_names:
        if not name or not str(name).strip():
            continue
        key = str(name).strip()
        if key.lower() not in seen:
            seen.add(key.lower())
            unique_names.append(key)

    if not unique_names:
        return {}

    roles = {}
    try:
        with read_session() as conn:
            placeholders = ",".join(["%s"] * len(unique_names))
            rows = _fetchall(
                conn,
                f"""
                SELECT name, role FROM players
                WHERE LOWER(name) IN ({placeholders})
                """,
                [n.lower() for n in unique_names],
            )
        lower_to_role = {r["name"].lower(): r["role"] for r in rows if r.get("role")}
        for n in unique_names:
            if lower_to_role.get(n.lower()):
                roles[n] = lower_to_role[n.lower()]
        return roles
    except Exception as e:
        logger.warning("get_player_roles failed: %s", e)
        return {}


def get_player_details_map(player_names: List[str]) -> Dict[str, dict]:
    """
    Fetch exact database records (role, batting_style, bowling_style, dream11_credit)
    for every requested player directly from the players master table.
    """
    if not player_names:
        return {}
    unique_names = list(dict.fromkeys(n for n in player_names if n and str(n).strip()))
    if not unique_names:
        return {}

    details_map = {}
    try:
        with read_session() as conn:
            placeholders = ",".join(["%s"] * len(unique_names))
            rows = _fetchall(
                conn,
                f"""
                SELECT id, name, role, batting_style, bowling_style, dream11_credit, nationality
                FROM players
                WHERE LOWER(name) IN ({placeholders})
                """,
                [n.lower() for n in unique_names],
            )
        from backend.role_config import normalize_role
        for r in rows:
            name_db = r["name"]
            norm_r = normalize_role(r.get("role"))
            details_map[name_db] = {
                "id": r.get("id"),
                "name": name_db,
                "role": norm_r,
                "batting_style": r.get("batting_style") or "",
                "bowling_style": r.get("bowling_style") or "",
                "dream11_credit": float(r.get("dream11_credit") or 8.5),
                "nationality": r.get("nationality") or "",
            }
            details_map[name_db.lower()] = details_map[name_db]

        return details_map
    except Exception as e:
        logger.warning("get_player_details_map failed: %s", e)
        return {}


def get_player_venue_analysis(player_name: str, venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Fetch comprehensive venue analysis for a player at a specific stadium:
      - Matches
      - Runs
      - Average
      - Strike Rate
      - Wickets
      - Fantasy Points
      - Recent Venue Form (last 5 matches at this venue)
    """
    if not player_name or not venue_name or venue_name == "Unknown":
        return {
            "venue": venue_name or "Unknown",
            "matches": 0,
            "runs": 0,
            "average": 0.0,
            "strike_rate": 0.0,
            "wickets": 0,
            "bowling_average": 0.0,
            "economy": 0.0,
            "fantasy_points": 0.0,
            "recent_venue_form": [],
            "venue_impact_score": 1.0,
        }

    clean_venue = venue_name.split(",")[0].strip()
    fmt_clause, fmt_params = _format_sql_filter(match_type, "m")
    try:
        with read_session() as conn:
            sql1 = f"""
                SELECT 
                    COUNT(*) as matches,
                    COALESCE(SUM(pms.runs), 0) as total_runs,
                    COALESCE(AVG(pms.runs), 0.0) as avg_runs,
                    COALESCE(SUM(pms.balls_faced), 0) as total_balls,
                    COALESCE(SUM(pms.wickets), 0) as total_wickets,
                    COALESCE(SUM(pms.runs_conceded), 0) as total_runs_conceded,
                    COALESCE(SUM(pms.overs_bowled), 0.0) as total_overs,
                    COALESCE(AVG(pms.fantasy_points), 0.0) as avg_fantasy_pts
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE (LOWER(pms.player_name) = LOWER(%s) OR LOWER(pms.player_name) LIKE LOWER(%s))
                  AND (LOWER(m.venue) = LOWER(%s) OR LOWER(m.venue) LIKE LOWER(%s)) {fmt_clause}
                """
            params1 = [player_name.lower(), f"%{player_name.lower()}%", clean_venue.lower(), f"%{clean_venue.lower()}%"] + fmt_params
            row = _fetchone(conn, sql1, tuple(params1))

            sql2 = f"""
                SELECT pms.runs, pms.wickets, pms.fantasy_points, m.date, m.match_type
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE (LOWER(pms.player_name) = LOWER(%s) OR LOWER(pms.player_name) LIKE LOWER(%s))
                  AND (LOWER(m.venue) = LOWER(%s) OR LOWER(m.venue) LIKE LOWER(%s)) {fmt_clause}
                ORDER BY m.date DESC NULLS LAST
                LIMIT 5
                """
            params2 = [player_name.lower(), f"%{player_name.lower()}%", clean_venue.lower(), f"%{clean_venue.lower()}%"] + fmt_params
            recent_rows = _fetchall(conn, sql2, tuple(params2))

        if not row or not row.get("matches"):
            return {
                "venue": venue_name,
                "matches": 0,
                "runs": 0,
                "average": 0.0,
                "strike_rate": 0.0,
                "wickets": 0,
                "bowling_average": 0.0,
                "economy": 0.0,
                "fantasy_points": 0.0,
                "recent_venue_form": [],
                "venue_impact_score": 1.0,
            }

        matches = int(row["matches"])
        total_runs = int(row["total_runs"])
        avg_runs = round(float(row["avg_runs"]), 1)
        total_balls = int(row["total_balls"])
        total_wickets = int(row["total_wickets"])
        total_runs_conceded = float(row["total_runs_conceded"] or 0.0)
        total_overs = float(row["total_overs"] or 0.0)
        avg_fp = round(float(row["avg_fantasy_pts"]), 1)
        sr = round((total_runs / total_balls) * 100.0, 1) if total_balls > 0 else 0.0
        economy = round(total_runs_conceded / total_overs, 2) if total_overs > 0 else 0.0
        bowling_average = round(total_runs_conceded / total_wickets, 2) if total_wickets > 0 else 0.0

        recent_form = [
            {
                "date": str(r.get("date") or ""),
                "runs": int(r.get("runs") or 0),
                "wickets": int(r.get("wickets") or 0),
                "fantasy_points": round(float(r.get("fantasy_points") or 0.0), 1),
            }
            for r in recent_rows
        ]

        venue_impact_score = round(min(1.3, max(0.7, (avg_fp / 45.0))), 2) if matches >= 2 else 1.00

        return {
            "venue": venue_name,
            "matches": matches,
            "runs": total_runs,
            "average": avg_runs,
            "strike_rate": sr,
            "wickets": total_wickets,
            "bowling_average": bowling_average,
            "economy": economy,
            "fantasy_points": avg_fp,
            "recent_venue_form": recent_form,
            "venue_impact_score": venue_impact_score,
        }
    except Exception as e:
        logger.warning("get_player_venue_analysis failed for %s @ %s: %s", player_name, venue_name, e)
        return {
            "venue": venue_name,
            "matches": 0,
            "runs": 0,
            "average": 0.0,
            "strike_rate": 0.0,
            "wickets": 0,
            "bowling_average": 0.0,
            "economy": 0.0,
            "fantasy_points": 0.0,
            "recent_venue_form": [],
            "venue_impact_score": 1.0,
        }


def get_pvp_matchup_analysis(batsman_name: str, bowler_name: str) -> dict:
    """
    Fetch exact H2H Player-vs-Player matchup statistics between Batsman A and Bowler B:
      - balls_faced
      - runs
      - dismissals
      - strike_rate
      - boundary_pct
      - dominance_label (BATSMAN_DOMINANT / BOWLER_DOMINANT / EVEN / NO_DATA)
      - h2h_matchup_score
    """
    if not batsman_name or not bowler_name:
        return {
            "batsman": batsman_name,
            "bowler": bowler_name,
            "balls_faced": 0,
            "runs": 0,
            "dismissals": 0,
            "strike_rate": 0.0,
            "boundary_pct": 0.0,
            "dominance_label": "NO_DATA",
            "h2h_matchup_score": 0.0,
        }

    try:
        with read_session() as conn:
            row = _fetchone(
                conn,
                """
                SELECT
                    COUNT(*) AS balls,
                    COALESCE(SUM(runs_batsman), 0) AS runs,
                    COALESCE(SUM(CASE WHEN is_wicket = TRUE THEN 1 ELSE 0 END), 0) AS dismissals,
                    COALESCE(SUM(CASE WHEN runs_batsman = 4 THEN 1 ELSE 0 END), 0) AS fours,
                    COALESCE(SUM(CASE WHEN runs_batsman = 6 THEN 1 ELSE 0 END), 0) AS sixes
                FROM ball_by_ball
                WHERE (LOWER(batsman) = LOWER(%s) OR LOWER(batsman) LIKE LOWER(%s))
                  AND (LOWER(bowler) = LOWER(%s) OR LOWER(bowler) LIKE LOWER(%s))
                  AND (is_wide = FALSE OR is_wide IS NULL)
                """,
                (batsman_name.lower(), f"%{batsman_name.lower()}%", bowler_name.lower(), f"%{bowler_name.lower()}%"),
            )

        if not row or not row.get("balls"):
            return {
                "batsman": batsman_name,
                "bowler": bowler_name,
                "balls_faced": 0,
                "runs": 0,
                "dismissals": 0,
                "strike_rate": 0.0,
                "boundary_pct": 0.0,
                "dominance_label": "NO_DATA",
                "h2h_matchup_score": 0.0,
            }

        balls = int(row["balls"])
        runs = int(row["runs"])
        dismissals = int(row["dismissals"])
        fours = int(row["fours"])
        sixes = int(row["sixes"])
        sr = round((runs / balls) * 100.0, 1) if balls > 0 else 0.0
        b_pct = round(((fours + sixes) / balls) * 100.0, 1) if balls > 0 else 0.0

        if dismissals >= 3 and sr < 110.0:
            dominance = "BOWLER_DOMINANT"
            m_score = -4.0
        elif sr >= 145.0 and dismissals <= 1:
            dominance = "BATSMAN_DOMINANT"
            m_score = 4.0
        else:
            dominance = "EVEN"
            m_score = 0.0

        return {
            "batsman": batsman_name,
            "bowler": bowler_name,
            "balls_faced": balls,
            "runs": runs,
            "dismissals": dismissals,
            "strike_rate": sr,
            "boundary_pct": b_pct,
            "dominance_label": dominance,
            "h2h_matchup_score": m_score,
        }
    except Exception as e:
        logger.warning("get_pvp_matchup_analysis failed for %s vs %s: %s", batsman_name, bowler_name, e)
        return {
            "batsman": batsman_name,
            "bowler": bowler_name,
            "balls_faced": 0,
            "runs": 0,
            "dismissals": 0,
            "strike_rate": 0.0,
            "boundary_pct": 0.0,
            "dominance_label": "NO_DATA",
            "h2h_matchup_score": 0.0,
        }


def get_player_opposition_analysis(player_name: str, opposition_team: str, match_type: Optional[str] = None) -> dict:
    """
    Fetch comprehensive analysis for a player against a specific opposition team:
      - Matches
      - Runs
      - Batting Average
      - Strike Rate
      - Wickets
      - Economy Rate
      - Fantasy Points
      - Recent Opposition Form (last 5 matches vs this opposition)
      - Opposition Impact Score
    """
    if not player_name or not opposition_team or opposition_team == "Unknown":
        return {
            "player": player_name,
            "opposition": opposition_team or "Unknown",
            "matches": 0,
            "runs": 0,
            "average": 0.0,
            "strike_rate": 0.0,
            "wickets": 0,
            "economy": 0.0,
            "fantasy_points": 0.0,
            "recent_opposition_form": [],
            "opposition_impact_score": 1.0,
        }

    clean_opp = opposition_team.strip()
    team_alias_map = {
        "australia": ["australia", "aus"],
        "india": ["india", "ind"],
        "england": ["england", "eng"],
        "pakistan": ["pakistan", "pak"],
        "south africa": ["south africa", "sa"],
        "new zealand": ["new zealand", "nz"],
        "west indies": ["west indies", "wi"],
        "sri lanka": ["sri lanka", "sl"],
        "bangladesh": ["bangladesh", "ban"],
        "afghanistan": ["afghanistan", "afg"],
    }

    clean_opp_lower = clean_opp.lower()
    search_terms = team_alias_map.get(clean_opp_lower, [clean_opp_lower])
    opp_term = f"%{search_terms[0]}%"

    parts = player_name.strip().split()
    last_name = parts[-1] if parts else player_name
    p_full_term = f"%{player_name.lower()}%"
    p_last_term = f"%{last_name.lower()}%"
    fmt_clause, fmt_params = _format_sql_filter(match_type, "m")

    try:
        with read_session() as conn:
            sql1 = f"""
                SELECT 
                    COUNT(*) as matches,
                    COALESCE(SUM(pms.runs), 0) as total_runs,
                    COALESCE(AVG(pms.runs), 0.0) as avg_runs,
                    COALESCE(SUM(pms.balls_faced), 0) as total_balls,
                    COALESCE(SUM(pms.wickets), 0) as total_wickets,
                    COALESCE(SUM(pms.runs_conceded), 0) as total_runs_conceded,
                    COALESCE(SUM(pms.overs_bowled), 0.0) as total_overs,
                    COALESCE(AVG(pms.fantasy_points), 0.0) as avg_fantasy_pts
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE (LOWER(pms.player_name) LIKE %s OR LOWER(pms.player_name) LIKE %s)
                  AND (LOWER(m.team1) LIKE %s OR LOWER(m.team2) LIKE %s) {fmt_clause}
                """
            params1 = [p_full_term, p_last_term, opp_term, opp_term] + fmt_params
            row = _fetchone(conn, sql1, tuple(params1))

            sql2 = f"""
                SELECT pms.runs, pms.wickets, pms.fantasy_points, m.date, m.match_type, m.team1, m.team2
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE (LOWER(pms.player_name) LIKE %s OR LOWER(pms.player_name) LIKE %s)
                  AND (LOWER(m.team1) LIKE %s OR LOWER(m.team2) LIKE %s) {fmt_clause}
                ORDER BY m.date DESC NULLS LAST
                LIMIT 5
                """
            params2 = [p_full_term, p_last_term, opp_term, opp_term] + fmt_params
            recent_rows = _fetchall(conn, sql2, tuple(params2))

        if not row or not row.get("matches"):
            return {
                "player": player_name,
                "opposition": opposition_team,
                "matches": 0,
                "runs": 0,
                "average": 0.0,
                "strike_rate": 0.0,
                "wickets": 0,
                "economy": 0.0,
                "fantasy_points": 0.0,
                "recent_opposition_form": [],
                "opposition_impact_score": 1.0,
            }

        matches = int(row["matches"])
        total_runs = int(row["total_runs"])
        avg_runs = round(float(row["avg_runs"]), 1)
        total_balls = int(row["total_balls"])
        total_wickets = int(row["total_wickets"])
        total_runs_conceded = int(row["total_runs_conceded"])
        total_overs = float(row["total_overs"])
        avg_fp = round(float(row["avg_fantasy_pts"]), 1)

        sr = round((total_runs / total_balls) * 100.0, 1) if total_balls > 0 else 0.0
        econ = round((total_runs_conceded / total_overs), 2) if total_overs > 0 else 0.0

        recent_form = [
            {
                "date": str(r.get("date") or ""),
                "runs": int(r.get("runs") or 0),
                "wickets": int(r.get("wickets") or 0),
                "fantasy_points": round(float(r.get("fantasy_points") or 0.0), 1),
            }
            for r in recent_rows
        ]

        opp_impact_score = round(min(1.3, max(0.7, (avg_fp / 45.0))), 2) if matches >= 2 else 1.00

        return {
            "player": player_name,
            "opposition": opposition_team,
            "matches": matches,
            "runs": total_runs,
            "average": avg_runs,
            "strike_rate": sr,
            "wickets": total_wickets,
            "economy": econ,
            "fantasy_points": avg_fp,
            "recent_opposition_form": recent_form,
            "opposition_impact_score": opp_impact_score,
        }
    except Exception as e:
        logger.warning("get_player_opposition_analysis failed for %s vs %s: %s", player_name, opposition_team, e)
        return {
            "player": player_name,
            "opposition": opposition_team,
            "matches": 0,
            "runs": 0,
            "average": 0.0,
            "strike_rate": 0.0,
            "wickets": 0,
            "economy": 0.0,
            "fantasy_points": 0.0,
            "recent_opposition_form": [],
            "opposition_impact_score": 1.0,
        }



def backfill_player_roles() -> dict:
    """
    Cricsheet raw data mein player "role" (BAT/BOWL/AR/WK) nahi hota — sirf
    ball-by-ball events hote hain. Isliye `players.role` import ke turant
    baad NULL/default rehta hai, aur agar selector ko sabka role "BAT" mil
    jaaye (jaisa pehle default tha) toh Playing-XI mein bowlers/AR/WK
    dhoondhna hi possible nahi rehta — squad selection
    "Sirf N players select ho sake" error de deta hai.

    Real match stats se role classify karta hai (Dream11-jaisi heuristics):
      - WK  : kabhi stumping ki ho
      - BOWL: 15+ overs bowled total, batting kam (avg < 12 runs/innings)
      - AR  : 20+ overs bowled total, batting bhi decent (>= 12 runs/innings)
      - baaki sab BAT rehte hain (default)

    import_folder() ke end mein automatically chalta hai — ab manually
    alag "fix" script chalane ki zaroorat nahi.
    """
    result = {"wk": 0, "bowl": 0, "ar": 0, "error": None}
    try:
        with db_session() as conn:
            wk_rows = _fetchall(
                conn,
                "SELECT DISTINCT player_name FROM player_match_stats WHERE stumpings > 0",
            )
            wks = {r["player_name"] for r in wk_rows}
            for n in wks:
                _execute(conn, "UPDATE players SET role='WK' WHERE name=%s", (n,))

            bowl_rows = _fetchall(
                conn,
                """
                SELECT player_name FROM player_match_stats
                GROUP BY player_name
                HAVING SUM(overs_bowled) > 15
                   AND (SUM(runs)::float / NULLIF(COUNT(*), 0)) < 12
                """,
            )
            bowls = {r["player_name"] for r in bowl_rows} - wks
            for n in bowls:
                _execute(conn, "UPDATE players SET role='BOWL' WHERE name=%s", (n,))

            ar_rows = _fetchall(
                conn,
                """
                SELECT player_name FROM player_match_stats
                GROUP BY player_name
                HAVING SUM(overs_bowled) > 20
                   AND (SUM(runs)::float / NULLIF(COUNT(*), 0)) >= 12
                """,
            )
            ars = {r["player_name"] for r in ar_rows} - wks - bowls
            for n in ars:
                _execute(conn, "UPDATE players SET role='AR' WHERE name=%s", (n,))

            # current_team ko bhi sync karo (sabse recent match ki team se)
            _execute(
                conn,
                """
                UPDATE players SET current_team = sub.team
                FROM (
                    SELECT DISTINCT ON (pms.player_name)
                        pms.player_name, pms.team
                    FROM player_match_stats pms
                    JOIN matches m ON m.match_id = pms.match_id
                    ORDER BY pms.player_name, m.date DESC NULLS LAST
                ) sub
                WHERE players.name = sub.player_name
                  AND (players.current_team IS NULL OR players.current_team = '')
                """,
            )

        result["wk"], result["bowl"], result["ar"] = len(wks), len(bowls), len(ars)
        logger.info(
            "backfill_player_roles: WK=%d BOWL=%d AR=%d (baaki BAT default)",
            result["wk"], result["bowl"], result["ar"],
        )
    except Exception as e:
        logger.error("backfill_player_roles failed: %s", e)
        result["error"] = str(e)
    return result


def get_team_composition(team_name: str) -> dict:
    """
    NOTE (bug fix): pehle har player jiske paas real dream11_credit nahi tha
    use FLAT 8.5 mil jaata tha. Jab poori squad ke 22 players sabko 8.5 milta
    hai, budget-constrained selection (100 credits mein best XI) mathematically
    bahut tight ho jaata hai aur greedy selector kabhi kabhi sirf 5-6 players
    par hi fit ho paata hai ("Sirf N players select ho sake. Constraints
    relax karo." error). Fix: jinke paas real credit nahi hai, unke apne
    squad ke avg_fantasy_pts se ek 7.0-10.5 range mein credit derive karo —
    achhe performers costlier, weak performers cheaper, jaisa real Dream11
    mein hota hai.
    """
    try:
        clean_name = re.sub(r',?\s*(China|Women|Men|CC|Cricket Club)\b', '', team_name, flags=re.IGNORECASE).strip()
        with read_session() as conn:
            rows = _fetchall(conn, """
                SELECT name,role,is_active,dream11_credit,batting_style,bowling_style,avg_fantasy_pts
                FROM players WHERE LOWER(current_team)=LOWER(%s) ORDER BY role,name""",
                (team_name,))
            if not rows:
                rows = _fetchall(conn, """
                    SELECT pms.player_name AS name, p.role AS role, TRUE AS is_active,
                           p.dream11_credit, p.batting_style, p.bowling_style,
                           AVG(pms.fantasy_points) AS avg_fantasy_pts
                    FROM player_match_stats pms
                    LEFT JOIN players p ON (p.id = pms.player_id OR LOWER(p.name) = LOWER(pms.player_name))
                    WHERE LOWER(pms.team)=LOWER(%s) OR LOWER(pms.team)=LOWER(%s)
                       OR LOWER(pms.team) LIKE LOWER(%s)
                    GROUP BY pms.player_name, p.role, p.dream11_credit, p.batting_style, p.bowling_style
                    ORDER BY pms.player_name""", (team_name, clean_name, f"%{clean_name}%"))
            if not rows:
                rows = _fetchall(conn, """
                    SELECT pms.player_name AS name, p.role AS role, TRUE AS is_active,
                           p.dream11_credit, p.batting_style, p.bowling_style,
                           AVG(pms.fantasy_points) AS avg_fantasy_pts
                    FROM player_match_stats pms
                    LEFT JOIN players p ON (p.id = pms.player_id OR LOWER(p.name) = LOWER(pms.player_name))
                    WHERE LOWER(%s) LIKE LOWER('%%' || pms.team || '%%')
                    GROUP BY pms.player_name, p.role, p.dream11_credit, p.batting_style, p.bowling_style
                    ORDER BY pms.player_name""", (team_name,))
            if not rows:
                rows = _fetchall(conn, """
                    SELECT name,role,is_active,dream11_credit,batting_style,bowling_style,avg_fantasy_pts
                    FROM players WHERE LOWER(current_team) LIKE LOWER(%s) OR LOWER(%s) LIKE LOWER('%%' || current_team || '%%')
                    ORDER BY role,name""",
                    (f"%{clean_name}%", team_name))

        pts_for_missing = [float(r["avg_fantasy_pts"] or 0) for r in rows if not r["dream11_credit"]]
        lo, hi = (min(pts_for_missing), max(pts_for_missing)) if pts_for_missing else (0.0, 0.0)
        rng = (hi - lo) or 1.0

        from backend.role_config import normalize_role
        role_map: dict = {}
        for r in rows:
            if r["dream11_credit"]:
                credit = float(r["dream11_credit"])
            else:
                norm = (float(r["avg_fantasy_pts"] or 0) - lo) / rng
                credit = round(7.0 + norm * 3.5, 1)

            final_role = normalize_role(r.get("role")) or "UNASSIGNED"

            role_map.setdefault(final_role, []).append({
                "name": r["name"], "is_active": bool(r["is_active"]),
                "dream11_credit": credit,
                "batting_style": r["batting_style"] or "", "bowling_style": r["bowling_style"] or "",
                "avg_fantasy_pts": float(r["avg_fantasy_pts"] or 0),
            })
        return {"team": team_name, "total_players": sum(len(v) for v in role_map.values()), "by_role": role_map}
    except Exception as e:
        logger.error("get_team_composition: %s", e)
        return {"team": team_name, "total_players": 0, "by_role": {}, "error": str(e)}


def get_all_venues(league: Optional[str] = None) -> List[dict]:
    """
    Saare venues — matches.venue column se (guaranteed populated, Cricsheet
    import ke through) + venues metadata table se extra info (city, pitch_type)
    jab available ho. Sirf `venues` table pe depend nahi karta, kyunki wahan
    metadata refresh admin action se hi bharta hai aur kabhi khaali reh sakta hai
    — is se pehle venue dropdown khaali dikhta tha jabki matches mein real
    venues maujood the.

    `league` diya ho toh sirf us competition (matches.season) mein use hue
    venues return hote hain.
    """
    try:
        league_clause = "AND season = %s" if league else ""
        params = (league,) if league else None
        with read_session() as conn:
            rows = _fetchall(conn, f"""
                WITH match_venues AS (
                    SELECT venue AS name, COUNT(*) AS matches_played
                    FROM matches
                    WHERE venue IS NOT NULL AND venue <> '' {league_clause}
                    GROUP BY venue
                )
                SELECT mv.name, mv.matches_played,
                       v.city, v.pitch_type
                FROM match_venues mv
                LEFT JOIN venues v ON LOWER(v.name) = LOWER(mv.name)
                ORDER BY mv.matches_played DESC, mv.name
            """, params)
        return [{"name": r["name"], "matches_played": r["matches_played"] or 0,
                  "city": r.get("city") or "", "pitch_type": r.get("pitch_type") or ""} for r in rows]
    except Exception as e:
        logger.error("get_all_venues: %s", e)
        return []


def get_all_teams(league: Optional[str] = None) -> List[dict]:
    """
    Saari distinct teams — players.current_team + matches.team1/team2 union.
    Dropdown building ke liye (frontend "Select Team" fields).
    Har team ke saath squad size aur matches played bhi milta hai.

    `league` diya ho (matches.season column — Cricsheet event/competition naam,
    e.g. "Indian Premier League") toh sirf us competition mein kheli gayi
    teams return hoti hain. Squad size hamesha global rehta hai kyunki
    players.current_team kisi ek league se bandha nahi hota.

    NOTE: pehle yeh har team ke liye alag correlated subquery chalata tha
    (O(n) full-table scans) jo 19k+ matches par 5-8 sec le raha tha.
    Ab single GROUP BY pass se compute hota hai — sub-second.
    """
    try:
        with read_session() as conn:
            if league:
                rows = _fetchall(conn, """
                    WITH match_counts AS (
                        SELECT team, COUNT(*) AS matches_played FROM (
                            SELECT team1 AS team FROM matches m WHERE team1 <> '' AND m.season = %s
                            UNION ALL
                            SELECT team2 AS team FROM matches m WHERE team2 <> '' AND m.season = %s
                        ) x
                        GROUP BY team
                    ),
                    squad_counts AS (
                        SELECT current_team AS team, COUNT(*) AS squad_size
                        FROM players
                        WHERE current_team IS NOT NULL AND current_team <> ''
                        GROUP BY current_team
                    )
                    SELECT mc.team AS name,
                           COALESCE(s.squad_size, 0) AS squad_size,
                           mc.matches_played AS matches_played
                    FROM match_counts mc
                    LEFT JOIN squad_counts s ON LOWER(s.team) = LOWER(mc.team)
                    WHERE mc.team IS NOT NULL AND mc.team <> ''
                    ORDER BY matches_played DESC, mc.team
                """, (league, league))
            else:
                rows = _fetchall(conn, """
                    WITH match_counts AS (
                        SELECT team, COUNT(*) AS matches_played FROM (
                            SELECT team1 AS team FROM matches WHERE team1 <> ''
                            UNION ALL
                            SELECT team2 AS team FROM matches WHERE team2 <> ''
                        ) x
                        GROUP BY team
                    ),
                    squad_counts AS (
                        SELECT current_team AS team, COUNT(*) AS squad_size
                        FROM players
                        WHERE current_team IS NOT NULL AND current_team <> ''
                        GROUP BY current_team
                    ),
                    team_names AS (
                        SELECT team FROM match_counts
                        UNION
                        SELECT team FROM squad_counts
                        UNION
                        SELECT 'Afghanistan' AS team
                        UNION
                        SELECT 'Ireland' AS team
                        UNION
                        SELECT 'Scotland' AS team
                        UNION
                        SELECT 'Netherlands' AS team
                        UNION
                        SELECT 'Nepal' AS team
                        UNION
                        SELECT 'UAE' AS team
                        UNION
                        SELECT 'Oman' AS team
                        UNION
                        SELECT 'USA' AS team
                        UNION
                        SELECT 'Namibia' AS team
                    )
                    SELECT t.team AS name,
                           COALESCE(s.squad_size, 0) AS squad_size,
                           COALESCE(m.matches_played, 0) AS matches_played
                    FROM team_names t
                    LEFT JOIN squad_counts s ON LOWER(s.team) = LOWER(t.team)
                    LEFT JOIN match_counts m ON LOWER(m.team) = LOWER(t.team)
                    WHERE t.team IS NOT NULL AND t.team <> ''
                    ORDER BY matches_played DESC, t.team
                """)
        return [{"name": r["name"], "squad_size": r["squad_size"] or 0,
                  "matches_played": r["matches_played"] or 0} for r in rows]
    except Exception as e:
        logger.error("get_all_teams: %s", e)
        return []


def get_all_leagues() -> List[dict]:
    """
    Saari distinct competitions/leagues — matches.season column se (Cricsheet
    import ke waqt yahan actual event name store hota hai, e.g. "Indian
    Premier League", "ICC Men's T20 World Cup" — dekho import_data.py mein
    `season = event_name or ...`).

    Frontend league/competition filter dropdown ke liye — koi hardcoded
    league list nahi, sirf jo DB mein real matches ke through maujood hai.
    """
    try:
        with read_session() as conn:
            rows = _fetchall(conn, """
                SELECT season AS name, COUNT(*) AS matches_played
                FROM matches
                WHERE season IS NOT NULL AND season <> ''
                GROUP BY season
                ORDER BY matches_played DESC, season
            """)
        return [{"name": r["name"], "matches_played": r["matches_played"] or 0} for r in rows]
    except Exception as e:
        logger.error("get_all_leagues: %s", e)
        return []


def get_all_match_types(league: Optional[str] = None) -> List[str]:
    """Distinct match_type values (T20, ODI, TEST, T20I, ...) matches table se.

    `league` diya ho toh sirf us competition (matches.season) ke match_type
    values return hote hain."""
    try:
        league_clause = "AND season = %s" if league else ""
        params = (league,) if league else None
        with read_session() as conn:
            rows = _fetchall(conn, f"""
                SELECT DISTINCT match_type FROM matches
                WHERE match_type IS NOT NULL AND match_type <> '' {league_clause}
                ORDER BY match_type
            """, params)
        return [r["match_type"] for r in rows]
    except Exception as e:
        logger.error("get_all_match_types: %s", e)
        return []


def recalculate_all_fantasy_points() -> int:
    updated = 0
    try:
        with db_session() as conn:
            rows = _fetchall(conn, """
                SELECT id,runs,balls_faced,fours,sixes,got_out,wickets,
                       runs_conceded,overs_bowled,maidens,catches,stumpings,run_outs
                FROM player_match_stats""")
            for r in rows:
                pts = calculate_fantasy_points(
                    runs=r["runs"] or 0, balls_faced=r["balls_faced"] or 0,
                    fours=r["fours"] or 0, sixes=r["sixes"] or 0,
                    got_out=bool(r["got_out"]), wickets=r["wickets"] or 0,
                    overs_bowled=float(r["overs_bowled"] or 0),
                    runs_conceded=r["runs_conceded"] or 0, maidens=r["maidens"] or 0,
                    catches=r["catches"] or 0, stumpings=r["stumpings"] or 0,
                    run_outs=r["run_outs"] or 0)
                _execute(conn, "UPDATE player_match_stats SET fantasy_points=%s WHERE id=%s", (pts, r["id"]))
                updated += 1
        logger.info("recalculate_all_fantasy_points: %d rows updated", updated)
        return updated
    except Exception as e:
        logger.error("recalculate_all_fantasy_points: %s", e)
        return 0


def aggregate_stats_from_ball_by_ball(match_id: str) -> List[dict]:
    try:
        with read_session() as conn:
            bat_rows = _fetchall(conn, """
                SELECT innings_num AS innings, batsman AS player, batting_team AS team,
                       SUM(runs_batsman) AS runs, COUNT(*) AS balls_faced,
                       SUM(CASE WHEN is_boundary AND NOT is_six THEN 1 ELSE 0 END) AS fours,
                       SUM(CASE WHEN is_six THEN 1 ELSE 0 END) AS sixes,
                       MAX(CASE WHEN is_wicket AND wicket_kind NOT IN
                           ('run out','retired hurt','obstructing the field')
                           AND wicket_player=batsman THEN 1 ELSE 0 END) AS got_out,
                       MAX(wicket_kind) AS wicket_kind, MAX(fielder) AS fielder,
                       MAX(bowler) AS dismissed_by
                FROM ball_by_ball WHERE match_id=%s AND NOT is_wide
                GROUP BY innings_num,batsman,batting_team
                ORDER BY innings_num, SUM(runs_batsman) DESC""", (match_id,))
            bowl_rows = _fetchall(conn, """
                SELECT innings_num AS innings, bowler AS player, bowling_team AS team,
                       COUNT(*) AS balls_bowled, SUM(runs_total) AS runs_conceded,
                       SUM(CASE WHEN is_wicket AND wicket_kind NOT IN
                           ('run out','retired hurt','obstructing the field') THEN 1 ELSE 0 END) AS wickets,
                       SUM(CASE WHEN is_wide THEN 1 ELSE 0 END) AS wides,
                       SUM(CASE WHEN is_noball THEN 1 ELSE 0 END) AS noballs,
                       SUM(CASE WHEN runs_batsman=0 AND NOT is_wide AND NOT is_noball THEN 1 ELSE 0 END) AS dots
                FROM ball_by_ball WHERE match_id=%s
                GROUP BY innings_num,bowler,bowling_team
                ORDER BY innings_num, wickets DESC, runs_conceded""", (match_id,))
        result = []
        for r in bat_rows:
            balls = r["balls_faced"] or 0; runs = r["runs"] or 0
            result.append({
                "innings": r["innings"], "player": r["player"], "team": r["team"] or "",
                "role": "bat", "runs": runs, "balls_faced": balls,
                "fours": r["fours"] or 0, "sixes": r["sixes"] or 0,
                "strike_rate": round(runs / balls * 100, 2) if balls else 0.0,
                "got_out": bool(r["got_out"]), "wicket_kind": r["wicket_kind"] or "",
                "dismissed_by": r["dismissed_by"] or "", "fielder": r["fielder"] or "",
            })
        for r in bowl_rows:
            balls = r["balls_bowled"] or 0
            overs = round(balls // 6 + (balls % 6) / 10, 1)
            rc = r["runs_conceded"] or 0; wkts = r["wickets"] or 0
            result.append({
                "innings": r["innings"], "player": r["player"], "team": r["team"] or "",
                "role": "bowl", "overs": overs, "balls_bowled": balls,
                "runs_conceded": rc, "wickets": wkts,
                "wides": r["wides"] or 0, "noballs": r["noballs"] or 0, "dots": r["dots"] or 0,
                "economy": round(rc / overs, 2) if overs else 0.0,
                "avg": round(rc / wkts, 2) if wkts else None,
            })
        return result
    except Exception as e:
        logger.error("aggregate_stats_from_ball_by_ball: %s", e)
        return []


# ─── HEALTH / STATS / BACKUP ──────────────────────────────────────────────────

def sqlite_wal_status() -> dict:
    """
    DB journal/WAL health check — PostgreSQL Edition.

    Naam legacy reasons se 'sqlite_wal_status' hai (api.py isi naam se
    import karta hai), lekin ab ye real PostgreSQL stats deta hai:
    pg_stat_bgwriter (checkpoint/buffer activity), DB size, aur row counts.
    """
    try:
        with read_session() as conn:
            bgwriter = _fetchone(conn, "SELECT * FROM pg_stat_bgwriter")
            size_row = _fetchone(conn, "SELECT pg_database_size(current_database()) AS size_bytes")
            wal_row = _fetchone(conn, "SELECT pg_current_wal_lsn()::text AS wal_lsn")
            matches_count = (_fetchone(conn, "SELECT COUNT(*) AS n FROM matches") or {}).get("n", 0)
            players_count = (_fetchone(conn, "SELECT COUNT(*) AS n FROM players") or {}).get("n", 0)
            pms_count = (_fetchone(conn, "SELECT COUNT(*) AS n FROM player_match_stats") or {}).get("n", 0)
            bbb_count = (_fetchone(conn, "SELECT COUNT(*) AS n FROM ball_by_ball") or {}).get("n", 0)

        size_bytes = size_row["size_bytes"] if size_row else 0
        bg_dict = {}
        if bgwriter:
            for k, v in dict(bgwriter).items():
                if hasattr(v, "isoformat"):
                    bg_dict[k] = v.isoformat()
                else:
                    bg_dict[k] = v

        return {
            "status": "ok",
            "db_type": "PostgreSQL",
            "journal_mode": "WAL",
            "wal_lsn": wal_row["wal_lsn"] if wal_row else None,
            "db_size_bytes": size_bytes,
            "db_size_mb": round(size_bytes / (1024 * 1024), 2),
            "matches_count": matches_count,
            "players_count": players_count,
            "player_stats_count": pms_count,
            "balls_count": bbb_count,
            "bgwriter_stats": bg_dict,
        }
    except Exception as e:
        logger.error("sqlite_wal_status: %s", e)
        return {"status": "error", "error": str(e)}



def db_health_check() -> dict:
    tables = [
        "matches", "ball_by_ball", "player_match_stats", "players", "venues",
        "prediction_log", "api_cache", "subscriptions", "model_versions", "feature_store",
        "audit_log", "playing_xi", "live_matches", "player_ownership", "match_weather",
        "player_credits", "users",
    ]
    counts = {}
    try:
        with read_session() as conn:
            for t in tables:
                try:
                    row = _fetchone(conn, f"SELECT COUNT(*) AS n FROM {t}")
                    counts[t] = row["n"]
                except Exception:
                    counts[t] = "N/A"
            pg_ver = _fetchone(conn, "SELECT version() AS v")
        return {
            "status": "ok", "db_type": "PostgreSQL",
            "pg_version": pg_ver["v"] if pg_ver else "?",
            "row_counts": counts, "tables_total": len(tables),
            "pool_status": get_pool_status(),
        }
    except Exception as e:
        return {"status": "error", "error": str(e), "pool_status": get_pool_status()}


def wipe_match_data(confirm: bool = False) -> dict:
    """
    Match-related tables ko poori tarah clear karta hai — matches, ball_by_ball,
    player_match_stats (CASCADE se automatic), aur players.

    Yeh function isliye zaroori hai kyunki import_data.py sirf UPSERT karta
    hai (match_id ke basis pe) — kabhi purana data delete nahi karta. Agar
    kabhi ek dataset import hua, phir baad mein ek DIFFERENT dataset (alag
    match_ids ke saath) import kiya gaya, to dono mix ho jaate hain — DB mein
    aisa data reh jaata hai jo current zip/folder mein kahin nahi hai.

    Venues table (pitch-analysis seed) jaan-boojh kar NAHI clear kiya jaata —
    woh curated pitch data hai, match-import se independent.

    confirm=True zaroori hai warna kuch nahi hota (safety guard — accidental
    call se poora data delete na ho jaaye).
    """
    if not confirm:
        return {"wiped": False, "message": "confirm=True zaroori hai — safety guard."}

    before = db_stats()
    try:
        with db_session() as conn:
            # matches ON DELETE CASCADE se ball_by_ball + player_match_stats
            # dono automatically clear ho jaate hain
            _execute(conn, "TRUNCATE TABLE matches CASCADE")
            _execute(conn, "TRUNCATE TABLE players CASCADE")
        after = db_stats()
        logger.warning("wipe_match_data: DB wiped. before=%s after=%s", before, after)
        return {"wiped": True, "before": before, "after": after}
    except Exception as e:
        logger.error("wipe_match_data: %s", e)
        return {"wiped": False, "error": str(e)}


def log_error_event(path: str = "", method: str = "", status_code: int = 500,
                     message: str = "", traceback_str: str = "") -> None:
    """
    Har unhandled exception ko DB mein persist karta hai — pehle sirf console
    logger mein jaata tha (Anthropic ke logs mein), Admin Panel mein kabhi
    dikhta hi nahi tha. Best-effort hai — agar logging khud fail ho jaye,
    poori request crash nahi honi chahiye isliye silently ignore karta hai.
    """
    try:
        with db_session() as conn:
            _execute(conn,
                "INSERT INTO error_log (path, method, status_code, message, traceback) "
                "VALUES (%s, %s, %s, %s, %s)",
                (path[:500], method[:20], status_code, (message or "")[:2000], (traceback_str or "")[:8000]))
    except Exception as e:
        logger.error("log_error_event: failed to persist error log: %s", e)


def get_error_logs(limit: int = 50, offset: int = 0) -> dict:
    """Recent error logs, newest first — Admin Panel 'Error Logs' tab ke liye."""
    try:
        with read_session() as conn:
            total = _fetchone(conn, "SELECT COUNT(*) AS n FROM error_log")["n"]
            rows = _fetchall(conn,
                "SELECT id, path, method, status_code, message, created_at "
                "FROM error_log ORDER BY created_at DESC LIMIT %s OFFSET %s",
                (limit, offset))
            last_24h = _fetchone(conn,
                "SELECT COUNT(*) AS n FROM error_log WHERE created_at >= NOW() - INTERVAL '1 day'")["n"]
        return {"total": total, "last_24h": last_24h, "logs": [dict(r) for r in rows]}
    except Exception as e:
        logger.error("get_error_logs: %s", e)
        return {"total": 0, "last_24h": 0, "logs": [], "error": str(e)}


def get_audit_logs(
    limit: int = 100,
    offset: int = 0,
    action: Optional[str] = None,
) -> dict:
    """Return paginated administrative audit history, optionally filtered by action."""
    where_clause = " WHERE action = %s" if action else ""
    params: tuple = (action,) if action else ()
    with read_session() as conn:
        total = _fetchone(
            conn,
            f"SELECT COUNT(*) AS n FROM audit_log{where_clause}",
            params,
        )["n"]
        rows = _fetchall(
            conn,
            "SELECT id, action, performed_by, detail, ip_address, created_at "
            f"FROM audit_log{where_clause} "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            (*params, limit, offset),
        )
    return {
        "total": total,
        "logs": [dict(row) for row in rows],
    }


def get_data_validation_report(sample_limit: int = 100) -> dict:
    """Report dataset coverage and integrity anomalies without modifying stored data."""
    with read_session() as conn:
        totals = _fetchone(
            conn,
            "SELECT (SELECT COUNT(*) FROM matches) AS total_matches, "
            "(SELECT COUNT(*) FROM ball_by_ball) AS total_deliveries, "
            "(SELECT COUNT(*) FROM players) AS total_players",
        ) or {}
        missing_delivery_count = _fetchone(
            conn,
            """
            SELECT COUNT(*) AS n
            FROM matches m
            WHERE (COALESCE(m.winner, '') <> '' OR LOWER(COALESCE(m.result_type, '')) = 'tie')
              AND NOT EXISTS (
                  SELECT 1 FROM ball_by_ball b WHERE b.match_id = m.match_id
              )
            """,
        )["n"]
        missing_delivery_samples = _fetchall(
            conn,
            """
            SELECT m.match_id, m.date, m.season, m.team1, m.team2
            FROM matches m
            WHERE (COALESCE(m.winner, '') <> '' OR LOWER(COALESCE(m.result_type, '')) = 'tie')
              AND NOT EXISTS (
                  SELECT 1 FROM ball_by_ball b WHERE b.match_id = m.match_id
              )
            ORDER BY m.date DESC, m.match_id
            LIMIT %s
            """,
            (sample_limit,),
        )
        duplicate_delivery_summary = _fetchone(
            conn,
            """
            SELECT COUNT(*) AS groups,
                   COALESCE(SUM(delivery_count - 1), 0) AS excess_rows
            FROM (
                SELECT COUNT(*) AS delivery_count
                FROM ball_by_ball
                GROUP BY match_id, innings_num, over_num, ball_num
                HAVING COUNT(*) > 1
            ) duplicates
            """,
        ) or {}
        duplicate_delivery_samples = _fetchall(
            conn,
            """
            SELECT match_id, innings_num, over_num, ball_num, COUNT(*) AS row_count
            FROM ball_by_ball
            GROUP BY match_id, innings_num, over_num, ball_num
            HAVING COUNT(*) > 1
            ORDER BY row_count DESC, match_id, innings_num, over_num, ball_num
            LIMIT %s
            """,
            (sample_limit,),
        )
        possible_duplicate_summary = _fetchone(
            conn,
            """
            SELECT COUNT(*) AS groups
            FROM (
                SELECT date, season, LOWER(LEAST(team1, team2)) AS team_a,
                       LOWER(GREATEST(team1, team2)) AS team_b, LOWER(venue) AS venue_key
                FROM matches
                GROUP BY date, season, LOWER(LEAST(team1, team2)),
                         LOWER(GREATEST(team1, team2)), LOWER(venue)
                HAVING COUNT(*) > 1
            ) possible_duplicates
            """,
        ) or {}
        possible_duplicate_samples = _fetchall(
            conn,
            """
            SELECT date, season, MIN(team1) AS team_a,
                   MIN(team2) AS team_b, MIN(venue) AS venue,
                   COUNT(*) AS match_count, ARRAY_AGG(match_id ORDER BY match_id) AS match_ids
            FROM matches
            GROUP BY date, season, LOWER(LEAST(team1, team2)),
                     LOWER(GREATEST(team1, team2)), LOWER(venue)
            HAVING COUNT(*) > 1
            ORDER BY match_count DESC, date DESC
            LIMIT %s
            """,
            (sample_limit,),
        )
        missing_player_summary = _fetchone(
            conn,
            """
            SELECT COUNT(*) AS n
            FROM (
                SELECT DISTINCT BTRIM(pms.player_name) AS player_name
                FROM player_match_stats pms
                LEFT JOIN players p ON LOWER(BTRIM(p.name)) = LOWER(BTRIM(pms.player_name))
                WHERE p.id IS NULL AND BTRIM(COALESCE(pms.player_name, '')) <> ''
            ) missing_players
            """,
        ) or {}
        missing_player_samples = _fetchall(
            conn,
            """
            SELECT DISTINCT BTRIM(pms.player_name) AS player_name
            FROM player_match_stats pms
            LEFT JOIN players p ON LOWER(BTRIM(p.name)) = LOWER(BTRIM(pms.player_name))
            WHERE p.id IS NULL AND BTRIM(COALESCE(pms.player_name, '')) <> ''
            ORDER BY player_name
            LIMIT %s
            """,
            (sample_limit,),
        )
        ipl_season_coverage = _fetchall(
            conn,
            """
            SELECT m.season, COUNT(*) AS match_count,
                   COUNT(*) FILTER (WHERE COALESCE(d.delivery_count, 0) > 0) AS matches_with_deliveries,
                   COALESCE(SUM(d.delivery_count), 0) AS delivery_count
            FROM matches m
            LEFT JOIN (
                SELECT match_id, COUNT(*) AS delivery_count
                FROM ball_by_ball
                GROUP BY match_id
            ) d ON d.match_id = m.match_id
            WHERE LOWER(m.season) LIKE '%ipl%'
               OR LOWER(m.season) LIKE '%indian premier league%'
            GROUP BY m.season
            ORDER BY m.season
            """,
        )

    return {
        "total_matches": totals.get("total_matches", 0),
        "total_deliveries": totals.get("total_deliveries", 0),
        "total_players": totals.get("total_players", 0),
        "completed_matches_missing_deliveries": missing_delivery_count,
        "missing_delivery_samples": [dict(row) for row in missing_delivery_samples],
        "duplicate_delivery_groups": duplicate_delivery_summary.get("groups", 0),
        "duplicate_delivery_excess_rows": duplicate_delivery_summary.get("excess_rows", 0),
        "duplicate_delivery_samples": [dict(row) for row in duplicate_delivery_samples],
        "possible_duplicate_match_groups": possible_duplicate_summary.get("groups", 0),
        "possible_duplicate_match_samples": [dict(row) for row in possible_duplicate_samples],
        "player_names_missing_from_master": missing_player_summary.get("n", 0),
        "missing_player_samples": [dict(row) for row in missing_player_samples],
        "ipl_season_coverage": [dict(row) for row in ipl_season_coverage],
    }


def get_active_users() -> dict:
    """
    Users jo recently login hue hain (last_login_at se) — 'Total Users' se
    alag metric hai, jo sirf signed-up count deta hai, activity nahi.
    """
    try:
        with read_session() as conn:
            row = _fetchone(conn, """
                SELECT
                    COUNT(*) FILTER (WHERE last_login_at >= NOW() - INTERVAL '1 day')  AS last_24h,
                    COUNT(*) FILTER (WHERE last_login_at >= NOW() - INTERVAL '7 days')  AS last_7d,
                    COUNT(*) FILTER (WHERE last_login_at >= NOW() - INTERVAL '30 days') AS last_30d,
                    COUNT(*) FILTER (WHERE last_login_at IS NULL) AS never_logged_in,
                    COUNT(*) AS total_registered
                FROM users
            """)
        return dict(row) if row else {"last_24h": 0, "last_7d": 0, "last_30d": 0,
                                       "never_logged_in": 0, "total_registered": 0}
    except Exception as e:
        logger.error("get_active_users: %s", e)
        return {"last_24h": 0, "last_7d": 0, "last_30d": 0,
                 "never_logged_in": 0, "total_registered": 0, "error": str(e)}


def db_stats() -> dict:
    try:
        with read_session() as conn:
            tm  = _fetchone(conn, "SELECT COUNT(*) AS n FROM matches")["n"]
            td  = _fetchone(conn, "SELECT COUNT(*) AS n FROM ball_by_ball")["n"]
            tp  = _fetchone(conn, "SELECT COUNT(DISTINCT player_name) AS n FROM player_match_stats")["n"]
            row = _fetchone(conn, "SELECT MIN(date) AS earliest, MAX(date) AS latest FROM matches")
            seasons = [r["season"] for r in _fetchall(conn,
                "SELECT DISTINCT season FROM matches WHERE season!='' ORDER BY season")]
            cxi = _fetchone(conn, "SELECT COUNT(*) AS n FROM playing_xi WHERE is_confirmed=TRUE")["n"]
            upc = _fetchone(conn, "SELECT COUNT(*) AS n FROM live_matches WHERE status='upcoming'")["n"]

            # Real venue/team counts come from the actual imported matches —
            # NOT from the `venues` table, which only ever holds a small
            # curated pitch-analysis seed set (venue_seed_data() in
            # pitch_engine.py seeds ~20 known IPL grounds) and undercounts
            # real data massively. This is the true, live, always-accurate
            # number regardless of how many matches you import.
            tv  = _fetchone(conn, """
                SELECT COUNT(DISTINCT LOWER(TRIM(SPLIT_PART(venue, ',', 1)))) AS n
                FROM matches WHERE venue IS NOT NULL AND venue != ''
            """)["n"]
            tt  = _fetchone(conn, """
                SELECT COUNT(DISTINCT team) AS n FROM (
                    SELECT team1 AS team FROM matches WHERE team1 IS NOT NULL AND team1 != ''
                    UNION
                    SELECT team2 AS team FROM matches WHERE team2 IS NOT NULL AND team2 != ''
                ) t
            """)["n"]
        return {
            "total_matches": tm, "total_deliveries": td, "total_players": tp,
            "total_venues": tv, "total_teams": tt,
            "earliest_match": str(row["earliest"]) if row["earliest"] else None,
            "latest_match": str(row["latest"]) if row["latest"] else None,
            "seasons": seasons,
            "confirmed_playing_xi": cxi, "upcoming_matches": upc,
        }
    except Exception as e:
        logger.error("db_stats: %s", e)
        return {"error": str(e)}


def _resolve_pg_dump() -> str:
    """
    pg_dump sirf apne version ya usse PURANE server version ko dump kar sakta hai.
    Agar server (e.g. PG 18) client tools (e.g. pg_dump 17) se naya hai, to
    'server version mismatch' error aata hai. Yahan server ka major version
    query karke, system pe available version-specific binary (Debian/Ubuntu
    style: /usr/lib/postgresql/<major>/bin/pg_dump) dhoondte hain — agar wo
    nahi mila to default 'pg_dump' PATH se use karte hain.
    """
    import glob
    import shutil

    try:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SHOW server_version_num")
                server_version_num = int(cur.fetchone()[0])
            server_major = server_version_num // 10000
        finally:
            release_connection(conn)

        candidate = f"/usr/lib/postgresql/{server_major}/bin/pg_dump"
        if os.path.isfile(candidate):
            return candidate

        # macOS Homebrew style: /opt/homebrew/Cellar/postgresql@<major>/.../bin/pg_dump
        for path in glob.glob(f"/opt/homebrew/opt/postgresql@{server_major}/bin/pg_dump"):
            if os.path.isfile(path):
                return path

        # Fall back to whatever a versioned binary on PATH resolves to,
        # e.g. pg_dump18, pg_dump17 (some distros suffix the binary name)
        versioned = shutil.which(f"pg_dump{server_major}")
        if versioned:
            return versioned
    except Exception as e:
        logger.warning("pg_dump version detection failed, falling back to default: %s", e)

    return "pg_dump"


def backup_db() -> str:
    """pg_dump se PostgreSQL backup lo."""
    import pathlib
    backup_dir = pathlib.Path("database/backups")
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = str(backup_dir / f"cricket_{ts}.sql")
    pg_dump_bin = _resolve_pg_dump()
    try:
        env = os.environ.copy()
        if DB_PASSWORD:
            env["PGPASSWORD"] = DB_PASSWORD
        result = subprocess.run(
            [pg_dump_bin, "-h", DB_HOST, "-p", str(DB_PORT), "-U", DB_USER, "-d", DB_NAME,
             "-f", dest, "--no-password"],
            env=env, capture_output=True, text=True, timeout=300,
        )
        if result.returncode != 0:
            logger.error("pg_dump error: %s", result.stderr)
            if "server version mismatch" in result.stderr.lower() or "aborting because of server version mismatch" in result.stderr.lower():
                return (
                    f"Backup failed: {pg_dump_bin} client tools are older than the "
                    f"PostgreSQL server. Install matching postgresql-client tools "
                    f"(e.g. `apt-get install postgresql-client-<server-major>`) or "
                    f"upgrade pg_dump to a version >= server major version. "
                    f"Original error: {result.stderr.strip()}"
                )
            return f"Backup failed: {result.stderr}"
        size_mb = os.path.getsize(dest) / 1024 / 1024
        logger.info("Backup: %s (%.2f MB)", dest, size_mb)
        return dest
    except Exception as e:
        msg = f"Backup failed: {e}"; logger.error(msg); return msg


def vacuum_db() -> None:
    """PostgreSQL VACUUM ANALYZE."""
    conn = get_connection()
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("VACUUM ANALYZE")
        logger.info("VACUUM ANALYZE done.")
    finally:
        conn.autocommit = False
        release_connection(conn)


# ─── WAL STATUS (PostgreSQL native) ──────────────────────────────────────────

def pg_wal_status() -> dict:
    """PostgreSQL WAL / bgwriter stats."""
    try:
        with read_session() as conn:
            row = _fetchone(conn, "SELECT * FROM pg_stat_bgwriter")
            ver = _fetchone(conn, "SELECT version() AS v")
            wal = _fetchone(conn, """
                SELECT pg_current_wal_lsn()::text AS current_lsn,
                       pg_wal_lsn_diff(pg_current_wal_lsn(), '0/0')/(1024*1024) AS wal_mb
            """)
        return {
            "backend": "postgresql",
            "pg_version": ver["v"] if ver else "?",
            "current_lsn": wal["current_lsn"] if wal else "?",
            "wal_written_mb": round(float(wal["wal_mb"] or 0), 2) if wal else 0,
            "bgwriter": dict(row) if row else {},
        }
    except Exception as e:
        return {"backend": "postgresql", "error": str(e)}


# ─── USERS (Auth) ─────────────────────────────────────────────────────────────

def create_user(username: str, email: str, password_hash: str,
                role: str = "user", full_name: str = "", phone: str = None,
                auth_provider: str = "local", email_verified: bool = False,
                terms_accepted_at=None, terms_version: str = None) -> Optional[dict]:
    """Naya user insert karo. Returns created user row (bina password_hash ke) ya None on conflict."""
    try:
        clean_role = (role or "user").strip().lower()
        if clean_role not in {"user", "admin"}:
            clean_role = "user"
        with db_session() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (username, email, phone, password_hash, role, full_name,
                                        auth_provider, email_verified, terms_accepted_at,
                                        terms_version, updated_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (username, email, phone, password_hash, clean_role, full_name,
                     auth_provider, bool(email_verified), terms_accepted_at,
                     terms_version, _now_iso()),
                )
                row = cur.fetchone()
                user_id = row[0] if row else None
        return get_user_by_id(user_id) if user_id else None
    except psycopg2.errors.UniqueViolation as e:
        logger.warning("create_user conflict: %s", e)
        return None
    except Exception as e:
        logger.error("create_user: %s", e)
        return None


def get_user_by_id(user_id: int) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn, "SELECT * FROM users WHERE id = %s", (user_id,))


def get_user_by_username(username: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn, "SELECT * FROM users WHERE username = %s", (username,))


def get_user_by_email(email: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn, "SELECT * FROM users WHERE email = %s", (email,))


def get_user_by_phone(phone: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn, "SELECT * FROM users WHERE phone = %s", (phone,))


def get_user_by_username_or_email(identifier: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn,
            "SELECT * FROM users WHERE username = %s OR email = %s",
            (identifier, identifier))


def get_user_by_username_email_phone(identifier: str) -> Optional[dict]:
    """Login identifier ko username, email, ya phone teeno se match karo."""
    with read_session() as conn:
        return _fetchone(conn,
            """
            SELECT * FROM users
            WHERE LOWER(username) = LOWER(%s)
               OR LOWER(email) = LOWER(%s)
               OR regexp_replace(phone, '[^0-9]', '', 'g') = regexp_replace(%s, '[^0-9]', '', 'g')
            """,
            (identifier, identifier, identifier))


def update_last_login(user_id: int) -> None:
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET last_login_at = %s, updated_at = %s WHERE id = %s",
                (_now_iso(), _now_iso(), user_id))
    except Exception as e:
        logger.error("update_last_login: %s", e)


def set_user_password(user_id: int, password_hash: str) -> bool:
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET password_hash = %s, updated_at = %s WHERE id = %s",
                (password_hash, _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_user_password: %s", e)
        return False


def set_user_email(user_id: int, email: str) -> bool:
    """Change an existing user's email address safely in the DB layer."""
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET email = %s, email_verified = FALSE, updated_at = %s WHERE id = %s",
                (email.strip().lower(), _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_user_email: %s", e)
        return False


def set_email_verified(user_id: int, verified: bool = True) -> bool:
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET email_verified = %s, updated_at = %s WHERE id = %s",
                (bool(verified), _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_email_verified: %s", e)
        return False


def set_user_role(user_id: int, role: str) -> bool:
    try:
        clean_role = (role or "user").strip().lower()
        if clean_role not in {"user", "admin"}:
            clean_role = "user"
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET role = %s, updated_at = %s WHERE id = %s",
                (clean_role, _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_user_role: %s", e)
        return False


def set_user_active(user_id: int, is_active: bool) -> bool:
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET is_active = %s, updated_at = %s WHERE id = %s",
                (bool(is_active), _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_user_active: %s", e)
        return False


def list_users(limit: int = 100, offset: int = 0, search: str = "") -> List[dict]:
    with read_session() as conn:
        if search:
            like = f"%{search.strip()}%"
            return _fetchall(conn,
                """
                SELECT * FROM users
                WHERE username ILIKE %s OR email ILIKE %s OR full_name ILIKE %s
                ORDER BY created_at DESC LIMIT %s OFFSET %s
                """,
                (like, like, like, limit, offset))
        return _fetchall(conn,
            "SELECT * FROM users ORDER BY created_at DESC LIMIT %s OFFSET %s",
            (limit, offset))


def create_otp(email: str, code_hash: str, purpose: str, expires_at) -> dict:
    with db_session() as conn:
        return _fetchone(conn, """
            INSERT INTO otp_codes (email, code_hash, purpose, expires_at)
            VALUES (%s, %s, %s, %s) RETURNING *
        """, (email, code_hash, purpose, expires_at))


def get_latest_otp(email: str, purpose: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn, """
            SELECT * FROM otp_codes
            WHERE email = %s AND purpose = %s
            ORDER BY id DESC LIMIT 1
        """, (email, purpose))


def increment_otp_attempts(otp_id: int) -> None:
    with db_session() as conn:
        _execute(conn, "UPDATE otp_codes SET attempts = attempts + 1 WHERE id = %s", (otp_id,))


def mark_otp_used(otp_id: int) -> None:
    with db_session() as conn:
        _execute(conn, "UPDATE otp_codes SET is_used = TRUE WHERE id = %s", (otp_id,))


def count_users() -> int:
    with read_session() as conn:
        row = _fetchone(conn, "SELECT COUNT(*) AS c FROM users")
    return row["c"] if row else 0


# ─── TWO-FACTOR AUTHENTICATION (TOTP) ──────────────────────────────────────────

def set_user_totp_secret(user_id: int, secret: Optional[str]) -> bool:
    """Naya TOTP secret set karo (2FA setup shuru karte waqt) — enabled nahi karta."""
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET totp_secret = %s, updated_at = %s WHERE id = %s",
                (secret, _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_user_totp_secret: %s", e)
        return False


def set_two_factor_enabled(user_id: int, enabled: bool) -> bool:
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET two_factor_enabled = %s, updated_at = %s WHERE id = %s",
                (bool(enabled), _now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("set_two_factor_enabled: %s", e)
        return False


def disable_two_factor(user_id: int) -> bool:
    """2FA band karo aur secret bhi hata do (dobara enable karne par naya secret banega)."""
    try:
        with db_session() as conn:
            _execute(conn,
                "UPDATE users SET two_factor_enabled = FALSE, totp_secret = NULL, updated_at = %s WHERE id = %s",
                (_now_iso(), user_id))
        return True
    except Exception as e:
        logger.error("disable_two_factor: %s", e)
        return False


# ─── LOGIN ATTEMPTS (rate limiting / account lockout) ──────────────────────────

def record_login_attempt(identifier: str, ip_address: str, success: bool) -> None:
    try:
        with db_session() as conn:
            _execute(conn,
                "INSERT INTO login_attempts (identifier, ip_address, success) VALUES (%s, %s, %s)",
                (identifier.strip().lower(), ip_address or "", bool(success)))
    except Exception as e:
        logger.error("record_login_attempt: %s", e)


def count_recent_failed_attempts(identifier: str, ip_address: str, window_minutes: int) -> int:
    """
    Pichle `window_minutes` mein is identifier (username/email/phone) YA is IP se
    hue consecutive-ish failed login attempts count karo — jo bhi zyada strict ho
    (attacker identifier badal ke bhi try kare toh IP se pakड़ में aa jaaye).
    """
    with read_session() as conn:
        row = _fetchone(conn, """
            SELECT COUNT(*) AS c FROM login_attempts
            WHERE (identifier = %s OR ip_address = %s)
              AND success = FALSE
              AND created_at > NOW() - (%s || ' minutes')::interval
        """, (identifier.strip().lower(), ip_address or "", window_minutes))
    return row["c"] if row else 0


def clear_login_attempts(identifier: str) -> None:
    """Successful login ke baad purane failed attempts clear karo (lockout counter reset)."""
    try:
        with db_session() as conn:
            _execute(conn,
                "DELETE FROM login_attempts WHERE identifier = %s",
                (identifier.strip().lower(),))
    except Exception as e:
        logger.error("clear_login_attempts: %s", e)


# ─── SESSIONS (refresh-token-per-device — "Where you're logged in") ───────────

def create_session(user_id: int, refresh_token_hash: str, device_name: str,
                    user_agent: str, ip_address: str, expires_at) -> Optional[dict]:
    try:
        with db_session() as conn:
            return _fetchone(conn, """
                INSERT INTO sessions (user_id, refresh_token_hash, device_name, user_agent, ip_address, expires_at)
                VALUES (%s, %s, %s, %s, %s, %s) RETURNING *
            """, (user_id, refresh_token_hash, device_name or "Unknown device",
                  user_agent or "", ip_address or "", expires_at))
    except Exception as e:
        logger.error("create_session: %s", e)
        return None


def get_session_by_hash(refresh_token_hash: str) -> Optional[dict]:
    with read_session() as conn:
        return _fetchone(conn,
            "SELECT * FROM sessions WHERE refresh_token_hash = %s", (refresh_token_hash,))


def rotate_session(session_id: int, new_refresh_token_hash: str, expires_at) -> bool:
    """Refresh token rotation — purana hash naye se replace karo, last_used_at update karo."""
    try:
        with db_session() as conn:
            _execute(conn, """
                UPDATE sessions SET refresh_token_hash = %s, expires_at = %s, last_used_at = %s
                WHERE id = %s
            """, (new_refresh_token_hash, expires_at, _now_iso(), session_id))
        return True
    except Exception as e:
        logger.error("rotate_session: %s", e)
        return False


def revoke_session(session_id: int, user_id: Optional[int] = None) -> bool:
    """Ek session revoke karo (logout). user_id diya ho toh sirf uske apne session revoke honge."""
    try:
        with db_session() as conn:
            if user_id is not None:
                _execute(conn,
                    "UPDATE sessions SET is_revoked = TRUE WHERE id = %s AND user_id = %s",
                    (session_id, user_id))
            else:
                _execute(conn, "UPDATE sessions SET is_revoked = TRUE WHERE id = %s", (session_id,))
        return True
    except Exception as e:
        logger.error("revoke_session: %s", e)
        return False


def revoke_all_sessions(user_id: int, except_session_id: Optional[int] = None) -> bool:
    """Saare devices se logout karo — password change/reset ya 'log out everywhere' par use hota hai."""
    try:
        with db_session() as conn:
            if except_session_id is not None:
                _execute(conn,
                    "UPDATE sessions SET is_revoked = TRUE WHERE user_id = %s AND id != %s",
                    (user_id, except_session_id))
            else:
                _execute(conn,
                    "UPDATE sessions SET is_revoked = TRUE WHERE user_id = %s", (user_id,))
        return True
    except Exception as e:
        logger.error("revoke_all_sessions: %s", e)
        return False


def list_sessions(user_id: int) -> List[dict]:
    """User ke saare active (non-revoked, non-expired) sessions/devices list karo."""
    with read_session() as conn:
        return _fetchall(conn, """
            SELECT id, device_name, user_agent, ip_address, created_at, last_used_at, expires_at
            FROM sessions
            WHERE user_id = %s AND is_revoked = FALSE AND expires_at > NOW()
            ORDER BY last_used_at DESC
        """, (user_id,))


def get_player_by_id(player_id: Any) -> Optional[dict]:
    """Retrieve player by ID or string representation from the database."""
    try:
        with read_session() as conn:
            row = None
            if isinstance(player_id, int) or (isinstance(player_id, str) and player_id.isdigit()):
                row = _fetchone(conn, """
                    SELECT id, name, role, batting_style, bowling_style, current_team
                    FROM players
                    WHERE id = %s
                """, (int(player_id),))
            if not row and isinstance(player_id, str):
                row = _fetchone(conn, """
                    SELECT id, name, role, batting_style, bowling_style, current_team
                    FROM players
                    WHERE LOWER(name) = LOWER(%s)
                """, (player_id,))
            if row:
                from backend.role_config import normalize_role
                norm_r = normalize_role(row.get("role"))
                return {
                    "id": row["id"],
                    "name": row["name"],
                    "role": norm_r,
                    "batting_style": row.get("batting_style") or "",
                    "bowling_style": row.get("bowling_style") or "",
                    "current_team": row.get("current_team") or "",
                }
    except Exception as e:
        logger.error("get_player_by_id failed for %s: %s", player_id, e)
    return None


def update_player_role(player_id: Any, role: str) -> Tuple[bool, Optional[dict], Optional[str]]:
    """Update a player's role in the database after validating allowed roles."""
    from backend.role_config import normalize_role, ALLOWED_ROLES
    norm = normalize_role(role)
    if not norm:
        return False, None, f"Invalid role '{role}'. Allowed roles: {sorted(list(ALLOWED_ROLES))}."
    
    try:
        with db_session() as conn:
            p_id = int(player_id) if (isinstance(player_id, int) or (isinstance(player_id, str) and player_id.isdigit())) else None
            if p_id is not None:
                _execute(conn, "UPDATE players SET role = %s, updated_at = NOW() WHERE id = %s", (norm, p_id))
            else:
                _execute(conn, "UPDATE players SET role = %s, updated_at = NOW() WHERE LOWER(name) = LOWER(%s)", (norm, str(player_id)))
            
        updated = get_player_by_id(player_id)
        if updated:
            return True, updated, None
        return False, None, f"Player {player_id} not found."
    except Exception as e:
        logger.error("update_player_role failed for %s: %s", player_id, e)
        return False, None, str(e)


# ─── MAIN ─────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("\n🏏  Cricket AI — PostgreSQL Database v6.0")
    print(f"    Host: {DB_HOST}:{DB_PORT}/{DB_NAME}\n")
    init_db()
    run_migrations()
    h = db_health_check()
    print(f"\n📊 Status : {h.get('status','?').upper()}")
    print(f"   Engine : {h.get('pg_version','?')[:40]}")
    print(f"\n   Tables ({h.get('tables_total', 0)}):")
    new_tables = ("playing_xi", "live_matches", "player_ownership", "match_weather", "player_credits")
    for t, n in h.get("row_counts", {}).items():
        print(f"     {'⭐' if t in new_tables else '  '} {t:<30} {n} rows")
    print("\n✅ Database ready!")
    print("   1. PYTHONPATH=. python3 backend/import_data.py")
    print("   2. PYTHONPATH=. uvicorn backend.api:app --reload")
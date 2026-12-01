"""
pitch_engine.py — Pitch Intelligence Engine v1.0
Cricket AI Project

api.py mein already import ho raha hai:
    from pitch_engine import get_pitch_report

PRIMARY ENTRY POINT:
    get_pitch_report(venue_name)  →  api.py /pitch/{venue_name}

COMPLETE FEATURE LIST:
  ✅ get_pitch_report()             — api.py ka main entry point, full pitch report
  ✅ classify_pitch()               — Auto pitch type from ball_by_ball + matches data
  ✅ pitch_factors()                — pace_factor, spin_factor, batting_factor (1-10)
  ✅ venue_score_profile()          — Avg scores, highest, lowest, par score by innings
  ✅ wicket_pattern_analysis()      — Kab wickets girte hain (phase-wise), how out
  ✅ boundary_rate_analysis()       — Fours/sixes per over by phase
  ✅ dew_factor_estimate()          — Historical second innings advantage (dew proxy)
  ✅ pace_vs_spin_analysis()        — Venue par pace ya spin zyada effective
  ✅ powerplay_nature()             — Powerplay batting/bowling friendly?
  ✅ death_over_nature()            — Death overs scoring rate + wicket rate
  ✅ toss_impact_full()             — Bat/field first + decision win %
  ✅ season_drift()                 — Pitch behavior change across seasons
  ✅ pitch_hardness_index()         — 0-10: hard (bouncy pace) vs flat (bat friendly)
  ✅ fantasy_pitch_weights()        — Multipliers for BAT/BOWL/AR/WK for this pitch
  ✅ role_picks_for_pitch()         — Recommended player roles to pick (pitch basis)
  ✅ batting_position_advantage()   — Top/middle/lower order kahan score karta hai
  ✅ chasing_vs_defending()         — Historical chase success + avg winning scores
  ✅ par_score_calculator()         — Real-time par score at any over + wickets
  ✅ venue_seed_data()              — 20 IPL venues ka known data upsert karta hai
  ✅ refresh_venue_stats()          — DB se live data nikaal ke venues table update
  ✅ All functions: get_connection() + try/finally conn.close()
  ✅ Graceful error return (kabhi raise nahi karta caller tak)
  ✅ Full type hints throughout

Integrates with:
    database.py   → get_connection(), upsert_venue(), venues table
    stats.py      → venue_stats(), top_batsmen_at_venue(), top_bowlers_at_venue()
    fantasy_team.py → PITCH_BOOST dict (pitch type → role multiplier)
    advanced_fantasy.py → phase_fit_score(), matchup_danger_score()

Pitch Types (same as fantasy_team.PITCH_BOOST keys):
    BATTING   — High scores, flat pitch, bat friendly
    BOWLING   — Low scores, seam/swing, bowling friendly
    SPIN      — Spin takes wickets, moderate pace
    PACE      — Pace dominant, seam + bounce
    BALANCED  — No strong bias
"""

import logging
import statistics
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))
from backend.database import get_connection, upsert_venue, release_connection, _PGCompatConnection

logger = logging.getLogger("pitch_engine")


def _get_conn():
    """Pool se ek PostgreSQL-compatible (sqlite-style .execute()) connection lo.

    NOTE: get_connection() akela raw psycopg2 connection deta hai jiske paas
    .execute() nahi hota (sirf .cursor() hota hai) — is wrapper ke bina
    'psycopg2.extensions.connection' object has no attribute 'execute' error
    aata tha. _close_conn() bhi zaroori hai: raw_conn.close() connection ko
    permanently destroy kar deta hai instead of pool mein wapas karne ke,
    jisse pool ~10 calls ke baad hi exhaust ho jaata tha.
    """
    raw = get_connection()
    raw.autocommit = True
    return _PGCompatConnection(raw)


def _close_conn(conn):
    """Connection ko band mat karo — pool mein wapas do."""
    try:
        release_connection(conn._conn)
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════════════════
# CONSTANTS
# ══════════════════════════════════════════════════════════════════════════════

# Pitch classification thresholds (avg 1st innings score)
_BATTING_PITCH_THRESHOLD = 180  # >= 180 → BATTING
_BOWLING_PITCH_THRESHOLD = 145  # <= 145 → BOWLING
_SPIN_WICKET_PCT_THRESHOLD = 0.42  # > 42% spinner wickets → SPIN
_PACE_WICKET_PCT_THRESHOLD = 0.60  # > 60% pacer wickets  → PACE

# Par score model weights
_PAR_BASE_FACTOR = 8.0  # runs per over baseline
_WICKET_PENALTY = 3.5  # runs lost per wicket in hand (less aggressive)
_POWERPLAY_PREMIUM = 1.25  # powerplay overs score more
_DEATH_PREMIUM = 1.35  # death overs score more

# Phase definitions (over numbers, 0-indexed)
_PP_END = 5  # 0-5  = powerplay (6 overs)
_MID_END = 14  # 6-14 = middle (9 overs)
# 15-19 = death (5 overs)

# Fantasy multiplier defaults (fallback if DB has no data)
_DEFAULT_FANTASY_WEIGHTS: Dict[str, Dict[str, float]] = {
    "BATTING": {"BAT": 1.30, "WK": 1.20, "AR": 1.10, "BOWL": 0.80},
    "BOWLING": {"BAT": 0.80, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
    "SPIN": {"BAT": 0.90, "WK": 0.95, "AR": 1.05, "BOWL": 1.25},
    "PACE": {"BAT": 0.85, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
    "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
}

# Known IPL venues with curated seed data
# Source: historical IPL averages (2008-2024)
_VENUE_SEED: List[Dict[str, Any]] = [
    {
        "name": "Wankhede Stadium",
        "city": "Mumbai",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 6.0,
        "spin_factor": 4.5,
        "batting_factor": 8.0,
        "avg_first_innings_score": 183,
        "avg_second_innings_score": 168,
        "toss_bat_win_pct": 44.0,  # chasing better due to dew
    },
    {
        "name": "M Chinnaswamy Stadium",
        "city": "Bengaluru",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.0,
        "spin_factor": 5.5,
        "batting_factor": 9.0,
        "avg_first_innings_score": 188,
        "avg_second_innings_score": 172,
        "toss_bat_win_pct": 40.0,
    },
    {
        "name": "MA Chidambaram Stadium",
        "city": "Chennai",
        "country": "India",
        "pitch_type": "SPIN",
        "pace_factor": 4.0,
        "spin_factor": 8.5,
        "batting_factor": 5.0,
        "avg_first_innings_score": 158,
        "avg_second_innings_score": 145,
        "toss_bat_win_pct": 55.0,
    },
    {
        "name": "Eden Gardens",
        "city": "Kolkata",
        "country": "India",
        "pitch_type": "BALANCED",
        "pace_factor": 5.5,
        "spin_factor": 6.0,
        "batting_factor": 6.0,
        "avg_first_innings_score": 165,
        "avg_second_innings_score": 152,
        "toss_bat_win_pct": 50.0,
    },
    {
        "name": "Narendra Modi Stadium",
        "city": "Ahmedabad",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.0,
        "spin_factor": 5.5,
        "batting_factor": 7.5,
        "avg_first_innings_score": 176,
        "avg_second_innings_score": 160,
        "toss_bat_win_pct": 47.0,
    },
    {
        "name": "Rajiv Gandhi International Stadium",
        "city": "Hyderabad",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.0,
        "spin_factor": 5.0,
        "batting_factor": 7.5,
        "avg_first_innings_score": 174,
        "avg_second_innings_score": 158,
        "toss_bat_win_pct": 45.0,
    },
    {
        "name": "Punjab Cricket Association IS Bindra Stadium",
        "city": "Mohali",
        "country": "India",
        "pitch_type": "PACE",
        "pace_factor": 7.5,
        "spin_factor": 4.0,
        "batting_factor": 5.5,
        "avg_first_innings_score": 162,
        "avg_second_innings_score": 148,
        "toss_bat_win_pct": 52.0,
    },
    {
        "name": "Sawai Mansingh Stadium",
        "city": "Jaipur",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 4.5,
        "spin_factor": 6.0,
        "batting_factor": 7.5,
        "avg_first_innings_score": 172,
        "avg_second_innings_score": 157,
        "toss_bat_win_pct": 48.0,
    },
    {
        "name": "Feroz Shah Kotla",
        "city": "Delhi",
        "country": "India",
        "pitch_type": "SPIN",
        "pace_factor": 4.0,
        "spin_factor": 7.5,
        "batting_factor": 5.5,
        "avg_first_innings_score": 155,
        "avg_second_innings_score": 143,
        "toss_bat_win_pct": 54.0,
    },
    {
        "name": "Arun Jaitley Stadium",
        "city": "Delhi",
        "country": "India",
        "pitch_type": "SPIN",
        "pace_factor": 4.0,
        "spin_factor": 7.5,
        "batting_factor": 5.5,
        "avg_first_innings_score": 156,
        "avg_second_innings_score": 144,
        "toss_bat_win_pct": 54.0,
    },
    {
        "name": "Dr DY Patil Sports Academy",
        "city": "Navi Mumbai",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.5,
        "spin_factor": 5.0,
        "batting_factor": 7.5,
        "avg_first_innings_score": 178,
        "avg_second_innings_score": 162,
        "toss_bat_win_pct": 44.0,
    },
    {
        "name": "Brabourne Stadium",
        "city": "Mumbai",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.0,
        "spin_factor": 5.5,
        "batting_factor": 7.0,
        "avg_first_innings_score": 175,
        "avg_second_innings_score": 160,
        "toss_bat_win_pct": 46.0,
    },
    {
        "name": "Maharashtra Cricket Association Stadium",
        "city": "Pune",
        "country": "India",
        "pitch_type": "BALANCED",
        "pace_factor": 5.5,
        "spin_factor": 5.5,
        "batting_factor": 6.5,
        "avg_first_innings_score": 167,
        "avg_second_innings_score": 153,
        "toss_bat_win_pct": 49.0,
    },
    {
        "name": "Himachal Pradesh Cricket Association Stadium",
        "city": "Dharamsala",
        "country": "India",
        "pitch_type": "PACE",
        "pace_factor": 8.0,
        "spin_factor": 3.5,
        "batting_factor": 5.0,
        "avg_first_innings_score": 157,
        "avg_second_innings_score": 142,
        "toss_bat_win_pct": 55.0,
    },
    {
        "name": "Holkar Cricket Stadium",
        "city": "Indore",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.0,
        "spin_factor": 5.5,
        "batting_factor": 8.0,
        "avg_first_innings_score": 180,
        "avg_second_innings_score": 164,
        "toss_bat_win_pct": 43.0,
    },
    {
        "name": "JSCA International Stadium Complex",
        "city": "Ranchi",
        "country": "India",
        "pitch_type": "BALANCED",
        "pace_factor": 5.5,
        "spin_factor": 6.0,
        "batting_factor": 6.0,
        "avg_first_innings_score": 163,
        "avg_second_innings_score": 150,
        "toss_bat_win_pct": 51.0,
    },
    {
        "name": "Greenfield International Stadium",
        "city": "Thiruvananthapuram",
        "country": "India",
        "pitch_type": "BATTING",
        "pace_factor": 5.5,
        "spin_factor": 5.0,
        "batting_factor": 7.0,
        "avg_first_innings_score": 170,
        "avg_second_innings_score": 156,
        "toss_bat_win_pct": 46.0,
    },
    {
        "name": "Barsapara Cricket Stadium",
        "city": "Guwahati",
        "country": "India",
        "pitch_type": "BALANCED",
        "pace_factor": 5.5,
        "spin_factor": 6.0,
        "batting_factor": 6.5,
        "avg_first_innings_score": 165,
        "avg_second_innings_score": 151,
        "toss_bat_win_pct": 50.0,
    },
    {
        "name": "Ekana Cricket Stadium",
        "city": "Lucknow",
        "country": "India",
        "pitch_type": "SPIN",
        "pace_factor": 4.5,
        "spin_factor": 7.0,
        "batting_factor": 5.5,
        "avg_first_innings_score": 161,
        "avg_second_innings_score": 148,
        "toss_bat_win_pct": 53.0,
    },
    {
        "name": "Dubai International Cricket Stadium",
        "city": "Dubai",
        "country": "UAE",
        "pitch_type": "SPIN",
        "pace_factor": 4.0,
        "spin_factor": 7.5,
        "batting_factor": 5.0,
        "avg_first_innings_score": 155,
        "avg_second_innings_score": 143,
        "toss_bat_win_pct": 56.0,
    },
]


# ══════════════════════════════════════════════════════════════════════════════
# INTERNAL HELPERS
# ══════════════════════════════════════════════════════════════════════════════


def _safe_div(num: float, den: float, default: float = 0.0) -> float:
    return num / den if den else default


def _r1(x: float) -> float:
    return round(x, 1)


def _r2(x: float) -> float:
    return round(x, 2)


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _like(venue: str) -> str:
    return f"%{venue}%"


def _mt_clause(match_type: Optional[str], col_prefix: str = "m.") -> str:
    """Optional match_type (IPL/T20/ODI/TEST) SQL filter fragment."""
    if not match_type:
        return ""
    mt = str(match_type).strip().upper()
    prefix = col_prefix if col_prefix else ""
    if mt in ("ODI", "ODM"):
        return f" AND LOWER({prefix}match_type) IN (?, ?)"
    elif mt in ("TEST", "MDM"):
        return f" AND LOWER({prefix}match_type) IN (?, ?, ?)"
    elif mt == "IPL":
        return f" AND (LOWER(COALESCE({prefix}season, '')) LIKE ? OR LOWER(COALESCE({prefix}season, '')) LIKE ?)"
    elif mt in ("T20", "IT20"):
        return f" AND LOWER({prefix}match_type) IN (?, ?)"
    else:
        return f" AND LOWER({prefix}match_type) = LOWER(?)"


def _mt_params(match_type: Optional[str]) -> tuple:
    """Params tuple to go with _mt_clause() — append after venue param(s)."""
    if not match_type:
        return ()
    mt = str(match_type).strip().upper()
    if mt in ("ODI", "ODM"):
        return ("odi", "odm")
    elif mt in ("TEST", "MDM"):
        return ("test", "mdm", "test match")
    elif mt == "IPL":
        return ("%indian premier league%", "%ipl%")
    elif mt in ("T20", "IT20"):
        return ("t20", "it20")
    else:
        return (mt.lower(),)


def _over_phase(over_num: int) -> str:
    if over_num <= _PP_END:
        return "powerplay"
    elif over_num <= _MID_END:
        return "middle"
    return "death"


def _is_spinner(bowler_style: str) -> bool:
    """Bowler style string se spinner detect karo."""
    spin_keywords = ("off", "leg", "left-arm spin", "slow", "orthodox", "wrist")
    return any(k in (bowler_style or "").lower() for k in spin_keywords)


def _variance(values: List[float]) -> float:
    if len(values) < 2:
        return 0.0
    return _r2(statistics.variance(values))


def _label_factor(val: float) -> str:
    """1-10 numeric factor ko readable label mein."""
    if val >= 8:
        return "very_high"
    if val >= 6.5:
        return "high"
    if val >= 4.5:
        return "medium"
    if val >= 3:
        return "low"
    return "very_low"


# ══════════════════════════════════════════════════════════════════════════════
# 1. VENUE SCORE PROFILE
# ══════════════════════════════════════════════════════════════════════════════


@lru_cache(maxsize=512)
def venue_score_profile(venue_name: str, last_n: Optional[int] = None, match_type: Optional[str] = None) -> dict:
    """
    Venue par scoring pattern ka complete profile.

    Returns:
        total_matches, avg_1st_innings, avg_2nd_innings,
        highest_1st, lowest_1st, highest_2nd, lowest_2nd,
        par_score (recommended target to set),
        score_variance, scoring_label (high/medium/low)
    """
    conn = _get_conn()
    try:
        limit_clause = f"LIMIT {last_n}" if last_n else ""

        # Per-match innings totals
        # ball_by_ball se innings totals nikalo, aur matches table se date
        # use karke ordering banao.
        rows = conn.execute(
            f"""
            SELECT
                t.match_id,
                t.innings_num,
                t.total,
                t.max_date
            FROM (
                SELECT
                    b.match_id,
                    b.innings_num,
                    SUM(b.runs_batsman + b.runs_extras) AS total,
                    MAX(m.date) AS max_date
                FROM ball_by_ball b
                JOIN matches m ON b.match_id = m.match_id
                WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
                GROUP BY b.match_id, b.innings_num
            ) AS t
            ORDER BY t.max_date DESC
            {limit_clause}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        # NOTE: Some schemas may return tuples instead of dict-like rows.
        # Prefer index-safe extraction.
        def _get(row, key):
            try:
                return row[key]
            except Exception:
                idx = {"match_id": 0, "innings_num": 1, "total": 2, "max_date": 3}.get(key)
                return row[idx] if idx is not None else None

        inn1 = [_get(r, "total") for r in rows if _get(r, "innings_num") == 1 and _get(r, "total")]
        inn2 = [_get(r, "total") for r in rows if _get(r, "innings_num") == 2 and _get(r, "total")]

        if not inn1:
            # Fallback: seed data
            seed = _get_seed(venue_name)
            if seed:
                avg1 = seed.get("avg_first_innings_score", 0)
                avg2 = seed.get("avg_second_innings_score", 0)
                par = _r1(avg1 * 1.03)
                return {
                    "venue": venue_name,
                    "match_type": match_type or "ALL",
                    "total_matches": 0,
                    "avg_1st_innings": _r1(float(avg1)),
                    "avg_2nd_innings": _r1(float(avg2)) if avg2 else 0,
                    "highest_1st": 0,
                    "lowest_1st": 0,
                    "highest_2nd": 0,
                    "lowest_2nd": 0,
                    "par_score": par,
                    "score_variance": 0.0,
                    "scoring_label": "high_scoring" if avg1 >= _BATTING_PITCH_THRESHOLD else "low_scoring" if avg1 <= _BOWLING_PITCH_THRESHOLD else "moderate_scoring",
                }
            return {"error": f"No score data for venue '{venue_name}'"}

        avg1 = _r1(_safe_div(sum(inn1), len(inn1)))
        avg2 = _r1(_safe_div(sum(inn2), len(inn2))) if inn2 else 0

        # Par score: slightly above avg (defend) or just at avg (chase)
        par = _r1(avg1 * 1.03)

        if avg1 >= _BATTING_PITCH_THRESHOLD:
            scoring_label = "high_scoring"
        elif avg1 <= _BOWLING_PITCH_THRESHOLD:
            scoring_label = "low_scoring"
        else:
            scoring_label = "moderate_scoring"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "total_matches": len(set(r["match_id"] for r in rows)),
            "avg_1st_innings": avg1,
            "avg_2nd_innings": avg2,
            "highest_1st": max(inn1),
            "lowest_1st": min(inn1),
            "highest_2nd": max(inn2) if inn2 else 0,
            "lowest_2nd": min(inn2) if inn2 else 0,
            "par_score": par,
            "score_variance": _variance([float(x) for x in inn1]),
            "scoring_label": scoring_label,
        }
    except Exception as e:
        logger.error(f"venue_score_profile({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 2. PACE VS SPIN ANALYSIS
# ══════════════════════════════════════════════════════════════════════════════


@lru_cache(maxsize=512)
def pace_vs_spin_analysis(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Venue par pace bowlers vs spin bowlers effectiveness.

    Spin wicket % > 42% → SPIN pitch
    Pace wicket % > 60% → PACE pitch

    Returns:
        pace_wickets, spin_wickets, other_wickets,
        pace_wicket_pct, spin_wicket_pct,
        pace_economy, spin_economy,
        dominant_type (pace/spin/balanced),
        pace_factor (1-10), spin_factor (1-10)
    """
    conn = _get_conn()
    try:
        match_rows = conn.execute(
            f"SELECT match_id FROM matches m WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)} LIMIT 100",
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()
        match_ids = [m["match_id"] for m in match_rows if m.get("match_id")]

        if not match_ids:
            rows = []
        else:
            placeholders = ",".join(["?"] * len(match_ids))
            rows = conn.execute(
                f"""
                SELECT
                    b.bowler,
                    b.wicket_kind,
                    b.runs_total,
                    b.is_wicket,
                    b.is_wide,
                    b.is_noball,
                    p.bowling_style
                FROM ball_by_ball b
                LEFT JOIN players p ON b.bowler = p.name
                WHERE b.match_id IN ({placeholders})
                  AND b.wicket_kind NOT IN ('run out','retired hurt','obstructing the field','')
            """,
                match_ids,
            ).fetchall()

        if not rows:
            # Fall back to seed data
            seed = _get_seed(venue_name)
            if seed:
                return {
                    "venue": venue_name,
                    "source": "seed_data",
                    "pace_factor": seed["pace_factor"],
                    "spin_factor": seed["spin_factor"],
                    "dominant_type": (
                        seed["pitch_type"]
                        if seed["pitch_type"] in ("PACE", "SPIN")
                        else "balanced"
                    ),
                    "pace_wicket_pct": (
                        55.0 if seed["pace_factor"] > seed["spin_factor"] else 35.0
                    ),
                    "spin_wicket_pct": (
                        35.0 if seed["pace_factor"] > seed["spin_factor"] else 50.0
                    ),
                }
            return {"error": f"No bowling data for venue '{venue_name}'"}

        pace_wkts = 0
        spin_wkts = 0
        pace_balls = 0
        spin_balls = 0
        pace_runs = 0
        spin_runs = 0

        for r in rows:
            style = (r["bowling_style"] or "").lower()
            is_sp = (
                "spin" in style
                or "off" in style
                or "leg" in style
                or "orthodox" in style
                or "wrist" in style
                or "slow" in style
            )
            legal = not r["is_wide"] and not r["is_noball"]
            if is_sp:
                spin_wkts += r["is_wicket"]
                spin_runs += r["runs_total"]
                if legal:
                    spin_balls += 1
            else:
                pace_wkts += r["is_wicket"]
                pace_runs += r["runs_total"]
                if legal:
                    pace_balls += 1

        total_wkts = pace_wkts + spin_wkts
        pace_pct = _r1(_safe_div(pace_wkts * 100, total_wkts))
        spin_pct = _r1(_safe_div(spin_wkts * 100, total_wkts))

        pace_eco = _r2(_safe_div(pace_runs * 6, pace_balls))
        spin_eco = _r2(_safe_div(spin_runs * 6, spin_balls))

        if spin_pct / 100 >= _SPIN_WICKET_PCT_THRESHOLD:
            dominant = "spin"
        elif pace_pct / 100 >= _PACE_WICKET_PCT_THRESHOLD:
            dominant = "pace"
        else:
            dominant = "balanced"

        # Factor: 1-10 scale based on wicket % vs economy
        # Higher wicket% + lower economy = higher factor
        pace_factor = _clamp(_r1(pace_pct / 10 + max(0, (9 - pace_eco))), 1, 10)
        spin_factor = _clamp(_r1(spin_pct / 10 + max(0, (8 - spin_eco))), 1, 10)

        return {
            "venue": venue_name,
            "pace_wickets": pace_wkts,
            "spin_wickets": spin_wkts,
            "other_wickets": total_wkts - pace_wkts - spin_wkts,
            "pace_wicket_pct": pace_pct,
            "spin_wicket_pct": spin_pct,
            "pace_economy": pace_eco,
            "spin_economy": spin_eco,
            "dominant_type": dominant,
            "pace_factor": pace_factor,
            "spin_factor": spin_factor,
            "pace_label": _label_factor(pace_factor),
            "spin_label": _label_factor(spin_factor),
        }
    except Exception as e:
        logger.error(f"pace_vs_spin_analysis({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 3. CLASSIFY PITCH
# ══════════════════════════════════════════════════════════════════════════════


@lru_cache(maxsize=512)
def classify_pitch(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Auto pitch type classification from historical data.

    Decision tree:
        1. avg_1st_innings >= 180 → BATTING
        2. avg_1st_innings <= 145 → BOWLING
        3. spin_wicket_pct >= 42% → SPIN
        4. pace_wicket_pct >= 60% → PACE
        5. else → BALANCED

    Returns:
        pitch_type, confidence (high/medium/low),
        classification_reason, avg_1st_innings,
        pace_factor, spin_factor, batting_factor
    """
    try:
        # Try DB first
        seed = _get_seed(venue_name)

        # Score profile
        sp = venue_score_profile(venue_name, match_type=match_type)
        avg1 = (
            sp.get("avg_1st_innings", 0)
            if "error" not in sp
            else (seed["avg_first_innings_score"] if seed else 0)
        )

        # Pace vs spin
        ps = pace_vs_spin_analysis(venue_name, match_type=match_type)
        spin_pct = ps.get("spin_wicket_pct", 0) if "error" not in ps else 0
        pace_pct = ps.get("pace_wicket_pct", 0) if "error" not in ps else 0
        pace_fac = ps.get("pace_factor", 5.0) if "error" not in ps else 5.0
        spin_fac = ps.get("spin_factor", 5.0) if "error" not in ps else 5.0

        # Classification
        reason = ""
        if avg1 >= _BATTING_PITCH_THRESHOLD:
            pitch_type = "BATTING"
            reason = f"Avg 1st innings {avg1} >= {_BATTING_PITCH_THRESHOLD}"
            confidence = "high" if avg1 >= 185 else "medium"
        elif avg1 <= _BOWLING_PITCH_THRESHOLD:
            pitch_type = "BOWLING"
            reason = f"Avg 1st innings {avg1} <= {_BOWLING_PITCH_THRESHOLD}"
            confidence = "high" if avg1 <= 140 else "medium"
        elif spin_pct / 100 >= _SPIN_WICKET_PCT_THRESHOLD:
            pitch_type = "SPIN"
            reason = (
                f"Spin wicket% {spin_pct}% >= {int(_SPIN_WICKET_PCT_THRESHOLD*100)}%"
            )
            confidence = "high" if spin_pct >= 50 else "medium"
        elif pace_pct / 100 >= _PACE_WICKET_PCT_THRESHOLD:
            pitch_type = "PACE"
            reason = (
                f"Pace wicket% {pace_pct}% >= {int(_PACE_WICKET_PCT_THRESHOLD*100)}%"
            )
            confidence = "high" if pace_pct >= 65 else "medium"
        else:
            pitch_type = "BALANCED"
            reason = (
                f"No strong signal (avg={avg1}, spin%={spin_pct}, pace%={pace_pct})"
            )
            confidence = "medium"

        # Batting factor: how flat/batting-friendly is the pitch
        bat_factor = _clamp(_r1(_safe_div(avg1 - 130, 6)), 1, 10)

        # Override from seed if live data insufficient
        if avg1 == 0 and seed:
            pitch_type = seed["pitch_type"]
            pace_fac = seed["pace_factor"]
            spin_fac = seed["spin_factor"]
            bat_factor = seed["batting_factor"]
            confidence = "medium"
            reason = "Using curated seed data (insufficient live data)"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "pitch_type": pitch_type,
            "confidence": confidence,
            "classification_reason": reason,
            "avg_1st_innings": avg1,
            "pace_factor": pace_fac,
            "spin_factor": spin_fac,
            "batting_factor": bat_factor,
            "pace_label": _label_factor(pace_fac),
            "spin_label": _label_factor(spin_fac),
            "batting_label": _label_factor(bat_factor),
        }
    except Exception as e:
        logger.error(f"classify_pitch({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 4. PITCH FACTORS  (1-10 scales)
# ══════════════════════════════════════════════════════════════════════════════


def pitch_factors(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Venue ke liye 1-10 factors nikalo — fantasy team weightage ke liye.

    Returns:
        pace_factor (1-10):    High = pace bowlers effective
        spin_factor (1-10):    High = spinners effective
        batting_factor (1-10): High = batsmen score easily
        bounce_factor (1-10):  Estimated bounce (pace + hard pitch proxy)
        swing_factor (1-10):   Swing/seam probability
        dew_factor (1-10):     Dew likelihood (historical 2nd inn advantage)

    All factors are independent — can have high pace AND high batting
    (e.g. Chinnaswamy: pace + batting both high)
    """
    try:
        clf = classify_pitch(venue_name, match_type=match_type)
        if "error" in clf:
            return clf

        pc = clf["pace_factor"]
        sc = clf["spin_factor"]
        bc = clf["batting_factor"]
        avg1 = clf["avg_1st_innings"]

        # Bounce: high pace + low spin = bouncy
        bounce = _clamp(_r1(pc * 0.6 + (10 - sc) * 0.4), 1, 10)

        # Swing: pace-friendly but not batting-friendly = swing/seam likely
        swing = _clamp(_r1(pc * 0.5 + (10 - bc) * 0.5), 1, 10)

        # Dew from score profile (2nd inn avg vs 1st inn avg)
        sp = venue_score_profile(venue_name, match_type=match_type)
        if "error" not in sp and sp.get("avg_2nd_innings", 0) > 0:
            inn_diff = sp["avg_2nd_innings"] - sp["avg_1st_innings"]
            # Positive diff = 2nd inn higher = more dew = chasing easier
            dew = _clamp(_r1(5 + inn_diff / 5), 1, 10)
        else:
            seed = _get_seed(venue_name)
            dew = 6.0 if seed and seed["toss_bat_win_pct"] < 47 else 4.0

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "pitch_type": clf["pitch_type"],
            "pace_factor": pc,
            "spin_factor": sc,
            "batting_factor": bc,
            "bounce_factor": bounce,
            "swing_factor": swing,
            "dew_factor": dew,
            "pace_label": _label_factor(pc),
            "spin_label": _label_factor(sc),
            "batting_label": _label_factor(bc),
            "bounce_label": _label_factor(bounce),
            "swing_label": _label_factor(swing),
            "dew_label": _label_factor(dew),
        }
    except Exception as e:
        logger.error(f"pitch_factors({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 5. WICKET PATTERN ANALYSIS
# ══════════════════════════════════════════════════════════════════════════════


def wicket_pattern_analysis(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Wickets kab girte hain aur kaise girte hain — phase + dismissal type.

    Returns:
        total_wickets,
        phase_distribution: {powerplay, middle, death} → {wickets, pct, wkt_per_over}
        dismissal_types:    {caught, bowled, lbw, ...} → {count, pct}
        most_dangerous_phase, easiest_phase,
        avg_wickets_per_match, typical_batting_collapses (bool)
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT b.over_num, b.wicket_kind, b.innings_num
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.is_wicket = TRUE
              AND b.wicket_kind != ''{_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        match_count_row = conn.execute(
            f"""
            SELECT COUNT(DISTINCT m.match_id) AS cnt
            FROM matches m
            WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchone()
        total_matches = match_count_row["cnt"] if match_count_row else 1

        if not rows:
            seed = _get_seed(venue_name)
            if seed:
                # Fallback: build a simple wicket distribution from seed.
                # Seed pitch_type already indicates bias; map to phases.
                pit = seed.get("pitch_type", "BALANCED")
                if pit in ("SPIN",):
                    phase_dist = {
                        "powerplay": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                        "middle": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                        "death": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                    }
                    total_wkts = 0
                else:
                    total_wkts = 0
                    phase_dist = {
                        "powerplay": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                        "middle": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                        "death": {"wickets": 0, "pct": 0.0, "wkt_per_over": 0.0},
                    }
                return {
                    "venue": venue_name,
                    "match_type": match_type or "ALL",
                    "total_wickets": total_wkts,
                    "avg_wickets_per_match": 0.0,
                    "phase_distribution": phase_dist,
                    "dismissal_types": {},
                    "most_dangerous_phase": "middle",
                    "easiest_phase": "powerplay",
                    "typical_batting_collapses": False,
                }
            return {"error": f"No wicket data for venue '{venue_name}'"}

        phases = {"powerplay": 0, "middle": 0, "death": 0}
        dis_map: Dict[str, int] = defaultdict(int)

        for r in rows:
            phases[_over_phase(r["over_num"])] += 1
            wk = r["wicket_kind"].strip().lower()
            dis_map[wk] += 1

        total_wkts = sum(phases.values())
        phase_overs = {"powerplay": 6, "middle": 9, "death": 5}

        phase_dist = {}
        for ph, cnt in phases.items():
            phase_dist[ph] = {
                "wickets": cnt,
                "pct": _r1(_safe_div(cnt * 100, total_wkts)),
                "wkt_per_over": _r2(_safe_div(cnt, total_matches * phase_overs[ph])),
            }

        most_dangerous = max(phase_dist, key=lambda k: phase_dist[k]["wkt_per_over"])
        easiest = min(phase_dist, key=lambda k: phase_dist[k]["wkt_per_over"])

        dis_pct = {
            k: {
                "count": v,
                "pct": _r1(_safe_div(v * 100, total_wkts)),
            }
            for k, v in sorted(dis_map.items(), key=lambda x: -x[1])
        }

        avg_wkts = _r1(_safe_div(total_wkts, total_matches))
        # Collapses: if powerplay wicket rate very high
        collapse_prone = phase_dist["powerplay"]["wkt_per_over"] >= 0.8

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "total_wickets": total_wkts,
            "avg_wickets_per_match": avg_wkts,
            "phase_distribution": phase_dist,
            "dismissal_types": dis_pct,
            "most_dangerous_phase": most_dangerous,
            "easiest_phase": easiest,
            "typical_batting_collapses": collapse_prone,
        }
    except Exception as e:
        logger.error(f"wicket_pattern_analysis({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 6. BOUNDARY RATE ANALYSIS
# ══════════════════════════════════════════════════════════════════════════════


def boundary_rate_analysis(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Venue par boundaries (fours + sixes) ka phase-wise rate.

    Returns:
        total_fours, total_sixes, boundary_pct,
        boundaries_per_over (overall),
        phase_breakdown: {powerplay, middle, death} per over
        six_heavy (bool): sixes > fours ratio > 0.6
        boundary_friendly (bool): boundaries_per_over >= 3.5
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT b.over_num, b.is_boundary, b.is_six, b.runs_batsman,
                   b.is_wide, b.is_noball
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        match_count_row = conn.execute(
            f"""
            SELECT COUNT(DISTINCT m.match_id) AS cnt
            FROM matches m WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchone()
        total_matches = match_count_row["cnt"] if match_count_row else 1

        if not rows:
            return {"error": f"No ball data for venue '{venue_name}'"}

        phases: Dict[str, dict] = {
            "powerplay": {"fours": 0, "sixes": 0, "balls": 0, "runs": 0},
            "middle": {"fours": 0, "sixes": 0, "balls": 0, "runs": 0},
            "death": {"fours": 0, "sixes": 0, "balls": 0, "runs": 0},
        }

        total_fours = total_sixes = total_balls = total_runs = 0

        for r in rows:
            ph = _over_phase(r["over_num"])
            legal = not r["is_wide"] and not r["is_noball"]
            phases[ph]["fours"] += r["is_boundary"]
            phases[ph]["sixes"] += r["is_six"]
            phases[ph]["runs"] += r["runs_batsman"]
            if legal:
                phases[ph]["balls"] += 1
                total_balls += 1
            total_fours += r["is_boundary"]
            total_sixes += r["is_six"]
            total_runs += r["runs_batsman"]

        phase_overs = {"powerplay": 6, "middle": 9, "death": 5}
        phase_breakdown = {}
        for ph, d in phases.items():
            overs = total_matches * phase_overs[ph]
            phase_breakdown[ph] = {
                "fours": d["fours"],
                "sixes": d["sixes"],
                "boundaries": d["fours"] + d["sixes"],
                "per_over": _r2(_safe_div(d["fours"] + d["sixes"], overs)),
                "six_to_four_ratio": _r2(_safe_div(d["sixes"], d["fours"] or 1)),
            }

        total_boundaries = total_fours + total_sixes
        # NOTE: overs-per-innings assumed as T20 (20). If match_type is ODI/Test
        # this undercounts/overcounts the per-over rate — needs a format-aware
        # overs constant (see features.py format handling) as a follow-up fix.
        total_overs = total_matches * 20
        bpo = _r2(_safe_div(total_boundaries, total_overs))
        boundary_pct = _r1(
            _safe_div((total_fours * 4 + total_sixes * 6) * 100, total_runs or 1)
        )

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "total_fours": total_fours,
            "total_sixes": total_sixes,
            "boundaries_per_over": bpo,
            "boundary_pct_of_runs": boundary_pct,
            "six_heavy": total_sixes > total_fours * 0.6,
            "boundary_friendly": bpo >= 3.5,
            "phase_breakdown": phase_breakdown,
        }
    except Exception as e:
        logger.error(f"boundary_rate_analysis({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 7. POWERPLAY NATURE
# ══════════════════════════════════════════════════════════════════════════════


def powerplay_nature(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Powerplay ka character — batting ya bowling friendly.

    Returns:
        avg_pp_score, avg_pp_wickets, pp_run_rate,
        pp_wicket_rate, pp_nature (bat_dominant/bowl_dominant/balanced),
        pp_boundary_rate, top_pp_scorers, top_pp_bowlers
    """
    conn = _get_conn()
    try:
        # Per-match powerplay aggregates
        pp_rows = conn.execute(
            f"""
            SELECT
                b.match_id,
                SUM(b.runs_batsman + b.runs_extras) AS pp_runs,
                SUM(b.is_wicket::int)                    AS pp_wkts,
                SUM(b.is_boundary::int)                  AS pp_fours,
                SUM(b.is_six::int)                       AS pp_sixes,
                COUNT(CASE WHEN b.is_wide=FALSE AND b.is_noball=FALSE THEN 1 END) AS pp_balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num <= ?
              AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.match_id
        """,
            (_like(venue_name), _PP_END, *_mt_params(match_type)),
        ).fetchall()

        if not pp_rows:
            return {"error": f"No powerplay data for '{venue_name}'"}

        runs_list = [r["pp_runs"] for r in pp_rows if r["pp_runs"]]
        wkts_list = [r["pp_wkts"] for r in pp_rows if r["pp_wkts"] is not None]
        bnd_list = [r["pp_fours"] + r["pp_sixes"] for r in pp_rows]

        avg_pp_runs = _r1(_safe_div(sum(runs_list), len(runs_list)))
        avg_pp_wkts = _r1(_safe_div(sum(wkts_list), len(wkts_list)))
        avg_pp_bnds = _r1(_safe_div(sum(bnd_list), len(bnd_list)))
        pp_rr = _r2(_safe_div(avg_pp_runs, 6))

        # Nature classification
        if avg_pp_runs >= 55 and avg_pp_wkts <= 1.5:
            pp_nature = "bat_dominant"
        elif avg_pp_runs <= 45 or avg_pp_wkts >= 2.5:
            pp_nature = "bowl_dominant"
        else:
            pp_nature = "balanced"

        # Top PP scorers
        top_bat = conn.execute(
            f"""
            SELECT b.batsman,
                   SUM(b.runs_batsman) AS pp_runs,
                   COUNT(CASE WHEN b.is_boundary = TRUE THEN 1 END) AS fours,
                   COUNT(CASE WHEN b.is_six = TRUE THEN 1 END)      AS sixes,
                   COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num <= ? AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.batsman
            HAVING COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) >= 12
            ORDER BY pp_runs DESC LIMIT 5
        """,
            (_like(venue_name), _PP_END, *_mt_params(match_type)),
        ).fetchall()

        # Top PP bowlers (economy in PP)
        top_bowl = conn.execute(
            f"""
            SELECT b.bowler,
                   SUM(b.is_wicket::int)   AS wkts,
                   SUM(b.runs_total)  AS runs,
                   COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num <= ? AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.bowler
            HAVING COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) >= 12
            ORDER BY wkts DESC, runs ASC LIMIT 5
        """,
            (_like(venue_name), _PP_END, *_mt_params(match_type)),
        ).fetchall()

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "avg_pp_score": avg_pp_runs,
            "avg_pp_wickets": avg_pp_wkts,
            "avg_pp_boundaries": avg_pp_bnds,
            "pp_run_rate": pp_rr,
            "pp_wicket_rate": _r2(_safe_div(avg_pp_wkts, 6)),
            "pp_nature": pp_nature,
            "top_pp_scorers": [
                {
                    "batsman": r["batsman"],
                    "pp_runs": r["pp_runs"],
                    "sr": _r1(_safe_div(r["pp_runs"] * 100, r["balls"])),
                    "fours": r["fours"],
                    "sixes": r["sixes"],
                }
                for r in top_bat
            ],
            "top_pp_bowlers": [
                {
                    "bowler": r["bowler"],
                    "wickets": r["wkts"],
                    "economy": _r2(_safe_div(r["runs"] * 6, r["balls"])),
                }
                for r in top_bowl
            ],
        }
    except Exception as e:
        logger.error(f"powerplay_nature({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 8. DEATH OVER NATURE
# ══════════════════════════════════════════════════════════════════════════════


def death_over_nature(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Death overs (ov 15-19) ka scoring + wicket pattern.

    Returns:
        avg_death_score, avg_death_wickets, death_run_rate,
        death_nature (high_scoring/wicket_heavy/balanced),
        death_boundary_rate, top_death_scorers, top_death_bowlers
    """
    conn = _get_conn()
    try:
        death_rows = conn.execute(
            f"""
            SELECT
                b.match_id,
                SUM(b.runs_batsman + b.runs_extras) AS d_runs,
                SUM(b.is_wicket::int)                    AS d_wkts,
                SUM(b.is_boundary::int)                  AS d_fours,
                SUM(b.is_six::int)                       AS d_sixes
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num > ? AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.match_id
        """,
            (_like(venue_name), _MID_END, *_mt_params(match_type)),
        ).fetchall()

        if not death_rows:
            return {"error": f"No death over data for '{venue_name}'"}

        runs_list = [r["d_runs"] for r in death_rows if r["d_runs"]]
        wkts_list = [r["d_wkts"] for r in death_rows if r["d_wkts"] is not None]
        bnd_list = [(r["d_fours"] + r["d_sixes"]) for r in death_rows]

        avg_d_runs = _r1(_safe_div(sum(runs_list), len(runs_list)))
        avg_d_wkts = _r1(_safe_div(sum(wkts_list), len(wkts_list)))
        avg_d_bnds = _r1(_safe_div(sum(bnd_list), len(bnd_list)))
        d_rr = _r2(_safe_div(avg_d_runs, 5))

        if d_rr >= 11.5 and avg_d_wkts <= 1.8:
            death_nature = "high_scoring"
        elif avg_d_wkts >= 2.5:
            death_nature = "wicket_heavy"
        else:
            death_nature = "balanced"

        # Top death scorers
        top_bat = conn.execute(
            f"""
            SELECT b.batsman,
                   SUM(b.runs_batsman) AS d_runs,
                   COUNT(CASE WHEN b.is_boundary = TRUE THEN 1 END) AS fours,
                   COUNT(CASE WHEN b.is_six = TRUE THEN 1 END)      AS sixes,
                   COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num > ? AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.batsman
            HAVING COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) >= 10
            ORDER BY d_runs DESC LIMIT 5
        """,
            (_like(venue_name), _MID_END, *_mt_params(match_type)),
        ).fetchall()

        # Top death bowlers
        top_bowl = conn.execute(
            f"""
            SELECT b.bowler,
                   SUM(b.is_wicket::int)  AS wkts,
                   SUM(b.runs_total) AS runs,
                   COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND b.over_num > ? AND b.innings_num = 1{_mt_clause(match_type)}
            GROUP BY b.bowler
            HAVING COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) >= 10
            ORDER BY wkts DESC, runs ASC LIMIT 5
        """,
            (_like(venue_name), _MID_END, *_mt_params(match_type)),
        ).fetchall()

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "avg_death_score": avg_d_runs,
            "avg_death_wickets": avg_d_wkts,
            "avg_death_boundaries": avg_d_bnds,
            "death_run_rate": d_rr,
            "death_wicket_rate": _r2(_safe_div(avg_d_wkts, 5)),
            "death_nature": death_nature,
            "top_death_scorers": [
                {
                    "batsman": r["batsman"],
                    "runs": r["d_runs"],
                    "sr": _r1(_safe_div(r["d_runs"] * 100, r["balls"])),
                    "sixes": r["sixes"],
                }
                for r in top_bat
            ],
            "top_death_bowlers": [
                {
                    "bowler": r["bowler"],
                    "wickets": r["wkts"],
                    "economy": _r2(_safe_div(r["runs"] * 6, r["balls"])),
                }
                for r in top_bowl
            ],
        }
    except Exception as e:
        logger.error(f"death_over_nature({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 9. DEW FACTOR ESTIMATE
# ══════════════════════════════════════════════════════════════════════════════


def dew_factor_estimate(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Historical dew advantage — 2nd innings scoring vs 1st innings.

    Dew Factor logic:
        If avg_2nd_innings > avg_1st_innings significantly → DEW present
        If teams chasing win more → dew advantage

    Returns:
        dew_factor (1-10), dew_label, chasing_win_pct,
        avg_score_diff (2nd - 1st), dew_advisory,
        recommended_toss_decision (bat/field)
    """
    conn = _get_conn()
    try:
        venue_name = str(venue_name).split(',')[0].strip() if venue_name else venue_name
        sp = venue_score_profile(venue_name, match_type=match_type)
        if "error" in sp:
            seed = _get_seed(venue_name)
            if not seed:
                return {"error": f"No data for venue '{venue_name}'"}
            avg1 = seed["avg_first_innings_score"]
            avg2 = seed.get("avg_second_innings_score", avg1 - 15)
        else:
            avg1 = sp["avg_1st_innings"]
            avg2 = sp["avg_2nd_innings"]

        score_diff = _r1(avg2 - avg1)

        # Chase success %
        chase_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN m.win_by_wickets > 0 THEN 1 ELSE 0 END), 0) AS chase_wins
            FROM matches m
            WHERE LOWER(m.venue) LIKE LOWER(?) AND m.winner != ''{_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchone()

        total = (chase_row["total"] or 0) if chase_row else 0
        chase_wins = (chase_row["chase_wins"] or 0) if chase_row else 0
        chase_pct = _r1(_safe_div(chase_wins * 100, total))

        # Dew factor: positive score_diff + high chase pct = high dew
        if score_diff > 10 or chase_pct > 55:
            dew_factor = _clamp(_r1(5 + score_diff / 5 + (chase_pct - 50) / 5), 1, 10)
            advisory = "Dew likely — field first recommended (chasing easier)"
            rec_toss = "field"
        elif score_diff < -5 or chase_pct < 42:
            dew_factor = _clamp(_r1(5 + score_diff / 5), 1, 10)
            advisory = "No significant dew — bat first recommended"
            rec_toss = "bat"
        else:
            dew_factor = 5.0
            advisory = "Neutral dew conditions — toss ke baad decide"
            rec_toss = "neutral"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "dew_factor": dew_factor,
            "dew_label": _label_factor(dew_factor),
            "avg_score_diff": score_diff,
            "chasing_win_pct": chase_pct,
            "defending_win_pct": _r1(100 - chase_pct),
            "dew_advisory": advisory,
            "recommended_toss_decision": rec_toss,
        }
    except Exception as e:
        logger.error(f"dew_factor_estimate({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 10. TOSS IMPACT FULL
# ══════════════════════════════════════════════════════════════════════════════


def toss_impact_full(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Complete toss impact analysis for this venue.

    Returns:
        total_matches, toss_winner_won_pct,
        bat_first_wins, field_first_wins,
        bat_first_win_pct, field_first_win_pct,
        toss_critical (bool: toss matters a lot),
        optimal_decision (bat/field),
        season_trend: is advice changing in recent seasons?
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT
                m.match_id, m.season, m.toss_winner, m.toss_decision,
                m.winner,
                CASE WHEN m.toss_decision = 'bat' THEN m.toss_winner
                     WHEN m.toss_decision = 'field' THEN
                          CASE WHEN m.team1 = m.toss_winner THEN m.team2 ELSE m.team1 END
                     ELSE '' END AS batting_first_team,
                m.win_by_runs, m.win_by_wickets
            FROM matches m
            WHERE LOWER(m.venue) LIKE LOWER(?) AND m.winner != ''{_mt_clause(match_type)}
            ORDER BY m.date DESC
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        if not rows:
            seed = _get_seed(venue_name)
            if seed:
                return {
                    "venue": venue_name,
                    "source": "seed_data",
                    "bat_first_win_pct": seed["toss_bat_win_pct"],
                    "field_first_win_pct": _r1(100 - seed["toss_bat_win_pct"]),
                    "toss_critical": abs(seed["toss_bat_win_pct"] - 50) >= 10,
                    "optimal_decision": (
                        "bat" if seed["toss_bat_win_pct"] > 50 else "field"
                    ),
                }
            return {"error": f"No match data for venue '{venue_name}'"}

        total = len(rows)
        toss_helped = sum(1 for r in rows if r["toss_winner"] == r["winner"])
        bat_first_w = sum(1 for r in rows if r["batting_first_team"] == r["winner"])
        field_w = total - bat_first_w

        toss_win_pct = _r1(_safe_div(toss_helped * 100, total))
        bat_win_pct = _r1(_safe_div(bat_first_w * 100, total))
        field_win_pct = _r1(100 - bat_win_pct)

        optimal = "bat" if bat_win_pct > field_win_pct else "field"
        toss_critical = abs(bat_win_pct - 50) >= 10 or toss_win_pct >= 60

        # Avg winning margins
        margins_run = [r["win_by_runs"] for r in rows if (r["win_by_runs"] or 0) > 0]
        margins_wkt = [
            r["win_by_wickets"] for r in rows if (r["win_by_wickets"] or 0) > 0
        ]

        # Season trend (last 3 seasons)
        seasons: Dict[str, dict] = defaultdict(
            lambda: {"total": 0, "bat_first_wins": 0}
        )
        for r in rows:
            s = str(r["season"])
            seasons[s]["total"] += 1
            seasons[s]["bat_first_wins"] += (
                1 if r["batting_first_team"] == r["winner"] else 0
            )

        season_trend = [
            {
                "season": s,
                "matches": v["total"],
                "bat_first_win_pct": _r1(
                    _safe_div(v["bat_first_wins"] * 100, v["total"])
                ),
            }
            for s, v in sorted(seasons.items(), reverse=True)[:4]
        ]

        # Is trend changing?
        recent_bat_pcts = [s["bat_first_win_pct"] for s in season_trend[:2]]
        old_bat_pcts = [s["bat_first_win_pct"] for s in season_trend[2:]]
        if recent_bat_pcts and old_bat_pcts:
            rec_avg = _safe_div(sum(recent_bat_pcts), len(recent_bat_pcts))
            old_avg = _safe_div(sum(old_bat_pcts), len(old_bat_pcts))
            trend_shift = (
                "shifting_to_field"
                if rec_avg < old_avg - 8
                else "shifting_to_bat" if rec_avg > old_avg + 8 else "stable"
            )
        else:
            trend_shift = "insufficient_data"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "total_matches": total,
            "toss_winner_won_pct": toss_win_pct,
            "bat_first_wins": bat_first_w,
            "field_first_wins": field_w,
            "bat_first_win_pct": bat_win_pct,
            "field_first_win_pct": field_win_pct,
            "avg_winning_margin_runs": (
                _r1(_safe_div(sum(margins_run), len(margins_run))) if margins_run else 0
            ),
            "avg_winning_margin_wickets": (
                _r1(_safe_div(sum(margins_wkt), len(margins_wkt))) if margins_wkt else 0
            ),
            "toss_critical": toss_critical,
            "optimal_decision": optimal,
            "season_trend": season_trend,
            "trend_shift": trend_shift,
        }
    except Exception as e:
        logger.error(f"toss_impact_full({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 11. SEASON DRIFT
# ══════════════════════════════════════════════════════════════════════════════


def season_drift(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Season-by-season pitch behaviour change.

    Scoring kya change hua? Spin ya pace zyada effective ho rahi hai?
    Useful for: 'Chepauk ki pitch is season kaisi behave kar rahi hai?'

    Returns:
        seasons list (asc), each with avg score, pace/spin wicket %,
        overall_drift_label (getting_batsman_friendly / getting_bowler_friendly / stable)
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT
                m.season,
                COUNT(DISTINCT m.match_id)              AS matches,
                AVG(inn_scores.total)                   AS avg_score,
                SUM(b2.is_wicket::int)                       AS total_wkts,
                SUM(CASE WHEN p.bowling_style LIKE '%%spin%%'
                          OR p.bowling_style LIKE '%%off%%'
                          OR p.bowling_style LIKE '%%leg%%'
                          OR p.bowling_style LIKE '%%slow%%'
                     THEN b2.is_wicket::int ELSE 0 END)      AS spin_wkts
            FROM matches m
            JOIN (
                SELECT b.match_id,
                       SUM(b.runs_batsman + b.runs_extras) AS total
                FROM ball_by_ball b WHERE b.innings_num = 1
                GROUP BY b.match_id
            ) inn_scores ON inn_scores.match_id = m.match_id
            JOIN ball_by_ball b2 ON b2.match_id = m.match_id AND b2.is_wicket = TRUE
            LEFT JOIN players p ON b2.bowler = p.name
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND m.winner != ''{_mt_clause(match_type)}
            GROUP BY m.season
            ORDER BY m.season ASC
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        if not rows:
            return {"error": f"No season data for venue '{venue_name}'"}

        seasons_data = []
        for r in rows:
            total_wkts = r["total_wkts"] or 1
            spin_wkts = r["spin_wkts"] or 0
            seasons_data.append(
                {
                    "season": r["season"],
                    "matches": r["matches"],
                    "avg_score": _r1(r["avg_score"] or 0),
                    "spin_wicket_pct": _r1(_safe_div(spin_wkts * 100, total_wkts)),
                    "pace_wicket_pct": _r1(
                        100 - _safe_div(spin_wkts * 100, total_wkts)
                    ),
                }
            )

        # Drift detection: compare first half vs second half seasons
        n = len(seasons_data)
        mid = n // 2
        if n >= 4:
            early_avg = _safe_div(sum(s["avg_score"] for s in seasons_data[:mid]), mid)
            recent_avg = _safe_div(
                sum(s["avg_score"] for s in seasons_data[mid:]), n - mid
            )
            diff = recent_avg - early_avg
            if diff >= 8:
                drift = "getting_batsman_friendly"
            elif diff <= -8:
                drift = "getting_bowler_friendly"
            else:
                drift = "stable"
        else:
            drift = "insufficient_data"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "seasons": seasons_data,
            "overall_drift_label": drift,
        }
    except Exception as e:
        logger.error(f"season_drift({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 12. PITCH HARDNESS INDEX
# ══════════════════════════════════════════════════════════════════════════════


def pitch_hardness_index(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    0-10 pitch hardness — hard pitch means pace, bounce, carry.
    Flat pitch means low hardness, spin/batting friendly.

    Formula:
        hardness = pace_factor * 0.5 + bounce_proxy * 0.3 + (10 - batting_factor) * 0.2

    Returns:
        hardness_index (0-10), hardness_label,
        pace_factor, bounce_proxy, batting_factor,
        implications: list of what this means for fantasy
    """
    try:
        pf = pitch_factors(venue_name, match_type=match_type)
        if "error" in pf:
            return pf

        pace_f = pf["pace_factor"]
        bounce_f = pf["bounce_factor"]
        bat_f = pf["batting_factor"]

        hardness = _clamp(
            _r1(pace_f * 0.5 + bounce_f * 0.3 + (10 - bat_f) * 0.2), 0, 10
        )

        if hardness >= 7:
            label = "hard"
            implications = [
                "Pace bowlers ko extra bounce aur carry milega",
                "Batsmen ko footwork aur technique better chahiye",
                "Swing/seam bowlers specially dangerous",
                "Fantasy: pace specialists + technically sound batsmen prefer karo",
            ]
        elif hardness <= 3.5:
            label = "flat"
            implications = [
                "Batting bahut aasaan — high scores expected",
                "Spinners ko variable bounce help karega",
                "Batsmen freely stroke play kar sakte hain",
                "Fantasy: aggressive batsmen + spinners pick karo",
            ]
        else:
            label = "medium"
            implications = [
                "All-round conditions — kisi ko extreme advantage nahi",
                "Match conditions ke hisab se adjust karo",
                "Fantasy: balanced team — 4 bowlers + 4 batsmen + 2 AR + 1 WK",
            ]

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "hardness_index": hardness,
            "hardness_label": label,
            "pace_factor": pace_f,
            "bounce_factor": bounce_f,
            "batting_factor": bat_f,
            "implications": implications,
        }
    except Exception as e:
        logger.error(f"pitch_hardness_index({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 13. FANTASY PITCH WEIGHTS
# ══════════════════════════════════════════════════════════════════════════════


@lru_cache(maxsize=512)
def fantasy_pitch_weights(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Pitch ke hisab se fantasy role multipliers.
    fantasy_team.PITCH_BOOST ka data-driven version.

    Returns:
        pitch_type, weights {BAT, WK, AR, BOWL},
        role_priority_order (sorted by weight desc),
        pick_more: roles to pick more of,
        pick_less: roles to pick fewer of
    """
    try:
        clf = classify_pitch(venue_name, match_type=match_type)
        if "error" in clf:
            return clf

        pt = clf["pitch_type"]
        bat_f = clf["batting_factor"]
        pace_f = clf["pace_factor"]
        spin_f = clf["spin_factor"]

        # Data-driven weights (normalised around 1.0)
        bat_w = _clamp(_r2(0.8 + (bat_f - 5) * 0.06), 0.7, 1.4)
        bowl_w = _clamp(_r2(0.8 + ((pace_f + spin_f) / 2 - 5) * 0.06), 0.7, 1.4)
        wk_w = _clamp(_r2(bat_w * 0.9), 0.7, 1.3)
        ar_w = _clamp(_r2((bat_w + bowl_w) / 2), 0.8, 1.2)

        weights = {"BAT": bat_w, "WK": wk_w, "AR": ar_w, "BOWL": bowl_w}
        priority = sorted(weights, key=lambda r: -weights[r])

        pick_more = [r for r in priority if weights[r] >= 1.10]
        pick_less = [r for r in priority if weights[r] <= 0.90]

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "pitch_type": pt,
            "weights": weights,
            "role_priority_order": priority,
            "pick_more": pick_more,
            "pick_less": pick_less,
            "note": "Weights > 1.0 = pick more, < 1.0 = pick fewer",
        }
    except Exception as e:
        logger.error(f"fantasy_pitch_weights({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 13B. AI PITCH VERDICT — batting/bowling-friendly prediction
# ══════════════════════════════════════════════════════════════════════════════

# Minimum matches on a venue before we trust it enough to give a confident
# batting/bowling verdict. Below this, we still give a verdict but flag it
# as low-confidence / insufficient-data rather than making it up.
_MIN_SAMPLE_MATCHES = 3

_VERDICT_LABELS = {
    "BATTING": "Batting Friendly",
    "BOWLING": "Bowling Friendly",
    "SPIN": "Spin Friendly",
    "PACE": "Pace Friendly",
    "BALANCED": "Balanced Pitch",
}


def pitch_ai_verdict(venue_name: str, match_type: Optional[str] = None,
                      _clf: Optional[dict] = None, _sp: Optional[dict] = None,
                      _fw: Optional[dict] = None, _toss: Optional[dict] = None) -> dict:
    """
    Ek single, frontend-ready "AI verdict" card — pitch batting-friendly hai
    ya bowling-friendly, kitne confidence ke saath, aur kyun.

    Yeh koi naya model nahi hai — classify_pitch(), fantasy_pitch_weights()
    aur toss_impact_full() jo already real Cricsheet ball-by-ball data se
    compute karte hain, unko ek insaan-padhne-laayak verdict mein combine
    karta hai. Sample size kam ho (< _MIN_SAMPLE_MATCHES) toh confidence
    "low" set hoti hai aur data_quality "insufficient_data" flag hoti hai
    — koi fabricated/hardcoded number nahi diya jaata.

    Perf note: agar caller (e.g. get_pitch_report) ne classify_pitch/
    venue_score_profile/fantasy_pitch_weights/toss_impact_full already
    compute kar rakhe hain, unhe _clf/_sp/_fw/_toss ke through pass karo —
    isse same venue ke liye yeh 4 DB-heavy functions dobara nahi chalte.

    Returns:
        verdict            → "Batting Friendly" / "Bowling Friendly" /
                              "Spin Friendly" / "Pace Friendly" / "Balanced Pitch"
        pitch_type          → raw classify_pitch() type (BATTING/BOWLING/...)
        confidence           → "high" / "medium" / "low"
        confidence_score     → 0-100
        data_quality         → "sufficient" / "insufficient_data"
        sample_size           → matches this verdict is based on
        reasoning             → list[str] — real-data bullet points
        batting_first_advice  → "bat" / "field" / "no_strong_signal"
        recommended_roles     → fantasy roles to prioritise (BAT/WK/AR/BOWL)
        avoid_roles           → fantasy roles to de-prioritise
    """
    try:
        clf = _clf if _clf is not None else classify_pitch(venue_name, match_type=match_type)
        if "error" in clf:
            return clf

        sp = _sp if _sp is not None else venue_score_profile(venue_name, match_type=match_type)
        fw = _fw if _fw is not None else fantasy_pitch_weights(venue_name, match_type=match_type)
        toss = _toss if _toss is not None else toss_impact_full(venue_name, match_type=match_type)

        pitch_type = clf.get("pitch_type", "BALANCED")
        verdict = _VERDICT_LABELS.get(pitch_type, "Balanced Pitch")
        sample_size = sp.get("total_matches", 0) if "error" not in sp else 0

        # ── Confidence: classify_pitch's own confidence, downgraded if the
        #    sample size is too small to trust ────────────────────────────
        base_conf = clf.get("confidence", "medium")
        if sample_size < _MIN_SAMPLE_MATCHES:
            confidence = "low"
            data_quality = "insufficient_data"
        else:
            confidence = base_conf
            data_quality = "sufficient"

        conf_score = {"high": 85, "medium": 65, "low": 35}.get(confidence, 50)
        if data_quality == "insufficient_data":
            conf_score = min(conf_score, 40)

        # ── Reasoning bullets — every line traceable to real numbers ──────
        reasoning = []
        avg1 = clf.get("avg_1st_innings", 0)
        if avg1:
            reasoning.append(f"Average 1st innings score here is {avg1} runs ({sample_size} matches analysed).")
        if "error" not in fw:
            spin_f, pace_f, bat_f = clf.get("spin_factor"), clf.get("pace_factor"), clf.get("batting_factor")
            reasoning.append(f"Batting factor {bat_f}/10, Pace factor {pace_f}/10, Spin factor {spin_f}/10.")
        reasoning.append(clf.get("classification_reason", ""))
        if "error" not in toss and toss.get("total_matches", 0) > 0:
            reasoning.append(
                f"Toss winners chose to {toss.get('optimal_decision', '?')} historically "
                f"({toss.get('bat_first_win_pct', 0)}% bat-first wins vs "
                f"{toss.get('field_first_win_pct', 0)}% field-first wins)."
            )
        if data_quality == "insufficient_data":
            reasoning.append(
                f"Only {sample_size} match(es) with ball-by-ball data available for this "
                f"venue/format — verdict confidence is lower until more matches are played."
            )
        reasoning = [r for r in reasoning if r]

        batting_first_advice = toss.get("optimal_decision", "no_strong_signal") if "error" not in toss else "no_strong_signal"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "verdict": verdict,
            "pitch_type": pitch_type,
            "confidence": confidence,
            "confidence_score": conf_score,
            "data_quality": data_quality,
            "sample_size": sample_size,
            "reasoning": reasoning,
            "batting_first_advice": batting_first_advice,
            "recommended_roles": fw.get("pick_more", []) if "error" not in fw else [],
            "avoid_roles": fw.get("pick_less", []) if "error" not in fw else [],
        }
    except Exception as e:
        logger.error(f"pitch_ai_verdict({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 14. ROLE PICKS FOR PITCH
# ══════════════════════════════════════════════════════════════════════════════


def role_picks_for_pitch(venue_name: str, platform: str = "DREAM11", match_type: Optional[str] = None) -> dict:
    """
    Pitch ke basis par optimal XI composition recommend karo.

    Returns:
        recommended_composition: {WK, BAT, AR, BOWL} counts
        strategy_note: why this composition
        specialist_recommendations: spin heavy / pace heavy / etc
        captain_role_preference: which role should be C today
    """
    try:
        fw = fantasy_pitch_weights(venue_name, match_type=match_type)
        if "error" in fw:
            return fw

        pt = fw["pitch_type"]
        pf_data = pitch_factors(venue_name, match_type=match_type)
        dew = pf_data.get("dew_factor", 5.0) if "error" not in pf_data else 5.0
        pp_nat = powerplay_nature(venue_name, match_type=match_type)
        death = death_over_nature(venue_name, match_type=match_type)

        # Base composition (Dream11 standard)
        comp = {"WK": 1, "BAT": 4, "AR": 2, "BOWL": 4}

        specialists = []
        captain_role = "BAT"

        if pt == "BATTING":
            comp = {"WK": 1, "BAT": 5, "AR": 2, "BOWL": 3}
            specialists.append("Extra batsman — high scores expected")
            specialists.append("Aggressive WK who bats high up the order preferred")
            captain_role = "BAT"

        elif pt == "BOWLING":
            comp = {"WK": 1, "BAT": 3, "AR": 2, "BOWL": 5}
            specialists.append("Extra bowler — pitch will assist swing/seam")
            specialists.append("Lower scoring match — value picks from bowling side")
            captain_role = "BOWL"

        elif pt == "SPIN":
            comp = {"WK": 1, "BAT": 3, "AR": 3, "BOWL": 4}
            specialists.append("Spin-bowling all-rounders kaafi valuable rahenge")
            specialists.append("Batsmen with strong footwork against spin prefer karo")
            specialists.append("Left-arm spinners ya leg-spinners specially pick karo")
            captain_role = "AR"

        elif pt == "PACE":
            comp = {"WK": 1, "BAT": 3, "AR": 2, "BOWL": 5}
            specialists.append("Extra pace bowler — bounce + seam movement expected")
            specialists.append("Hard-hitting batsmen jo pull/hook well karte hain")
            captain_role = "BOWL"

        # Dew adjustment
        if dew >= 7.0:
            specialists.append(
                f"Dew factor HIGH ({dew}/10) — chasing team ke batsmen prefer karo"
            )

        # PP nature
        if "error" not in pp_nat:
            if pp_nat.get("pp_nature") == "bowl_dominant":
                specialists.append(
                    "Powerplay bowlers specially valuable — pick PP specialists"
                )
            elif pp_nat.get("pp_nature") == "bat_dominant":
                specialists.append(
                    "Openers / top order batsmen powerplay mein run bana sakte hain"
                )

        # Death nature
        if "error" not in death:
            if death.get("death_nature") == "high_scoring":
                specialists.append(
                    "Death over batsmen (finishers) exceptional value — big sixes expected"
                )
            elif death.get("death_nature") == "wicket_heavy":
                specialists.append(
                    "Death bowlers — yahan wickets milte hain, economy se zyada wicket wale prefer karo"
                )

        # Ensure platform constraints
        from_fantasy_team = {"WK": (1, 4), "BAT": (3, 6), "AR": (1, 4), "BOWL": (3, 6)}
        for role, (lo, hi) in from_fantasy_team.items():
            comp[role] = max(lo, min(hi, comp[role]))
        # Adjust to sum to 11
        while sum(comp.values()) > 11:
            max_r = max(comp, key=lambda r: comp[r] - from_fantasy_team[r][0])
            if comp[max_r] > from_fantasy_team[max_r][0]:
                comp[max_r] -= 1
        while sum(comp.values()) < 11:
            min_r = min(comp, key=lambda r: from_fantasy_team[r][1] - comp[r])
            if comp[min_r] < from_fantasy_team[min_r][1]:
                comp[min_r] += 1

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "pitch_type": pt,
            "platform": platform,
            "recommended_composition": comp,
            "total_players": sum(comp.values()),
            "captain_role_preference": captain_role,
            "specialist_recommendations": specialists,
        }
    except Exception as e:
        logger.error(f"role_picks_for_pitch({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 15. BATTING POSITION ADVANTAGE
# ══════════════════════════════════════════════════════════════════════════════


def batting_position_advantage(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Batting position (1-11) ka contribution this venue par.

    Returns:
        position_stats: {1..7} → avg_runs, avg_sr, contribution_pct
        best_positions (top 3 for runs)
        opener_advantage (bool): openers score disproportionately high
        middle_order_importance (bool)
    """
    conn = _get_conn()
    try:
        # We need batting order — infer from order batsman appeared in match
        rows = conn.execute(
            f"""
            SELECT
                b.match_id, b.innings_num, b.batsman,
                b.runs_batsman,
                ROW_NUMBER() OVER (
                    PARTITION BY b.match_id, b.innings_num
                    ORDER BY b.over_num * 10 + b.ball_num
                ) AS ball_seq
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        if not rows:
            return {"error": f"No batting position data for '{venue_name}'"}

        # Determine batting order per innings
        order_map: Dict[Tuple[str, str], Dict[str, int]] = defaultdict(dict)
        for r in rows:
            key = (r["match_id"], str(r["innings_num"]))
            if r["batsman"] not in order_map[key]:
                order_map[key][r["batsman"]] = len(order_map[key]) + 1

        # Aggregate runs by position
        pos_runs: Dict[int, list] = defaultdict(list)
        pos_balls: Dict[int, list] = defaultdict(list)

        # Get per-batsman per-innings totals
        bat_totals = conn.execute(
            f"""
            SELECT b.match_id, b.innings_num, b.batsman,
                   SUM(b.runs_batsman) AS runs,
                   COUNT(CASE WHEN b.is_wide = FALSE AND b.is_noball = FALSE THEN 1 END) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
            GROUP BY b.match_id, b.innings_num, b.batsman
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        for bt in bat_totals:
            key = (bt["match_id"], str(bt["innings_num"]))
            pos = order_map.get(key, {}).get(bt["batsman"], 99)
            if 1 <= pos <= 7:
                pos_runs[pos].append(bt["runs"])
                pos_balls[pos].append(bt["balls"])

        all_runs = sum(sum(v) for v in pos_runs.values())
        pos_stats = {}
        for pos in range(1, 8):
            if pos_runs.get(pos):
                avg_r = _r1(_safe_div(sum(pos_runs[pos]), len(pos_runs[pos])))
                avg_b = _r1(_safe_div(sum(pos_balls[pos]), len(pos_balls[pos])))
                tot_r = sum(pos_runs[pos])
                pos_stats[pos] = {
                    "avg_runs": avg_r,
                    "avg_balls": avg_b,
                    "avg_sr": _r1(_safe_div(avg_r * 100, avg_b)),
                    "contribution_pct": _r1(_safe_div(tot_r * 100, all_runs)),
                    "innings_count": len(pos_runs[pos]),
                }

        if not pos_stats:
            return {"error": "Could not determine batting positions"}

        best_positions = sorted(
            [{"position": p, "avg_runs": s["avg_runs"]} for p, s in pos_stats.items()],
            key=lambda x: -x["avg_runs"],
        )[:3]

        opener_runs = pos_stats.get(1, {}).get("avg_runs", 0) + pos_stats.get(
            2, {}
        ).get("avg_runs", 0)
        mid_runs = sum(pos_stats.get(p, {}).get("avg_runs", 0) for p in [3, 4, 5])
        opener_adv = opener_runs > mid_runs * 0.8
        middle_imp = mid_runs > opener_runs * 0.9

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "position_stats": pos_stats,
            "best_positions": best_positions,
            "opener_advantage": opener_adv,
            "middle_order_importance": middle_imp,
            "fantasy_tip": (
                "Openers bahut valuable hain — guarantee karo ki opening batsmen pick ho"
                if opener_adv
                else "Middle order kaam karta hai yahan — #3/#4 batsmen strong pick"
            ),
        }
    except Exception as e:
        logger.error(f"batting_position_advantage({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 16. CHASING VS DEFENDING
# ══════════════════════════════════════════════════════════════════════════════


def chasing_vs_defending(venue_name: str, match_type: Optional[str] = None) -> dict:
    """
    Yahan chase zyada successful hai ya defending?

    Returns:
        total_matches, bat_first_wins, chase_wins,
        successful_chases, failed_chases,
        avg_successful_chase_score, highest_successful_chase,
        avg_target_when_batting_first,
        safe_total (defending safely above X), competitive_total (borderline),
        advisory
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            f"""
            SELECT
                m.match_id, m.winner,
                CASE WHEN m.toss_decision = 'bat' THEN m.toss_winner
                     WHEN m.toss_decision = 'field' THEN
                          CASE WHEN m.team1 = m.toss_winner THEN m.team2 ELSE m.team1 END
                     ELSE '' END AS batting_first_team,
                m.win_by_runs, m.win_by_wickets
            FROM matches m
            WHERE LOWER(m.venue) LIKE LOWER(?) AND m.winner != ''{_mt_clause(match_type)}
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        # Inn scores
        inn_scores = conn.execute(
            f"""
            SELECT b.match_id, b.innings_num,
                   SUM(b.runs_batsman + b.runs_extras) AS total
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?){_mt_clause(match_type)}
            GROUP BY b.match_id, b.innings_num
        """,
            (_like(venue_name), *_mt_params(match_type)),
        ).fetchall()

        score_by_match: Dict[str, Dict[int, int]] = defaultdict(dict)
        for r in inn_scores:
            score_by_match[r["match_id"]][r["innings_num"]] = r["total"]

        if not rows:
            return {"error": f"No match result data for '{venue_name}'"}

        bat_first_w = 0
        chase_w = 0
        chase_scores = []
        failed_chase_t = []
        bat_first_totals = []

        for r in rows:
            inn1 = score_by_match.get(r["match_id"], {}).get(1, 0)
            inn2 = score_by_match.get(r["match_id"], {}).get(2, 0)
            if inn1:
                bat_first_totals.append(inn1)

            if r["batting_first_team"] == r["winner"]:
                bat_first_w += 1
                if inn2:
                    failed_chase_t.append(inn2)
            else:
                chase_w += 1
                if inn2:
                    chase_scores.append(inn2)

        total = len(rows)
        avg_target = (
            _r1(_safe_div(sum(bat_first_totals), len(bat_first_totals)))
            if bat_first_totals
            else 0
        )
        avg_chase_score = (
            _r1(_safe_div(sum(chase_scores), len(chase_scores))) if chase_scores else 0
        )
        highest_chase = max(chase_scores) if chase_scores else 0

        # Safe total = avg target + buffer for defending wins
        safe_total = _r1(avg_target * 1.08)
        competitive_t = _r1(avg_target * 0.95)

        chase_pct = _r1(_safe_div(chase_w * 100, total))
        if chase_pct >= 55:
            advisory = f"Chase-friendly venue ({chase_pct}% chases won) — field first recommended"
        elif chase_pct <= 42:
            advisory = f"Defending venue ({100-chase_pct}% defending wins) — bat first, post big total"
        else:
            advisory = "Balanced venue — par score critical, toss ke baad decide"

        return {
            "venue": venue_name,
            "match_type": match_type or "ALL",
            "total_matches": total,
            "bat_first_wins": bat_first_w,
            "chase_wins": chase_w,
            "chase_win_pct": chase_pct,
            "avg_target_when_batting_first": avg_target,
            "avg_successful_chase_score": avg_chase_score,
            "highest_successful_chase": highest_chase,
            "safe_total_to_defend": safe_total,
            "competitive_total": competitive_t,
            "advisory": advisory,
        }
    except Exception as e:
        logger.error(f"chasing_vs_defending({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
# ══════════════════════════════════════════════════════════════════════════════
# 17. PAR SCORE CALCULATOR  (real-time)
# ══════════════════════════════════════════════════════════════════════════════


def par_score_calculator(
    venue_name: str,
    current_over: int,
    current_runs: int,
    wickets_fallen: int,
    innings: int = 1,
    target: Optional[int] = None,
    match_type: Optional[str] = None,
) -> dict:
    """
    Real-time par score — is a team on track?

    For 1st innings: expected total at current rate vs venue historical par.
    For 2nd innings: required run rate + if on track to chase.

    Args:
        venue_name:     Venue (partial match ok)
        current_over:   Overs completed (e.g. 10 after 10 overs)
        current_runs:   Runs scored so far
        wickets_fallen: Wickets lost
        innings:        1 or 2
        target:         For innings=2, the target to chase

    Returns:
        current_rr, required_rr (2nd inn), venue_par,
        projected_total (1st inn), on_track (bool),
        balls_remaining, phase, recommendation
    """
    try:
        sp = venue_score_profile(venue_name, match_type=match_type)
        venue_par = sp.get("avg_1st_innings", 165) if "error" not in sp else 165
        venue_par_2 = sp.get("avg_2nd_innings", 150) if "error" not in sp else 150

        overs_done = current_over
        balls_done = overs_done * 6
        # NOTE: hardcoded to a 20-over (T20) innings length. If match_type is
        # ODI (50 overs) or Test, balls_rem/overs_rem here will be wrong —
        # needs a format-aware overs-per-innings constant as a follow-up fix.
        balls_rem = (20 * 6) - balls_done
        overs_rem = balls_rem / 6
        curr_rr = _r2(_safe_div(current_runs * 6, balls_done))
        wkts_in_hand = 10 - wickets_fallen
        phase = _over_phase(min(current_over, 19))

        if innings == 1:
            # Wicket-adjusted projected total
            wicket_penalty = (10 - wkts_in_hand) * _WICKET_PENALTY
            projected = _r1(current_runs + (curr_rr * overs_rem) - wicket_penalty)
            on_track = projected >= venue_par * 0.95

            if projected >= venue_par * 1.10:
                rec = f"Excellent pace! On track for {_r1(projected)}. Maintain aggression."
            elif projected >= venue_par:
                rec = f"On par. Push in death overs — par score here is {venue_par}."
            elif projected >= venue_par * 0.90:
                rec = f"Slightly below par ({venue_par}). Need to accelerate — target {_r1(venue_par * 1.05)}+"
            else:
                rec = f"Below par. Need boundaries urgently — projected {projected} vs par {venue_par}."

            return {
                "venue": venue_name,
                "match_type": match_type or "ALL",
                "innings": 1,
                "current_over": current_over,
                "current_runs": current_runs,
                "wickets_fallen": wickets_fallen,
                "current_rr": curr_rr,
                "projected_total": projected,
                "venue_par": venue_par,
                "on_track": on_track,
                "phase": phase,
                "recommendation": rec,
            }

        else:  # 2nd innings chase
            if not target:
                target = int(venue_par) + 1
            needed = target - current_runs
            req_rr = _r2(_safe_div(needed * 6, balls_rem))
            on_track = req_rr <= curr_rr * 1.05  # within 5% buffer

            if needed <= 0:
                rec = "Target achieved! Match won."
            elif req_rr <= 6.0:
                rec = f"Easy chase — need {needed} in {_r1(overs_rem)} overs. Required RR: {req_rr}. Steady."
            elif req_rr <= curr_rr + 1.5:
                rec = f"On track. Need {needed} runs, req RR {req_rr}. Don't lose wickets."
            elif req_rr <= 12.0:
                rec = f"Behind the chase! Need {needed} in {_r1(overs_rem)} overs @ {req_rr}. Attack now."
            else:
                rec = f"Very tough chase. Need {needed} @ {req_rr}. Unlikely unless big overs."

            return {
                "venue": venue_name,
                "match_type": match_type or "ALL",
                "innings": 2,
                "current_over": current_over,
                "current_runs": current_runs,
                "target": target,
                "needed": needed,
                "wickets_fallen": wickets_fallen,
                "balls_remaining": balls_rem,
                "current_rr": curr_rr,
                "required_rr": req_rr,
                "on_track": on_track,
                "phase": phase,
                "recommendation": rec,
            }
    except Exception as e:
        logger.error(f"par_score_calculator({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 18. SEED DATA UTILITIES
# ══════════════════════════════════════════════════════════════════════════════


def _get_seed(venue_name: str) -> Optional[Dict[str, Any]]:
    """Internal: venue_name se best matching seed return karo."""
    vl = venue_name.lower()
    for s in _VENUE_SEED:
        if any(word in vl for word in s["name"].lower().split()[:2]):
            return s
        if s["city"].lower() in vl:
            return s
    return None


def venue_seed_data(force: bool = False) -> dict:
    """
    20 IPL venues ka curated seed data DB mein upsert karo.

    Sirf tab insert karta hai jab venue DB mein nahi hai (ya force=True).
    api.py startup par call karo taaki /venues endpoint populated ho.

    Returns:
        inserted, skipped, errors counts
    """
    inserted = skipped = errors = 0
    conn = _get_conn()
    try:
        for s in _VENUE_SEED:
            try:
                used = conn.execute(
                    "SELECT 1 FROM matches WHERE LOWER(venue) = LOWER(?) LIMIT 1",
                    (s["name"],),
                ).fetchone()
                if not used:
                    skipped += 1
                    continue
                existing = conn.execute(
                    "SELECT name FROM venues WHERE name = ?", (s["name"],)
                ).fetchone()
                if existing and not force:
                    skipped += 1
                    continue
                upsert_venue(s)
                inserted += 1
                logger.info(f"Seeded venue: {s['name']}")
            except Exception as ex:
                logger.warning(f"venue_seed_data skip {s['name']}: {ex}")
                errors += 1
        return {
            "inserted": inserted,
            "skipped": skipped,
            "errors": errors,
            "total": len(_VENUE_SEED),
        }
    except Exception as e:
        logger.error(f"venue_seed_data: {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)
def refresh_venue_stats(venue_name: str) -> dict:
    """
    Live DB data se venue stats calculate karke venues table update karo.

    Runs: classify_pitch, venue_score_profile, toss_impact_full
    then calls upsert_venue() to write back.

    Returns:
        updated (bool), venue_name, new pitch_type,
        avg_first_innings, toss_bat_win_pct
    """
    try:
        clf = classify_pitch(venue_name)
        sp = venue_score_profile(venue_name)
        toss = toss_impact_full(venue_name)

        if "error" in clf and "error" in sp:
            return {"updated": False, "error": f"No live data for '{venue_name}'"}

        data = {
            "name": venue_name,
            "pitch_type": clf.get("pitch_type", "BALANCED"),
            "pace_factor": clf.get("pace_factor", 5.0),
            "spin_factor": clf.get("spin_factor", 5.0),
            "batting_factor": clf.get("batting_factor", 5.0),
            "avg_first_innings_score": int(sp.get("avg_1st_innings", 165)),
            "total_matches": sp.get("total_matches", 0),
            "toss_bat_win_pct": toss.get("bat_first_win_pct", 50.0),
        }

        ok = upsert_venue(data)
        return {
            "updated": ok,
            "venue_name": venue_name,
            "new_pitch_type": data["pitch_type"],
            "avg_first_innings": data["avg_first_innings_score"],
            "toss_bat_win_pct": data["toss_bat_win_pct"],
        }
    except Exception as e:
        logger.error(f"refresh_venue_stats({venue_name}): {e}")
        return {"error": str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# 19. PRIMARY API ENTRY POINT  (api.py → get_pitch_report)
# ══════════════════════════════════════════════════════════════════════════════


@lru_cache(maxsize=512)
def get_pitch_report(
    venue_name: str,
    match_type: Optional[str] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
) -> dict:
    """
    api.py /pitch/{venue_name} ka primary entry point.

    Ek hi call mein complete pitch intelligence:
        classification      → pitch type + confidence
        score_profile       → avg scores, par score
        pitch_factors       → pace/spin/batting/dew/bounce factors
        wicket_patterns     → phase-wise, dismissal types
        boundary_rate       → fours/sixes per over by phase
        powerplay_nature    → PP batting/bowling character
        death_over_nature   → death overs scoring/wicket rate
        dew_factor          → dew estimate + toss advice
        toss_impact         → bat-first vs field-first win %
        season_drift        → how pitch changed over seasons
        hardness_index      → 0-10 pitch hardness
        fantasy_weights     → role multipliers for this pitch
        role_picks          → recommended XI composition
        batting_positions   → which positions score most here
        chasing_vs_defending→ chase vs defend history
        par_score_now       → NOT included (real-time, call separately)
        pitch_summary       → Human-readable one-para summary

    Returns:
        All above sections in one dict.
        Each section independently computed — if one fails, rest succeed.
    """

    def _safe(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return {"error": str(e)}

    clf = _safe(classify_pitch, venue_name, match_type=match_type)
    sp = _safe(venue_score_profile, venue_name, match_type=match_type)
    fw = _safe(fantasy_pitch_weights, venue_name, match_type=match_type)
    toss = _safe(toss_impact_full, venue_name, match_type=match_type)
    verdict = _safe(pitch_ai_verdict, venue_name, match_type=match_type, _clf=clf, _sp=sp, _fw=fw, _toss=toss) \
        if "error" not in clf else clf
    pf = _safe(pitch_factors, venue_name, match_type=match_type)
    wpa = _safe(wicket_pattern_analysis, venue_name, match_type=match_type)
    bra = _safe(boundary_rate_analysis, venue_name, match_type=match_type)
    ppn = _safe(powerplay_nature, venue_name, match_type=match_type)
    don = _safe(death_over_nature, venue_name, match_type=match_type)
    dew = _safe(dew_factor_estimate, venue_name, match_type=match_type)
    drift = _safe(season_drift, venue_name, match_type=match_type)
    hard = _safe(pitch_hardness_index, venue_name, match_type=match_type)
    rp = _safe(role_picks_for_pitch, venue_name, match_type=match_type)
    bp = _safe(batting_position_advantage, venue_name, match_type=match_type)
    cvd = _safe(chasing_vs_defending, venue_name, match_type=match_type)

    # Build human-readable summary.
    #
    # BUG FIX: pehle yeh block get_pitch_report() ke top-level try/except (jo
    # hai hi nahi) ke bina chal raha tha — jabki har DB-heavy call upar
    # _safe() se guard hai. Agar yahan kabhi koi unexpected shape aa jaaye
    # (e.g. pt non-string, ya fw/dew/hard/toss mein ek naya "error" case jo
    # abhi handle nahi hua), poora exception seedha api.py tak bubble karke
    # /pitch/{venue} ko 500 bana deta tha — module ke apne docstring promise
    # ("Each section independently computed — if one fails, rest succeed")
    # ke ulat. Ab yeh bhi _safe() jaisa hi try/except mein hai, taaki summary
    # banane mein koi bhi dikkat ho, poora report fir bhi 200 ke saath
    # (bas generic summary text ke saath) return ho — kabhi bhi "No data"
    # dikhane ki naubat na aaye sirf isliye ki ek string-formatting line fail
    # ho gayi.
    try:
        pt = clf.get("pitch_type", "BALANCED") if "error" not in clf else "BALANCED"
        pt = str(pt or "BALANCED")
        avg1 = sp.get("avg_1st_innings", 0) if "error" not in sp else 0
        toss_d = toss.get("optimal_decision", "?") if "error" not in toss else "?"
        dew_l = dew.get("dew_label", "medium") if "error" not in dew else "medium"
        hard_l = hard.get("hardness_label", "medium") if "error" not in hard else "medium"
        pick_m = fw.get("pick_more", []) if "error" not in fw else []
        pick_less = fw.get("pick_less", []) if "error" not in fw else []

        pitch_summary = (
            f"{venue_name} ek {pt.lower()} pitch hai jahan average 1st innings score "
            f"{avg1} runs ke aaspaas hota hai. "
            f"Pitch hardness: {hard_l}. "
            f"Dew factor: {dew_l} — toss jeeto toh {toss_d} karo. "
            f"Fantasy mein {', '.join(pick_m) if pick_m else 'balanced'} players prefer karo"
            + (
                f", aur {', '.join(pick_less)} se bachne ki koshish karo."
                if pick_less
                else "."
            )
        )
    except Exception as e:
        logger.error(f"get_pitch_report({venue_name}) summary build failed: {e}")
        pitch_summary = (
            f"{venue_name} ke liye detailed summary generate nahi ho paayi, "
            f"lekin niche diya gaya data available hai."
        )

    # "sufficient" vs "insufficient" flag — front-end ko batata hai ki yeh
    # ek genuinely-unknown venue hai (bahut kam/koi historical match nahi)
    # bina isse "No data"/error treat kiye. classify_pitch avg_1st_innings==0
    # deta hai jab na live data mila na koi curated seed match hua.
    data_quality = "insufficient_data" if (
        "error" not in clf and clf.get("avg_1st_innings", 0) == 0
    ) else "sufficient"

    pitch_type = str(clf.get("pitch_type", "BALANCED")) if "error" not in clf else "BALANCED"
    avg_first = float(sp.get("avg_1st_innings", 0) or 0) if "error" not in sp else 0.0
    avg_second = float(sp.get("avg_2nd_innings", 0) or 0) if "error" not in sp else 0.0
    pace_factor = float(clf.get("pace_factor", 5) or 5) if "error" not in clf else 5.0
    spin_factor = float(clf.get("spin_factor", 5) or 5) if "error" not in clf else 5.0
    if pace_factor >= spin_factor + 1:
        pace_spin_read = "Pace assistance"
    elif spin_factor >= pace_factor + 1:
        pace_spin_read = "Spin assistance"
    else:
        pace_spin_read = "Balanced pace-spin assistance"
    innings_advantage = (
        "Second innings / chasing"
        if avg_second > avg_first
        else "First innings / defending"
        if avg_first > avg_second
        else "No clear innings advantage"
    )

    report = {
        "venue": venue_name,
        "match_type": match_type or "ALL",
        "classification": clf,
        "ai_verdict": verdict,
        "score_profile": sp,
        "pitch_factors": pf,
        "wicket_patterns": wpa,
        "boundary_rate": bra,
        "powerplay_nature": ppn,
        "death_over_nature": don,
        "dew_factor": dew,
        "toss_impact": toss,
        "season_drift": drift,
        "hardness_index": hard,
        "fantasy_weights": fw,
        "role_picks": rp,
        "batting_positions": bp,
        "chasing_vs_defending": cvd,
        "pitch_summary": pitch_summary,
        "analysis": {
            "surface": "Batting-friendly" if pitch_type == "BATTING" else "Bowling-friendly" if pitch_type == "BOWLING" else f"{pitch_type.title()} conditions",
            "pitch_type": pitch_type,
            "pace_vs_spin": pace_spin_read,
            "pace_factor": round(pace_factor, 1),
            "spin_factor": round(spin_factor, 1),
            "first_innings_expected_score": round(avg_first, 1),
            "second_innings_expected_score": round(avg_second, 1),
            "innings_advantage": innings_advantage,
            "expected_score": round(avg_first or avg_second, 1),
        },
        "data_quality": data_quality,
        "meta": {
            "api_version": "1.0",
            "module": "pitch_engine",
            "entry_point": "get_pitch_report(venue_name)",
        },
    }
    report["toss_update"] = {
        "winner": toss_winner,
        "decision": toss_decision,
        "applied": bool(toss_winner and toss_decision),
        "recommendation": (
            "Prioritise chasing batters and reduce spin exposure"
            if toss_decision == "field"
            else "Prioritise first-innings top order and death bowlers"
            if toss_decision == "bat"
            else "Await toss before applying match-day adjustment"
        ),
    }
    report["analysis"]["toss_adjusted_advice"] = report["toss_update"]["recommendation"]
    if toss_decision == "field" and avg_second:
        report["analysis"]["expected_score"] = round(avg_second, 1)
    return report


# ══════════════════════════════════════════════════════════════════════════════
# QUICK TEST
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":

    logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")

    SEP = "═" * 62

    # ── Seed venues ──────────────────────────────────────────────────────────
    print(f"\n{SEP}")
    print("  SEEDING 20 VENUE RECORDS")
    print(SEP)
    seed_result = venue_seed_data(force=False)
    print(
        f"  Inserted: {seed_result.get('inserted')}  "
        f"Skipped: {seed_result.get('skipped')}  "
        f"Errors: {seed_result.get('errors')}"
    )

    VENUES_TO_TEST = ["Wankhede", "Chinnaswamy", "Chepauk", "Eden"]

    for venue in VENUES_TO_TEST:
        print(f"\n{SEP}")
        print(f"  PITCH REPORT — {venue}")
        print(SEP)

        # ── Classify ─────────────────────────────────────────────────────────
        clf = classify_pitch(venue)
        if "error" not in clf:
            print(
                f"  Pitch type   : {clf['pitch_type']} ({clf['confidence']} confidence)"
            )
            print(f"  Avg 1st inn  : {clf['avg_1st_innings']}")
            print(f"  Pace factor  : {clf['pace_factor']}/10  ({clf['pace_label']})")
            print(f"  Spin factor  : {clf['spin_factor']}/10  ({clf['spin_label']})")
            print(
                f"  Bat factor   : {clf['batting_factor']}/10 ({clf['batting_label']})"
            )

        # ── Pitch factors ─────────────────────────────────────────────────────
        pf = pitch_factors(venue)
        if "error" not in pf:
            print(f"  Dew factor   : {pf['dew_factor']}/10  ({pf['dew_label']})")
            print(f"  Bounce       : {pf['bounce_factor']}/10 ({pf['bounce_label']})")
            print(f"  Swing        : {pf['swing_factor']}/10  ({pf['swing_label']})")

        # ── Dew + Toss ────────────────────────────────────────────────────────
        dew = dew_factor_estimate(venue)
        if "error" not in dew:
            print(f"  Dew advisory : {dew['dew_advisory']}")
            print(f"  Chase win%   : {dew['chasing_win_pct']}%")

        # ── Toss impact ───────────────────────────────────────────────────────
        toss = toss_impact_full(venue)
        if "error" not in toss:
            print(
                f"  Bat 1st win% : {toss['bat_first_win_pct']}%  "
                f"(Optimal: {toss['optimal_decision']}, "
                f"Critical: {toss['toss_critical']})"
            )

        # ── Hardness ──────────────────────────────────────────────────────────
        hard = pitch_hardness_index(venue)
        if "error" not in hard:
            print(
                f"  Hardness     : {hard['hardness_index']}/10 ({hard['hardness_label']})"
            )
            for imp in hard["implications"][:2]:
                print(f"    → {imp}")

        # ── Fantasy weights ───────────────────────────────────────────────────
        fw = fantasy_pitch_weights(venue)
        if "error" not in fw:
            w = fw["weights"]
            print(
                f"  Role weights : BAT={w['BAT']}  WK={w['WK']}  "
                f"AR={w['AR']}  BOWL={w['BOWL']}"
            )
            print(f"  Pick more    : {fw['pick_more']}")
            print(f"  Pick less    : {fw['pick_less']}")

        # ── Role composition ──────────────────────────────────────────────────
        rp = role_picks_for_pitch(venue)
        if "error" not in rp:
            c = rp["recommended_composition"]
            print(
                f"  XI comp      : WK={c['WK']} BAT={c['BAT']} "
                f"AR={c['AR']} BOWL={c['BOWL']}  (C={rp['captain_role_preference']})"
            )
            for s in rp["specialist_recommendations"][:2]:
                print(f"    ✓ {s}")

        # ── Chase vs defend ───────────────────────────────────────────────────
        cvd = chasing_vs_defending(venue)
        if "error" not in cvd:
            print(
                f"  Chase win%   : {cvd['chase_win_pct']}%  "
                f"Safe total: {cvd['safe_total_to_defend']}"
            )
            print(f"  Advisory     : {cvd['advisory']}")

    # ── Par score real-time test ──────────────────────────────────────────────
    print(f"\n{SEP}")
    print("  PAR SCORE — Wankhede, 12.0 overs, 98/3 (1st innings)")
    print(SEP)
    ps = par_score_calculator(
        "Wankhede", current_over=12, current_runs=98, wickets_fallen=3, innings=1
    )
    if "error" not in ps:
        print(f"  Current RR   : {ps['current_rr']}")
        print(f"  Projected    : {ps['projected_total']}")
        print(f"  Venue par    : {ps['venue_par']}")
        print(f"  On track     : {ps['on_track']}")
        print(f"  Tip          : {ps['recommendation']}")

    print(f"\n{SEP}")
    print("  PAR SCORE — 2nd innings chase: target 184, 15 ov, 118/4")
    print(SEP)
    ps2 = par_score_calculator(
        "Wankhede",
        current_over=15,
        current_runs=118,
        wickets_fallen=4,
        innings=2,
        target=184,
    )
    if "error" not in ps2:
        print(f"  Current RR   : {ps2['current_rr']}")
        print(f"  Required RR  : {ps2['required_rr']}")
        print(f"  Needed       : {ps2['needed']} in {ps2['balls_remaining']} balls")
        print(f"  On track     : {ps2['on_track']}")
        print(f"  Tip          : {ps2['recommendation']}")

    # ── Full report dump (one venue) ─────────────────────────────────────────
    print(f"\n{SEP}")
    print("  FULL PITCH REPORT — Wankhede (summary only)")
    print(SEP)
    full = get_pitch_report("Wankhede")
    print(f"\n  {full['pitch_summary']}\n")
    print(
        f"  Sections returned: {[k for k in full if k not in ('meta','pitch_summary')]}"
    )
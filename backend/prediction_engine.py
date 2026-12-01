"""
prediction_engine.py — Hybrid Prediction Engine v4.0
Cricket AI Project

PRIMARY ENTRY POINT (used by fantasy_team.py):
    score_all_players(match_id, venue_name, pitch_type, conditions, tier)
        → List[PlayerScore]

COMPLETE FEATURE LIST:
  ✅ score_all_players()        — Main entry: ranked player scores for a match
  ✅ predict_player()           — Single player full prediction dict
  ✅ predict_match_players()    — All players in a match with tier gating
  ✅ hybrid_score()             — Rule-based + ML blend (configurable weight)
  ✅ rule_based_score()         — Pure stat-based prediction (FREE tier)
  ✅ ml_score()                 — XGBoost-based prediction (PREMIUM tier)
  ✅ captain_suggestions()      — Top 5 C/VC picks with reasoning
  ✅ differential_picks()       — Low-ownership, high-upside players
  ✅ role_adjusted_score()      — Pitch-type × role multiplier applied
  ✅ form_weighted_score()      — Recent form decay weighting (5-match window)
  ✅ venue_adjusted_score()     — Historical venue performance overlay
  ✅ matchup_score()            — Batsman vs Bowler H2H advantage
  ✅ phase_specialist_score()   — PP / mid / death overs specialist bonus
  ✅ consistency_adjusted()     — Consistent performers get bonus
  ✅ opposition_strength_factor() — Weak vs strong opposition adjustment
  ✅ prediction_confidence()    — Confidence % per player (data completeness)
  ✅ log_prediction()           — Auto-log to prediction_log table
  ✅ batch_predict()            — Efficient multi-match prediction
  ✅ get_prediction_history()   — Past predictions + accuracy tracking
  ✅ Tier access control        — FREE / BASIC / PREMIUM feature gates
  ✅ Dream11 scoring system     — Fantasy pts formula embedded
  ✅ Graceful fallbacks         — Never crashes, always returns valid data
  ✅ Full type hints throughout
  ✅ Structured logging

Tier Feature Matrix:
  FREE    → rule_based only, top-10 players, no C/VC reasoning, no matchups
  BASIC   → rule_based + form + venue, top-15, C/VC suggestions, basic matchups
  PREMIUM → full hybrid (ML + rules), all players, differential picks,
            phase specialist, H2H matchups, confidence scores, full reasoning

Integrates with:
    database.py     → get_connection(), log_prediction(), prediction_log table
    stats.py        → batting_stats(), bowling_stats(), venue_stats(),
                       batsman_vs_bowler(), top_performers()
    pitch_engine.py → get_pitch_report(), fantasy_pitch_weights()
    fantasy_team.py → score_all_players() is the primary import target

Run standalone to test:
    python3 backend/prediction_engine.py --match-id 1 --venue "Wankhede Stadium"
"""

from __future__ import annotations

import argparse
import json
import logging
from backend.match_simulator import simulate_match, simulate_player_performance
from backend.exceptions import PlayerNotFoundError, InsufficientDataError, PredictionError
from backend.config import ML_WEIGHT, RULE_WEIGHT, MIN_MATCHES_FOR_PREDICTION, CONFIDENCE_HIGH, CONFIDENCE_MID, D11_BATTING, D11_BOWLING, PITCH_MULTIPLIERS, batting_rules_for_format, bowling_rules_for_format
import sys
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

# ── Internal module imports (graceful if not available) ──────────────────────
try:
    from backend.database import get_connection, log_prediction, _PGCompatConnection, release_connection, read_session

    _DB_AVAILABLE = True
except ImportError:
    _DB_AVAILABLE = False
    logging.warning("database.py not found — DB features disabled")

try:
    from backend.stats import (
        batsman_vs_bowler,
        batting_career as batting_stats,
        bowling_career as bowling_stats,
        batting_recent_form,
        bowling_recent_form,
        venue_stats,
        _format_sql_conditions,
    )

    _STATS_AVAILABLE = True
except ImportError:
    _STATS_AVAILABLE = False
    logging.warning("stats.py not found — using fallback stat generation")

try:
    from pitch_engine import fantasy_pitch_weights, get_pitch_report

    _PITCH_AVAILABLE = True
except ImportError:
    _PITCH_AVAILABLE = False
    logging.warning("pitch_engine.py not found — using default pitch weights")

# ── ML imports (optional — only for PREMIUM tier) ───────────────────────────
try:
    import pickle
    import warnings

    import numpy as np
    from xgboost import XGBRegressor

    _ML_AVAILABLE = True
except ImportError:
    _ML_AVAILABLE = False
    logging.info("numpy/pickle not available — ML scoring disabled")

# ml/features.py builds the SAME 43/38-dim vectors that backend/train_real.py
# trains the real models against — using a different, hand-rolled vector here
# would silently mismatch feature counts and make every real-data-trained
# model fail prediction (caught below, returns 0.0).
try:
    from ml.features import batting_dict_to_vector, bowling_dict_to_vector

    _FEATURES_VEC_AVAILABLE = True
except ImportError:
    _FEATURES_VEC_AVAILABLE = False
    logging.warning("ml/features.py vector builders not found — using legacy 16-feature fallback")

try:
    from backend.recent_form_engine import (
        compute_batter_recent_form,
        compute_bowler_recent_form,
        compute_all_rounder_recent_form,
        compute_normalized_form_scores,
        fetch_venue_recent_form,
        fetch_opposition_recent_form,
    )
    _RECENT_ENGINE_AVAILABLE = True
except ImportError:
    _RECENT_ENGINE_AVAILABLE = False
    logging.warning("backend/recent_form_engine.py not found")

# ─────────────────────────────────────────────────────────────────────────────
# LOGGER
# ─────────────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | [prediction_engine] %(message)s",
)
logger = logging.getLogger("prediction_engine")


# ═════════════════════════════════════════════════════════════════════════════
# CONSTANTS & CONFIGURATION
# ═════════════════════════════════════════════════════════════════════════════

# Tier definitions
TIER_FREE = "FREE"
TIER_BASIC = "BASIC"
TIER_PREMIUM = "PREMIUM"

TIER_HIERARCHY = {TIER_FREE: 0, TIER_BASIC: 1, TIER_PREMIUM: 2}

# ML model path (legacy default — generic / T20-weighted single model)
_ML_MODEL_DIR = Path(__file__).resolve().parent.parent / "ml" / "saved_models"
_BAT_MODEL_PATH = _ML_MODEL_DIR / "batting_xgb.pkl"
_BOWL_MODEL_PATH = _ML_MODEL_DIR / "bowling_xgb.pkl"


def _native_model_path(path: Path) -> Path:
    return path.with_suffix(".json")


def _save_native_model(model: Any, path: Path) -> None:
    try:
        model.save_model(path)
    except TypeError:
        model.get_booster().save_model(path)

# ── Format-specific models (IPL / T20 / ODI / TEST) ────────────────────────────
# Har format ka apna trained model — recent-form, venue aur opposition patterns
# format ke hisaab se alag hote hain (T20 vs Test bilkul alag games hain), isliye
# ek hi combined model ki jagah 4 alag models train + serve kiye jaate hain.
# train karne ke liye: PYTHONPATH=. python3 backend/train_real.py --format ipl
MODEL_FORMATS = ("IPL", "T20", "ODI", "TEST")


def resolve_model_format(match_type: Optional[str], league: Optional[str] = None) -> str:
    """
    Cricsheet match_type (+ optional league/season naam) ko humare 4 model
    buckets mein se ek mein resolve karo: IPL / T20 / ODI / TEST.

    IPL ko T20 se alag isliye rakha hai kyunki app ka primary use-case hai aur
    behaviour (auction pricing, home conditions, squad depth) baaki T20 leagues
    se kaafi alag hota hai.
    """
    mt = (match_type or "T20").upper().strip()
    lg = (league or "").upper()

    if mt == "IPL" or "IPL" in mt or ("INDIAN PREMIER LEAGUE" in lg or "IPL" in lg):
        return "IPL"
    if mt in ("TEST", "MDM"):
        return "TEST"
    if mt in ("ODI", "ODM"):
        return "ODI"
    if mt in ("T20", "IT20"):
        return "T20"
    return "T20"


def model_paths_for_format(format_key: str) -> Tuple[Path, Path]:
    """Batting/bowling .pkl paths for a given format bucket (IPL/T20/ODI/TEST)."""
    fk = (format_key or "T20").upper()
    if fk not in MODEL_FORMATS:
        fk = "T20"
    suffix = fk.lower()
    return (
        _ML_MODEL_DIR / f"batting_xgb_{suffix}.pkl",
        _ML_MODEL_DIR / f"bowling_xgb_{suffix}.pkl",
    )

# Hybrid blend weights: rule_weight + ml_weight = 1.0
_HYBRID_RULE_WEIGHT = 0.45
# Loaded from config.py
_HYBRID_ML_WEIGHT = ML_WEIGHT

# Dream11 scoring constants (official ruleset)
D11 = {
    # Batting
    "run": 1.0,
    "boundary_4": 1.0,
    "boundary_6": 2.0,
    "half_century": 8.0,
    "century": 16.0,
    "duck_bat": -2.0,
    "sr_above_170": 6.0,  # SR 170+
    "sr_above_150": 4.0,  # SR 150-169.99
    "sr_above_130": 2.0,  # SR 130-149.99
    "sr_below_70": -6.0,  # SR < 70 (min 10 balls)
    "sr_below_60": -4.0,  # (hierarchy — use worst applicable)
    # Bowling
    "wicket": 25.0,
    "lbw_bowled": 8.0,  # bonus
    "3wkt": 4.0,
    "4wkt": 8.0,
    "5wkt": 16.0,
    "maiden": 4.0,
    "er_below_5": 6.0,  # Economy < 5 (min 2 overs)
    "er_below_6": 4.0,
    "er_below_7": 2.0,
    "er_above_10": -6.0,
    "er_above_9": -4.0,
    "er_above_8": -2.0,
    # Fielding
    "catch": 8.0,
    "stumping": 12.0,
    "run_out": 6.0,
    # Special
    "playing_xi": 4.0,
}

# Pitch type → role multiplier (fallback if pitch_engine not available)
_DEFAULT_PITCH_WEIGHTS: Dict[str, Dict[str, float]] = {
    "BATTING": {"BAT": 1.30, "WK": 1.20, "AR": 1.10, "BOWL": 0.80},
    "BOWLING": {"BAT": 0.80, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
    "SPIN": {"BAT": 0.90, "WK": 0.95, "AR": 1.05, "BOWL": 1.25},
    "PACE": {"BAT": 0.85, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
    "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
}

# Phase specialist bonus (additive to base score)
_PHASE_BONUS = {
    "PP_BATSMAN": 4.5,  # Powerplay top-order specialist
    "DEATH_BATSMAN": 5.0,  # Death-over hitter
    "PP_BOWLER": 5.5,  # Powerplay wicket-taker
    "DEATH_BOWLER": 5.0,  # Death-over specialist
    "SPIN_SPECIALIST": 4.0,  # Spinner on spin pitch
}

# Opposition strength tiers (can be loaded from DB in future)
_OPPOSITION_MODIFIER = {
    "STRONG": 0.85,  # Playing against top 4 teams → harder
    "AVERAGE": 1.00,
    "WEAK": 1.15,  # Playing against bottom 4  → easier
}

# Confidence calculation weights
_CONFIDENCE_WEIGHTS = {
    "has_career_stats": 0.25,
    "has_recent_stats": 0.35,
    "has_venue_stats": 0.20,
    "has_matchup_data": 0.20,
}


# ═════════════════════════════════════════════════════════════════════════════
# DATA CLASSES
# ═════════════════════════════════════════════════════════════════════════════


@dataclass
class PlayerScore:
    """
    Single player's prediction output — used by fantasy_team.py.

    All scores normalised to Dream11 expected fantasy points (0–200 range).
    """

    player_name: str
    role: str  # BAT / BOWL / AR / WK
    team: str
    credits: float  # Dream11 credit value (7.0–11.0)

    # Core scores
    base_score: float = 0.0  # Pre-adjustment rule-based score
    final_score: float = 0.0  # Post all-adjustments expected pts
    ml_score: float = 0.0  # XGBoost predicted pts (PREMIUM only)
    predicted_batting_pts: Optional[float] = None
    predicted_bowling_pts: Optional[float] = None

    # Adjustment breakdowns (for UI display)
    form_bonus: float = 0.0
    venue_bonus: float = 0.0
    pitch_multiplier: float = 1.0
    matchup_bonus: float = 0.0
    phase_bonus: float = 0.0
    consistency_bonus: float = 0.0
    fielding_bonus: float = 0.0
    opportunity_score: float = 0.0
    playing_xi_certainty: float = 0.0
    opposition_factor: float = 1.0
    weighted_components: Dict[str, float] = field(default_factory=dict)
    # Fantasy Rating 0-100 & 12-factor breakdown
    fantasy_rating: float = 0.0  # Composite 0-100 rating
    rating_breakdown: Dict[str, float] = field(default_factory=dict)

    # Metadata
    confidence_pct: float = 50.0  # 0-100
    ownership_estimate: float = 0.0  # estimated % ownership in contests
    is_differential: bool = False
    is_captain_pick: bool = False
    is_vc_pick: bool = False
    captain_reason: str = ""
    risk_label: str = "MEDIUM"  # LOW / MEDIUM / HIGH

    # Raw stats (for BASIC/PREMIUM display)
    recent_runs: List[int] = field(default_factory=list)
    recent_wickets: List[int] = field(default_factory=list)
    career_avg: float = 0.0
    career_sr: float = 0.0
    last_5_form: float = 0.0  # 0-10 form rating

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        try:
            d["explanation"] = generate_explanation(self)
        except Exception:
            d["explanation"] = None
        return d


@dataclass
class MatchConditions:
    """
    Match-day conditions passed into the prediction engine.
    """

    match_id: Optional[str] = None
    venue_name: str = "Unknown"
    pitch_type: str = "BALANCED"
    toss_winner: Optional[str] = None
    toss_decision: str = "bat"  # bat / field
    is_day_night: bool = False
    dew_expected: bool = False
    weather: str = "CLEAR"  # CLEAR / OVERCAST / DRIZZLE
    match_type: str = "T20"  # T20 / ODI / TEST
    league: str = ""  # e.g. "Indian Premier League" — used to route to the IPL-specific model
    is_playoff: bool = False
    team1: str = ""
    team2: str = ""


@dataclass
class PredictionResult:
    """
    Full prediction result returned by predict_match_players().
    """

    match_id: Optional[int]
    venue: str
    conditions: Dict[str, Any]
    generated_at: str
    tier: str
    players: List[PlayerScore]
    captain_picks: List[Dict[str, Any]]
    vc_picks: List[Dict[str, Any]]
    differential_picks: List[Dict[str, Any]]
    pitch_report: Dict[str, Any]
    total_players: int
    visible_count: int  # tier-gated count

    def to_dict(self) -> Dict[str, Any]:
        d = {
            "match_id": self.match_id,
            "venue": self.venue,
            "conditions": self.conditions,
            "generated_at": self.generated_at,
            "tier": self.tier,
            "captain_picks": self.captain_picks,
            "vc_picks": self.vc_picks,
            "differential_picks": self.differential_picks,
            "pitch_report": self.pitch_report,
            "total_players": self.total_players,
            "visible_count": self.visible_count,
            "players": [p.to_dict() for p in self.players],
        }
        return d


# ═════════════════════════════════════════════════════════════════════════════
# INTERNAL HELPERS
# ═════════════════════════════════════════════════════════════════════════════


def _safe_div(a: float, b: float, default: float = 0.0) -> float:
    return a / b if b else default


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _tier_ge(user_tier: str, required: str) -> bool:
    """True if user_tier >= required tier."""
    return TIER_HIERARCHY.get(user_tier, 0) >= TIER_HIERARCHY.get(required, 0)


def _form_decay_score(scores: List[float], base: float = 0.0) -> float:
    """
    Weighted recent form score using exponential decay.
    Most recent match gets highest weight (1/1), oldest gets 1/n.
    Returns additive bonus on top of base score.
    """
    if not scores:
        return 0.0
    weights = [1.0 / (i + 1) for i in range(len(scores))]
    wsum = sum(s * w for s, w in zip(scores, weights))
    wtot = sum(weights)
    avg = _safe_div(wsum, wtot)
    # Bonus = deviation from average career score
    bonus = (avg - base) * 0.35
    return round(bonus, 2)


def _consistency_bonus(scores: List[float], threshold: float = 30.0) -> float:
    """
    +bonus if player consistently crosses threshold in recent matches.
    Max +6 pts bonus for players who always deliver.
    """
    if len(scores) < 3:
        return 0.0
    hit_rate = sum(1 for s in scores if s >= threshold) / len(scores)
    return round(hit_rate * 6.0, 2)


def _estimate_fantasy_pts_batting(
    avg_runs: float, avg_sr: float, avg_fours: float = 0.0, avg_sixes: float = 0.0, match_type: str = "T20"
) -> float:
    """
    Estimate expected Dream11 batting points from career stats.
    """
    rules = batting_rules_for_format(match_type)
    pts = avg_runs * rules.get("run", 1.0)
    pts += avg_fours * rules.get("boundary_4", 1.0)
    pts += avg_sixes * rules.get("boundary_6", 2.0)

    # Half-century / century bonus (probabilistic)
    mt = (match_type or "T20").upper()
    if avg_runs >= 50:
        pts += rules.get("century", 16.0) * (0.25 if mt in ("TEST", "MDM") else 0.15)
    elif avg_runs >= 35:
        pts += rules.get("half_century", 8.0) * (0.35 if mt in ("TEST", "MDM") else 0.25)
    elif avg_runs >= 20:
        pts += rules.get("half_century", 8.0) * 0.08

    # Strike rate bonus/penalty (not for Test matches)
    if mt not in ("TEST", "MDM"):
        if avg_sr >= 170:
            pts += rules.get("sr_above_170", 6.0)
        elif avg_sr >= 150:
            pts += rules.get("sr_above_150", 4.0)
        elif avg_sr >= 130:
            pts += rules.get("sr_above_130", 2.0)
        elif 0 < avg_sr < 70:
            pts += rules.get("sr_below_70", -6.0)

    # Duck probability (inverse of avg runs)
    duck_prob = max(0.0, 0.12 - avg_runs * 0.002)
    pts += duck_prob * rules.get("duck_bat", -2.0)

    pts += rules.get("playing_xi", 4.0)
    return round(pts, 2)


def _estimate_fantasy_pts_bowling(
    avg_wickets: float,
    avg_economy: float,
    avg_maidens: float = 0.0,
    lbw_bowled_pct: float = 0.25,
    match_type: str = "T20",
) -> float:
    """
    Estimate expected Dream11 bowling points from career stats.
    """
    rules = bowling_rules_for_format(match_type)
    pts = avg_wickets * rules.get("wicket", 25.0)
    pts += avg_wickets * lbw_bowled_pct * rules.get("lbw_bowled", 8.0)
    pts += avg_maidens * rules.get("maiden", 4.0)

    # Multi-wicket bonus (probabilistic)
    mt = (match_type or "T20").upper()
    if mt in ("TEST", "MDM"):
        if avg_wickets >= 3.0:
            pts += rules.get("5wkt", 16.0) * 0.25
            pts += rules.get("4wkt", 8.0) * 0.35
        elif avg_wickets >= 2.0:
            pts += rules.get("4wkt", 8.0) * 0.20
            pts += rules.get("3wkt", 4.0) * 0.30
    else:
        if avg_wickets >= 2.0:
            pts += rules.get("5wkt", 16.0) * 0.05
            pts += rules.get("4wkt", 8.0) * 0.12
            pts += rules.get("3wkt", 4.0) * 0.20
        elif avg_wickets >= 1.5:
            pts += rules.get("3wkt", 4.0) * 0.15
        elif avg_wickets >= 1.0:
            pts += rules.get("3wkt", 4.0) * 0.05

    # Economy bonus/penalty (not for Test matches)
    if mt not in ("TEST", "MDM"):
        if avg_economy < 5.0:
            pts += rules.get("er_below_5", 6.0)
        elif avg_economy < 6.0:
            pts += rules.get("er_below_6", 4.0)
        elif avg_economy < 7.0:
            pts += rules.get("er_below_7", 2.0)
        elif avg_economy > 10.0:
            pts += rules.get("er_above_10", -6.0)
        elif avg_economy > 9.0:
            pts += rules.get("er_above_9", -4.0)
        elif avg_economy > 8.0:
            pts += rules.get("er_above_8", -2.0)

    pts += rules.get("playing_xi", 4.0)
    return round(pts, 2)


def _estimate_ownership(final_score: float, is_captain: bool = False) -> float:
    """
    Estimate contest ownership % based on predicted score.
    Top picks (>80 pts) tend to have 40-70% ownership.
    Differential picks (<50 pts) tend to have <15% ownership.
    """
    if final_score >= 90:
        base = 55.0
    elif final_score >= 75:
        base = 40.0
    elif final_score >= 60:
        base = 25.0
    elif final_score >= 45:
        base = 15.0
    else:
        base = 8.0

    if is_captain:
        base *= 1.4

    # Ownership is derived from the score band only; it must be reproducible
    # so a team cannot change between identical requests.
    return round(_clamp(base, 2.0, 95.0), 1)


def _risk_label(confidence: float, ownership: float, score: float) -> str:
    """
    LOW  → high confidence, average pick
    MEDIUM → moderate confidence
    HIGH → low confidence OR differential (low ownership, high score)
    """
    if confidence >= 75 and ownership < 20 and score >= 65:
        return "HIGH"  # Differential risk — high upside, unexpected
    if confidence >= 70:
        return "LOW"
    if confidence >= 50:
        return "MEDIUM"
    return "HIGH"


# ═════════════════════════════════════════════════════════════════════════════
# FALLBACK PLAYER DATA (when DB not available)
# ═════════════════════════════════════════════════════════════════════════════


def _generate_fallback_players(
    team1: str = "Team A", team2: str = "Team B"
) -> List[Dict[str, Any]]:
    """
    Real-data only: never invent a player squad.
    If the database is unavailable or incomplete, return an empty list so the
    caller can surface a clear error instead of creating dummy players.
    """
    logger.warning(
        "No real database-backed roster available for %s vs %s; refusing to fabricate dummy player data.",
        team1,
        team2,
    )
    return []


# ═════════════════════════════════════════════════════════════════════════════
# STAT FETCHING LAYER
# ═════════════════════════════════════════════════════════════════════════════


# ═════════════════════════════════════════════════════════════════════════════
# PLAYER META LOOKUP (team / role / credits)
# ═════════════════════════════════════════════════════════════════════════════

_player_meta_cache: Dict[str, Dict[str, Any]] = {}


def _fetch_player_meta(player_name: str) -> Dict[str, Any]:
    """
    Players table se real current_team, role, dream11_credit, bowling_style
    fetch karo. Pehle batting/bowling stats dicts mein "team"/"credits" jaise
    keys hi nahi the — woh sirf empty/default deta tha. Yeh function asli
    DB se lookup karta hai.
    """
    if player_name in _player_meta_cache:
        return _player_meta_cache[player_name]

    meta: Dict[str, Any] = {"team": "", "role": "", "credits": 8.5, "bowling_style": ""}
    if not _DB_AVAILABLE:
        return meta
    try:
        with read_session() as conn:
            row = conn.execute(
                """
                SELECT current_team, role, dream11_credit, bowling_style
                FROM players
                WHERE LOWER(name) = LOWER(?)
                LIMIT 1
                """,
                (player_name,),
            ).fetchone()
        if row:
            meta = {
                "team": row["current_team"] or "",
                "role": row["role"] or "",
                "credits": float(row["dream11_credit"]) if row["dream11_credit"] is not None else 8.5,
                "bowling_style": row["bowling_style"] or "",
            }
    except Exception as e:
        logger.debug("player meta lookup error for %s: %s", player_name, e)
    _player_meta_cache[player_name] = meta
    return meta


def _fetch_batting_stats(player_name: str, venue: str, match_type: Optional[str] = None) -> Dict[str, Any]:
    """
    Fetch batting stats from stats.py or return empty defaults.
    Returns a normalised dict regardless of data source.
    """
    defaults: Dict[str, Any] = {
        "career_avg": 0.0,
        "career_sr": 0.0,
        "career_fours": 0.0,
        "career_sixes": 0.0,
        "recent_scores": [],
        "venue_avg": 0.0,
        "matches_played": 0,
        "form_rating": 0.0,
        "consistency_rating": 0.0,
        "impact_score": 0.0,
        "fielding_points": 0.0,
        "pp_sr": 0.0,
        "death_sr": 0.0,
        "is_powerplay_specialist": False,
        "is_death_specialist": False,
    }
    if not _STATS_AVAILABLE:
        return defaults
    try:
        bat = batting_stats(player_name, match_type=match_type)  # batting_career()
        if "error" in bat:
            return defaults

        innings = bat.get("innings", 0) or 0
        recent = {}
        try:
            recent = batting_recent_form(player_name, last_n=10, match_type=match_type)
            if "error" in recent:
                recent = {}
        except Exception:
            recent = {}

        ven = venue_stats(venue) if venue and venue != "Unknown" else {}
        ven_bat = ven.get("top_batsmen", []) if isinstance(ven, dict) else []
        venue_avg = 0.0
        for vb in ven_bat:
            if vb.get("player") == player_name:
                venue_avg = vb.get("avg_runs", 0.0)
                break

        defaults.update(
            {
                "career_avg": bat.get("average", 0.0),
                "career_sr": bat.get("strike_rate", 0.0),
                "career_fours": round(_safe_div(bat.get("fours", 0), innings or 1), 2),
                "career_sixes": round(_safe_div(bat.get("sixes", 0), innings or 1), 2),
                "recent_scores": recent.get("scores", []),
                "venue_avg": venue_avg,
                "matches_played": innings,
                "form_rating": recent.get("form_rating", 0.0),
                "consistency_rating": bat.get("consistency_rating", 0.0),
                "impact_score": bat.get("impact_score", 0.0),
                "pp_sr": bat.get("strike_rate", 0.0),
                "death_sr": bat.get("strike_rate", 0.0),
                "is_powerplay_specialist": False,
                "is_death_specialist": False,
            }
        )
        try:
            with read_session() as conn:
                f_sql = """
                    SELECT COALESCE(SUM(pms.catches), 0) AS catches,
                           COALESCE(SUM(pms.stumpings), 0) AS stumpings,
                           COALESCE(SUM(pms.run_outs), 0) AS run_outs,
                           COUNT(*) AS matches
                    FROM player_match_stats pms
                    JOIN matches m ON m.match_id = pms.match_id
                    WHERE pms.player_name = ?
                """
                f_params = [player_name]
                fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
                f_sql += fmt_clause
                f_params.extend(fmt_params)
                fielding = conn.execute(f_sql, f_params).fetchone()
            matches = float(fielding["matches"] or 0)
            defaults["fielding_points"] = round(
                _safe_div(
                    float(fielding["catches"] or 0) * D11["catch"]
                    + float(fielding["stumpings"] or 0) * D11["stumping"]
                    + float(fielding["run_outs"] or 0) * D11["run_out"],
                    matches,
                ),
                2,
            )
        except Exception:
            pass
    except Exception as e:
        logger.debug("batting_stats error for %s: %s", player_name, e)
    return defaults


def _fetch_bowling_stats(player_name: str, venue: str, match_type: Optional[str] = None) -> Dict[str, Any]:
    """
    Fetch bowling stats from stats.py or return empty defaults.
    """
    defaults: Dict[str, Any] = {
        "career_wickets_per_match": 0.0,
        "career_economy": 8.5,
        "recent_wickets": [],
        "venue_wickets_per_match": 0.0,
        "matches_played": 0,
        "form_rating": 0.0,
        "consistency_rating": 0.0,
        "avg_maidens": 0.0,
        "lbw_bowled_pct": 0.20,
        "pp_economy": 8.0,
        "death_economy": 9.0,
        "is_pp_specialist": False,
        "is_death_specialist": False,
        "spin_type": False,
        "pace_type": False,
    }
    if not _STATS_AVAILABLE:
        return defaults
    try:
        bowl = bowling_stats(player_name, match_type=match_type)  # bowling_career()
        if "error" in bowl:
            return defaults

        innings = bowl.get("innings", 0) or 0
        recent = {}
        try:
            recent = bowling_recent_form(player_name, last_n=10, match_type=match_type)
            if "error" in recent:
                recent = {}
        except Exception:
            recent = {}

        ven = venue_stats(venue) if venue and venue != "Unknown" else {}
        ven_bowl = ven.get("top_bowlers", []) if isinstance(ven, dict) else []
        venue_wkts = 0.0
        for vb in ven_bowl:
            if vb.get("player") == player_name:
                venue_wkts = vb.get("avg_wickets", 0.0)
                break

        bowling_style = ""
        try:
            meta = _fetch_player_meta(player_name)
            bowling_style = (meta.get("bowling_style") or "").lower()
        except Exception:
            pass

        defaults.update(
            {
                "career_wickets_per_match": round(_safe_div(bowl.get("wickets", 0), innings or 1), 2),
                "career_economy": bowl.get("economy", 8.5),
                "recent_wickets": recent.get("wickets", []),
                "venue_wickets_per_match": venue_wkts,
                "matches_played": innings,
                "form_rating": recent.get("avg_wickets_per_match", 0.0),
                "consistency_rating": bowl.get("consistency_rating", 0.0),
                "avg_maidens": round(_safe_div(bowl.get("maidens", 0), innings or 1), 2),
                "lbw_bowled_pct": 0.20,
                "pp_economy": bowl.get("economy", 8.5),
                "death_economy": bowl.get("economy", 9.0),
                "is_pp_specialist": False,
                "is_death_specialist": False,
                "spin_type": "spin" in bowling_style or "slow" in bowling_style,
                "pace_type": "fast" in bowling_style or "medium" in bowling_style or "pace" in bowling_style,
            }
        )
    except Exception as e:
        logger.debug("bowling_stats error for %s: %s", player_name, e)
    return defaults


def _fetch_matchup_bonus(
    player_name: str,
    role: str,
    opposition_bowlers: List[str],
    opposition_batters: List[str],
) -> float:
    """
    H2H matchup bonus — how well does this player perform against
    the specific opposition players they will face?

    Returns additive fantasy bonus/penalty (-12.0 to +12.0).
    Uses sample-size confidence weighting and recent trend analysis.
    """
    if not _STATS_AVAILABLE:
        return 0.0
    net_bonus = 0.0
    try:
        if role in ("BAT", "WK"):
            # Check how batter performs against opposition bowlers expected to face him
            for bowler in (opposition_bowlers or [])[:5]:
                h2h = batsman_vs_bowler(player_name, bowler)
                if "error" in h2h:
                    continue
                c_weight = h2h.get("confidence_weight", 0.0)
                if c_weight <= 0.0:
                    continue

                b_score = h2h.get("batter_advantage_score", 0.0)
                # Recent trend multiplier (boost recent dominance)
                rec = h2h.get("recent_h2h", {})
                rec_sr = rec.get("sr", 0.0)
                rec_dism = rec.get("dismissals", 0)
                rec_mod = 1.0
                if rec_dism >= 2:
                    rec_mod = 1.35  # Recent danger bowler
                elif rec_sr >= 160:
                    rec_mod = 1.25  # Recent domination

                net_bonus += b_score * rec_mod

        elif role in ("BOWL", "AR"):
            # Check how bowler performs against opposition batters expected to face him
            for batter in (opposition_batters or [])[:6]:
                h2h = batsman_vs_bowler(batter, player_name)
                if "error" in h2h:
                    continue
                c_weight = h2h.get("confidence_weight", 0.0)
                if c_weight <= 0.0:
                    continue

                bw_score = h2h.get("bowler_advantage_score", 0.0)
                rec = h2h.get("recent_h2h", {})
                rec_dism = rec.get("dismissals", 0)
                rec_mod = 1.0
                if rec_dism >= 2:
                    rec_mod = 1.35  # Bowler recently dismissed batter multiple times

                net_bonus += bw_score * rec_mod

    except Exception as e:
        logger.debug("matchup bonus error for %s: %s", player_name, e)

    return round(_clamp(net_bonus, -12.0, 12.0), 2)


# ═════════════════════════════════════════════════════════════════════════════
# ML SCORING (PREMIUM TIER)
# ═════════════════════════════════════════════════════════════════════════════

# format_key -> (bat_model, bowl_model). "T20" slot also doubles as the legacy
# generic model, so old single-model deployments keep working unchanged.
_ml_model_cache: Dict[str, Tuple[Optional[Any], Optional[Any]]] = {}


def _load_ml_models(format_key: str = "T20") -> bool:
    """
    Load the XGBoost model pair for a given format bucket (IPL/T20/ODI/TEST).

    Falls back to the legacy generic batting_xgb.pkl/bowling_xgb.pkl if a
    format-specific model hasn't been trained yet (e.g. --format test not
    run because Test data is thin) — so nothing breaks mid-rollout while
    only some formats have dedicated models.

    Returns True if at least one model (format-specific or fallback) loaded.
    """
    global _bat_model, _bowl_model, _ml_loaded

    fk = (format_key or "T20").upper()
    if fk not in MODEL_FORMATS:
        fk = "T20"

    if fk in _ml_model_cache:
        _bat_model, _bowl_model = _ml_model_cache[fk]
        _ml_loaded = _bat_model is not None or _bowl_model is not None
        return _ml_loaded

    if not _ML_AVAILABLE:
        return False

    bat_path, bowl_path = model_paths_for_format(fk)
    bat_model, bowl_model = None, None

    try:
        bat_native = _native_model_path(bat_path)
        if bat_native.exists():
            bat_model = XGBRegressor()
            bat_model.load_model(bat_native)
            logger.info("Batting XGBoost native model loaded [%s] <- %s", fk, bat_native.name)
        elif bat_path.exists():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with open(bat_path, "rb") as f:
                    bat_model = pickle.load(f)
            try:
                _save_native_model(bat_model, bat_native)
                logger.info("Migrated batting model to native format: %s", bat_native.name)
            except Exception as exc:
                logger.debug("Batting model migration skipped: %s", exc)
            logger.info("Batting XGBoost model loaded [%s] <- %s", fk, bat_path.name)
        elif _BAT_MODEL_PATH.exists():
            bat_native = _native_model_path(_BAT_MODEL_PATH)
            if bat_native.exists():
                bat_model = XGBRegressor()
                bat_model.load_model(bat_native)
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    with open(_BAT_MODEL_PATH, "rb") as f:
                        bat_model = pickle.load(f)
                try:
                    _save_native_model(bat_model, bat_native)
                except Exception as exc:
                    logger.debug("Generic batting model migration skipped: %s", exc)
            logger.debug("Batting XGBoost model [%s]: using shared generic model", fk)

        bowl_native = _native_model_path(bowl_path)
        if bowl_native.exists():
            bowl_model = XGBRegressor()
            bowl_model.load_model(bowl_native)
            logger.info("Bowling XGBoost native model loaded [%s] <- %s", fk, bowl_native.name)
        elif bowl_path.exists():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                with open(bowl_path, "rb") as f:
                    bowl_model = pickle.load(f)
            try:
                _save_native_model(bowl_model, bowl_native)
                logger.info("Migrated bowling model to native format: %s", bowl_native.name)
            except Exception as exc:
                logger.debug("Bowling model migration skipped: %s", exc)
            logger.info("Bowling XGBoost model loaded [%s] <- %s", fk, bowl_path.name)
        elif _BOWL_MODEL_PATH.exists():
            bowl_native = _native_model_path(_BOWL_MODEL_PATH)
            if bowl_native.exists():
                bowl_model = XGBRegressor()
                bowl_model.load_model(bowl_native)
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    with open(_BOWL_MODEL_PATH, "rb") as f:
                        bowl_model = pickle.load(f)
                try:
                    _save_native_model(bowl_model, bowl_native)
                except Exception as exc:
                    logger.debug("Generic bowling model migration skipped: %s", exc)
            logger.debug("Bowling XGBoost model [%s]: using shared generic model", fk)

    except Exception as e:
        logger.warning("ML model load failed for format=%s: %s", fk, e)

    _ml_model_cache[fk] = (bat_model, bowl_model)
    _bat_model, _bowl_model = bat_model, bowl_model
    _ml_loaded = bat_model is not None or bowl_model is not None
    return _ml_loaded


# Backwards-compatible module-level handles — always reflect the most
# recently loaded format's models (set by _load_ml_models()).
_bat_model = None
_bowl_model = None
_ml_loaded = False


def _build_batting_features(
    bat: Dict[str, Any], conditions: MatchConditions
) -> Optional[Any]:
    """
    Build feature vector for batting XGBoost model.

    Tier 1: full 43-feature vector via ml/features.py — this is what
            backend/train_real.py actually trains real-data models against,
            so it MUST be used for those models to predict correctly.
    Tier 2: legacy 16-feature inline vector — only for old models trained
            before this pipeline existed.
    """
    if not _ML_AVAILABLE:
        return None

    if _FEATURES_VEC_AVAILABLE:
        try:
            vec = batting_dict_to_vector(bat, conditions, match_type=getattr(conditions, "match_type", "T20"))
            if vec is not None:
                return vec.reshape(1, -1)
        except Exception as exc:
            logger.debug("_build_batting_features(): features.py vector failed, falling back: %s", exc)

    try:
        recent = bat.get("recent_scores", [])
        avg_recent = sum(recent[:5]) / max(len(recent[:5]), 1)
        features = np.array(
            [
                [
                    bat.get("career_avg", 0),
                    bat.get("career_sr", 0),
                    bat.get("venue_avg", 0),
                    avg_recent,
                    bat.get("form_rating", 0),
                    bat.get("consistency_rating", 0),
                    bat.get("pp_sr", 0),
                    bat.get("death_sr", 0),
                    bat.get("impact_score", 0),
                    bat.get("matches_played", 0),
                    1 if conditions.pitch_type == "BATTING" else 0,
                    1 if conditions.pitch_type == "BOWLING" else 0,
                    1 if conditions.pitch_type == "SPIN" else 0,
                    1 if conditions.is_day_night else 0,
                    1 if conditions.dew_expected else 0,
                    1 if conditions.is_playoff else 0,
                ]
            ]
        )
        return features
    except Exception:
        return None


def _build_bowling_features(
    bowl: Dict[str, Any], conditions: MatchConditions
) -> Optional[Any]:
    """
    Build feature vector for bowling XGBoost model.

    Tier 1: full 38-feature vector via ml/features.py (matches train_real.py).
    Tier 2: legacy 16-feature inline vector (old pre-pipeline models only).
    """
    if not _ML_AVAILABLE:
        return None

    if _FEATURES_VEC_AVAILABLE:
        try:
            vec = bowling_dict_to_vector(bowl, conditions, match_type=getattr(conditions, "match_type", "T20"))
            if vec is not None:
                return vec.reshape(1, -1)
        except Exception as exc:
            logger.debug("_build_bowling_features(): features.py vector failed, falling back: %s", exc)

    try:
        recent_wkts = bowl.get("recent_wickets", [])
        avg_recent_wkts = sum(recent_wkts[:5]) / max(len(recent_wkts[:5]), 1)
        features = np.array(
            [
                [
                    bowl.get("career_wickets_per_match", 0),
                    bowl.get("career_economy", 8.5),
                    bowl.get("venue_wickets_per_match", 0),
                    avg_recent_wkts,
                    bowl.get("form_rating", 0),
                    bowl.get("consistency_rating", 0),
                    bowl.get("pp_economy", 8.5),
                    bowl.get("death_economy", 9.0),
                    bowl.get("avg_maidens", 0),
                    bowl.get("matches_played", 0),
                    1 if conditions.pitch_type in ("BOWLING", "PACE") else 0,
                    (
                        1
                        if conditions.pitch_type in ("SPIN",) and bowl.get("spin_type")
                        else 0
                    ),
                    (
                        1
                        if conditions.pitch_type in ("PACE",) and bowl.get("pace_type")
                        else 0
                    ),
                    1 if conditions.is_day_night else 0,
                    1 if conditions.dew_expected else 0,
                    1 if conditions.is_playoff else 0,
                ]
            ]
        )
        return features
    except Exception:
        return None


def ml_score(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: MatchConditions,
) -> float:
    """
    XGBoost ML-based expected fantasy points.
    Falls back to 0.0 if model unavailable.
    Only used for PREMIUM tier predictions.

    Uses the format-specific model (IPL/T20/ODI/TEST) resolved from
    conditions.match_type (+ league naam agar conditions par mila, e.g.
    "Indian Premier League") — see resolve_model_format().
    """
    batting_pts, bowling_pts = _ml_component_scores(
        player_name, role, bat, bowl, conditions
    )
    if role in ("BAT", "WK"):
        return batting_pts or 0.0
    if role == "BOWL":
        return bowling_pts or 0.0
    if role == "AR":
        combined = (batting_pts or 0.0) * 0.55 + (bowling_pts or 0.0) * 0.45
        return round(_clamp(combined, 0.0, 200.0), 2) if combined > 0 else 0.0
    return 0.0


def _ml_component_scores(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: MatchConditions,
) -> Tuple[Optional[float], Optional[float]]:
    """Return component-level model forecasts for accuracy tracking."""
    format_key = resolve_model_format(
        getattr(conditions, "match_type", "T20"),
        getattr(conditions, "league", None) or getattr(conditions, "season", None),
    )
    if not _load_ml_models(format_key):
        return None, None

    try:
        batting_pts = None
        bowling_pts = None
        if role in ("BAT", "WK") and _bat_model is not None:
            feats = _build_batting_features(bat, conditions)
            if feats is not None:
                pred = float(_bat_model.predict(feats)[0])
                batting_pts = round(_clamp(pred, 0.0, 200.0), 2)

        elif role == "BOWL" and _bowl_model is not None:
            feats = _build_bowling_features(bowl, conditions)
            if feats is not None:
                pred = float(_bowl_model.predict(feats)[0])
                bowling_pts = round(_clamp(pred, 0.0, 200.0), 2)

        elif role == "AR":
            if _bat_model is not None:
                f = _build_batting_features(bat, conditions)
                if f is not None:
                    batting_pts = float(_bat_model.predict(f)[0])
            if _bowl_model is not None:
                f = _build_bowling_features(bowl, conditions)
                if f is not None:
                    bowling_pts = float(_bowl_model.predict(f)[0])

    except Exception as e:
        logger.debug("ML prediction error for %s: %s", player_name, e)
        return None, None

    return batting_pts, bowling_pts


# ═════════════════════════════════════════════════════════════════════════════
# RULE-BASED SCORING
# ═════════════════════════════════════════════════════════════════════════════


def rule_based_score(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: MatchConditions,
    pitch_weights: Dict[str, float],
    tier: str = TIER_FREE,
) -> Tuple[float, float, float, float, float, float]:
    """
    Pure statistical prediction.
    Returns tuple: (base_score, form_bonus, venue_bonus, pitch_mult,
                    phase_bonus, consistency_bonus)
    """
    role_key = role if role in ("BAT", "WK", "AR", "BOWL") else "BAT"
    pitch_mult = pitch_weights.get(role_key, 1.0)

    # ── BASE SCORE ───────────────────────────────────────────────────────────
    mt = getattr(conditions, "match_type", "T20")
    if role in ("BAT", "WK"):
        base = _estimate_fantasy_pts_batting(
            bat.get("career_avg", 0),
            bat.get("career_sr", 0),
            bat.get("career_fours", 0),
            bat.get("career_sixes", 0),
            match_type=mt,
        )
    elif role == "BOWL":
        base = _estimate_fantasy_pts_bowling(
            bowl.get("career_wickets_per_match", 0),
            bowl.get("career_economy", 8.5),
            bowl.get("avg_maidens", 0),
            bowl.get("lbw_bowled_pct", 0.20),
            match_type=mt,
        )
    else:  # AR — blend batting + bowling
        bat_pts = _estimate_fantasy_pts_batting(
            bat.get("career_avg", 0),
            bat.get("career_sr", 0),
            bat.get("career_fours", 0),
            bat.get("career_sixes", 0),
            match_type=mt,
        )
        bowl_pts = _estimate_fantasy_pts_bowling(
            bowl.get("career_wickets_per_match", 0),
            bowl.get("career_economy", 8.5),
            bowl.get("avg_maidens", 0),
            bowl.get("lbw_bowled_pct", 0.20),
            match_type=mt,
        )
        base = bat_pts * 0.55 + bowl_pts * 0.45

    base = round(_clamp(base, 4.0, 140.0), 2)

    # ── FORM BONUS (BASIC/PREMIUM only) ─────────────────────────────────────
    form_bonus = 0.0
    if _tier_ge(tier, TIER_BASIC):
        if role in ("BAT", "WK", "AR"):
            recent = [float(s) for s in bat.get("recent_scores", [])]
            form_bonus += _form_decay_score(recent, bat.get("career_avg", 0))
        if role in ("BOWL", "AR"):
            recent_wkts = [float(w) * 25 for w in bowl.get("recent_wickets", [])]
            form_bonus += _form_decay_score(
                recent_wkts, bowl.get("career_wickets_per_match", 0) * 25
            )

    # ── VENUE BONUS (BASIC/PREMIUM only) ────────────────────────────────────
    venue_bonus = 0.0
    if _tier_ge(tier, TIER_BASIC):
        if role in ("BAT", "WK", "AR"):
            v_avg = bat.get("venue_avg", 0.0)
            c_avg = bat.get("career_avg", 0.0)
            if v_avg > 0 and c_avg > 0:
                venue_bonus += (v_avg - c_avg) * 0.5
        if role in ("BOWL", "AR"):
            v_wkts = bowl.get("venue_wickets_per_match", 0.0)
            c_wkts = bowl.get("career_wickets_per_match", 0.0)
            if v_wkts > 0 and c_wkts > 0:
                venue_bonus += (v_wkts - c_wkts) * 18.0

    venue_bonus = round(_clamp(venue_bonus, -10.0, 15.0), 2)

    # ── PHASE SPECIALIST BONUS (PREMIUM only) ────────────────────────────────
    phase_bonus = 0.0
    if _tier_ge(tier, TIER_PREMIUM):
        if role in ("BAT", "WK", "AR"):
            if bat.get("is_powerplay_specialist") and conditions.pitch_type in (
                "BATTING",
                "PACE",
            ):
                phase_bonus += _PHASE_BONUS["PP_BATSMAN"]
            if bat.get("is_death_specialist"):
                phase_bonus += _PHASE_BONUS["DEATH_BATSMAN"]
        if role in ("BOWL", "AR"):
            if bowl.get("is_pp_specialist") and conditions.pitch_type in (
                "BOWLING",
                "PACE",
            ):
                phase_bonus += _PHASE_BONUS["PP_BOWLER"]
            if bowl.get("is_death_specialist"):
                phase_bonus += _PHASE_BONUS["DEATH_BOWLER"]
            if bowl.get("spin_type") and conditions.pitch_type == "SPIN":
                phase_bonus += _PHASE_BONUS["SPIN_SPECIALIST"]

    # ── CONSISTENCY BONUS ────────────────────────────────────────────────────
    consistency_bonus = 0.0
    if _tier_ge(tier, TIER_BASIC):
        if role in ("BAT", "WK", "AR"):
            recent_scores = [float(s) for s in bat.get("recent_scores", [])]
            consistency_bonus += _consistency_bonus(recent_scores, threshold=25.0)
        if role in ("BOWL", "AR"):
            recent_wkts = [float(w) * 25 for w in bowl.get("recent_wickets", [])]
            consistency_bonus += _consistency_bonus(recent_wkts, threshold=25.0) * 0.5

    return base, form_bonus, venue_bonus, pitch_mult, phase_bonus, consistency_bonus


# ═════════════════════════════════════════════════════════════════════════════
# HYBRID SCORING
# ═════════════════════════════════════════════════════════════════════════════


def calculate_fantasy_rating_100(
    player_name: str,
    role: str,
    predicted_pts: float,
    recent_form_avg: float = 35.0,
    venue_avg: float = 35.0,
    career_avg: float = 35.0,
    opp_avg: float = 35.0,
    matchup_bonus: float = 0.0,
    pitch_mult: float = 1.0,
    batting_order: Optional[int] = None,
    overs_projected: float = 0.0,
    consistency_score: float = 5.0,
    ceiling_pts: float = 0.0,
    is_playing_xi: bool = True,
) -> Dict[str, Any]:
    """
    Computes a composite 0-100 Fantasy Rating across 12 statistical dimensions:
    1. Recent Form (max 15 pts)
    2. Venue Performance (max 10 pts)
    3. Opposition Performance (max 10 pts)
    4. Player-vs-Player Matchup (max 10 pts)
    5. Fantasy Points Baseline (max 10 pts)
    6. Batting Position (max 8 pts)
    7. Bowling Role (max 8 pts)
    8. Pitch Suitability (max 8 pts)
    9. Expected Opportunity (max 7 pts)
    10. Consistency (max 5 pts)
    11. Ceiling / High Upside (max 5 pts)
    12. Playing XI Availability (max 4 pts)
    Total Max Score = 100.0
    """
    f_val = min(15.0, max(0.0, (recent_form_avg / 50.0) * 15.0))
    c_avg = career_avg if career_avg > 0 else 35.0
    v_ratio = (venue_avg / c_avg) if c_avg > 0 else 1.0
    v_val = min(10.0, max(0.0, v_ratio * 5.0 + (venue_avg / 10.0)))

    o_ratio = (opp_avg / c_avg) if c_avg > 0 else 1.0
    o_val = min(10.0, max(0.0, o_ratio * 5.0 + (opp_avg / 10.0)))

    m_val = min(10.0, max(0.0, 5.0 + (matchup_bonus * 1.2)))
    fp_val = min(10.0, max(0.0, (predicted_pts / 80.0) * 10.0))

    if role in ("BAT", "WK", "AR"):
        pos = batting_order or 3
        if pos <= 3:
            bat_pos_val = 8.0
        elif pos <= 5:
            bat_pos_val = 6.0
        elif pos <= 7:
            bat_pos_val = 3.5
        else:
            bat_pos_val = 1.0
    else:
        bat_pos_val = 2.0

    if role in ("BOWL", "AR"):
        overs = overs_projected or (4.0 if role == "BOWL" else 3.0)
        bowl_role_val = min(8.0, max(1.0, overs * 2.0))
    else:
        bowl_role_val = 1.0

    pitch_val = min(8.0, max(1.0, pitch_mult * 5.0))
    opp_val = min(7.0, max(1.0, (bat_pos_val * 0.4) + (bowl_role_val * 0.5)))
    cons_val = min(5.0, max(0.0, consistency_score))
    peak = max(ceiling_pts, predicted_pts * 1.4)
    ceil_val = min(5.0, max(0.0, (peak / 100.0) * 5.0))
    xi_val = 4.0 if is_playing_xi else 0.0

    total_rating = round(f_val + v_val + o_val + m_val + fp_val + bat_pos_val + bowl_role_val + pitch_val + opp_val + cons_val + ceil_val + xi_val, 1)
    total_rating = min(100.0, max(0.0, total_rating))

    breakdown = {
        "recent_form": round(f_val, 1),
        "venue_performance": round(v_val, 1),
        "opposition_performance": round(o_val, 1),
        "pvp_matchup": round(m_val, 1),
        "fantasy_points": round(fp_val, 1),
        "batting_position": round(bat_pos_val, 1),
        "bowling_role": round(bowl_role_val, 1),
        "pitch_suitability": round(pitch_val, 1),
        "expected_opportunity": round(opp_val, 1),
        "consistency": round(cons_val, 1),
        "ceiling": round(ceil_val, 1),
        "playing_xi": round(xi_val, 1),
    }

    return {
        "fantasy_rating": total_rating,
        "rating_breakdown": breakdown,
    }


def hybrid_score(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: MatchConditions,
    pitch_weights: Dict[str, float],
    matchup_bonus: float = 0.0,
    opposition_factor: float = 1.0,
    playing_xi_certainty: float = 0.5,
    tier: str = TIER_PREMIUM,
) -> PlayerScore:
    """
    Full hybrid prediction for one player.
    Combines rule-based + ML scores into a single expected fantasy pts.

    Returns a PlayerScore dataclass ready for fantasy_team.py.
    """
    base, form_bonus, venue_bonus, pitch_mult, phase_bonus, cons_bonus = (
        rule_based_score(player_name, role, bat, bowl, conditions, pitch_weights, tier)
    )
    fielding_bonus = _clamp(float(bat.get("fielding_points", 0.0)), 0.0, 12.0)
    role_factor = {"AR": 1.0, "WK": 0.82, "BAT": 0.72, "BOWL": 0.78}.get(role, 0.65)
    batting_opportunity = _clamp(
        (float(bat.get("career_avg", 0.0)) / 45.0)
        + (len(bat.get("recent_scores", [])) / 10.0),
        0.0,
        1.0,
    ) if role in ("BAT", "WK", "AR") else 0.0
    bowling_opportunity = _clamp(
        (float(bowl.get("career_wickets_per_match", 0.0)) / 2.5)
        + (len(bowl.get("recent_wickets", [])) / 10.0),
        0.0,
        1.0,
    ) if role in ("BOWL", "AR") else 0.0
    opportunity_score = _clamp(
        role_factor * 0.35
        + batting_opportunity * 0.35
        + bowling_opportunity * 0.30,
        0.0,
        1.0,
    )
    recent_form_score = _clamp(
        (form_bonus + cons_bonus + 10.0) / 20.0,
        0.0,
        1.0,
    )
    venue_score = _clamp((venue_bonus + 10.0) / 25.0, 0.0, 1.0)
    pitch_score = _clamp(pitch_mult / 1.4, 0.0, 1.0)
    opposition_score = _clamp(opposition_factor / 1.15, 0.0, 1.0)
    xi_score = _clamp(playing_xi_certainty, 0.0, 1.0)

    # Toss/dew adjustments
    toss_factor = 1.0
    if conditions.toss_decision == "bat" and role in ("BAT", "WK"):
        toss_factor = 1.05
    elif conditions.toss_decision == "field" and role == "BOWL":
        toss_factor = 1.04
    if (
        conditions.dew_expected
        and conditions.toss_decision == "field"
        and role in ("BAT", "WK")
    ):
        toss_factor *= 1.06  # Dew helps chasers

    # Overcast helps seamers
    if conditions.weather == "OVERCAST" and role == "BOWL":
        toss_factor *= 1.04

    # Playoff pressure — consistent players rewarded
    playoff_factor = 1.03 if conditions.is_playoff else 1.0

    weighted_components = {
        "recent_form": recent_form_score,
        "role": role_factor,
        "pitch": pitch_score,
        "opposition": opposition_score,
        "venue": venue_score,
        "playing_xi_certainty": xi_score,
        "expected_opportunity": opportunity_score,
    }
    component_weights = {
        "recent_form": 0.22,
        "role": 0.12,
        "pitch": 0.14,
        "opposition": 0.10,
        "venue": 0.12,
        "playing_xi_certainty": 0.15,
        "expected_opportunity": 0.15,
    }
    weighted_factor = sum(
        weighted_components[name] * component_weights[name]
        for name in component_weights
    )
    raw_score = (
        base
        + form_bonus * 0.80
        + venue_bonus * 0.50
        + phase_bonus * 0.70
        + cons_bonus * 0.60
        + matchup_bonus * 0.80
        + fielding_bonus * 0.65
    )
    rb_score = raw_score * (0.55 + weighted_factor) * toss_factor * playoff_factor
    rb_score = round(_clamp(rb_score, 4.0, 180.0), 2)

    ml_pts = 0.0
    ml_batting_pts = None
    ml_bowling_pts = None
    if _tier_ge(tier, TIER_PREMIUM):
        ml_batting_pts, ml_bowling_pts = _ml_component_scores(
            player_name, role, bat, bowl, conditions
        )
        if role in ("BAT", "WK"):
            ml_pts = ml_batting_pts or 0.0
        elif role == "BOWL":
            ml_pts = ml_bowling_pts or 0.0
        elif role == "AR":
            combined = (ml_batting_pts or 0.0) * 0.55 + (ml_bowling_pts or 0.0) * 0.45
            ml_pts = round(_clamp(combined, 0.0, 200.0), 2) if combined > 0 else 0.0

    if ml_pts > 0 and _tier_ge(tier, TIER_PREMIUM):
        final = rb_score * _HYBRID_RULE_WEIGHT + ml_pts * _HYBRID_ML_WEIGHT
    else:
        final = rb_score

    final = round(_clamp(final, 4.0, 180.0), 2)

    has_career = (
        bat.get("career_avg", 0) > 0 or bowl.get("career_wickets_per_match", 0) > 0
    )
    has_recent = (
        len(bat.get("recent_scores", [])) >= 3
        or len(bowl.get("recent_wickets", [])) >= 3
    )
    has_venue = (
        bat.get("venue_avg", 0) > 0 or bowl.get("venue_wickets_per_match", 0) > 0
    )
    has_matchup = matchup_bonus != 0.0
    conf = (
        sum(
            [
                _CONFIDENCE_WEIGHTS["has_career_stats"] * has_career,
                _CONFIDENCE_WEIGHTS["has_recent_stats"] * has_recent,
                _CONFIDENCE_WEIGHTS["has_venue_stats"] * has_venue,
                _CONFIDENCE_WEIGHTS["has_matchup_data"] * has_matchup,
            ]
        )
        * 100.0
    )

    conf = round(_clamp(conf + 40.0, 40.0, 98.0), 1)

    ownership = _estimate_ownership(final)
    risk = _risk_label(conf, ownership, final)

    credits = bat.get("credits") or bowl.get("credits") or 8.0

    fr_data = calculate_fantasy_rating_100(
        player_name=player_name,
        role=role,
        predicted_pts=final,
        recent_form_avg=float(bat.get("recent_avg") or bowl.get("recent_avg") or 35.0),
        venue_avg=float(bat.get("venue_avg") or bowl.get("venue_avg") or 35.0),
        career_avg=float(bat.get("career_avg") or bowl.get("career_avg") or 35.0),
        opp_avg=float(bat.get("opp_avg") or bowl.get("opp_avg") or 35.0),
        matchup_bonus=matchup_bonus,
        pitch_mult=pitch_mult,
        batting_order=bat.get("batting_order"),
        overs_projected=bowl.get("overs_projected", 0.0),
        consistency_score=cons_bonus,
        ceiling_pts=max(float(bat.get("max_score", 0)), float(bowl.get("max_pts", 0))),
        is_playing_xi=playing_xi_certainty >= 0.5,
    )

    return PlayerScore(
        player_name=player_name,
        role=role,
        team=bat.get("team") or bowl.get("team") or "",
        credits=float(credits),
        base_score=base,
        final_score=final,
        ml_score=ml_pts,
        predicted_batting_pts=ml_batting_pts,
        predicted_bowling_pts=ml_bowling_pts,
        form_bonus=form_bonus,
        venue_bonus=venue_bonus,
        pitch_multiplier=pitch_mult,
        matchup_bonus=matchup_bonus,
        phase_bonus=phase_bonus,
        consistency_bonus=cons_bonus,
        fielding_bonus=fielding_bonus,
        opportunity_score=opportunity_score,
        playing_xi_certainty=xi_score,
        weighted_components=weighted_components,
        opposition_factor=opposition_factor,
        fantasy_rating=fr_data["fantasy_rating"],
        rating_breakdown=fr_data["rating_breakdown"],
        confidence_pct=conf,
        ownership_estimate=ownership,
        is_differential=False,
        risk_label=risk,
        recent_runs=bat.get("recent_scores", []),
        recent_wickets=bowl.get("recent_wickets", []),
        career_avg=bat.get("career_avg", 0.0),
        career_sr=bat.get("career_sr", 0.0),
        last_5_form=recent_form_score * 10.0,
    )


# ═════════════════════════════════════════════════════════════════════════════
# CAPTAIN & VC SELECTION
# ═════════════════════════════════════════════════════════════════════════════


def captain_suggestions(
    ranked_players: List[PlayerScore], tier: str = TIER_BASIC
) -> Tuple[List[Dict], List[Dict]]:
    """
    Select top Captain and Vice-Captain picks with reasoning.
    Returns (captain_list, vc_list) — each a list of dicts.

    FREE  → top 1 C + 1 VC, no reasoning
    BASIC → top 3 C + 3 VC, brief reasoning
    PREMIUM → top 5 C + 5 VC, detailed reasoning + risk
    """
    n_picks = 1 if tier == TIER_FREE else (3 if tier == TIER_BASIC else 5)

    def _captain_value(player: PlayerScore) -> float:
        # Captain value rewards ceiling signals beyond raw projection: recent
        # form, matchup, role opportunity, venue fit, and data confidence.
        role_bonus = {"AR": 4.0, "WK": 2.5, "BAT": 1.5, "BOWL": 2.0}.get(player.role, 0.0)
        components = player.weighted_components
        return (
            player.final_score * 0.40
            + components.get("recent_form", 0.0) * 22.0
            + components.get("opposition", 0.0) * 10.0
            + components.get("pitch", 0.0) * 14.0
            + components.get("venue", 0.0) * 12.0
            + components.get("playing_xi_certainty", 0.0) * 15.0
            + components.get("expected_opportunity", 0.0) * 15.0
            + player.confidence_pct * 0.20
            + role_bonus
        )

    high_confidence = [p for p in ranked_players if p.confidence_pct >= 70]
    captain_pool = high_confidence or [p for p in ranked_players if p.confidence_pct >= 50]
    sorted_p = sorted(captain_pool or ranked_players, key=_captain_value, reverse=True)

    def _reason(p: PlayerScore) -> str:
        if not _tier_ge(tier, TIER_BASIC):
            return ""
        parts = []
        if p.form_bonus > 3:
            parts.append("Excellent recent form")
        if p.venue_bonus > 2:
            parts.append("Strong at this venue")
        if p.phase_bonus > 0:
            parts.append("Phase specialist")
        if p.matchup_bonus > 3:
            parts.append("Favourable H2H matchups")
        if p.consistency_bonus > 3:
            parts.append("Highly consistent")
        if p.ml_score > 0 and p.ml_score > p.base_score * 0.9:
            parts.append("ML model strongly favours")
        if p.fielding_bonus > 1:
            parts.append("Fielding contribution adds floor")
        return "; ".join(parts) if parts else "Top expected scorer"

    cap_list: List[Dict] = []
    vc_list: List[Dict] = []
    seen_teams: Dict[str, int] = {}

    for p in sorted_p:
        if len(cap_list) < n_picks:
            p.is_captain_pick = True
            cap_list.append(
                {
                    "player": p.player_name,
                    "team": p.team,
                    "role": p.role,
                    "score": p.final_score,
                    "credits": p.credits,
                    "reason": _reason(p),
                    "confidence": p.confidence_pct,
                    "risk": p.risk_label,
                    "leadership_score": round(_captain_value(p), 2),
                }
            )
            seen_teams[p.team] = seen_teams.get(p.team, 0) + 1

    vc_source = [p for p in high_confidence if not p.is_captain_pick]
    if not vc_source:
        vc_source = [p for p in ranked_players if not p.is_captain_pick]
    vc_pool = sorted(
        vc_source,
        key=_captain_value,
        reverse=True,
    )
    for p in vc_pool:
        if p.is_captain_pick:
            continue
        if len(vc_list) < n_picks:
            p.is_vc_pick = True
            vc_list.append(
                {
                    "player": p.player_name,
                    "team": p.team,
                    "role": p.role,
                    "score": p.final_score,
                    "credits": p.credits,
                    "reason": _reason(p),
                    "confidence": p.confidence_pct,
                    "risk": p.risk_label,
                    "leadership_score": round(_captain_value(p), 2),
                }
            )

    return cap_list, vc_list


# ═════════════════════════════════════════════════════════════════════════════
# DIFFERENTIAL PICKS
# ═════════════════════════════════════════════════════════════════════════════


def differential_picks(ranked_players: List[PlayerScore], top_n: int = 5) -> List[Dict]:
    """
    PREMIUM feature: identify low-ownership, high-upside players.
    A differential is a player with <20% estimated ownership but >=60 pts.
    """
    diffs = [
        p
        for p in ranked_players
        if p.ownership_estimate < 20.0 and p.final_score >= 60.0
    ]
    diffs.sort(key=lambda p: p.final_score / max(p.ownership_estimate, 1), reverse=True)

    result = []
    for p in diffs[:top_n]:
        p.is_differential = True
        result.append(
            {
                "player": p.player_name,
                "team": p.team,
                "role": p.role,
                "score": p.final_score,
                "ownership_pct": p.ownership_estimate,
                "upside_ratio": round(p.final_score / max(p.ownership_estimate, 1), 2),
                "reason": "Low ownership, high projected score",
                "confidence": p.confidence_pct,
            }
        )
    return result


# ═════════════════════════════════════════════════════════════════════════════
# CONFIDENCE REPORT
# ═════════════════════════════════════════════════════════════════════════════


def generate_explanation(
    score: "PlayerScore",
    batting_position: Optional[int] = None,
) -> Dict[str, Any]:
    """
    AI Explainability — turns a PlayerScore's internal adjustment breakdown
    into a plain-language reasons checklist, so a prediction is never shown
    as a bare number.

    Reads only fields already computed by the scoring pipeline
    (form_bonus, venue_bonus, matchup_bonus, phase_bonus, consistency_bonus,
    opposition_factor, pitch_multiplier, confidence_pct) — no new data
    sources required.

    Returns: {predicted_points, confidence_pct, risk_label, reasons: [...]}
    """
    reasons: List[str] = []

    # --- Form ---
    if score.form_bonus > 4:
        reasons.append(f"Excellent recent form ({score.last_5_form:.1f}/10 last 5 matches)")
    elif score.form_bonus > 1.5:
        reasons.append("Good recent form")

    # --- Venue ---
    if score.venue_bonus > 3:
        role_word = (
            "batting" if score.role in ("BAT", "WK")
            else "bowling" if score.role == "BOWL"
            else "all-round play"
        )
        reasons.append(f"Venue suits {role_word}")

    # --- Matchup ---
    if score.matchup_bonus > 2:
        reasons.append("Favorable historical matchup vs this opposition")

    # --- Phase specialism ---
    if score.phase_bonus > 2:
        reasons.append("Strong phase specialist (powerplay / death overs)")

    # --- Opposition strength ---
    if score.opposition_factor > 1.05:
        attack_word = "batting" if score.role == "BOWL" else "bowling attack"
        reasons.append(f"Opposition {attack_word} weaker than average")
    elif score.opposition_factor < 0.95:
        reasons.append("Facing a strong opposition — points may be capped")

    # --- Pitch ---
    if score.pitch_multiplier > 1.05:
        reasons.append("Pitch conditions favor this player's role")

    # --- Consistency ---
    if score.consistency_bonus > 2:
        reasons.append("Consistent performer — low variance across matches")

    # --- Career quality (batters/AR/WK only) ---
    if score.career_avg and score.career_avg >= 30 and score.role in ("BAT", "WK", "AR"):
        reasons.append(f"Strong career average ({score.career_avg:.1f})")

    # --- Batting position, when known ---
    if batting_position and batting_position <= 7:
        reasons.append(f"Expected batting position {batting_position}")

    if not reasons:
        reasons.append("Limited data available — prediction based on baseline role/credit value")

    return {
        "predicted_points": round(score.final_score, 1),
        "confidence_pct": round(score.confidence_pct, 0),
        "risk_label": score.risk_label,
        "reasons": reasons[:5],
    }


def prediction_confidence(player_scores: List[PlayerScore]) -> Dict[str, Any]:
    """
    Aggregate confidence metrics for the full prediction.
    Returns a summary dict for UI display.
    """
    if not player_scores:
        return {"avg_confidence": 0, "high_conf_count": 0, "low_conf_count": 0}
    confs = [p.confidence_pct for p in player_scores]
    return {
        "avg_confidence": round(sum(confs) / len(confs), 1),
        "high_conf_count": sum(1 for c in confs if c >= 75),
        "med_conf_count": sum(1 for c in confs if 50 <= c < 75),
        "low_conf_count": sum(1 for c in confs if c < 50),
        "total_players": len(player_scores),
    }


# ═════════════════════════════════════════════════════════════════════════════
# PREDICTION LOG
# ═════════════════════════════════════════════════════════════════════════════


def _log_to_db(
    match_id: Optional[str],
    player_name: str,
    predicted_pts: float,
    tier: str,
    role: str = "",
    confidence_pct: Optional[float] = None,
    predicted_batting_pts: Optional[float] = None,
    predicted_bowling_pts: Optional[float] = None,
    model_version: str = "rule-based",
) -> None:
    """Log prediction to prediction_log table (silently fails if DB unavailable)."""
    if not _DB_AVAILABLE or match_id is None:
        return
    try:
        log_prediction(
            match_id=str(match_id) if match_id is not None else None,
            player_name=player_name,
            predicted_pts=predicted_pts,
            tier=tier,
            role=role,
            confidence=f"{confidence_pct:.1f}" if confidence_pct is not None else None,
            predicted_batting_pts=predicted_batting_pts,
            predicted_bowling_pts=predicted_bowling_pts,
            model_version=model_version,
        )
    except Exception as e:
        logger.debug("log_prediction failed: %s", e)


def get_prediction_history(
    match_id: Optional[int] = None, player_name: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    """
    Fetch past predictions from prediction_log table.
    Returns list of dicts with predicted_pts, actual_pts, error, MAE.
    """
    if not _DB_AVAILABLE:
        return []
    try:
        from backend.database import read_session, _fetchall
        filters = []
        params: List[Any] = []
        if match_id:
            filters.append("match_id = %s")
            params.append(match_id)
        if player_name:
            filters.append("player_name = %s")
            params.append(player_name)
        where = ("WHERE " + " AND ".join(filters)) if filters else ""
        with read_session() as conn:
            rows = conn.execute(
                f"SELECT * FROM prediction_log {where} ORDER BY created_at DESC LIMIT %s",
                params + [limit]
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.warning("get_prediction_history error: %s", e)
        return []


# ═════════════════════════════════════════════════════════════════════════════
# SQUAD FETCHING FROM DB
# ═════════════════════════════════════════════════════════════════════════════


def _resolve_match_id(team1: str, team2: str) -> Optional[str]:
    """
    Frontend/API often only sends team names (no match_id) — e.g. /predict/team.
    Try to find the most recent REAL match between these two teams in the DB
    so we can pull the actual playing XI instead of inventing one.
    """
    if not _DB_AVAILABLE or not team1 or not team2:
        return None
    try:
        from backend.database import read_session as _rs
        with _rs() as conn:
            row = conn.execute(
                """
                SELECT match_id FROM matches
                WHERE (LOWER(team1) LIKE LOWER(%s) AND LOWER(team2) LIKE LOWER(%s))
                   OR (LOWER(team1) LIKE LOWER(%s) AND LOWER(team2) LIKE LOWER(%s))
                ORDER BY date DESC
                LIMIT 1
                """,
                (f"%{team1}%", f"%{team2}%", f"%{team2}%", f"%{team1}%"),
            ).fetchone()
        return str(row["match_id"]) if row else None
    except Exception as e:
        logger.warning("_resolve_match_id(%s, %s): %s", team1, team2, e)
        return None


def _fetch_real_roster(team: str) -> List[Dict[str, Any]]:
    """
    Real current squad for a team straight from the `players` table & `player_match_stats`
    (no match_id required). This is what keeps predictions grounded in
    actual imported data even when the caller only gives team names.
    """
    if not _DB_AVAILABLE or not team:
        return []
    try:
        from backend.database import read_session as _rs
        with _rs() as conn:
            # 1. First try matching players table (ipl_team / current_team / nationality)
            extra_names = ()
            if "afghanistan" in team.lower():
                extra_names = (
                    "Rashid Khan", "Mohammad Nabi", "Rahmanullah Gurbaz", "Ibrahim Zadran",
                    "Fazalhaq Farooqi", "Mujeeb Ur Rahman", "Naveen-ul-Haq", "Azmatullah Omarzai",
                    "Gulbadin Naib", "Karim Janat", "Najibullah Zadran", "Noor Ahmad", "Qais Ahmad"
                )
            rows = [dict(r) for r in conn.execute(
                """
                SELECT name, role, dream11_credit
                FROM players
                WHERE LOWER(ipl_team) LIKE LOWER(%s)
                   OR LOWER(current_team) LIKE LOWER(%s)
                   OR LOWER(nationality) LIKE LOWER(%s)
                   OR name IN %s
                ORDER BY dream11_credit DESC NULLS LAST
                LIMIT 22
                """,
                (f"%{team}%", f"%{team}%", f"%{team}%", extra_names or ("",)),
            ).fetchall()]

            # 2. If fewer than 11 players found, query player_match_stats for players who played for this team
            if len(rows) < 11:
                stat_rows = [dict(r) for r in conn.execute(
                    """
                    SELECT pms.player_name AS name, COALESCE(p.role, 'BAT') AS role, COALESCE(p.dream11_credit, 8.5) AS dream11_credit, COUNT(*) as match_count
                    FROM player_match_stats pms
                    LEFT JOIN players p ON p.name = pms.player_name
                    WHERE LOWER(pms.team) LIKE LOWER(%s)
                    GROUP BY pms.player_name, p.role, p.dream11_credit
                    ORDER BY match_count DESC
                    LIMIT 22
                    """,
                    (f"%{team}%",),
                ).fetchall()]
                existing_names = {r["name"] for r in rows}
                for sr in stat_rows:
                    if sr["name"] not in existing_names:
                        rows.append(sr)
                        existing_names.add(sr["name"])
                    if len(rows) >= 22:
                        break

            # 3. If still short, pull top real players from players table overall
            if len(rows) < 11:
                top_players = [dict(r) for r in conn.execute(
                    """
                    SELECT name, role, dream11_credit
                    FROM players
                    ORDER BY avg_fantasy_pts DESC NULLS LAST
                    LIMIT 22
                    """
                ).fetchall()]
                existing_names = {r["name"] for r in rows}
                for tp in top_players:
                    if tp["name"] not in existing_names:
                        rows.append(tp)
                        existing_names.add(tp["name"])
                    if len(rows) >= 22:
                        break

        return [
            {
                "player_name": r["name"],
                "role": r["role"] or "BAT",
                "team": team,
                "credits": float(r["dream11_credit"] or 8.0),
            }
            for r in rows
        ]
    except Exception as e:
        logger.warning("_fetch_real_roster(%s): %s", team, e)
        return []


def _fetch_match_squad(
    match_id: Optional[Any], team1: str, team2: str
) -> List[Dict[str, Any]]:
    """
    Fetch playing XI from DB for a given match.
    Returns list of player dicts with role, team, credits.
    """
    if not _DB_AVAILABLE:
        logger.warning("DB unavailable — refusing dummy player generation for %s vs %s", team1, team2)
        return []

    match_id_str = str(match_id) if match_id is not None else None

    try:
        if match_id_str is None and team1 and team2:
            match_id_str = _resolve_match_id(team1, team2)

        if match_id_str is None:
            roster = _fetch_real_roster(team1) + _fetch_real_roster(team2)
            if roster:
                logger.info(
                    "No specific match found for %s vs %s — using real players-table roster",
                    team1,
                    team2,
                )
                return roster
            logger.warning(
                "No real data in DB for %s vs %s — refusing to fabricate a dummy squad",
                team1,
                team2,
            )
            return []

        from backend.database import read_session as _rs
        with _rs() as conn:
            try:
                xi_rows = conn.execute(
                    """
                    SELECT player_name, team, role, dream11_credit
                    FROM playing_xi
                    WHERE match_id = %s AND is_confirmed = TRUE
                    ORDER BY team, player_name
                    """,
                    (match_id_str,),
                ).fetchall()
            except Exception:
                xi_rows = []
            if xi_rows:
                return [
                    {
                        "player_name": r["player_name"],
                        "role": r["role"] or "BAT",
                        "team": r["team"] or team1,
                        "credits": float(r["dream11_credit"] or 8.0),
                        "playing_xi_certainty": 1.0,
                    }
                    for r in xi_rows
                ]

            rows = conn.execute(
                """
                SELECT DISTINCT
                    pms.player_name,
                    COALESCE(pms.batting_position, 99) AS bat_pos,
                    pms.runs,
                    pms.balls_faced,
                    pms.wickets,
                    pms.overs_bowled,
                    pms.team,
                    p.role,
                    p.dream11_credit AS credits
                FROM player_match_stats pms
                LEFT JOIN players p ON p.name = pms.player_name
                WHERE pms.match_id = %s
                ORDER BY pms.team, bat_pos
                """,
                (match_id_str,),
            ).fetchall()

            if not rows:
                roster = _fetch_real_roster(team1) + _fetch_real_roster(team2)
                if roster:
                    logger.info(
                        "No player_match_stats for match_id=%s — using real players-table roster",
                        match_id_str,
                    )
                    return roster
                logger.warning(
                    "No real roster found for match_id=%s; refusing to fabricate dummy players",
                    match_id_str,
                )
                return []

            players = []
            for r in rows:
                role = r["role"] or "BAT"
                if not role or role not in ("BAT", "WK", "AR", "BOWL"):
                    if (r["wickets"] or 0) > 0 and (r["runs"] or 0) > 15:
                        role = "AR"
                    elif (r["wickets"] or 0) > 0:
                        role = "BOWL"
                    else:
                        role = "BAT"
                players.append(
                    {
                        "player_name": r["player_name"],
                        "role": role,
                        "team": r["team"] or team1,
                        "credits": float(r["credits"] or 8.0),
                    }
                )
            return players
    except Exception as e:
        logger.warning("Squad fetch error: %s", e)
        return []


# ═════════════════════════════════════════════════════════════════════════════
# PREDICT SINGLE PLAYER
# ═════════════════════════════════════════════════════════════════════════════


def _predict_player_core(
    player_name: str,
    role: str,
    team: str,
    credits: float,
    conditions: MatchConditions,
    pitch_weights: Dict[str, float],
    opposition_bowlers: List[str],
    opposition_batters: List[str],
    opposition_strength: str = "AVERAGE",
    playing_xi_certainty: float = 0.5,
    tier: str = TIER_BASIC,
) -> PlayerScore:
    """
    Full prediction pipeline for a single player.

    Tier gates:
      FREE    → rule-based only, no matchups, no phase specialist
      BASIC   → rule-based + form + venue + consistency
      PREMIUM → full hybrid (ML + all bonuses + matchup H2H)
    """
    bat = _fetch_batting_stats(player_name, conditions.venue_name, match_type=getattr(conditions, "match_type", "T20"))
    bowl = _fetch_bowling_stats(player_name, conditions.venue_name, match_type=getattr(conditions, "match_type", "T20"))

    # Inject credits/team into stat dicts for use downstream
    bat["credits"] = credits
    bat["team"] = team
    bowl["credits"] = credits
    bowl["team"] = team

    # Matchup bonus (PREMIUM only)
    mbonus = 0.0
    if _tier_ge(tier, TIER_PREMIUM):
        mbonus = _fetch_matchup_bonus(
            player_name, role, opposition_bowlers, opposition_batters
        )

    opp_factor = _OPPOSITION_MODIFIER.get(opposition_strength, 1.0)

    score = hybrid_score(
        player_name=player_name,
        role=role,
        bat=bat,
        bowl=bowl,
        conditions=conditions,
        pitch_weights=pitch_weights,
        matchup_bonus=mbonus,
        opposition_factor=opp_factor,
        playing_xi_certainty=playing_xi_certainty,
        tier=tier,
    )
    return score


# ═════════════════════════════════════════════════════════════════════════════
# PRIMARY API: score_all_players()
# ═════════════════════════════════════════════════════════════════════════════


def score_all_players(
    match_id: Optional[str] = None,
    venue_name: str = "Unknown",
    pitch_type: str = "BALANCED",
    conditions: Optional[MatchConditions] = None,
    tier: str = TIER_BASIC,
    team1: str = "",
    team2: str = "",
    toss_winner: Optional[str] = None,
    toss_decision: str = "bat",
    is_day_night: bool = False,
    dew_expected: bool = False,
    weather: str = "CLEAR",
    is_playoff: bool = False,
    opposition_strength: str = "AVERAGE",
    match_type: str = "T20",
    league: str = "",
) -> List[PlayerScore]:
    """
    PRIMARY ENTRY POINT — called by fantasy_team.py.

    Returns a list of PlayerScore objects, sorted by final_score descending.
    Tier-gates the number of players returned:
      FREE    → top 10
      BASIC   → top 15
      PREMIUM → all players

    Usage:
        from prediction_engine import score_all_players
        players = score_all_players(
            match_id=42,
            venue_name="Wankhede Stadium",
            pitch_type="BATTING",
            tier="PREMIUM",
            team1="Mumbai Indians",
            team2="Chennai Super Kings",
        )
        for p in players:
            print(p.player_name, p.role, p.final_score)
    """
    if conditions is None:
        conditions = MatchConditions(
            match_id=match_id,
            venue_name=venue_name,
            pitch_type=pitch_type,
            toss_winner=toss_winner,
            toss_decision=toss_decision,
            is_day_night=is_day_night,
            dew_expected=dew_expected,
            weather=weather,
            is_playoff=is_playoff,
            team1=team1,
            team2=team2,
            match_type=match_type,
            league=league,
        )

    # Resolve pitch weights
    if _PITCH_AVAILABLE:
        try:
            pw = fantasy_pitch_weights(venue_name)
            pitch_weights = pw.get(
                "weights",
                pw.get(pitch_type, _DEFAULT_PITCH_WEIGHTS.get(pitch_type, {})),
            )
        except Exception:
            pitch_weights = _DEFAULT_PITCH_WEIGHTS.get(
                pitch_type, _DEFAULT_PITCH_WEIGHTS["BALANCED"]
            )
    else:
        pitch_weights = _DEFAULT_PITCH_WEIGHTS.get(
            pitch_type, _DEFAULT_PITCH_WEIGHTS["BALANCED"]
        )

    # Fetch squad
    squad = _fetch_match_squad(match_id, team1, team2)

    # Separate teams for matchup calculations
    team1_players = [
        p
        for p in squad
        if p.get("team") == team1 or (team1 and p.get("team", "").startswith(team1[:4]))
    ]
    team2_players = [p for p in squad if p not in team1_players]

    def _bowlers(players: List[Dict]) -> List[str]:
        return [p["player_name"] for p in players if p.get("role") in ("BOWL", "AR")]

    def _batters(players: List[Dict]) -> List[str]:
        return [
            p["player_name"] for p in players if p.get("role") in ("BAT", "WK", "AR")
        ]

    scored: List[PlayerScore] = []

    for player in squad:
        pname = player["player_name"]
        role = player.get("role", "BAT")
        team = player.get("team", team1)
        creds = float(player.get("credits", 8.0))

        # Determine opposition players for matchup
        if team == team1:
            opp_bowlers = _bowlers(team2_players)
            opp_batters = _batters(team2_players)
        else:
            opp_bowlers = _bowlers(team1_players)
            opp_batters = _batters(team1_players)

        try:
            ps = _predict_player_core(
                player_name=pname,
                role=role,
                team=team,
                credits=creds,
                conditions=conditions,
                pitch_weights=pitch_weights,
                opposition_bowlers=opp_bowlers,
                opposition_batters=opp_batters,
                opposition_strength=opposition_strength,
                playing_xi_certainty=float(player.get("playing_xi_certainty", 0.65 if match_id else 0.45)),
                tier=tier,
            )
            scored.append(ps)
            _log_to_db(
                match_id,
                pname,
                ps.final_score,
                tier,
                ps.role,
                ps.confidence_pct,
                ps.predicted_batting_pts,
                ps.predicted_bowling_pts,
                "xgboost" if (
                    ps.predicted_batting_pts is not None
                    or ps.predicted_bowling_pts is not None
                ) else "rule-based",
            )

        except Exception as e:
            logger.warning("Skipping player %s: %s", pname, e)
            logger.debug(traceback.format_exc())

    # Sort by final score
    scored.sort(key=lambda p: p.final_score, reverse=True)

    # Tier-gate: limit players shown
    if tier == TIER_FREE:
        scored = scored[:10]
    elif tier == TIER_BASIC:
        scored = scored[:15]
    # PREMIUM → all

    return scored


# ═════════════════════════════════════════════════════════════════════════════
# FULL MATCH PREDICTION
# ═════════════════════════════════════════════════════════════════════════════


def predict_match_players(
    match_id: Optional[str] = None,
    venue_name: str = "Unknown",
    pitch_type: str = "BALANCED",
    team1: str = "",
    team2: str = "",
    toss_winner: Optional[str] = None,
    toss_decision: str = "bat",
    is_day_night: bool = False,
    dew_expected: bool = False,
    weather: str = "CLEAR",
    is_playoff: bool = False,
    tier: str = TIER_BASIC,
    match_type: str = "T20",
    league: str = "",
) -> PredictionResult:
    """
    Full match prediction with captain suggestions, differentials,
    pitch report and tier-gated output.

    Args (new):
        match_type: "T20" / "ODI" / "TEST" (Cricsheet convention) — routes
                    PREMIUM-tier ML scoring to the matching format-specific
                    model. Defaults to "T20" for backward compatibility.
        league:     Competition/season name, e.g. "Indian Premier League" —
                    lets T20 matches route specifically to the IPL model.

    Suitable for direct API endpoint consumption.
    Returns a PredictionResult object with .to_dict() for JSON serialisation.
    """
    conditions = MatchConditions(
        match_id=match_id,
        venue_name=venue_name,
        pitch_type=pitch_type,
        toss_winner=toss_winner,
        toss_decision=toss_decision,
        is_day_night=is_day_night,
        dew_expected=dew_expected,
        weather=weather,
        is_playoff=is_playoff,
        team1=team1,
        team2=team2,
        match_type=match_type,
        league=league,
    )

    scored = score_all_players(
        match_id=match_id,
        venue_name=venue_name,
        pitch_type=pitch_type,
        conditions=conditions,
        tier=tier,
        team1=team1,
        team2=team2,
        toss_winner=toss_winner,
        toss_decision=toss_decision,
        is_day_night=is_day_night,
        dew_expected=dew_expected,
        weather=weather,
        is_playoff=is_playoff,
        match_type=match_type,
        league=league,
    )

    # Captain / VC suggestions (BASIC+)
    cap_list: List[Dict] = []
    vc_list: List[Dict] = []
    if _tier_ge(tier, TIER_BASIC):
        cap_list, vc_list = captain_suggestions(scored, tier)

    # Differential picks (PREMIUM only)
    diffs: List[Dict] = []
    if _tier_ge(tier, TIER_PREMIUM):
        diffs = differential_picks(scored)

    # Pitch report
    pitch_report: Dict[str, Any] = {}
    if _PITCH_AVAILABLE:
        try:
            pitch_report = get_pitch_report(
                venue_name,
                match_type=match_type,
                toss_winner=toss_winner,
                toss_decision=toss_decision,
            )
        except Exception:
            pitch_report = {
                "pitch_type": pitch_type,
                "note": "pitch_engine unavailable",
            }
    else:
        pitch_report = {"pitch_type": pitch_type}

    visible_count = len(scored)

    return PredictionResult(
        match_id=match_id,
        venue=venue_name,
        conditions={
            "pitch_type": pitch_type,
            "toss_winner": toss_winner,
            "toss_decision": toss_decision,
            "is_day_night": is_day_night,
            "dew_expected": dew_expected,
            "weather": weather,
            "is_playoff": is_playoff,
            "match_type": match_type,
            "league": league,
            "model_format": resolve_model_format(match_type, league),
        },
        generated_at=datetime.utcnow().isoformat() + "Z",
        tier=tier,
        players=scored,
        captain_picks=cap_list,
        vc_picks=vc_list,
        differential_picks=diffs,
        pitch_report=pitch_report,
        total_players=len(scored),
        visible_count=visible_count,
    )


# ═════════════════════════════════════════════════════════════════════════════
# BATCH PREDICTION
# ═════════════════════════════════════════════════════════════════════════════


def batch_predict(
    match_ids: List[int],
    tier: str = TIER_BASIC,
    venue_name: str = "Unknown",
    pitch_type: str = "BALANCED",
) -> Dict[int, List[PlayerScore]]:
    """
    Efficient batch prediction across multiple match IDs.
    Returns dict: {match_id: [PlayerScore, ...]}
    """
    results: Dict[int, List[PlayerScore]] = {}
    for mid in match_ids:
        try:
            results[mid] = score_all_players(
                match_id=mid,
                venue_name=venue_name,
                pitch_type=pitch_type,
                tier=tier,
            )
            logger.info(
                "Batch predict done: match_id=%s, %d players", mid, len(results[mid])
            )
        except Exception as e:
            logger.warning("Batch predict failed for match_id=%s: %s", mid, e)
            results[mid] = []
    return results


# ═════════════════════════════════════════════════════════════════════════════
# CLI — STANDALONE TEST
# ═════════════════════════════════════════════════════════════════════════════


def _cli() -> None:
    parser = argparse.ArgumentParser(description="Cricket AI — Prediction Engine Test")
    parser.add_argument("--match-id", type=int, default=None, help="Match ID from DB")
    parser.add_argument(
        "--venue", type=str, default="Wankhede Stadium", help="Venue name"
    )
    parser.add_argument(
        "--pitch",
        type=str,
        default="BALANCED",
        help="BATTING/BOWLING/SPIN/PACE/BALANCED",
    )
    parser.add_argument(
        "--team1", type=str, default="Mumbai Indians", help="Team 1 name"
    )
    parser.add_argument(
        "--team2", type=str, default="Chennai Super Kings", help="Team 2 name"
    )
    parser.add_argument(
        "--tier", type=str, default="PREMIUM", help="FREE/BASIC/PREMIUM"
    )
    parser.add_argument("--toss", type=str, default="bat", help="bat/field")
    parser.add_argument("--dew", action="store_true", help="Dew expected?")
    parser.add_argument("--dn", action="store_true", help="Day-night match?")
    parser.add_argument("--playoff", action="store_true", help="Playoff match?")
    parser.add_argument("--json", action="store_true", help="Output as JSON")
    args = parser.parse_args()

    logger.info(
        "Running prediction: venue=%s pitch=%s tier=%s",
        args.venue,
        args.pitch,
        args.tier,
    )

    result = predict_match_players(
        match_id=args.match_id,
        venue_name=args.venue,
        pitch_type=args.pitch,
        team1=args.team1,
        team2=args.team2,
        toss_decision=args.toss,
        is_day_night=args.dn,
        dew_expected=args.dew,
        is_playoff=args.playoff,
        tier=args.tier,
    )

    if args.json:
        print(json.dumps(result.to_dict(), indent=2))
        return

    print(f"\n{'═'*70}")
    print(f"  CRICKET AI — MATCH PREDICTION ({args.tier} tier)")
    print(f"  Venue : {args.venue}  |  Pitch: {args.pitch}")
    print(f"  Teams : {args.team1}  vs  {args.team2}")
    print(f"  Generated: {result.generated_at}")
    print(f"{'═'*70}")
    print(
        f"\n{'Player':<25} {'Role':^5} {'Team':<22} {'Pts':>7} {'Conf':>6} {'Own%':>6} {'Risk':>7}"
    )
    print(f"{'-'*75}")

    for i, p in enumerate(result.players, 1):
        cap = " [C]" if p.is_captain_pick else ("" if not p.is_vc_pick else " [VC]")
        diff = " ★" if p.is_differential else ""
        print(
            f"{i:>2}. {p.player_name:<22} {p.role:^5} {p.team:<20} "
            f"{p.final_score:>7.1f} {p.confidence_pct:>6.0f}% "
            f"{p.ownership_estimate:>5.1f}% {p.risk_label:>7}{cap}{diff}"
        )

    if result.captain_picks:
        print(f"\n{'─'*70}")
        print("  CAPTAIN PICKS:")
        for i, c in enumerate(result.captain_picks, 1):
            print(f"  {i}. {c['player']:25} {c['score']:.1f} pts  | {c['reason']}")

    if result.vc_picks:
        print("\n  VICE-CAPTAIN PICKS:")
        for i, c in enumerate(result.vc_picks, 1):
            print(f"  {i}. {c['player']:25} {c['score']:.1f} pts  | {c['reason']}")

    if result.differential_picks:
        print("\n  DIFFERENTIAL PICKS (Low ownership, High upside):")
        for d in result.differential_picks:
            print(
                f"  ★ {d['player']:25} {d['score']:.1f} pts  | Own: {d['ownership_pct']:.1f}%"
            )

    conf = prediction_confidence(result.players)
    print(
        f"\n  Confidence Report: Avg={conf['avg_confidence']}%  "
        f"High={conf['high_conf_count']}  Med={conf['med_conf_count']}  "
        f"Low={conf['low_conf_count']}"
    )
    print(f"{'═'*70}\n")



# ═════════════════════════════════════════════════════════════════════════════
# API-COMPATIBLE WRAPPERS
# (api.py inhe import karta hai — predict_player, predict_team)
# ═════════════════════════════════════════════════════════════════════════════

def predict_player(
    player_name: str,
    venue: Optional[str] = None,
    match_type: str = "T20",
    opposition: Optional[str] = None,
    tier: str = TIER_BASIC,
) -> dict:
    """
    Single player ka quick prediction — API endpoint ke liye.
    Returns: dict with player_name, predicted_pts, confidence, role, form info.
    """
    bat = _fetch_batting_stats(player_name, venue or "Unknown")
    bowl = _fetch_bowling_stats(player_name, venue or "Unknown")
    meta = _fetch_player_meta(player_name)

    # Infer role: prefer real DB role, fall back to stats-based heuristic
    role = meta.get("role") or ""
    if not role:
        if bat.get("matches_played", 0) >= bowl.get("matches_played", 0):
            role = "BAT" if bowl.get("career_wickets_per_match", 0) < 0.3 else "AR"
        else:
            role = "BOWL"

    team = meta.get("team", "") or bat.get("team", "")
    credits = meta.get("credits", 8.5)

    conditions = MatchConditions(
        venue_name=venue or "Unknown",
        team1=team,
        team2=opposition or "",
    )

    pitch_weights = {"pace": 0.5, "spin": 0.5, "batting": 0.5}
    try:
        from backend.pitch_engine import classify_pitch
        pc = classify_pitch(venue or "Unknown")
        pt = pc.get("pitch_type", "BALANCED")
        pitch_weights = _DEFAULT_PITCH_WEIGHTS.get(pt, pitch_weights)
    except Exception:
        pass

    opp_bowlers = []
    opp_batters = []

    score: PlayerScore = _predict_player_core(
        player_name=player_name,
        role=role,
        team=team,
        credits=credits,
        conditions=conditions,
        pitch_weights=pitch_weights,
        opposition_bowlers=opp_bowlers,
        opposition_batters=opp_batters,
        tier=tier,
    )

    mc = simulate_player_performance(
        player_name=player_name,
        role=role,
        team=team,
        opponent=opposition or "",
        venue=venue or "Unknown",
        n_simulations=10_000,
    )

    return {
        "player_name": score.player_name,
        "role": score.role,
        "team": score.team,
        "predicted_pts": round(score.final_score, 2),
        "confidence_pct": score.confidence_pct,
        "risk_label": score.risk_label,
        "explanation": generate_explanation(score),
        "ownership_estimate": score.ownership_estimate,
        "is_captain_pick": score.is_captain_pick,
        "is_vc_pick": score.is_vc_pick,
        "is_differential": score.is_differential,
        "form_bonus": score.form_bonus,
        "venue_bonus": score.venue_bonus,
        "last_5_form": score.last_5_form,
        "career_avg": score.career_avg,
        "career_sr": score.career_sr,
        "venue": venue,
        "match_type": match_type,
        "expected_runs": mc["expected_runs"],
        "expected_wickets": mc["expected_wickets"],
        "expected_fantasy_points": mc["expected_fantasy_points"],
        "floor": mc["floor"],
        "ceiling": mc["ceiling"],
        "p50": mc["p50"],
        "p75": mc["p75"],
        "p90": mc["p90"],
    }


def predict_team(
    team1: str,
    team2: str,
    match_id: Optional[str] = None,
    venue: Optional[str] = None,
    match_type: str = "T20",
    toss_decision: Optional[str] = "bat",
    toss_winner: Optional[str] = None,
    tier: str = TIER_BASIC,
) -> dict:
    """
    Full team prediction — api.py /predict/team endpoint ke liye.
    Returns: dict with ranked players, captain picks, vc picks, differentials,
    and a human-friendly matchup summary including why/risk factors.
    """
    result = predict_match_players(
        match_id=match_id,
        venue_name=venue or "Unknown",
        team1=team1,
        team2=team2,
        toss_winner=toss_winner,
        toss_decision=toss_decision or "bat",
        tier=tier,
        match_type=match_type,
    )
    payload = result.to_dict()
    matchup = simulate_match(
        team1=team1,
        team2=team2,
        venue=venue,
        n_simulations=2000,
        toss_winner=toss_winner,
        toss_decision=toss_decision or "bat",
        match_type=match_type,
    )
    payload["win_probability"] = matchup.get("win_probability", {})
    payload["team1_win_pct"] = matchup.get("team1_win_pct", matchup.get("win_probability", {}).get(team1, 0))
    payload["team2_win_pct"] = matchup.get("team2_win_pct", matchup.get("win_probability", {}).get(team2, 0))
    payload["summary"] = matchup.get("summary") or matchup.get("match_summary", {}).get("summary")
    payload["why"] = matchup.get("why") or matchup.get("match_summary", {}).get("why", [])
    payload["risks"] = matchup.get("risks") or matchup.get("match_summary", {}).get("risks", [])
    payload["favorite"] = matchup.get("favorite")
    return payload


# ═════════════════════════════════════════════════════════════════════════════
# PREDICTION ACCURACY DASHBOARD
# ═════════════════════════════════════════════════════════════════════════════
#
# Per-player card used by the frontend "Prediction Accuracy Dashboard".
# Built entirely from fields already computed by score_all_players() /
# predict_match_players() -- confidence_pct, risk_label, ownership_estimate --
# so the labels below stay consistent with the rest of the engine (captain
# picks, differential picks, GL/H2H value) instead of introducing a second
# scoring system.
#
# Pick logic:
#   SAFE PICK          high confidence + not high-risk. Good for every
#                       contest type, the "can't go too wrong" player.
#   DIFFERENTIAL PICK  low ownership (<20%) with decent confidence -- the
#                       engine already flags this as is_differential.
#   GRAND LEAGUE PICK  low-to-mid ownership (<35%) + confidence not low.
#                       Mirrors advanced_fantasy.py's gl_value(): GL contests
#                       reward ceiling/upside over the floor, so ownership
#                       matters more than for H2H/small league.
#   SMALL LEAGUE PICK  high confidence + LOW/MEDIUM risk, ownership
#                       irrelevant. Mirrors h2h_value(): small leagues have
#                       few opponents, so consistency (floor) beats
#                       differentiation.
# ─────────────────────────────────────────────────────────────────────────────

RISK_LEVEL_DISPLAY = {"LOW": "Low", "MEDIUM": "Medium", "HIGH": "High"}


def _player_dashboard_card(p: "PlayerScore") -> Dict[str, Any]:
    """Build one player's Prediction Accuracy Dashboard card."""
    conf = round(p.confidence_pct, 0)
    risk = (p.risk_label or "MEDIUM").upper()
    ownership = p.ownership_estimate

    safe_pick = conf >= 65 and risk != "HIGH"
    differential_pick = bool(p.is_differential) and conf >= 50
    grand_league_pick = ownership < 35 and conf >= 50
    small_league_pick = conf >= 60 and risk in ("LOW", "MEDIUM")

    tags = []
    if safe_pick:
        tags.append("SAFE")
    if differential_pick:
        tags.append("DIFFERENTIAL")
    if grand_league_pick:
        tags.append("GRAND_LEAGUE")
    if small_league_pick:
        tags.append("SMALL_LEAGUE")

    return {
        "player_name": p.player_name,
        "role": p.role,
        "team": p.team,
        "predicted_pts": round(p.final_score, 2),
        "confidence_score": int(conf),  # e.g. 92 (%)
        "risk_level": RISK_LEVEL_DISPLAY.get(risk, "Medium"),
        "ownership_estimate": round(ownership, 1),
        "safe_pick": safe_pick,
        "differential_pick": differential_pick,
        "grand_league_pick": grand_league_pick,
        "small_league_pick": small_league_pick,
        "recommended_for": tags,
    }


def build_accuracy_dashboard(players: List["PlayerScore"]) -> List[Dict[str, Any]]:
    """
    Turn a list of PlayerScore into Prediction Accuracy Dashboard cards,
    sorted by predicted points (best pick first).
    """
    cards = [_player_dashboard_card(p) for p in players]
    cards.sort(key=lambda c: c["predicted_pts"], reverse=True)
    return cards


def predict_accuracy_dashboard(
    team1: str,
    team2: str,
    venue: Optional[str] = None,
    match_type: str = "T20",
    toss_decision: str = "bat",
    toss_winner: Optional[str] = None,
    tier: str = TIER_BASIC,
) -> dict:
    """
    Full Prediction Accuracy Dashboard for a match -- api.py
    /predict/accuracy-dashboard endpoint ke liye.

    Returns per-player: confidence score, risk level, and Safe / Differential
    / Grand League / Small League pick flags, plus a match-level summary.
    """
    result = predict_match_players(
        venue_name=venue or "Unknown",
        team1=team1,
        team2=team2,
        toss_winner=toss_winner,
        toss_decision=toss_decision,
        tier=tier,
        match_type=match_type,
    )
    cards = build_accuracy_dashboard(result.players)

    summary = {
        "total_players": len(cards),
        "safe_picks": sum(1 for c in cards if c["safe_pick"]),
        "differential_picks": sum(1 for c in cards if c["differential_pick"]),
        "grand_league_picks": sum(1 for c in cards if c["grand_league_pick"]),
        "small_league_picks": sum(1 for c in cards if c["small_league_pick"]),
        "avg_confidence": round(
            sum(c["confidence_score"] for c in cards) / len(cards), 1
        ) if cards else 0.0,
    }

    return {
        "team1": team1,
        "team2": team2,
        "venue": venue or "Unknown",
        "match_type": match_type,
        "summary": summary,
        "players": cards,
    }
if __name__ == "__main__":
    _cli()
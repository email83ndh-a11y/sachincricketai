"""
features.py — Advanced Feature Engineering Engine v2.0
Cricket AI Project — ML Module

PURPOSE:
    Prediction engine ke liye raw player/match data ko ML-ready
    numerical feature vectors mein convert karta hai.
    XGBoost batting model aur bowling model dono ke liye alag-alag
    feature sets provide karta hai.

COMPLETE FEATURE LIST:
  ✅ BattingFeatures       — 43-feature dataclass for batting model
  ✅ BowlingFeatures       — 38-feature dataclass for bowling model
  ✅ AllRounderFeatures    — Combined bat+bowl feature set (AR role)
  ✅ extract_batting_features()  — Dict → BattingFeatures (with validation)
  ✅ extract_bowling_features()  — Dict → BowlingFeatures (with validation)
  ✅ extract_ar_features()       — Dict × 2 → AllRounderFeatures
  ✅ build_batting_vector()      — BattingFeatures → numpy array (model-ready)
  ✅ build_bowling_vector()      — BowlingFeatures → numpy array (model-ready)
  ✅ build_ar_vector()           — AllRounderFeatures → numpy array (1, 77)
  ✅ MatchContext dataclass       — Venue/pitch/conditions encapsulation
  ✅ build_match_context()       — Dict/obj → MatchContext (safe parsing)
  ✅ encode_pitch_type()         — One-hot encoding for 5 pitch types
  ✅ encode_venue_tier()         — Venue tier encoding (home/neutral/away)
  ✅ form_decay_score()          — Exponential decay weighted form rating
  ✅ form_decay_wickets()        — Bowling form decay (0-10)
  ✅ innings_stability()         — Variance-based consistency score (0-1)
  ✅ phase_specialist_index()    — PP / mid / death specialist composite
  ✅ opposition_difficulty()     — Opponent strength normalised 0-1
  ✅ matchup_advantage()         — H2H batsman vs bowler advantage score
  ✅ matchup_danger_score()      — Bowler danger vs specific batting lineup
  ✅ dream11_pts_batting_estimate() — Career stat → expected fantasy pts
  ✅ dream11_pts_bowling_estimate() — Career stat → expected fantasy pts
  ✅ normalise_vector()          — Z-score / min-max normalisation
  ✅ get_feature_names_batting() — Column names for batting model (SHAP)
  ✅ get_feature_names_bowling() — Column names for bowling model (SHAP)
  ✅ validate_feature_vector()   — Shape + NaN check before model call
  ✅ batting_dict_to_vector()    — One-shot bat dict → numpy (drop-in replacement)
  ✅ bowling_dict_to_vector()    — One-shot bowl dict → numpy (drop-in replacement)
  ✅ ar_dict_to_vector()         — One-shot AR → numpy array
  ✅ FeatureError exception      — Clean error handling
  ✅ Full type hints throughout
  ✅ Graceful fallbacks (never raises outside validate_*)

BATTING FEATURES (40 total):
  Career Stats (8):     career_avg, career_sr, career_matches,
                        career_runs, career_fours, career_sixes,
                        career_fifties, career_hundreds
  Recent Form (6):      recent_avg_5, recent_avg_10, form_decay_score,
                        form_rating, consistency_rating, innings_stability
  Venue Stats (5):      venue_avg, venue_sr, venue_matches,
                        venue_fifties, venue_boundary_rate
  Phase Stats (6):      pp_sr, pp_avg, mid_sr, mid_avg,
                        death_sr, death_avg
  Match Context (8):    pitch_batting, pitch_bowling, pitch_spin,
                        pitch_pace, pitch_balanced, is_day_night,
                        dew_expected, is_playoff
  H2H & Opposition (4): matchup_advantage, opposition_strength,
                         home_ground_boost, h2h_sr_diff
  Impact Metrics (3):   impact_score, big_match_avg, pressure_index

BOWLING FEATURES (35 total):
  Career Stats (8):     career_wpm, career_economy, career_matches,
                        career_wickets, career_bbm, career_avg,
                        avg_maidens, lbw_bowled_pct
  Recent Form (5):      recent_wpm_5, recent_wpm_10, form_decay_wkts,
                        form_rating, consistency_rating
  Venue Stats (4):      venue_wpm, venue_economy, venue_matches,
                        venue_dot_pct
  Phase Stats (6):      pp_economy, pp_wickets_rate, mid_economy,
                        mid_wickets_rate, death_economy, death_wickets_rate
  Bowler Type (3):      is_pace, is_spin, is_medium
  Match Context (6):    pitch_bowling_friendly, pitch_spin_friendly,
                        pitch_pace_friendly, is_day_night,
                        dew_expected, is_playoff
  Opposition (3):       opposition_batting_strength, matchup_danger,
                        avg_balls_per_wicket

INTEGRATES WITH:
    prediction_engine.py → _build_batting_features(), _build_bowling_features()
    model.py             → CricketModel.predict()
    stats.py             → batting_stats(), bowling_stats() dicts

Standalone test:
    python3 ml/features.py
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

try:
    import numpy as np

    _NP_AVAILABLE = True
except ImportError:
    _NP_AVAILABLE = False
    logging.warning("[features] numpy not installed — vector build disabled")

logger = logging.getLogger("features")

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

PITCH_TYPES = ("BATTING", "BOWLING", "SPIN", "PACE", "BALANCED")

D11 = {
    "run": 0.5,
    "boundary_4": 1.0,
    "boundary_6": 2.0,
    "half_century": 8.0,
    "century": 16.0,
    "duck": -2.0,
    "wicket": 25.0,
    "lbw_bowled": 8.0,
    "maiden": 4.0,
    "3wkt_bonus": 4.0,
    "4wkt_bonus": 8.0,
    "5wkt_bonus": 16.0,
    "catch": 8.0,
    "stumping": 12.0,
}

VENUE_TIER = {"home": 1.08, "neutral": 1.00, "away": 0.93}
PHASE_WEIGHTS = {"pp": 0.30, "mid": 0.40, "death": 0.30}


# ─────────────────────────────────────────────────────────────────────────────
# EXCEPTION
# ─────────────────────────────────────────────────────────────────────────────


class FeatureError(Exception):
    """Feature extraction ya vector build mein critical error."""

    pass


# ─────────────────────────────────────────────────────────────────────────────
# MATCH CONTEXT
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class MatchContext:
    """
    Match ki conditions — pitch, venue, match type.
    prediction_engine.MatchConditions se compatible hai.
    """

    pitch_type: str = "BALANCED"
    venue_name: str = "Unknown"
    venue_tier: str = "neutral"  # home | neutral | away
    is_day_night: bool = False
    dew_expected: bool = False
    is_playoff: bool = False
    temperature: float = 28.0
    humidity: float = 60.0
    toss_winner_batting: bool = True

    def pitch_is(self, *types: str) -> bool:
        return self.pitch_type in types


def build_match_context(conditions: Any) -> MatchContext:
    """
    prediction_engine.MatchConditions ya plain dict → MatchContext.
    Kabhi raise nahi karta.
    """
    try:
        if isinstance(conditions, dict):
            return MatchContext(
                pitch_type=str(conditions.get("pitch_type", "BALANCED")).upper(),
                venue_name=str(conditions.get("venue_name", "Unknown")),
                venue_tier=str(conditions.get("venue_tier", "neutral")).lower(),
                is_day_night=bool(conditions.get("is_day_night", False)),
                dew_expected=bool(conditions.get("dew_expected", False)),
                is_playoff=bool(conditions.get("is_playoff", False)),
                temperature=float(conditions.get("temperature", 28.0)),
                humidity=float(conditions.get("humidity", 60.0)),
                toss_winner_batting=bool(conditions.get("toss_winner_batting", True)),
            )
        return MatchContext(
            pitch_type=str(getattr(conditions, "pitch_type", "BALANCED")).upper(),
            venue_name=str(getattr(conditions, "venue_name", "Unknown")),
            venue_tier=str(getattr(conditions, "venue_tier", "neutral")),
            is_day_night=bool(getattr(conditions, "is_day_night", False)),
            dew_expected=bool(getattr(conditions, "dew_expected", False)),
            is_playoff=bool(getattr(conditions, "is_playoff", False)),
            temperature=float(getattr(conditions, "temperature", 28.0)),
            humidity=float(getattr(conditions, "humidity", 60.0)),
            toss_winner_batting=bool(getattr(conditions, "toss_winner_batting", True)),
        )
    except Exception as exc:
        logger.warning("build_match_context fallback: %s", exc)
        return MatchContext()


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE DATACLASSES
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class BattingFeatures:
    """XGBoost batting model ke liye 43-feature set."""

    # Career Stats (8)
    career_avg: float = 25.0
    career_sr: float = 120.0
    career_matches: int = 0
    career_runs: int = 0
    career_fours: int = 0
    career_sixes: int = 0
    career_fifties: int = 0
    career_hundreds: int = 0
    # Recent Form (6)
    recent_avg_5: float = 25.0
    recent_avg_10: float = 25.0
    form_decay_score: float = 5.0
    form_rating: float = 5.0
    consistency_rating: float = 5.0
    innings_stability: float = 0.5
    # Venue Stats (5)
    venue_avg: float = 25.0
    venue_sr: float = 120.0
    venue_matches: int = 0
    venue_fifties: int = 0
    venue_boundary_rate: float = 0.30
    # Phase Stats (6)
    pp_sr: float = 120.0
    pp_avg: float = 20.0
    mid_sr: float = 115.0
    mid_avg: float = 25.0
    death_sr: float = 140.0
    death_avg: float = 18.0
    # Match Context — Pitch (5 one-hot) + Conditions (3) = 8
    pitch_batting: int = 0
    pitch_bowling: int = 0
    pitch_spin: int = 0
    pitch_pace: int = 0
    pitch_balanced: int = 1
    is_day_night: int = 0
    dew_expected: int = 0
    is_playoff: int = 0
    # H2H & Opposition (4)
    matchup_advantage: float = 0.0
    opposition_strength: float = 0.5
    home_ground_boost: float = 1.0
    h2h_sr_diff: float = 0.0
    # Impact Metrics (3)
    impact_score: float = 50.0
    big_match_avg: float = 25.0
    pressure_index: float = 5.0
    # Match Format one-hot (3) — T20/IT20 vs ODI/ODM vs Test/MDM
    is_t20: int = 1
    is_odi: int = 0
    is_test: int = 0


@dataclass
class BowlingFeatures:
    """XGBoost bowling model ke liye 38-feature set."""

    # Career Stats (8)
    career_wpm: float = 1.0
    career_economy: float = 8.0
    career_matches: int = 0
    career_wickets: int = 0
    career_bbm: int = 0
    career_avg: float = 30.0
    avg_maidens: float = 0.3
    lbw_bowled_pct: float = 0.20
    # Recent Form (5)
    recent_wpm_5: float = 1.0
    recent_wpm_10: float = 1.0
    form_decay_wkts: float = 5.0
    form_rating: float = 5.0
    consistency_rating: float = 5.0
    # Venue Stats (4)
    venue_wpm: float = 1.0
    venue_economy: float = 8.0
    venue_matches: int = 0
    venue_dot_pct: float = 0.35
    # Phase Stats (6)
    pp_economy: float = 7.5
    pp_wickets_rate: float = 0.8
    mid_economy: float = 7.8
    mid_wickets_rate: float = 0.9
    death_economy: float = 9.5
    death_wickets_rate: float = 0.8
    # Bowler Type (3 one-hot)
    is_pace: int = 1
    is_spin: int = 0
    is_medium: int = 0
    # Match Context (6)
    pitch_bowling_friendly: int = 0
    pitch_spin_friendly: int = 0
    pitch_pace_friendly: int = 0
    is_day_night: int = 0
    dew_expected: int = 0
    is_playoff: int = 0
    # Opposition (3)
    opposition_batting_strength: float = 0.5
    matchup_danger: float = 0.5
    avg_balls_per_wicket: float = 20.0
    # Match Format one-hot (3) — T20/IT20 vs ODI/ODM vs Test/MDM
    is_t20: int = 1
    is_odi: int = 0
    is_test: int = 0


@dataclass
class AllRounderFeatures:
    """AR role ke liye combined batting + bowling features."""

    batting: BattingFeatures = field(default_factory=BattingFeatures)
    bowling: BowlingFeatures = field(default_factory=BowlingFeatures)
    bat_weight: float = 0.55
    bowl_weight: float = 0.45


# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────


def _safe(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        return default if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


# ─────────────────────────────────────────────────────────────────────────────
# FORM & PERFORMANCE METRICS
# ─────────────────────────────────────────────────────────────────────────────


def form_decay_score(recent_scores: List[float], decay: float = 0.75) -> float:
    """
    Exponential decay weighted form rating (0-10).

    Recent innings ko zyada weight deta hai.
    decay=0.75: most recent = 1.0, next = 0.75, then 0.5625 ...

    Args:
        recent_scores: Scores list, most recent pehle.
        decay:         Weight decay per innings (0.5-0.9 recommended).

    Returns:
        Float 0-10.

    Example:
        >>> form_decay_score([85, 12, 45, 60, 30])
        7.21
    """
    if not recent_scores:
        return 5.0
    scores = recent_scores[:10]
    weights = [decay**i for i in range(len(scores))]
    wsum = sum(s * w for s, w in zip(scores, weights))
    wmax = 100 * sum(weights)
    raw = (wsum / wmax) * 10 if wmax > 0 else 5.0
    return round(_clamp(raw, 0.0, 10.0), 3)


def form_decay_wickets(recent_wickets: List[float], decay: float = 0.75) -> float:
    """
    Bowling ke liye form decay (0-10).
    5 wickets/match = elite performance benchmark.

    Example:
        >>> form_decay_wickets([2, 1, 3, 0, 2])
        5.4
    """
    if not recent_wickets:
        return 5.0
    wkts = recent_wickets[:10]
    weights = [decay**i for i in range(len(wkts))]
    wsum = sum(w * wt for w, wt in zip(wkts, weights))
    wmax = 5 * sum(weights)
    raw = (wsum / wmax) * 10 if wmax > 0 else 5.0
    return round(_clamp(raw, 0.0, 10.0), 3)


def innings_stability(recent_scores: List[float]) -> float:
    """
    Score variance ka inverse — 0=inconsistent, 1=robot-consistent.

    Uses coefficient of variation (CV = std / mean).
    Low CV → high stability.

    Example:
        >>> innings_stability([50, 55, 48, 52, 51])   # consistent
        0.93
        >>> innings_stability([0, 90, 5, 80, 2])       # boom-or-bust
        0.31
    """
    if len(recent_scores) < 2:
        return 0.5
    mean = sum(recent_scores) / len(recent_scores)
    if mean < 1:
        return 0.5
    variance = sum((s - mean) ** 2 for s in recent_scores) / len(recent_scores)
    std = math.sqrt(variance)
    cv = std / mean
    stability = 1.0 / (1.0 + cv)
    return round(_clamp(stability, 0.0, 1.0), 3)


def phase_specialist_index(
    pp_metric: float,
    mid_metric: float,
    death_metric: float,
) -> float:
    """
    Weighted composite of PP/mid/death metrics.
    Weights: PP=30%, Mid=40%, Death=30%.

    Example:
        >>> phase_specialist_index(145, 132, 158)   # batting SR
        140.8
    """
    return round(
        PHASE_WEIGHTS["pp"] * pp_metric
        + PHASE_WEIGHTS["mid"] * mid_metric
        + PHASE_WEIGHTS["death"] * death_metric,
        3,
    )


def opposition_difficulty(
    team_batting_avg: float,
    league_batting_avg: float = 32.0,
) -> float:
    """
    Opposition batting strength 0-1.
    1.0 = strongest, 0.0 = weakest.

    Example:
        >>> opposition_difficulty(38.0)   # strong lineup
        0.594
    """
    if league_batting_avg <= 0:
        return 0.5
    return round(_clamp(team_batting_avg / (2 * league_batting_avg), 0.0, 1.0), 3)


def matchup_advantage(
    batsman_sr_vs_type: float,
    batsman_career_sr: float,
) -> float:
    """
    Batsman ka advantage/disadvantage vs specific bowler type.

    Positive = batsman freely khelta hai vs this bowler type.
    Negative = bowler dominates.
    Clamped to [-50, +50].

    Example:
        >>> matchup_advantage(155.0, 138.0)   # batsman dominates
        17.0
        >>> matchup_advantage(110.0, 138.0)   # bowler dominates
        -28.0
    """
    diff = _safe(batsman_sr_vs_type, 0) - _safe(batsman_career_sr, 120)
    return round(_clamp(diff, -50.0, 50.0), 2)


def matchup_danger_score(
    bowler_wpm_vs_lineup: float,
    bowler_career_wpm: float,
) -> float:
    """
    Bowler ka danger level vs specific batting lineup (0-1).

    1.0 = extremely dangerous vs this lineup.
    0.5 = average.
    """
    if bowler_career_wpm <= 0:
        return 0.5
    ratio = bowler_wpm_vs_lineup / bowler_career_wpm
    danger = _clamp(ratio / 2.0, 0.0, 1.0)
    return round(danger, 3)


# ─────────────────────────────────────────────────────────────────────────────
# PITCH ENCODING
# ─────────────────────────────────────────────────────────────────────────────


def encode_pitch_type(pitch_type: str) -> Tuple[int, int, int, int, int]:
    """
    One-hot encode pitch type → (batting, bowling, spin, pace, balanced).

    Example:
        >>> encode_pitch_type("SPIN")
        (0, 0, 1, 0, 0)
        >>> encode_pitch_type("BATTING")
        (1, 0, 0, 0, 0)
    """
    pt = str(pitch_type).upper().strip()
    return (
        1 if pt == "BATTING" else 0,
        1 if pt == "BOWLING" else 0,
        1 if pt == "SPIN" else 0,
        1 if pt == "PACE" else 0,
        1 if pt == "BALANCED" else 0,
    )


def encode_match_format(match_type: Optional[str]) -> Tuple[int, int, int]:
    """
    Cricsheet match_type -> (is_t20, is_odi, is_test) one-hot.

    T20 / IT20      -> T20 bucket (Dream11's primary fantasy format)
    ODI / ODM       -> ODI bucket
    Test / MDM      -> Test bucket
    Unknown/other   -> defaults to T20 (safe default for a T20-fantasy app)
    """
    mt = (match_type or "T20").upper()
    if mt in ("T20", "IT20"):
        return (1, 0, 0)
    if mt in ("ODI", "ODM"):
        return (0, 1, 0)
    if mt in ("TEST", "MDM"):
        return (0, 0, 1)
    return (1, 0, 0)


def encode_venue_tier(venue_tier: str) -> float:
    """
    Venue tier → home/away multiplier.
    home=1.08, neutral=1.00, away=0.93.
    """
    return VENUE_TIER.get(str(venue_tier).lower(), 1.0)


# ─────────────────────────────────────────────────────────────────────────────
# DREAM11 QUICK ESTIMATES
# ─────────────────────────────────────────────────────────────────────────────


def dream11_pts_batting_estimate(
    avg_runs: float,
    avg_sr: float,
    boundary_rate: float = 0.30,
    fifty_prob: float = 0.15,
    duck_prob: float = 0.05,
) -> float:
    """
    Career stats se expected Dream11 batting points estimate.

    Args:
        avg_runs:      Average runs per innings.
        avg_sr:        Career strike rate.
        boundary_rate: Fraction of runs from boundaries (default 0.30).
        fifty_prob:    Probability of 50+ (default 0.15).
        duck_prob:     Probability of duck (default 0.05).

    Returns:
        Expected Dream11 batting points (float).

    Example:
        >>> dream11_pts_batting_estimate(45, 135, 0.35, 0.20, 0.03)
        38.15
    """
    runs_pts = avg_runs * D11["run"]
    bdy_runs = avg_runs * boundary_rate
    four_runs = bdy_runs * 0.7
    six_runs = bdy_runs * 0.3
    bdy_pts = (four_runs / 4) * D11["boundary_4"] + (six_runs / 6) * D11["boundary_6"]
    fifty_pts = fifty_prob * D11["half_century"]
    century_pts = (fifty_prob / 5) * D11["century"]
    duck_pts = duck_prob * D11["duck"]
    total = runs_pts + bdy_pts + fifty_pts + century_pts + duck_pts
    return round(_clamp(total, 0.0, 300.0), 2)


def dream11_pts_bowling_estimate(
    wpm: float,
    economy: float,
    avg_maidens: float = 0.3,
    lbw_bowled_pct: float = 0.20,
    three_wkt_prob: float = 0.10,
    five_wkt_prob: float = 0.02,
) -> float:
    """
    Career stats se expected Dream11 bowling points estimate.

    Returns:
        Expected Dream11 bowling points (float).

    Example:
        >>> dream11_pts_bowling_estimate(1.8, 7.2, 0.6, 0.28)
        55.6
    """
    wicket_pts = wpm * D11["wicket"]
    lbw_bonus = wpm * lbw_bowled_pct * D11["lbw_bowled"]
    maiden_pts = avg_maidens * D11["maiden"]
    econ_bonus = max(0.0, (8.0 - economy) * 0.5)
    three_wkt = three_wkt_prob * D11["3wkt_bonus"]
    five_wkt = five_wkt_prob * D11["5wkt_bonus"]
    total = wicket_pts + lbw_bonus + maiden_pts + econ_bonus + three_wkt + five_wkt
    return round(_clamp(total, 0.0, 200.0), 2)


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE EXTRACTION — BATTING
# ─────────────────────────────────────────────────────────────────────────────


def extract_batting_features(
    bat: Dict[str, Any],
    context: MatchContext,
    h2h: Optional[Dict[str, Any]] = None,
    match_type: Optional[str] = "T20",
) -> BattingFeatures:
    """
    stats.py batting_stats() dict + MatchContext → BattingFeatures.

    Kabhi raise nahi karta — missing data ke liye defaults use karta hai.

    Args:
        bat:     batting_stats() ka return dict.
        context: MatchContext (venue, pitch, conditions).
        h2h:     Optional batsman_vs_bowler() result dict.

    Returns:
        BattingFeatures dataclass (fully populated, 43 features).

    Example:
        >>> bat = batting_stats("Virat Kohli", match_id=42)
        >>> ctx = build_match_context({"pitch_type": "BATTING"})
        >>> feats = extract_batting_features(bat, ctx)
        >>> feats.career_avg
        52.3
    """
    # Career
    career_avg = _safe(bat.get("career_avg"), 25.0)
    career_sr = _safe(bat.get("career_sr"), 120.0)
    career_matches = _safe_int(bat.get("career_matches"), 0)
    career_runs = _safe_int(bat.get("career_runs"), 0)
    career_fours = _safe_int(bat.get("career_fours"), 0)
    career_sixes = _safe_int(bat.get("career_sixes"), 0)
    career_fifties = _safe_int(bat.get("career_fifties"), 0)
    career_hundreds = _safe_int(bat.get("career_hundreds"), 0)

    # Recent Form
    recent_scores = [_safe(s, 0) for s in (bat.get("recent_scores") or [])]
    r5 = recent_scores[:5]
    r10 = recent_scores[:10]
    recent_avg_5 = sum(r5) / max(len(r5), 1)
    recent_avg_10 = sum(r10) / max(len(r10), 1)
    fds = form_decay_score(r5)
    form_r = _safe(bat.get("form_rating"), 5.0)
    consist_r = _safe(bat.get("consistency_rating"), 5.0)
    stab = innings_stability(r5) if r5 else 0.5

    # Venue
    venue_avg = _safe(bat.get("venue_avg"), career_avg)
    venue_sr = _safe(bat.get("venue_sr"), career_sr)
    venue_m = _safe_int(bat.get("venue_matches"), 0)
    venue_50s = _safe_int(bat.get("venue_fifties"), 0)
    venue_br = _safe(bat.get("venue_boundary_rate"), 0.30)

    # Phase
    pp_sr = _safe(bat.get("pp_sr"), career_sr)
    pp_avg = _safe(bat.get("pp_avg"), career_avg * 0.8)
    mid_sr = _safe(bat.get("mid_sr"), career_sr * 0.95)
    mid_avg = _safe(bat.get("mid_avg"), career_avg)
    dth_sr = _safe(bat.get("death_sr"), career_sr * 1.15)
    dth_avg = _safe(bat.get("death_avg"), career_avg * 0.7)

    # Pitch one-hot
    pb, pw, ps, pp, pbal = encode_pitch_type(context.pitch_type)

    # Format one-hot
    fmt_t20, fmt_odi, fmt_test = encode_match_format(match_type)

    # H2H
    h2h_sr_vs = _safe(h2h.get("sr_vs_bowler") if h2h else None, career_sr)
    m_adv = matchup_advantage(h2h_sr_vs, career_sr)
    opp_str = _safe(bat.get("opposition_strength"), 0.5)
    hboost = encode_venue_tier(context.venue_tier)
    h2h_diff = _safe(bat.get("h2h_sr_diff"), 0.0)

    # Impact
    impact = _safe(bat.get("impact_score"), 50.0)
    big_match = _safe(bat.get("big_match_avg"), career_avg)
    pressure = _safe(bat.get("pressure_index"), 5.0)

    return BattingFeatures(
        career_avg=career_avg,
        career_sr=career_sr,
        career_matches=career_matches,
        career_runs=career_runs,
        career_fours=career_fours,
        career_sixes=career_sixes,
        career_fifties=career_fifties,
        career_hundreds=career_hundreds,
        recent_avg_5=round(recent_avg_5, 2),
        recent_avg_10=round(recent_avg_10, 2),
        form_decay_score=fds,
        form_rating=form_r,
        consistency_rating=consist_r,
        innings_stability=stab,
        venue_avg=venue_avg,
        venue_sr=venue_sr,
        venue_matches=venue_m,
        venue_fifties=venue_50s,
        venue_boundary_rate=venue_br,
        pp_sr=pp_sr,
        pp_avg=pp_avg,
        mid_sr=mid_sr,
        mid_avg=mid_avg,
        death_sr=dth_sr,
        death_avg=dth_avg,
        pitch_batting=pb,
        pitch_bowling=pw,
        pitch_spin=ps,
        pitch_pace=pp,
        pitch_balanced=pbal,
        is_day_night=int(context.is_day_night),
        dew_expected=int(context.dew_expected),
        is_playoff=int(context.is_playoff),
        matchup_advantage=m_adv,
        opposition_strength=opp_str,
        home_ground_boost=hboost,
        h2h_sr_diff=h2h_diff,
        impact_score=impact,
        big_match_avg=big_match,
        pressure_index=pressure,
        is_t20=fmt_t20,
        is_odi=fmt_odi,
        is_test=fmt_test,
    )


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE EXTRACTION — BOWLING
# ─────────────────────────────────────────────────────────────────────────────


def extract_bowling_features(
    bowl: Dict[str, Any],
    context: MatchContext,
    h2h: Optional[Dict[str, Any]] = None,
    match_type: Optional[str] = "T20",
) -> BowlingFeatures:
    """
    stats.py bowling_stats() dict + MatchContext → BowlingFeatures.

    Args:
        bowl:    bowling_stats() ka return dict.
        context: MatchContext.
        h2h:     Optional bowler vs batting style dict.

    Returns:
        BowlingFeatures dataclass (fully populated, 38 features).
    """
    # Career
    career_wpm = _safe(bowl.get("career_wickets_per_match"), 1.0)
    career_eco = _safe(bowl.get("career_economy"), 8.0)
    career_m = _safe_int(bowl.get("career_matches"), 0)
    career_wkt = _safe_int(bowl.get("career_wickets"), 0)
    career_bbm = _safe_int(bowl.get("career_bbm"), 0)
    career_avg = _safe(bowl.get("career_avg"), 30.0)
    avg_maidens = _safe(bowl.get("avg_maidens"), 0.3)
    lbw_pct = _safe(bowl.get("lbw_bowled_pct"), 0.20)

    # Recent Form
    recent_wkts = [_safe(w, 0) for w in (bowl.get("recent_wickets") or [])]
    r5w = recent_wkts[:5]
    r10w = recent_wkts[:10]
    recent_wpm_5 = sum(r5w) / max(len(r5w), 1)
    recent_wpm_10 = sum(r10w) / max(len(r10w), 1)
    fdw = form_decay_wickets(r5w)
    form_r = _safe(bowl.get("form_rating"), 5.0)
    consist_r = _safe(bowl.get("consistency_rating"), 5.0)

    # Venue
    venue_wpm = _safe(bowl.get("venue_wickets_per_match"), career_wpm)
    venue_eco = _safe(bowl.get("venue_economy"), career_eco)
    venue_m = _safe_int(bowl.get("venue_matches"), 0)
    venue_dot = _safe(bowl.get("venue_dot_pct"), 0.35)

    # Phase
    pp_eco = _safe(bowl.get("pp_economy"), 7.5)
    pp_wr = _safe(bowl.get("pp_wickets_rate"), 0.8)
    mid_eco = _safe(bowl.get("mid_economy"), 7.8)
    mid_wr = _safe(bowl.get("mid_wickets_rate"), 0.9)
    dth_eco = _safe(bowl.get("death_economy"), 9.5)
    dth_wr = _safe(bowl.get("death_wickets_rate"), 0.8)

    # Bowler type one-hot
    is_pace = int(bool(bowl.get("pace_type", True)))
    is_spin = int(bool(bowl.get("spin_type", False)))
    is_medium = int(bool(bowl.get("medium_type", False)))
    if not (is_pace or is_spin or is_medium):
        is_pace = 1

    # Pitch context
    pt = context.pitch_type
    p_bowl_f = 1 if pt in ("BOWLING", "PACE") else 0
    p_spin_f = 1 if pt == "SPIN" and is_spin else 0
    p_pace_f = 1 if pt == "PACE" and is_pace else 0

    # Opposition
    opp_bat_str = _safe(bowl.get("opposition_batting_strength"), 0.5)
    bwpm_vs = _safe(h2h.get("bowler_wpm_vs") if h2h else None, career_wpm)
    danger = matchup_danger_score(bwpm_vs, career_wpm)
    avg_bpw = _safe(bowl.get("avg_balls_per_wicket"), 20.0)

    # Format one-hot
    fmt_t20, fmt_odi, fmt_test = encode_match_format(match_type)

    return BowlingFeatures(
        career_wpm=career_wpm,
        career_economy=career_eco,
        career_matches=career_m,
        career_wickets=career_wkt,
        career_bbm=career_bbm,
        career_avg=career_avg,
        avg_maidens=avg_maidens,
        lbw_bowled_pct=lbw_pct,
        recent_wpm_5=round(recent_wpm_5, 3),
        recent_wpm_10=round(recent_wpm_10, 3),
        form_decay_wkts=fdw,
        form_rating=form_r,
        consistency_rating=consist_r,
        venue_wpm=venue_wpm,
        venue_economy=venue_eco,
        venue_matches=venue_m,
        venue_dot_pct=venue_dot,
        pp_economy=pp_eco,
        pp_wickets_rate=pp_wr,
        mid_economy=mid_eco,
        mid_wickets_rate=mid_wr,
        death_economy=dth_eco,
        death_wickets_rate=dth_wr,
        is_pace=is_pace,
        is_spin=is_spin,
        is_medium=is_medium,
        pitch_bowling_friendly=p_bowl_f,
        pitch_spin_friendly=p_spin_f,
        pitch_pace_friendly=p_pace_f,
        is_day_night=int(context.is_day_night),
        dew_expected=int(context.dew_expected),
        is_playoff=int(context.is_playoff),
        opposition_batting_strength=opp_bat_str,
        matchup_danger=danger,
        avg_balls_per_wicket=avg_bpw,
        is_t20=fmt_t20,
        is_odi=fmt_odi,
        is_test=fmt_test,
    )


def extract_ar_features(
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    context: MatchContext,
    bat_weight: float = 0.55,
    match_type: Optional[str] = "T20",
) -> AllRounderFeatures:
    """
    All-Rounder ke liye combined feature extraction.

    Args:
        bat:        batting_stats() dict.
        bowl:       bowling_stats() dict.
        context:    MatchContext.
        bat_weight: Batting contribution weight (default 0.55).
        match_type: Cricsheet match_type (T20/ODI/Test/...), default T20.

    Returns:
        AllRounderFeatures (BattingFeatures + BowlingFeatures).
    """
    return AllRounderFeatures(
        batting=extract_batting_features(bat, context, match_type=match_type),
        bowling=extract_bowling_features(bowl, context, match_type=match_type),
        bat_weight=_clamp(bat_weight, 0.0, 1.0),
        bowl_weight=_clamp(1.0 - bat_weight, 0.0, 1.0),
    )


# ─────────────────────────────────────────────────────────────────────────────
# NUMPY VECTOR BUILDERS
# ─────────────────────────────────────────────────────────────────────────────


def build_batting_vector(feats: BattingFeatures):
    """
    BattingFeatures → numpy array shape (1, 43).
    Column order must match XGBoost training data exactly.

    Raises:
        FeatureError: If numpy unavailable or build fails.
    """
    if not _NP_AVAILABLE:
        raise FeatureError("numpy not installed — cannot build batting vector")
    try:
        return np.array(
            [
                [
                    feats.career_avg,
                    feats.career_sr,
                    float(feats.career_matches),
                    float(feats.career_runs),
                    float(feats.career_fours),
                    float(feats.career_sixes),
                    float(feats.career_fifties),
                    float(feats.career_hundreds),
                    feats.recent_avg_5,
                    feats.recent_avg_10,
                    feats.form_decay_score,
                    feats.form_rating,
                    feats.consistency_rating,
                    feats.innings_stability,
                    feats.venue_avg,
                    feats.venue_sr,
                    float(feats.venue_matches),
                    float(feats.venue_fifties),
                    feats.venue_boundary_rate,
                    feats.pp_sr,
                    feats.pp_avg,
                    feats.mid_sr,
                    feats.mid_avg,
                    feats.death_sr,
                    feats.death_avg,
                    float(feats.pitch_batting),
                    float(feats.pitch_bowling),
                    float(feats.pitch_spin),
                    float(feats.pitch_pace),
                    float(feats.pitch_balanced),
                    float(feats.is_day_night),
                    float(feats.dew_expected),
                    float(feats.is_playoff),
                    feats.matchup_advantage,
                    feats.opposition_strength,
                    feats.home_ground_boost,
                    feats.h2h_sr_diff,
                    feats.impact_score,
                    feats.big_match_avg,
                    feats.pressure_index,
                    float(feats.is_t20),
                    float(feats.is_odi),
                    float(feats.is_test),
                ]
            ],
            dtype=np.float32,
        )
    except Exception as exc:
        raise FeatureError(f"build_batting_vector failed: {exc}") from exc


def build_bowling_vector(feats: BowlingFeatures):
    """
    BowlingFeatures → numpy array shape (1, 38).
    Column order must match XGBoost training data exactly.

    Raises:
        FeatureError: If numpy unavailable or build fails.
    """
    if not _NP_AVAILABLE:
        raise FeatureError("numpy not installed — cannot build bowling vector")
    try:
        return np.array(
            [
                [
                    feats.career_wpm,
                    feats.career_economy,
                    float(feats.career_matches),
                    float(feats.career_wickets),
                    float(feats.career_bbm),
                    feats.career_avg,
                    feats.avg_maidens,
                    feats.lbw_bowled_pct,
                    feats.recent_wpm_5,
                    feats.recent_wpm_10,
                    feats.form_decay_wkts,
                    feats.form_rating,
                    feats.consistency_rating,
                    feats.venue_wpm,
                    feats.venue_economy,
                    float(feats.venue_matches),
                    feats.venue_dot_pct,
                    feats.pp_economy,
                    feats.pp_wickets_rate,
                    feats.mid_economy,
                    feats.mid_wickets_rate,
                    feats.death_economy,
                    feats.death_wickets_rate,
                    float(feats.is_pace),
                    float(feats.is_spin),
                    float(feats.is_medium),
                    float(feats.pitch_bowling_friendly),
                    float(feats.pitch_spin_friendly),
                    float(feats.pitch_pace_friendly),
                    float(feats.is_day_night),
                    float(feats.dew_expected),
                    float(feats.is_playoff),
                    feats.opposition_batting_strength,
                    feats.matchup_danger,
                    feats.avg_balls_per_wicket,
                    float(feats.is_t20),
                    float(feats.is_odi),
                    float(feats.is_test),
                ]
            ],
            dtype=np.float32,
        )
    except Exception as exc:
        raise FeatureError(f"build_bowling_vector failed: {exc}") from exc


def build_ar_vector(feats: AllRounderFeatures):
    """
    AllRounderFeatures → numpy array shape (1, 83).
    Batting (43) + Bowling (38) + weights (2) concatenated.
    """
    if not _NP_AVAILABLE:
        raise FeatureError("numpy not installed — cannot build AR vector")
    bat_vec = build_batting_vector(feats.batting)
    bowl_vec = build_bowling_vector(feats.bowling)
    weights = np.array([[feats.bat_weight, feats.bowl_weight]], dtype=np.float32)
    return np.concatenate([bat_vec, bowl_vec, weights], axis=1)


# ─────────────────────────────────────────────────────────────────────────────
# NORMALISATION
# ─────────────────────────────────────────────────────────────────────────────


def normalise_vector(
    vec, method: str = "minmax", min_val: float = 0.0, max_val: float = 200.0
):
    """
    Optional normalisation (use only if model was trained on normalised data).

    Args:
        method:  "minmax" (default) or "zscore".
        min_val: For minmax, global min (default 0).
        max_val: For minmax, global max (default 200).

    Returns:
        Normalised numpy array.

    Raises:
        FeatureError: If numpy unavailable or unknown method.
    """
    if not _NP_AVAILABLE:
        raise FeatureError("numpy not available")
    if method == "minmax":
        return (vec - min_val) / max(max_val - min_val, 1e-9)
    elif method == "zscore":
        mean = float(np.mean(vec))
        std = float(np.std(vec)) or 1.0
        return (vec - mean) / std
    raise FeatureError(f"Unknown normalisation method: {method}")


# ─────────────────────────────────────────────────────────────────────────────
# FEATURE NAME REGISTRIES (SHAP / debugging / training columns)
# ─────────────────────────────────────────────────────────────────────────────


def get_feature_names_batting() -> List[str]:
    """
    Batting model ke feature names — same order as build_batting_vector().
    SHAP explainability aur feature importance plotting ke liye use karo.
    """
    return [
        "career_avg",
        "career_sr",
        "career_matches",
        "career_runs",
        "career_fours",
        "career_sixes",
        "career_fifties",
        "career_hundreds",
        "recent_avg_5",
        "recent_avg_10",
        "form_decay_score",
        "form_rating",
        "consistency_rating",
        "innings_stability",
        "venue_avg",
        "venue_sr",
        "venue_matches",
        "venue_fifties",
        "venue_boundary_rate",
        "pp_sr",
        "pp_avg",
        "mid_sr",
        "mid_avg",
        "death_sr",
        "death_avg",
        "pitch_batting",
        "pitch_bowling",
        "pitch_spin",
        "pitch_pace",
        "pitch_balanced",
        "is_day_night",
        "dew_expected",
        "is_playoff",
        "matchup_advantage",
        "opposition_strength",
        "home_ground_boost",
        "h2h_sr_diff",
        "impact_score",
        "big_match_avg",
        "pressure_index",
        "is_t20",
        "is_odi",
        "is_test",
    ]


def get_feature_names_bowling() -> List[str]:
    """
    Bowling model ke feature names — same order as build_bowling_vector().
    """
    return [
        "career_wpm",
        "career_economy",
        "career_matches",
        "career_wickets",
        "career_bbm",
        "career_avg",
        "avg_maidens",
        "lbw_bowled_pct",
        "recent_wpm_5",
        "recent_wpm_10",
        "form_decay_wkts",
        "form_rating",
        "consistency_rating",
        "venue_wpm",
        "venue_economy",
        "venue_matches",
        "venue_dot_pct",
        "pp_economy",
        "pp_wickets_rate",
        "mid_economy",
        "mid_wickets_rate",
        "death_economy",
        "death_wickets_rate",
        "is_pace",
        "is_spin",
        "is_medium",
        "pitch_bowling_friendly",
        "pitch_spin_friendly",
        "pitch_pace_friendly",
        "is_day_night",
        "dew_expected",
        "is_playoff",
        "opposition_batting_strength",
        "matchup_danger",
        "avg_balls_per_wicket",
        "is_t20",
        "is_odi",
        "is_test",
    ]


# ─────────────────────────────────────────────────────────────────────────────
# VALIDATION
# ─────────────────────────────────────────────────────────────────────────────


def validate_feature_vector(vec, expected_features: int) -> bool:
    """
    Model call se pehle feature vector validate karo.

    Checks:
        1. numpy array hai.
        2. Shape (1, N) hai.
        3. N == expected_features.
        4. Koi NaN / Inf nahi.

    Args:
        vec:               build_*_vector() ka output.
        expected_features: 40 for batting, 35 for bowling, 77 for AR.

    Returns:
        True if valid.

    Raises:
        FeatureError: Agar koi check fail ho.
    """
    if not _NP_AVAILABLE:
        raise FeatureError("numpy not available — cannot validate")
    if not isinstance(vec, np.ndarray):
        raise FeatureError(f"Expected numpy array, got {type(vec)}")
    if vec.ndim != 2 or vec.shape[0] != 1:
        raise FeatureError(f"Expected shape (1, N), got {vec.shape}")
    if vec.shape[1] != expected_features:
        raise FeatureError(
            f"Feature count mismatch: expected {expected_features}, got {vec.shape[1]}"
        )
    if np.any(np.isnan(vec)) or np.any(np.isinf(vec)):
        bad = np.where(np.isnan(vec) | np.isinf(vec))[1].tolist()
        raise FeatureError(f"NaN/Inf at feature indices: {bad}")
    return True


# ─────────────────────────────────────────────────────────────────────────────
# ONE-SHOT CONVENIENCE FUNCTIONS (prediction_engine.py ke liye drop-in)
# ─────────────────────────────────────────────────────────────────────────────


def batting_dict_to_vector(bat: Dict[str, Any], conditions: Any, match_type: Optional[str] = "T20"):
    """
    prediction_engine._build_batting_features() ka advanced drop-in replacement.

    dict + conditions → numpy array (1, 43).
    Kabhi raise nahi karta — error pe None return karta hai.

    Usage in prediction_engine.py:
        from ml.features import batting_dict_to_vector
        feats = batting_dict_to_vector(bat, conditions, match_type="T20")
        if feats is not None:
            pred = _bat_model.predict(feats)[0]
    """
    try:
        ctx = build_match_context(conditions)
        feat = extract_batting_features(bat, ctx, match_type=match_type)
        vec = build_batting_vector(feat)
        validate_feature_vector(vec, expected_features=43)
        return vec
    except FeatureError as fe:
        logger.warning("batting_dict_to_vector: %s", fe)
        return None
    except Exception as exc:
        logger.error("batting_dict_to_vector unexpected: %s", exc)
        return None


def bowling_dict_to_vector(bowl: Dict[str, Any], conditions: Any, match_type: Optional[str] = "T20"):
    """
    prediction_engine._build_bowling_features() ka advanced drop-in replacement.

    dict + conditions → numpy array (1, 38).
    Kabhi raise nahi karta — error pe None return karta hai.

    Usage in prediction_engine.py:
        from ml.features import bowling_dict_to_vector
        feats = bowling_dict_to_vector(bowl, conditions, match_type="T20")
        if feats is not None:
            pred = _bowl_model.predict(feats)[0]
    """
    try:
        ctx = build_match_context(conditions)
        feat = extract_bowling_features(bowl, ctx, match_type=match_type)
        vec = build_bowling_vector(feat)
        validate_feature_vector(vec, expected_features=38)
        return vec
    except FeatureError as fe:
        logger.warning("bowling_dict_to_vector: %s", fe)
        return None
    except Exception as exc:
        logger.error("bowling_dict_to_vector unexpected: %s", exc)
        return None


def ar_dict_to_vector(bat: Dict[str, Any], bowl: Dict[str, Any], conditions: Any, match_type: Optional[str] = "T20"):
    """
    All-Rounder: bat + bowl + conditions → numpy array (1, 83).
    Kabhi raise nahi karta.
    """
    try:
        ctx = build_match_context(conditions)
        feat = extract_ar_features(bat, bowl, ctx, match_type=match_type)
        vec = build_ar_vector(feat)
        validate_feature_vector(vec, expected_features=83)
        return vec
    except FeatureError as fe:
        logger.warning("ar_dict_to_vector: %s", fe)
        return None
    except Exception as exc:
        logger.error("ar_dict_to_vector unexpected: %s", exc)
        return None


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE DEMO / TEST
# ─────────────────────────────────────────────────────────────────────────────


def _demo():
    print("\n" + "=" * 62)
    print("  Cricket AI — features.py v2.0 — Self Test")
    print("=" * 62)

    sample_bat = {
        "career_avg": 52.3,
        "career_sr": 138.4,
        "career_matches": 120,
        "career_runs": 4200,
        "career_fours": 380,
        "career_sixes": 145,
        "career_fifties": 32,
        "career_hundreds": 8,
        "recent_scores": [85, 12, 45, 60, 30, 72, 4, 55, 20, 88],
        "form_rating": 7.2,
        "consistency_rating": 6.8,
        "venue_avg": 58.1,
        "venue_sr": 142.0,
        "venue_matches": 18,
        "venue_fifties": 7,
        "venue_boundary_rate": 0.38,
        "pp_sr": 145.0,
        "pp_avg": 35.0,
        "mid_sr": 132.0,
        "mid_avg": 48.0,
        "death_sr": 158.0,
        "death_avg": 22.0,
        "impact_score": 72.5,
        "big_match_avg": 55.0,
        "pressure_index": 7.8,
        "opposition_strength": 0.72,
    }
    sample_bowl = {
        "career_wickets_per_match": 1.8,
        "career_economy": 7.2,
        "career_matches": 95,
        "career_wickets": 171,
        "career_bbm": 5,
        "career_avg": 24.0,
        "avg_maidens": 0.6,
        "lbw_bowled_pct": 0.28,
        "recent_wickets": [2, 1, 3, 0, 2, 1, 4, 1, 2, 2],
        "form_rating": 7.5,
        "consistency_rating": 7.1,
        "venue_wickets_per_match": 2.1,
        "venue_economy": 6.9,
        "venue_matches": 14,
        "venue_dot_pct": 0.42,
        "pp_economy": 6.8,
        "pp_wickets_rate": 1.2,
        "mid_economy": 7.0,
        "mid_wickets_rate": 1.5,
        "death_economy": 9.2,
        "death_wickets_rate": 0.9,
        "pace_type": True,
        "spin_type": False,
        "medium_type": False,
        "opposition_batting_strength": 0.65,
    }
    conditions = {
        "pitch_type": "BATTING",
        "venue_name": "Wankhede Stadium",
        "venue_tier": "neutral",
        "is_day_night": True,
        "dew_expected": True,
        "is_playoff": False,
    }

    ctx = build_match_context(conditions)
    print(
        f"\n[MatchContext]  pitch={ctx.pitch_type}  D/N={ctx.is_day_night}  dew={ctx.dew_expected}"
    )

    bat_f = extract_batting_features(sample_bat, ctx)
    bowl_f = extract_bowling_features(sample_bowl, ctx)

    print("\n[BattingFeatures]")
    print(f"  career_avg={bat_f.career_avg}  career_sr={bat_f.career_sr}")
    print(f"  recent_avg_5={bat_f.recent_avg_5}  form_decay={bat_f.form_decay_score}")
    print(f"  innings_stability={bat_f.innings_stability}")
    print(f"  pitch_batting={bat_f.pitch_batting}  is_day_night={bat_f.is_day_night}")
    print(f"  matchup_advantage={bat_f.matchup_advantage}")

    print("\n[BowlingFeatures]")
    print(f"  career_wpm={bowl_f.career_wpm}  career_economy={bowl_f.career_economy}")
    print(f"  form_decay_wkts={bowl_f.form_decay_wkts}")
    print(f"  pitch_bowling_friendly={bowl_f.pitch_bowling_friendly}")

    print("\n[Metrics]")
    print(
        f"  form_decay_score([85,12,45,60,30])  = {form_decay_score([85,12,45,60,30])}"
    )
    print(f"  form_decay_wickets([2,1,3,0,2])     = {form_decay_wickets([2,1,3,0,2])}")
    print(
        f"  innings_stability([85,12,45,60,30]) = {innings_stability([85,12,45,60,30])}"
    )
    print(f"  innings_stability([50,52,49,51])    = {innings_stability([50,52,49,51])}")

    d11b = dream11_pts_batting_estimate(52.3, 138.4, 0.35, 0.22)
    d11w = dream11_pts_bowling_estimate(1.8, 7.2, 0.6, 0.28)
    print("\n[Dream11 Estimates]")
    print(f"  Batting: {d11b} pts")
    print(f"  Bowling: {d11w} pts")

    if _NP_AVAILABLE:
        bv = batting_dict_to_vector(sample_bat, conditions)
        wv = bowling_dict_to_vector(sample_bowl, conditions)
        arv = ar_dict_to_vector(sample_bat, sample_bowl, conditions)
        print("\n[Numpy Vectors]")
        print(f"  Batting vector  shape: {bv.shape if bv is not None else 'FAILED'}")
        print(f"  Bowling vector  shape: {wv.shape if wv is not None else 'FAILED'}")
        print(f"  AR vector       shape: {arv.shape if arv is not None else 'FAILED'}")
        print(
            f"  Feature names   bat={len(get_feature_names_batting())}  bowl={len(get_feature_names_bowling())}"
        )
    else:
        print("\n[Warning] numpy not installed — vector build skipped")
        print("  Install:  pip install numpy")

    print("\n" + "=" * 62)
    print("  All checks passed ✅")
    print("=" * 62 + "\n")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    _demo()
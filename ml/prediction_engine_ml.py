"""
prediction_engine_ml.py — Cricket AI Prediction Engine v1.0
Cricket AI Project — ML Module

PURPOSE:
    model.py ke CricketModel ko use karke production-ready predictions deta hai.
    Sirf scores nahi — confidence, role breakdown, Dream11 team selection,
    aur human-readable explanation bhi provide karta hai.

COMPLETE FEATURE LIST:
  ✅ ml_score()          — Single player ka fantasy score (confidence + breakdown)
  ✅ score_squad()       — Poori squad rank karo ML scores se
  ✅ pick_dream11()      — Role constraints ke saath optimal XI select karo
  ✅ explain_pick()      — Kisi player ka score explain karo (top drivers)
  ✅ warm_models()       — Models ko background mein preload karo
  ✅ ScoreResult         — Typed result object (score, confidence, breakdown)
  ✅ PlayerRank          — Squad ranking entry (name, role, score, tier)
  ✅ Dream11Team         — Selected XI with captain/vc recommendations
  ✅ Graceful fallbacks  — XGBoost nahi? Rule-based heuristics chalte hain
  ✅ Full type hints throughout

INTEGRATES WITH:
    model.py        → CricketModel, load_models(), ModelNotTrainedError
    features.py     → Feature names for explanation
    stats.py        → bat/bowl dicts ka expected schema

STANDALONE USAGE:
    from prediction_engine_ml import ml_score, score_squad, pick_dream11, explain_pick

    # Single player score
    result = ml_score("Rohit Sharma", "BAT", bat_stats, bowl_stats, conditions)
    print(result.score, result.confidence, result.breakdown)

    # Full squad ranking
    ranks = score_squad(squad_list, conditions)

    # Dream11 XI selection
    team = pick_dream11(squad_list, conditions)

    # Explain why a player was scored this way
    lines = explain_pick("Virat Kohli", "BAT", bat_stats, bowl_stats, conditions)
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("prediction_engine_ml")

# ── model.py se import ────────────────────────────────────────────────────────
try:
    from model import (BAT_FEATURE_COUNT, BOWL_FEATURE_COUNT, CricketModel,
                       ModelNotTrainedError, ModelUnavailableError,
                       load_models, train_and_save)

    _MODEL_AVAILABLE = True
except ImportError:
    try:
        from ml.model import (BAT_FEATURE_COUNT, BOWL_FEATURE_COUNT,
                              CricketModel, ModelNotTrainedError,
                              ModelUnavailableError, load_models,
                              train_and_save)

        _MODEL_AVAILABLE = True
    except ImportError:
        _MODEL_AVAILABLE = False
        logger.warning("[engine] model.py not found — rule-based fallback active")

# ── features.py se import (explanation ke liye) ───────────────────────────────
try:
    from features import get_feature_names_batting, get_feature_names_bowling

    _FEATURES_AVAILABLE = True
except ImportError:
    try:
        from ml.features import (get_feature_names_batting,
                                 get_feature_names_bowling)

        _FEATURES_AVAILABLE = True
    except ImportError:
        _FEATURES_AVAILABLE = False


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

# Dream11 valid role strings
_VALID_ROLES = {"BAT", "WK", "BOWL", "AR"}

# Dream11 XI ke liye default role constraints
_DEFAULT_SLOTS = {
    "WK": (1, 2),  # (min, max)
    "BAT": (3, 5),
    "AR": (1, 3),
    "BOWL": (3, 5),
}
_TOTAL_PLAYERS = 11

# Score tiers (expected pts range ke basis pe)
_TIER_THRESHOLDS = [
    (90, "S"),  # Elite pick
    (70, "A"),  # Strong pick
    (50, "B"),  # Solid pick
    (35, "C"),  # Risky pick
    (0, "D"),  # Avoid
]

# Confidence calculation ke liye — innings count se calibrate hota hai
_MIN_MATCHES_HIGH_CONF = 30  # 30+ matches → high confidence
_MIN_MATCHES_MED_CONF = 10  # 10–29       → medium confidence

# Captain multiplier (2×) / VC multiplier (1.5×) ke liye score threshold
_CAPTAIN_MIN_SCORE = 60.0
_VC_MIN_SCORE = 45.0

# Rule-based fallback ke liye weights (jab model unavailable ho)
_FALLBACK_BAT_WEIGHTS = {
    "career_avg": 0.30,
    "career_sr": 0.15,
    "venue_avg": 0.20,
    "form_rating": 0.20,
    "consistency_rating": 0.10,
    "impact_score": 0.05,
}
_FALLBACK_BOWL_WEIGHTS = {
    "career_wickets_per_match": 0.35,
    "career_economy": 0.20,  # inverted
    "venue_wickets_per_match": 0.20,
    "form_rating": 0.15,
    "consistency_rating": 0.10,
}


# ─────────────────────────────────────────────────────────────────────────────
# TYPED RESULT OBJECTS
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class ScoreResult:
    """
    Ek player ke liye ML prediction ka poora result.

    Attributes:
        player_name:  Player ka naam
        role:         "BAT" | "WK" | "BOWL" | "AR"
        score:        Predicted Dream11 fantasy pts (0–200)
        confidence:   "HIGH" | "MEDIUM" | "LOW" (data quality ke basis pe)
        breakdown:    Role-wise sub-scores dict (e.g. {"batting": 72.5, "bowling": 38.0})
        tier:         "S" | "A" | "B" | "C" | "D" (score band)
        source:       "ML" | "FALLBACK" (kaunse engine ne score diya)
        latency_ms:   Prediction time in milliseconds
        notes:        Human-readable warnings ya flags
    """

    player_name: str
    role: str
    score: float
    confidence: str = "MEDIUM"
    breakdown: Dict[str, float] = field(default_factory=dict)
    tier: str = "C"
    source: str = "ML"
    latency_ms: float = 0.0
    notes: List[str] = field(default_factory=list)

    def __repr__(self) -> str:
        return (
            f"ScoreResult({self.player_name!r}, {self.role}, "
            f"score={self.score:.1f}, tier={self.tier}, conf={self.confidence})"
        )


@dataclass
class PlayerRank:
    """
    Squad ranking mein ek player ki entry.

    Attributes:
        rank:        Overall rank (1 = best)
        result:      Full ScoreResult
        is_captain:  Captain recommended karna chahiye?
        is_vc:       Vice-captain recommended karna chahiye?
    """

    rank: int
    result: ScoreResult
    is_captain: bool = False
    is_vc: bool = False

    @property
    def player_name(self) -> str:
        return self.result.player_name

    @property
    def score(self) -> float:
        return self.result.score

    @property
    def role(self) -> str:
        return self.result.role


@dataclass
class Dream11Team:
    """
    Final selected Dream11 XI.

    Attributes:
        players:      Selected 11 PlayerRank objects
        captain:      Captain PlayerRank
        vice_captain: Vice-captain PlayerRank
        total_score:  Sum of all predicted scores
        avg_score:    Average predicted score
        formation:    Role count dict (e.g. {"WK":1,"BAT":4,"AR":2,"BOWL":4})
        warnings:     Constraint violations ya data issues
    """

    players: List[PlayerRank]
    captain: PlayerRank
    vice_captain: PlayerRank
    total_score: float = 0.0
    avg_score: float = 0.0
    formation: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    def print_team(self) -> None:
        """Console pe nicely formatted team print karo."""
        print("\n" + "═" * 52)
        print("  🏏  DREAM11 AI TEAM SELECTION")
        print("═" * 52)
        for pr in sorted(self.players, key=lambda x: x.rank):
            c_tag = " [C]" if pr.is_captain else (" [VC]" if pr.is_vc else "")
            print(
                f"  {pr.rank:2}. [{pr.role:<4}] "
                f"{pr.player_name:<22} "
                f"{pr.score:5.1f} pts  "
                f"Tier-{pr.result.tier}{c_tag}"
            )
        print("─" * 52)
        form_str = "  ".join(f"{k}:{v}" for k, v in sorted(self.formation.items()))
        print(f"  Formation : {form_str}")
        print(f"  Avg Score : {self.avg_score:.1f} pts")
        if self.warnings:
            print("  ⚠️  Warnings:")
            for w in self.warnings:
                print(f"      • {w}")
        print("═" * 52 + "\n")


# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL HELPERS
# ─────────────────────────────────────────────────────────────────────────────


def _normalise_role(role: str) -> str:
    r = role.strip().upper()
    if r in _VALID_ROLES:
        return r
    # common aliases
    aliases = {
        "BATSMAN": "BAT",
        "WICKETKEEPER": "WK",
        "KEEPER": "WK",
        "BOWLER": "BOWL",
        "ALL-ROUNDER": "AR",
        "ALLROUNDER": "AR",
    }
    return aliases.get(r, "BAT")


def _get_tier(score: float) -> str:
    for threshold, tier in _TIER_THRESHOLDS:
        if score >= threshold:
            return tier
    return "D"


def _get_confidence(bat: Dict[str, Any], bowl: Dict[str, Any], role: str) -> str:
    """
    Data completeness aur match volume se confidence estimate karo.
    """
    role = _normalise_role(role)
    if role in ("BAT", "WK"):
        matches = bat.get("matches_played") or bat.get("career_matches", 0)
        has_venue = bool(bat.get("venue_avg") or bat.get("venue_matches"))
        has_form = bool(bat.get("recent_scores"))
    else:
        matches = bowl.get("matches_played") or bowl.get("career_matches", 0)
        has_venue = bool(
            bowl.get("venue_wickets_per_match") or bowl.get("venue_matches")
        )
        has_form = bool(bowl.get("recent_wickets"))

    if role == "AR":
        bat_matches = bat.get("matches_played", bat.get("career_matches", 0))
        bowl_matches = bowl.get("matches_played", bowl.get("career_matches", 0))
        matches = min(bat_matches, bowl_matches)

    if matches >= _MIN_MATCHES_HIGH_CONF and has_venue and has_form:
        return "HIGH"
    elif matches >= _MIN_MATCHES_MED_CONF:
        return "MEDIUM"
    else:
        return "LOW"


def _clamp(v: float, lo: float = 0.0, hi: float = 200.0) -> float:
    return max(lo, min(hi, v))


# ─────────────────────────────────────────────────────────────────────────────
# RULE-BASED FALLBACK (jab model.py unavailable ho)
# ─────────────────────────────────────────────────────────────────────────────


def _fallback_bat_score(bat: Dict[str, Any], conditions: Any) -> float:
    """
    Weighted heuristic batting score jab XGBoost load nahi ho.
    Realistic 0–200 range mein return karta hai.
    """
    avg = bat.get("career_avg", 25.0)
    sr = bat.get("career_sr", 115.0)
    v_avg = bat.get("venue_avg", avg)
    form = bat.get("form_rating", 5.0)  # 0–10
    cons = bat.get("consistency_rating", 5.0)  # 0–10
    imp = bat.get("impact_score", 50.0)  # 0–100

    # Recent form bonus
    recent = bat.get("recent_scores", [])
    ra5 = sum(recent[:5]) / max(len(recent[:5]), 1) if recent else avg

    # Weighted composite
    base = (
        avg * 0.25
        + v_avg * 0.20
        + ra5 * 0.25
        + form * 4.0 * 0.15  # normalise 0-10 → 0-40
        + cons * 3.0 * 0.10
        + imp * 0.3 * 0.05
    )

    # SR bonus/penalty (T20 specific)
    sr_adj = 0.0
    if sr >= 160:
        sr_adj = 8.0
    elif sr >= 140:
        sr_adj = 4.0
    elif sr < 80:
        sr_adj = -8.0
    elif sr < 100:
        sr_adj = -4.0

    # Pitch type adjustment
    pt = ""
    if hasattr(conditions, "pitch_type"):
        pt = conditions.pitch_type
    elif isinstance(conditions, dict):
        pt = str(conditions.get("pitch_type", "")).upper()

    pt_adj = 6.0 if "BATTING" in pt else (-4.0 if "BOWLING" in pt else 0.0)

    return _clamp(base + sr_adj + pt_adj + 4.0)


def _fallback_bowl_score(bowl: Dict[str, Any], conditions: Any) -> float:
    """
    Weighted heuristic bowling score jab XGBoost load nahi ho.
    """
    wpm = bowl.get("career_wickets_per_match", 1.0)
    eco = bowl.get("career_economy", 8.0)
    v_wpm = bowl.get("venue_wickets_per_match", wpm)
    form = bowl.get("form_rating", 5.0)
    cons = bowl.get("consistency_rating", 5.0)
    mdn = bowl.get("avg_maidens", 0.5)

    recent_w = bowl.get("recent_wickets", [])
    rw5 = sum(recent_w[:5]) / max(len(recent_w[:5]), 1) if recent_w else wpm

    # Base: wickets drive bowling score
    base = (
        wpm * 20.0 * 0.30
        + v_wpm * 20.0 * 0.20
        + rw5 * 20.0 * 0.25
        + form * 3.0 * 0.15
        + cons * 2.5 * 0.10
    )
    base += mdn * 3.0

    # Economy adjustment
    eco_adj = 0.0
    if eco < 6:
        eco_adj = 8.0
    elif eco < 7:
        eco_adj = 4.0
    elif eco > 10:
        eco_adj = -8.0
    elif eco > 9:
        eco_adj = -4.0

    pt = ""
    if hasattr(conditions, "pitch_type"):
        pt = conditions.pitch_type
    elif isinstance(conditions, dict):
        pt = str(conditions.get("pitch_type", "")).upper()

    pt_adj = 6.0 if "BOWLING" in pt else (-4.0 if "BATTING" in pt else 0.0)

    # Dew factor: bowlers ko nuksaan (batting side ko faida)
    dew = False
    if hasattr(conditions, "dew_expected"):
        dew = conditions.dew_expected
    elif isinstance(conditions, dict):
        dew = bool(conditions.get("dew_expected", False))

    dew_adj = -5.0 if dew else 0.0

    return _clamp(base + eco_adj + pt_adj + dew_adj + 4.0)


def _fallback_score(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: Any,
) -> Tuple[float, Dict[str, float]]:
    """
    Rule-based fallback jab model unavailable ho.
    Returns (score, breakdown_dict).
    """
    role = _normalise_role(role)

    if role in ("BAT", "WK"):
        s = _fallback_bat_score(bat, conditions)
        return s, {"batting": s}

    elif role == "BOWL":
        s = _fallback_bowl_score(bowl, conditions)
        return s, {"bowling": s}

    elif role == "AR":
        bs = _fallback_bat_score(bat, conditions)
        ws = _fallback_bowl_score(bowl, conditions)
        s = _clamp(bs * 0.55 + ws * 0.45)
        return s, {"batting": round(bs, 2), "bowling": round(ws, 2)}

    else:
        s = _fallback_bat_score(bat, conditions)
        return s, {"batting": s}


# ─────────────────────────────────────────────────────────────────────────────
# MODEL WARM-UP
# ─────────────────────────────────────────────────────────────────────────────

_warmed: bool = False


def warm_models(auto_train: bool = False) -> bool:
    """
    Models ko preload karo (first request se pehle call karo).

    Args:
        auto_train: Saved models nahi mile toh automatically train karo?
                    Production mein False rakho; dev mein True.

    Returns:
        True agar models ready hain, False otherwise.
    """
    global _warmed
    if _warmed:
        return True
    if not _MODEL_AVAILABLE:
        logger.warning("[engine] model.py unavailable — fallback mode")
        return False

    t0 = time.monotonic()
    model = load_models()

    if not model.is_ready:
        if auto_train:
            logger.info("[engine] No saved models — auto-training...")
            try:
                train_and_save(n_samples=3000, verbose=False)
                model = load_models()
            except Exception as e:
                logger.error("[engine] Auto-train failed: %s", e)
                return False
        else:
            logger.warning(
                "[engine] Models not loaded — run: python3 ml/model.py --train"
            )
            return False

    elapsed = (time.monotonic() - t0) * 1000
    logger.info("[engine] Models warmed in %.1f ms", elapsed)
    _warmed = True
    return True


# ─────────────────────────────────────────────────────────────────────────────
# CORE: ml_score()
# ─────────────────────────────────────────────────────────────────────────────


def ml_score(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: Any,
    *,
    force_fallback: bool = False,
) -> ScoreResult:
    """
    Ek player ka expected Dream11 fantasy score predict karo.

    Agar ML model available aur loaded hai toh XGBoost use karta hai.
    Warna rule-based heuristic fallback karta hai — kabhie crash nahi karta.

    Args:
        player_name:    Display name (logging + result mein use hota hai)
        role:           "BAT" | "WK" | "BOWL" | "AR"
        bat:            Batting stats dict (career_avg, career_sr, recent_scores, etc.)
        bowl:           Bowling stats dict (career_wickets_per_match, career_economy, etc.)
        conditions:     MatchConditions object ya dict:
                            {"pitch_type": "BATTING", "is_day_night": True,
                             "dew_expected": False, "is_playoff": False, "venue_name": "..."}
        force_fallback: True karo to deliberately ML bypass karo (testing ke liye)

    Returns:
        ScoreResult with score, confidence, breakdown, tier, source, latency_ms, notes
    """
    t0 = time.monotonic()
    role = _normalise_role(role)
    notes: List[str] = []

    # ── ML path ───────────────────────────────────────────────────────────────
    score = 0.0
    breakdown: Dict[str, float] = {}
    source = "ML"
    used_ml = False

    if _MODEL_AVAILABLE and not force_fallback:
        try:
            model = load_models()
            if model.is_ready:
                if role in ("BAT", "WK"):
                    score = model.predict_batting(bat, conditions)
                    breakdown = {"batting": score}

                elif role == "BOWL":
                    score = model.predict_bowling(bowl, conditions)
                    breakdown = {"bowling": score}

                elif role == "AR":
                    bs = model.predict_batting(bat, conditions)
                    ws = model.predict_bowling(bowl, conditions)
                    score = _clamp(bs * 0.55 + ws * 0.45)
                    breakdown = {
                        "batting": round(bs, 2),
                        "bowling": round(ws, 2),
                        "combined": round(score, 2),
                    }

                used_ml = True
            else:
                notes.append("ML models not loaded — fallback used")
        except Exception as e:
            logger.warning("[engine] ml_score ML error for %s: %s", player_name, e)
            notes.append(f"ML error: {e!s:.60} — fallback used")

    # ── Fallback path ─────────────────────────────────────────────────────────
    if not used_ml:
        score, breakdown = _fallback_score(player_name, role, bat, bowl, conditions)
        source = "FALLBACK"

    score = round(_clamp(score), 2)

    # ── Confidence ────────────────────────────────────────────────────────────
    confidence = _get_confidence(bat, bowl, role)
    if source == "FALLBACK" and confidence == "HIGH":
        confidence = "MEDIUM"  # fallback mein thoda uncertainty add karo

    # ── Low data warnings ─────────────────────────────────────────────────────
    matches = (bat if role in ("BAT", "WK") else bowl).get(
        "matches_played",
        (bat if role in ("BAT", "WK") else bowl).get("career_matches", 0),
    )
    if matches < 5:
        notes.append("⚠️ Very few matches — prediction highly uncertain")
    if not bat.get("venue_avg") and not bowl.get("venue_wickets_per_match"):
        notes.append("ℹ️ No venue-specific data — generic prediction")
    if score < 10.0:
        notes.append("⚠️ Very low predicted score — reconsider selection")

    latency = round((time.monotonic() - t0) * 1000, 2)
    logger.debug(
        "[engine] %s (%s): %.1f pts [%s/%s] in %.1f ms",
        player_name,
        role,
        score,
        source,
        confidence,
        latency,
    )

    return ScoreResult(
        player_name=player_name,
        role=role,
        score=score,
        confidence=confidence,
        breakdown=breakdown,
        tier=_get_tier(score),
        source=source,
        latency_ms=latency,
        notes=notes,
    )


# ─────────────────────────────────────────────────────────────────────────────
# SQUAD SCORING: score_squad()
# ─────────────────────────────────────────────────────────────────────────────


def score_squad(
    squad: List[Dict[str, Any]],
    conditions: Any,
    *,
    top_n: Optional[int] = None,
) -> List[PlayerRank]:
    """
    Poori squad ke players ko score karo aur rank karo.

    Args:
        squad:      List of player dicts. Har dict mein hona chahiye:
                    {
                        "name":       str,
                        "role":       "BAT" | "WK" | "BOWL" | "AR",
                        "bat_stats":  dict,   # career_avg, career_sr, etc.
                        "bowl_stats": dict,   # career_wickets_per_match, etc.
                    }
        conditions: MatchConditions object ya dict
        top_n:      Sirf top N return karo (None → sab return karo)

    Returns:
        List[PlayerRank] sorted by predicted score (highest first)

    Example:
        squad = [
            {"name": "Rohit Sharma",   "role": "BAT",  "bat_stats": {...}, "bowl_stats": {}},
            {"name": "Jasprit Bumrah", "role": "BOWL", "bat_stats": {}, "bowl_stats": {...}},
        ]
        ranked = score_squad(squad, conditions, top_n=11)
    """
    if not squad:
        logger.warning("[engine] score_squad: empty squad")
        return []

    scored: List[ScoreResult] = []
    for player in squad:
        name = player.get("name", "Unknown")
        role = player.get("role", "BAT")
        bat = player.get("bat_stats", {})
        bowl = player.get("bowl_stats", {})
        result = ml_score(name, role, bat, bowl, conditions)
        scored.append(result)

    # Score ke basis pe sort (descending)
    scored.sort(key=lambda r: r.score, reverse=True)

    # Captain / VC: highest scoring eligible players
    cap_result = None
    vc_result = None
    for r in scored:
        if r.score >= _CAPTAIN_MIN_SCORE and cap_result is None:
            cap_result = r
        elif r.score >= _VC_MIN_SCORE and vc_result is None and r is not cap_result:
            vc_result = r
        if cap_result and vc_result:
            break

    ranked: List[PlayerRank] = []
    for i, r in enumerate(scored, start=1):
        pr = PlayerRank(
            rank=i,
            result=r,
            is_captain=r is cap_result,
            is_vc=r is vc_result,
        )
        ranked.append(pr)

    return ranked[:top_n] if top_n else ranked


# ─────────────────────────────────────────────────────────────────────────────
# DREAM11 XI SELECTION: pick_dream11()
# ─────────────────────────────────────────────────────────────────────────────


def pick_dream11(
    squad: List[Dict[str, Any]],
    conditions: Any,
    *,
    slots: Optional[Dict[str, Tuple[int, int]]] = None,
    credits: Optional[Dict[str, float]] = None,
    max_credits: float = 100.0,
) -> Dream11Team:
    """
    ML scores ke basis pe optimal Dream11 XI select karo.

    Role constraints satisfy karte hue highest-scoring 11 players choose karta hai.
    Optional credit budget constraints bhi support karta hai.

    Args:
        squad:       score_squad() jaisa squad list
        conditions:  MatchConditions object ya dict
        slots:       Role constraints dict, e.g.:
                     {"WK": (1,2), "BAT": (3,5), "AR": (1,3), "BOWL": (3,5)}
                     Default: Dream11 standard constraints
        credits:     Player credits dict {"Rohit Sharma": 10.5, ...}
                     None → credit constraint ignore hoga
        max_credits: Total credits budget (default 100.0)

    Returns:
        Dream11Team with selected XI, captain, vc, formation, total_score

    Raises:
        ValueError: Squad itna chhota hai ki 11 nahi ban sakte
    """
    if len(squad) < _TOTAL_PLAYERS:
        raise ValueError(
            f"Squad mein sirf {len(squad)} players — "
            f"minimum {_TOTAL_PLAYERS} chahiye"
        )

    constraints = slots or _DEFAULT_SLOTS
    warnings: List[str] = []

    # Saare players score karo
    all_ranked = score_squad(squad, conditions)

    # ── Greedy selection with role constraints ────────────────────────────────
    # Role → (current_count, min_required, max_allowed)
    role_state: Dict[str, Dict[str, int]] = {
        role: {"count": 0, "min": mn, "max": mx}
        for role, (mn, mx) in constraints.items()
    }

    selected: List[PlayerRank] = []
    remaining: List[PlayerRank] = list(all_ranked)
    total_credits = 0.0

    # Pass 1: min-fill karo (greedy by score within each role)
    for role, state in role_state.items():
        needed = state["min"]
        candidates = [p for p in remaining if p.role == role]
        if len(candidates) < needed:
            warnings.append(
                f"⚠️ {role} ke liye sirf {len(candidates)} players — "
                f"min {needed} chahiye"
            )
            needed = len(candidates)

        # Best scoring candidates select karo
        picks = sorted(candidates, key=lambda p: p.score, reverse=True)[:needed]
        for p in picks:
            # Credit check
            if credits:
                pc = credits.get(p.player_name, 8.0)
                if total_credits + pc > max_credits:
                    continue
                total_credits += pc
            selected.append(p)
            remaining.remove(p)
            role_state[role]["count"] += 1

    # Pass 2: remaining slots fill karo (any role, best score, within max)
    spots_left = _TOTAL_PLAYERS - len(selected)
    for candidate in remaining:
        if spots_left <= 0:
            break
        role = candidate.role
        state = role_state.get(role, {"count": 0, "max": 999})
        if state["count"] >= state.get("max", 999):
            continue
        if credits:
            pc = credits.get(candidate.player_name, 8.0)
            if total_credits + pc > max_credits:
                warnings.append(
                    f"💳 {candidate.player_name} credit limit ke bahar ({pc:.1f}) — skipped"
                )
                continue
            total_credits += pc
        selected.append(candidate)
        if role in role_state:
            role_state[role]["count"] += 1
        spots_left -= 1

    # ── Validate constraint satisfaction ─────────────────────────────────────
    for role, state in role_state.items():
        if state["count"] < state["min"]:
            warnings.append(
                f"⚠️ {role}: {state['count']}/{state['min']} minimum satisfied nahi hua"
            )
        if state["count"] > state["max"]:
            warnings.append(
                f"⚠️ {role}: {state['count']} selected > max {state['max']}"
            )

    if len(selected) < _TOTAL_PLAYERS:
        warnings.append(
            f"⚠️ Sirf {len(selected)} players select ho sake ({_TOTAL_PLAYERS} chahiye)"
        )

    # Re-rank selected players
    selected.sort(key=lambda p: p.score, reverse=True)
    for i, p in enumerate(selected, start=1):
        p.rank = i

    # ── Captain / VC assignment ───────────────────────────────────────────────
    # Reset sabke flags
    for p in selected:
        p.is_captain = False
        p.is_vc = False

    cap_pr = selected[0] if selected else None
    vc_pr = selected[1] if len(selected) > 1 else None

    if cap_pr:
        cap_pr.is_captain = True
        if cap_pr.score < _CAPTAIN_MIN_SCORE:
            warnings.append(
                f"ℹ️ Captain {cap_pr.player_name} ka score low ({cap_pr.score:.1f}) — "
                "match conditions verify karo"
            )
    if vc_pr:
        vc_pr.is_vc = True

    # ── Formation ─────────────────────────────────────────────────────────────
    formation: Dict[str, int] = {}
    for p in selected:
        formation[p.role] = formation.get(p.role, 0) + 1

    total_score = sum(p.score for p in selected)
    avg_score = total_score / max(len(selected), 1)

    return Dream11Team(
        players=selected,
        captain=cap_pr,
        vice_captain=vc_pr,
        total_score=round(total_score, 2),
        avg_score=round(avg_score, 2),
        formation=formation,
        warnings=warnings,
    )


# ─────────────────────────────────────────────────────────────────────────────
# EXPLANATION: explain_pick()
# ─────────────────────────────────────────────────────────────────────────────


def explain_pick(
    player_name: str,
    role: str,
    bat: Dict[str, Any],
    bowl: Dict[str, Any],
    conditions: Any,
    *,
    top_n: int = 8,
) -> List[str]:
    """
    Kisi player ke predicted score ke peeche ke main drivers explain karo.

    ML feature importance + actual player stats combine karke human-readable
    bullets generate karta hai.

    Args:
        player_name:  Player ka naam
        role:         "BAT" | "WK" | "BOWL" | "AR"
        bat, bowl:    Stats dicts
        conditions:   Match conditions
        top_n:        Kitne top driver bullets dikhane hain

    Returns:
        List[str] of human-readable explanation bullets (print karo ya UI mein show karo)

    Example output:
        ["✅ Career average 48.5 — elite batter",
         "✅ Venue average 54.0 — performs well here",
         "✅ Recent form: 72, 15, 88, 40, 55 (avg 54.0)",
         "⚠️ Strike rate 118 — slightly below T20 ideal",
         "✅ Batting pitch — big advantage for batters"]
    """
    role = _normalise_role(role)
    lines: List[str] = [f"📊 {player_name} ({role}) — Score Breakdown:"]

    result = ml_score(player_name, role, bat, bowl, conditions)
    lines.append(f"   Predicted Score : {result.score:.1f} pts  [Tier-{result.tier}]")
    lines.append(
        f"   Source          : {result.source}  |  Confidence: {result.confidence}"
    )
    lines.append("")

    # ── Feature importance from model ─────────────────────────────────────────
    feat_imp: List[Tuple[str, float]] = []
    if _MODEL_AVAILABLE:
        try:
            model = load_models()
            if model.is_ready:
                is_bat = role in ("BAT", "WK", "AR")
                mtype = "batting" if is_bat else "bowling"
                feat_imp = model.feature_importance(mtype, top_n=top_n)
        except Exception:
            pass

    # ── Narrative explanation ─────────────────────────────────────────────────
    def _fmt(val: Any, suffix: str = "") -> str:
        if isinstance(val, float):
            return f"{val:.1f}{suffix}"
        return str(val) + suffix

    lines.append("   Key Drivers:")

    # Batting explanation
    if role in ("BAT", "WK", "AR"):
        avg = bat.get("career_avg", 0)
        sr = bat.get("career_sr", 0)
        v_avg = bat.get("venue_avg", 0)
        form = bat.get("form_rating", 0)
        recent = bat.get("recent_scores", [])
        ra5 = sum(recent[:5]) / max(len(recent[:5]), 1) if recent else 0
        r_str = ", ".join(str(x) for x in recent[:5]) if recent else "N/A"

        lines.append(
            f"   {'✅' if avg >= 35 else '⚠️'} "
            f"Career Avg: {_fmt(avg)} "
            f"({'elite' if avg >= 50 else 'good' if avg >= 35 else 'average' if avg >= 20 else 'weak'})"
        )
        lines.append(
            f"   {'✅' if sr >= 130 else '⚠️'} "
            f"Strike Rate: {_fmt(sr)} "
            f"({'explosive' if sr >= 160 else 'good' if sr >= 130 else 'moderate' if sr >= 100 else 'slow'})"
        )
        if v_avg:
            lines.append(
                f"   {'✅' if v_avg >= avg else '⚠️'} "
                f"Venue Avg: {_fmt(v_avg)} "
                f"({'↑ better than career' if v_avg > avg * 1.1 else '↓ worse than career' if v_avg < avg * 0.9 else '≈ similar to career'})"
            )
        if recent:
            lines.append(
                f"   {'✅' if ra5 >= 35 else '⚠️'} "
                f"Recent Form (last 5): [{r_str}]  avg {_fmt(ra5)}"
            )
        if form:
            lines.append(f"   ℹ️ Form Rating: {_fmt(form)}/10")

    # Bowling explanation
    if role in ("BOWL", "AR"):
        wpm = bowl.get("career_wickets_per_match", 0)
        eco = bowl.get("career_economy", 0)
        v_wpm = bowl.get("venue_wickets_per_match", 0)
        mdn = bowl.get("avg_maidens", 0)
        recent_w = bowl.get("recent_wickets", [])
        rw5 = sum(recent_w[:5]) / max(len(recent_w[:5]), 1) if recent_w else 0
        rw_str = ", ".join(str(x) for x in recent_w[:5]) if recent_w else "N/A"

        lines.append(
            f"   {'✅' if wpm >= 2 else '⚠️'} "
            f"Wickets/Match: {_fmt(wpm)} "
            f"({'elite' if wpm >= 3 else 'good' if wpm >= 2 else 'average' if wpm >= 1 else 'weak'})"
        )
        lines.append(
            f"   {'✅' if eco < 7 else '⚠️'} "
            f"Economy: {_fmt(eco)} "
            f"({'excellent' if eco < 6 else 'good' if eco < 7 else 'moderate' if eco < 8.5 else 'expensive'})"
        )
        if v_wpm:
            lines.append(
                f"   {'✅' if v_wpm >= wpm else '⚠️'} "
                f"Venue W/Match: {_fmt(v_wpm)} "
                f"({'↑ better here' if v_wpm > wpm * 1.1 else '↓ worse here' if v_wpm < wpm * 0.9 else '≈ typical'})"
            )
        if recent_w:
            lines.append(
                f"   {'✅' if rw5 >= 2 else '⚠️'} "
                f"Recent Wickets (last 5): [{rw_str}]  avg {_fmt(rw5)}/match"
            )
        if mdn:
            lines.append(f"   ℹ️ Avg Maidens: {_fmt(mdn)}/match")

    # Conditions explanation
    lines.append("")
    lines.append("   Match Conditions:")
    pt = getattr(conditions, "pitch_type", None) or (
        conditions.get("pitch_type") if isinstance(conditions, dict) else "BALANCED"
    )
    dn = getattr(conditions, "is_day_night", None) or (
        conditions.get("is_day_night", False) if isinstance(conditions, dict) else False
    )
    dew = getattr(conditions, "dew_expected", None) or (
        conditions.get("dew_expected", False) if isinstance(conditions, dict) else False
    )
    po = getattr(conditions, "is_playoff", None) or (
        conditions.get("is_playoff", False) if isinstance(conditions, dict) else False
    )
    vn = getattr(conditions, "venue_name", None) or (
        conditions.get("venue_name", "") if isinstance(conditions, dict) else ""
    )

    if vn:
        lines.append(f"   📍 Venue: {vn}")
    if pt:
        bat_friendly = "BATTING" in str(pt).upper()
        bowl_friendly = "BOWLING" in str(pt).upper() or "SPIN" in str(pt).upper()
        emoji = "🏏" if bat_friendly else ("🎳" if bowl_friendly else "⚖️")
        lines.append(f"   {emoji} Pitch: {pt}")
        if role in ("BAT", "WK") and bat_friendly:
            lines.append("      → Batting pitch — batter ke liye advantage")
        elif role in ("BOWL", "AR") and bowl_friendly:
            lines.append("      → Bowling/Spin pitch — bowler ke liye advantage")

    if dn:
        lines.append("   🌙 Day-Night match")
    if dew:
        dew_emoji = "⚠️" if role in ("BOWL", "AR") else "✅"
        lines.append(
            f"   {dew_emoji} Dew expected — {'bowling mushkil' if role == 'BOWL' else 'batting easy'}"
        )
    if po:
        lines.append("   🏆 Playoff match — pressure performance important")

    # ML feature importance (agar available ho)
    if feat_imp:
        lines.append("")
        lines.append(f"   Top {min(top_n, len(feat_imp))} ML Feature Importances:")
        for fname, fimp in feat_imp[:top_n]:
            bar = "▓" * max(1, int(fimp * 150))
            lines.append(f"     {fname:<30} {fimp:.4f}  {bar}")

    # Notes / warnings
    if result.notes:
        lines.append("")
        lines.append("   ⚠️ Notes:")
        for note in result.notes:
            lines.append(f"     {note}")

    return lines


# ─────────────────────────────────────────────────────────────────────────────
# QUICK DEMO (standalone)
# ─────────────────────────────────────────────────────────────────────────────


def _run_demo() -> None:
    """
    Poora engine demo karo — training nahi chahiye (fallback use karega
    agar models nahi hain).
    """
    print("\n" + "═" * 60)
    print("  Cricket AI — prediction_engine_ml.py v1.0  DEMO")
    print("═" * 60)

    # ── Shared test data ──────────────────────────────────────────────────────
    conditions = {
        "pitch_type": "BATTING",
        "venue_name": "Wankhede Stadium",
        "is_day_night": True,
        "dew_expected": True,
        "is_playoff": False,
    }

    rohit_bat = {
        "career_avg": 48.5,
        "career_sr": 142.0,
        "career_matches": 130,
        "career_runs": 4100,
        "career_fours": 350,
        "career_sixes": 155,
        "career_fifties": 28,
        "career_hundreds": 7,
        "recent_scores": [72, 15, 88, 40, 55],
        "form_rating": 7.8,
        "consistency_rating": 7.0,
        "venue_avg": 54.0,
        "venue_sr": 145.0,
        "venue_matches": 22,
        "venue_fifties": 8,
        "pp_sr": 148.0,
        "pp_avg": 38.0,
        "death_sr": 168.0,
        "death_avg": 25.0,
        "impact_score": 78.0,
        "matches_played": 130,
    }
    bumrah_bowl = {
        "career_wickets_per_match": 2.4,
        "career_economy": 6.2,
        "career_matches": 120,
        "career_wickets": 288,
        "career_bbm": 6,
        "career_avg": 19.0,
        "avg_maidens": 0.9,
        "lbw_bowled_pct": 0.38,
        "recent_wickets": [3, 2, 4, 1, 3],
        "form_rating": 9.1,
        "consistency_rating": 8.8,
        "venue_wickets_per_match": 2.8,
        "venue_economy": 5.9,
        "venue_matches": 18,
        "venue_dot_pct": 0.52,
        "pp_economy": 6.1,
        "pp_wickets_rate": 1.5,
        "death_economy": 7.8,
        "death_wickets_rate": 2.1,
        "pace_type": True,
        "matches_played": 120,
    }
    hardik_bat = {
        "career_avg": 28.0,
        "career_sr": 138.0,
        "career_matches": 100,
        "recent_scores": [45, 0, 32, 65, 18],
        "form_rating": 6.5,
        "consistency_rating": 5.8,
        "venue_avg": 30.0,
        "impact_score": 65.0,
        "matches_played": 100,
    }
    hardik_bowl = {
        "career_wickets_per_match": 1.8,
        "career_economy": 8.2,
        "career_matches": 100,
        "avg_maidens": 0.3,
        "recent_wickets": [2, 0, 1, 2, 1],
        "form_rating": 6.5,
        "venue_wickets_per_match": 1.6,
        "matches_played": 100,
    }

    # ── 1. Single player scores ───────────────────────────────────────────────
    print("\n  [1] Single Player Predictions:")
    for name, role, bat, bowl in [
        ("Rohit Sharma", "BAT", rohit_bat, {}),
        ("Jasprit Bumrah", "BOWL", {}, bumrah_bowl),
        ("Hardik Pandya", "AR", hardik_bat, hardik_bowl),
    ]:
        r = ml_score(name, role, bat, bowl, conditions)
        print(
            f"     {name:<22} [{role}]  "
            f"{r.score:5.1f} pts  "
            f"Tier-{r.tier}  "
            f"Conf:{r.confidence:<7}  "
            f"[{r.source}]"
        )

    # ── 2. Squad scoring ──────────────────────────────────────────────────────
    print("\n  [2] Squad Ranking (top 6):")
    squad = [
        {
            "name": "Rohit Sharma",
            "role": "BAT",
            "bat_stats": rohit_bat,
            "bowl_stats": {},
        },
        {
            "name": "Jasprit Bumrah",
            "role": "BOWL",
            "bat_stats": {},
            "bowl_stats": bumrah_bowl,
        },
        {
            "name": "Hardik Pandya",
            "role": "AR",
            "bat_stats": hardik_bat,
            "bowl_stats": hardik_bowl,
        },
        {
            "name": "Virat Kohli",
            "role": "BAT",
            "bat_stats": {
                **rohit_bat,
                "career_avg": 52.0,
                "career_sr": 131.0,
                "impact_score": 82.0,
            },
            "bowl_stats": {},
        },
        {
            "name": "MS Dhoni",
            "role": "WK",
            "bat_stats": {**rohit_bat, "career_avg": 42.0, "career_sr": 148.0},
            "bowl_stats": {},
        },
        {
            "name": "Ravindra Jadeja",
            "role": "AR",
            "bat_stats": {**hardik_bat, "career_avg": 25.0},
            "bowl_stats": {**hardik_bowl, "career_economy": 7.1},
        },
        {
            "name": "KL Rahul",
            "role": "WK",
            "bat_stats": {**rohit_bat, "career_avg": 44.0, "career_sr": 136.0},
            "bowl_stats": {},
        },
        {
            "name": "Mohammed Shami",
            "role": "BOWL",
            "bat_stats": {},
            "bowl_stats": {
                **bumrah_bowl,
                "career_wickets_per_match": 2.0,
                "career_economy": 7.1,
            },
        },
        {
            "name": "Suryakumar Yadav",
            "role": "BAT",
            "bat_stats": {
                **rohit_bat,
                "career_avg": 46.0,
                "career_sr": 175.0,
                "impact_score": 85.0,
            },
            "bowl_stats": {},
        },
        {
            "name": "Yuzvendra Chahal",
            "role": "BOWL",
            "bat_stats": {},
            "bowl_stats": {
                **bumrah_bowl,
                "career_wickets_per_match": 2.2,
                "career_economy": 7.4,
                "pace_type": False,
            },
        },
        {
            "name": "Shreyas Iyer",
            "role": "BAT",
            "bat_stats": {**rohit_bat, "career_avg": 38.0, "career_sr": 130.0},
            "bowl_stats": {},
        },
    ]

    ranked = score_squad(squad, conditions, top_n=6)
    for pr in ranked:
        c_tag = " [C]" if pr.is_captain else (" [VC]" if pr.is_vc else "")
        print(
            f"     {pr.rank:2}. {pr.player_name:<22} [{pr.role:<4}]  "
            f"{pr.score:5.1f} pts  Tier-{pr.result.tier}{c_tag}"
        )

    # ── 3. Dream11 team ───────────────────────────────────────────────────────
    print("\n  [3] Dream11 XI Selection:")
    team = pick_dream11(squad, conditions)
    team.print_team()

    # ── 4. Explain a pick ─────────────────────────────────────────────────────
    print("  [4] explain_pick() — Rohit Sharma:")
    lines = explain_pick("Rohit Sharma", "BAT", rohit_bat, {}, conditions)
    for line in lines:
        print(f"  {line}")

    print("\n" + "═" * 60 + "\n")


if __name__ == "__main__":
    import logging as _logging

    _logging.basicConfig(level=logging.WARNING)

    warm_models(auto_train=False)
    _run_demo()

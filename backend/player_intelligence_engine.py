"""
player_intelligence_engine.py — Player Intelligence Engine v2.0 (ADVANCED)
Cricket AI Project — CENTRAL INTELLIGENCE LAYER

IS FILE KA KAAM:
  Ye project ka "brain" hai. Har player ka final score nikalne ke liye ye
  file neeche wali pipeline chalati hai — har stage ek existing module
  (stats.py, ai_features.py, historical_analysis.py, pitch_engine.py,
  fantasy_team.py, advanced_fantasy.py) ka kaam reuse karti hai:

    Player
      -> Recent Form              (stats.batting_recent_form / bowling_recent_form)
      -> Career Form + Trajectory (stats.batting_career/bowling_career + batting_by_season trend)
      -> Venue Form                (stats.batting_at_venue / bowling_at_venue)
      -> Opposition Form           (stats.batsman_vs_bowler — vs likely opp. XI)
      -> Pitch Suitability         (pitch_engine.pitch_ai_verdict + pace_vs_spin_analysis)
      -> Weather Suitability       (ai_features.feature_weather_analysis / dew_factor_estimate)
      -> Toss & Match Context      (pitch_engine.toss_impact_full — optional)
      -> Role                      (fantasy_team.auto_detect_role)
      -> Batting Position          (stats.batting_by_phase + pitch_engine.batting_position_advantage)
      -> Bowling Phase             (stats.bowling_by_phase)
      -> Matchup                   (opposition-form ka refined/amplified version)
      -> Consistency + Ceiling/Floor (advanced_fantasy.MonteCarloSimulator — real Monte-Carlo)
      -> Availability Override     (fantasy_team.get_player_status — injury/out hard-cap)
      -> Expected Opportunity      (ai_features.feature_playing_xi_prediction)
      -> Fantasy Projection        (historical_analysis fantasy-estimate helpers + MC mean)
      -> FINAL PLAYER SCORE        (sab additive stages ka weighted combine x multipliers)
      -> Narrative                 (poora human-readable paragraph explanation)

  V2 mein ADVANCED additions (v1 se zyada):
    - Real Monte-Carlo simulation (10,000 runs) har player ke liye — sirf
      heuristic consistency nahi, balki asli p10/p50/p90, bust%/boom% distribution.
    - Career trajectory detection (rising/stable/declining) season-by-season
      data se — "is player ka career upar ja raha hai ya neeche".
    - Pace vs Spin venue-character factor pitch suitability ko aur refine karta hai.
    - Toss & match-context multiplier (agar toss_winner/toss_decision diya jaye).
    - Injury/availability HARD OVERRIDE — chahe baaki sab stages kitne bhi
      acche ho, agar player injured/not-playing hai to final score cap ho jata hai.
    - In-memory TTL cache — same player/match ke liye baar-baar heavy DB calls
      nahi karta (default 10 min).
    - analyze_match() — pura match orchestrate karta hai: dono squads rank
      karta hai, cross-team differentials nikalta hai, aur ek combined
      captain/vice-captain recommendation deta hai (poori pipeline ke final
      scores par based — sirf ek engine, sab AI features isi se draw karte hain).
    - generate_narrative() — sirf one-line summary nahi, ek poora
      paragraph-style human-readable explanation, sabhi 15 stages cover karta hai.

  Har stage defensive hai: agar underlying module/data missing hai to wo
  stage neutral score return karta hai aur pipeline aage badhta rehta hai —
  kabhi crash nahi karta.

USAGE:
    from backend.player_intelligence_engine import PlayerIntelligenceEngine

    engine = PlayerIntelligenceEngine()

    report = engine.analyze_player(
        player_name="V Kohli",
        team="India",
        opponent_team="Pakistan",
        venue="Dubai International Stadium",
        city="Dubai",
        match_type="T20",
        toss_winner="India",
        toss_decision="bat",
    )
    print(report.final_score, report.confidence, report.summary)
    print(report.narrative)

    # Poore match ka analysis (dono squads + captain/vc + differentials):
    match_report = engine.analyze_match(
        team1="India", team2="Pakistan",
        venue="Dubai International Stadium", city="Dubai",
    )
    print(match_report["captain_recommendation"])

INTEGRATES WITH:
  stats.py               -> raw batting/bowling numbers (form, career, venue, phase, H2H, season)
  ai_features.py         -> squad resolution, weather, playing-XI probability
  historical_analysis.py -> fantasy-points-per-stat estimators + pitch role weights
  pitch_engine.py        -> pitch classification, role multipliers, batting-position,
                             pace-vs-spin character, toss impact
  fantasy_team.py        -> role detection, player-status (injury/out) flags
  advanced_fantasy.py    -> Monte-Carlo simulation for consistency + floor/ceiling
"""

from __future__ import annotations

import inspect
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("player_intelligence_engine")

# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL IMPORTS — sab defensive (koi bhi module missing ho to pipeline
# crash nahi karega, sirf us stage ka score neutral reh jayega)
# ─────────────────────────────────────────────────────────────────────────────

try:
    from backend.fantasy_team import get_player_status
    _HAS_FANTASY_TEAM = True
except Exception as e:
    logger.warning(f"fantasy_team import failed: {e}")
    _HAS_FANTASY_TEAM = False

try:
    from backend.stats import (
        batting_at_venue,
        batting_by_phase,
        batting_by_season,
        batting_career,
        batting_recent_form,
        batsman_vs_bowler,
        bowling_at_venue,
        bowling_by_phase,
        bowling_career,
        bowling_recent_form,
        _consistency_rating,
        _form_rating,
    )
    _HAS_STATS = True
except Exception as e:
    logger.warning(f"stats import failed: {e}")
    _HAS_STATS = False

try:
    from backend.historical_analysis import (
        _batting_fantasy_estimate,
        _bowling_fantasy_estimate,
        PITCH_ROLE_WEIGHTS,
    )
    _HAS_HISTORICAL = True
except Exception as e:
    logger.warning(f"historical_analysis import failed: {e}")
    _HAS_HISTORICAL = False

    # Fallback estimators agar historical_analysis load na ho paye
    def _batting_fantasy_estimate(avg, sr, fours=0, sixes=0):  # type: ignore
        return max(0.0, avg * 1.0 + (sr - 100) * 0.2 + fours * 0.5 + sixes * 1.0)

    def _bowling_fantasy_estimate(avg_wkts, econ, maidens=0):  # type: ignore
        return max(0.0, avg_wkts * 25 + max(0, (8.0 - econ)) * 3 + maidens * 2)

    PITCH_ROLE_WEIGHTS = {
        "BATTING": {"BAT": 1.35, "WK": 1.20, "AR": 1.10, "BOWL": 0.75},
        "BOWLING": {"BAT": 0.78, "WK": 0.88, "AR": 1.00, "BOWL": 1.35},
        "SPIN": {"BAT": 0.85, "WK": 0.92, "AR": 1.05, "BOWL": 1.30},
        "PACE": {"BAT": 0.82, "WK": 0.90, "AR": 1.00, "BOWL": 1.32},
        "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
    }

try:
    from backend.pitch_engine import (
        pitch_ai_verdict,
        fantasy_pitch_weights,
        batting_position_advantage,
        classify_pitch,
        pace_vs_spin_analysis,
        toss_impact_full,
    )
    _HAS_PITCH = True
except Exception as e:
    logger.warning(f"pitch_engine import failed: {e}")
    _HAS_PITCH = False

try:
    from backend.ai_features import (
        resolve_team_squads,
        _roles_and_credits,
        feature_weather_analysis,
        feature_playing_xi_prediction,
    )
    _HAS_AI_FEATURES = True
except Exception as e:
    logger.warning(f"ai_features import failed: {e}")
    _HAS_AI_FEATURES = False

try:
    from backend.advanced_fantasy import MonteCarloSimulator, Player as _AFPlayer, PointsCalculator
    _HAS_ADVANCED_FANTASY = True
except Exception as e:
    logger.debug(f"advanced_fantasy import failed (optional): {e}")
    _HAS_ADVANCED_FANTASY = False


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

NEUTRAL_SCORE = 50.0  # jab data missing ho to ye default 0-100 score use hota hai

# Final score ko simple, explicit 10-component formula ke hisaab se build karo.
# Yeh weights exact user-specified model ko reflect karte hain.
# Pitch / Weather / Toss multiplier ko final score ke bahar rakha gaya hai,
# kyunki wo additive score nahi balki live-condition multiplier hain.
PIPELINE_WEIGHTS: Dict[str, float] = {
    "recent_form": 0.25,
    "venue_form": 0.15,
    "opposition_form": 0.10,
    "pitch_suitability": 0.10,
    "expected_batting_opportunity": 0.10,
    "expected_bowling_opportunity": 0.10,
    "consistency": 0.05,
    "matchup": 0.05,
    "historical_performance": 0.05,
    "team_probability": 0.05,
}
assert abs(sum(PIPELINE_WEIGHTS.values()) - 1.0) < 1e-6

# Fantasy projection ko 0-100 range mein normalize karne ke liye scale
FANTASY_PROJECTION_SCALE = 110.0  # ~110 fantasy pts = "score" ka 100

# Cache TTL (seconds) — same player/match query baar-baar heavy DB hit na kare
CACHE_TTL_SECONDS = 600  # 10 minutes


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _safe(fn, *args, default=None, **kwargs):
    """Safely call a stage function while tolerating legacy signatures.

    Some tests and older call sites pass functions that do not accept newer
    keyword arguments like match_type. In those cases, retry the call without
    the incompatible keyword rather than failing the whole analysis stage.
    """
    try:
        return fn(*args, **kwargs)
    except TypeError as e:
        try:
            sig = inspect.signature(fn)
            accepted = set(sig.parameters)
            if accepted and (not kwargs or all(k in accepted for k in kwargs)):
                raise
            filtered = {k: v for k, v in kwargs.items() if k in accepted}
            if filtered != kwargs:
                logger.debug(
                    "%s called with unsupported keywords %s; retrying without them",
                    getattr(fn, "__name__", fn),
                    sorted(set(kwargs) - set(filtered)),
                )
                return fn(*args, **filtered)
        except (TypeError, ValueError):
            pass
        logger.debug(f"{getattr(fn, '__name__', fn)}({args}, {kwargs}) failed: {e}")
        return default
    except Exception as e:
        logger.debug(f"{getattr(fn, '__name__', fn)}({args}, {kwargs}) failed: {e}")
        return default


# ─────────────────────────────────────────────────────────────────────────────
# TINY IN-MEMORY TTL CACHE
# ─────────────────────────────────────────────────────────────────────────────


class _TTLCache:
    """
    Minimal in-memory cache with expiry — poore project ke liye external
    dependency (redis etc.) nahi chahiye, sirf process-lifetime ke liye
    same player/venue/match combo dobara compute na ho, isliye kaafi hai.
    """

    def __init__(self, ttl_seconds: int = CACHE_TTL_SECONDS):
        self.ttl = ttl_seconds
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Optional[Any]:
        entry = self._store.get(key)
        if not entry:
            return None
        ts, value = entry
        if time.time() - ts > self.ttl:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        self._store[key] = (time.time(), value)

    def clear(self) -> None:
        self._store.clear()

    def size(self) -> int:
        return len(self._store)


# ─────────────────────────────────────────────────────────────────────────────
# REPORT DATA CLASS
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class PlayerIntelligenceReport:
    player_name: str
    role: str
    team: str
    opponent_team: str
    venue: str

    # Stage 1
    recent_form_score: float = NEUTRAL_SCORE
    recent_form_insight: str = ""

    # Stage 2
    career_form_score: float = NEUTRAL_SCORE
    career_form_insight: str = ""
    career_trajectory: str = "stable"  # rising | stable | declining
    career_trajectory_score: float = NEUTRAL_SCORE
    career_trajectory_insight: str = ""

    # Stage 3
    venue_form_score: float = NEUTRAL_SCORE
    venue_form_insight: str = ""

    # Stage 4
    opposition_form_score: float = NEUTRAL_SCORE
    opposition_form_insight: str = ""

    # Stage 5
    pitch_suitability_mult: float = 1.0
    pitch_suitability_insight: str = ""

    # Stage 6
    weather_suitability_mult: float = 1.0
    weather_suitability_insight: str = ""

    # Stage 6b (advanced)
    toss_context_mult: float = 1.0
    toss_context_insight: str = ""

    # Stage 8/9
    batting_position: Optional[str] = None
    bowling_phase: Optional[str] = None
    position_phase_fit_score: float = NEUTRAL_SCORE
    position_phase_insight: str = ""

    # Stage 10
    matchup_score: float = NEUTRAL_SCORE
    matchup_insight: str = ""

    # Stage 11 (advanced — real Monte Carlo)
    consistency_score: float = NEUTRAL_SCORE
    consistency_insight: str = ""
    floor_pts: float = 0.0
    ceiling_pts: float = 0.0
    p10_pts: float = 0.0
    p50_pts: float = 0.0
    p90_pts: float = 0.0
    bust_pct: float = 0.0
    boom_pct: float = 0.0

    # Availability
    availability_status: str = "available"  # available | doubtful | out
    availability_insight: str = ""

    # Stage 12
    expected_opportunity_pct: float = 70.0
    expected_opportunity_insight: str = ""

    # Stage 13
    fantasy_projection_pts: float = 0.0
    fantasy_projection_insight: str = ""

    # ── FINAL OUTPUT ──
    final_score: float = 0.0
    confidence: str = "medium"  # low | medium | high
    summary: str = ""
    narrative: str = ""

    def stage_breakdown(self) -> Dict[str, Any]:
        """UI/API ke liye ek flat dict — sab stages ek jagah."""
        return {
            "player": self.player_name,
            "role": self.role,
            "team": self.team,
            "opponent": self.opponent_team,
            "venue": self.venue,
            "pipeline": {
                "1_recent_form": {"score": self.recent_form_score, "insight": self.recent_form_insight},
                "2_career_form": {"score": self.career_form_score, "insight": self.career_form_insight},
                "2b_career_trajectory": {
                    "trend": self.career_trajectory,
                    "score": self.career_trajectory_score,
                    "insight": self.career_trajectory_insight,
                },
                "3_venue_form": {"score": self.venue_form_score, "insight": self.venue_form_insight},
                "4_opposition_form": {"score": self.opposition_form_score, "insight": self.opposition_form_insight},
                "5_pitch_suitability": {"multiplier": self.pitch_suitability_mult, "insight": self.pitch_suitability_insight},
                "6_weather_suitability": {"multiplier": self.weather_suitability_mult, "insight": self.weather_suitability_insight},
                "6b_toss_context": {"multiplier": self.toss_context_mult, "insight": self.toss_context_insight},
                "7_role": self.role,
                "8_batting_position": self.batting_position,
                "9_bowling_phase": self.bowling_phase,
                "position_phase_fit": {"score": self.position_phase_fit_score, "insight": self.position_phase_insight},
                "10_matchup": {"score": self.matchup_score, "insight": self.matchup_insight},
                "11_consistency": {
                    "score": self.consistency_score,
                    "insight": self.consistency_insight,
                    "floor_pts": self.floor_pts,
                    "ceiling_pts": self.ceiling_pts,
                    "p10_pts": self.p10_pts,
                    "p50_pts": self.p50_pts,
                    "p90_pts": self.p90_pts,
                    "bust_pct": self.bust_pct,
                    "boom_pct": self.boom_pct,
                },
                "availability": {"status": self.availability_status, "insight": self.availability_insight},
                "12_expected_opportunity": {"pct": self.expected_opportunity_pct, "insight": self.expected_opportunity_insight},
                "13_fantasy_projection": {"pts": self.fantasy_projection_pts, "insight": self.fantasy_projection_insight},
            },
            "14_final_player_score": self.final_score,
            "confidence": self.confidence,
            "summary": self.summary,
            "narrative": self.narrative,
        }


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENGINE
# ─────────────────────────────────────────────────────────────────────────────


class PlayerIntelligenceEngine:
    """
    Central intelligence layer. Har method ek pipeline stage hai — sab
    stages 0-100 (ya multiplier) return karte hain taaki inhe consistently
    combine kiya ja sake.
    """

    def __init__(self, use_cache: bool = True, monte_carlo_runs: int = 10_000):
        self.stats_ok = _HAS_STATS
        self.pitch_ok = _HAS_PITCH
        self.ai_features_ok = _HAS_AI_FEATURES
        self.historical_ok = _HAS_HISTORICAL
        self.fantasy_team_ok = _HAS_FANTASY_TEAM
        self.advanced_fantasy_ok = _HAS_ADVANCED_FANTASY

        self._cache = _TTLCache() if use_cache else None
        self._mc = MonteCarloSimulator(n_simulations=monte_carlo_runs) if self.advanced_fantasy_ok else None

        if not self.stats_ok:
            logger.warning(
                "PlayerIntelligenceEngine: stats.py load nahi hua — "
                "recent/career/venue/matchup stages neutral (50.0) rahenge."
            )
        if not self.advanced_fantasy_ok:
            logger.info(
                "PlayerIntelligenceEngine: advanced_fantasy.py nahi mila — "
                "consistency/floor/ceiling heuristic fallback use karega (no real Monte Carlo)."
            )

    # ── STAGE 1: RECENT FORM — recency-first, with 5/10/15 windows + season/career fallback ──
    def _stage_recent_form(self, player: str, role: str, match_type: Optional[str] = None) -> Tuple[float, str]:
        if not self.stats_ok:
            return NEUTRAL_SCORE, "Stats module unavailable"

        def _recency_weights(window_size: int) -> List[float]:
            if window_size <= 1:
                return [1.0]
            weights = [1.0 + (window_size - idx - 1) * 0.18 for idx in range(window_size)]
            total = sum(weights)
            return [w / total for w in weights]

        def _batting_form_from_context(recent_context: List[Dict[str, Any]], weights: List[float]) -> float:
            if not recent_context:
                return 0.0
            n = min(len(weights), len(recent_context))
            weighted_runs = sum(float(item.get("runs") or 0.0) * weights[i] for i, item in enumerate(recent_context[:n]))
            weighted_balls = sum(float(item.get("balls") or 1.0) * weights[i] for i, item in enumerate(recent_context[:n]))
            weighted_sr = (weighted_runs * 100.0) / max(weighted_balls, 1.0)
            weighted_avg = weighted_runs / max(sum(weights[:n]), 1.0)
            raw = weighted_avg * 1.45 + max(0.0, weighted_sr - 100.0) * 0.52 + 16.0
            return _clamp(raw, 0.0, 100.0)

        def _bowling_form_from_context(recent_context: List[Dict[str, Any]], weights: List[float]) -> float:
            if not recent_context:
                return 0.0
            n = min(len(weights), len(recent_context))
            weighted_wkts = sum(float(item.get("wickets") or 0.0) * weights[i] for i, item in enumerate(recent_context[:n]))
            weighted_econ = sum(float(item.get("economy") or 8.0) * weights[i] for i, item in enumerate(recent_context[:n])) / sum(weights[:n])
            raw = weighted_wkts * 22.0 + max(0.0, 8.0 - weighted_econ) * 6.0 + 12.0
            return _clamp(raw, 0.0, 100.0)

        if role == "BOWL":
            window_scores = []
            insight_parts = []
            for window in (5, 10, 15):
                data = _safe(bowling_recent_form, player, last_n=window, match_type=match_type)
                if not data or "error" in data:
                    continue
                recent_ctx = data.get("recent_context") or []
                if not recent_ctx:
                    continue
                weights = _recency_weights(min(window, len(recent_ctx)))
                score = _bowling_form_from_context(recent_ctx, weights)
                window_scores.append((window, score))
                insight_parts.append(f"Last {window} matches: {score:.1f}/100")
            if not window_scores:
                return NEUTRAL_SCORE, "No recent bowling data"

            recency_score = sum(score * (0.55 if window == 5 else 0.30 if window == 10 else 0.15) for window, score in window_scores)
            season_score = 0.0
            season_data = _safe(bowling_recent_form, player, last_n=15, match_type=match_type)
            if season_data and "error" not in season_data:
                season_score = _bowling_form_from_context(season_data.get("recent_context") or [], _recency_weights(min(15, len(season_data.get("recent_context") or []))))
            career_data = _safe(bowling_recent_form, player, last_n=30, match_type=match_type)
            career_score = _bowling_form_from_context((career_data or {}).get("recent_context") or [], _recency_weights(min(30, len((career_data or {}).get("recent_context") or [])))) if career_data and "error" not in career_data else 0.0
            # Recent form must dominate. Older season/career signals are only a tiny fallback
            # and never allowed to materially outweigh the latest match window.
            final_score = recency_score * 0.85 + season_score * 0.10 + career_score * 0.05
            insight = " | ".join(insight_parts)
            return round(_clamp(final_score, 0.0, 100.0), 2), insight

        window_scores = []
        insight_parts = []
        for window in (5, 10, 15):
            data = _safe(batting_recent_form, player, last_n=window, match_type=match_type)
            if not data or "error" in data:
                continue
            recent_ctx = data.get("recent_context") or []
            if not recent_ctx:
                continue
            weights = _recency_weights(min(window, len(recent_ctx)))
            score = _batting_form_from_context(recent_ctx, weights)
            window_scores.append((window, score))
            insight_parts.append(f"Last {window} matches: {score:.1f}/100")

        if not window_scores:
            if role == "AR":
                bdata = _safe(bowling_recent_form, player, last_n=5)
                if bdata and "error" not in bdata:
                    return _clamp(_bowling_form_from_context((bdata.get("recent_context") or []), _recency_weights(min(5, len(bdata.get("recent_context") or [])))), 0.0, 100.0), "AR: recent bowling form used (no batting data)"
            return NEUTRAL_SCORE, "No recent batting data"

        recency_score = sum(score * (0.55 if window == 5 else 0.30 if window == 10 else 0.15) for window, score in window_scores)

        season_score = 0.0
        season_data = _safe(batting_by_season, player, match_type=match_type, default=[])
        if season_data:
            valid = [s for s in season_data if isinstance(s, dict) and s.get("innings")]
            if valid:
                latest = valid[-1]
                season_score = min(100.0, max(0.0, (latest.get("average", 0.0) * 1.2) + max(0.0, latest.get("strike_rate", 0.0) - 100.0) * 0.35))

        career_data = _safe(batting_career, player, match_type=match_type)
        career_score = 0.0
        if career_data and "error" not in career_data:
            career_score = min(100.0, max(0.0, (career_data.get("average", 0.0) * 1.2) + max(0.0, career_data.get("strike_rate", 0.0) - 100.0) * 0.35))

        # Recent matches must dominate. Older season/career records are kept only as
        # a small fallback and cannot materially dilute current form.
        final_score = recency_score * 0.85 + season_score * 0.10 + career_score * 0.05

        if role == "AR":
            bdata = _safe(bowling_recent_form, player, last_n=5)
            if bdata and "error" not in bdata:
                bowl_score = _bowling_form_from_context((bdata.get("recent_context") or []), _recency_weights(min(5, len(bdata.get("recent_context") or []))))
                final_score = _clamp(final_score * 0.55 + bowl_score * 0.45, 0.0, 100.0)

        insight = " | ".join(insight_parts)
        return round(_clamp(final_score, 0.0, 100.0), 2), insight

    # ── STAGE 2: CAREER FORM ───────────────────────────────────────────────
    def _stage_career_form(self, player: str, role: str, match_type: Optional[str] = None) -> Tuple[float, str]:
        if not self.stats_ok:
            return NEUTRAL_SCORE, "Stats module unavailable"

        if role == "BOWL":
            data = _safe(bowling_career, player, match_type=match_type)
            if not data or "error" in data:
                return NEUTRAL_SCORE, "No career bowling data"
            inn = data.get("innings", 1) or 1
            avg_wkts = (data.get("wickets", 0) or 0) / inn
            pts = _bowling_fantasy_estimate(avg_wkts, data.get("economy", 8.0))
            insight = f"Career: {data.get('wickets')} wkts in {inn} matches, eco {data.get('economy')}"
            return _clamp(pts), insight

        bdata = _safe(batting_career, player, match_type=match_type)
        if not bdata or "error" in bdata:
            return NEUTRAL_SCORE, "No career batting data"
        pts = _batting_fantasy_estimate(bdata.get("average", 0.0), bdata.get("strike_rate", 0.0))
        score = _clamp(pts)

        if role == "AR":
            wdata = _safe(bowling_career, player, match_type=match_type)
            if wdata and "error" not in wdata:
                inn = wdata.get("innings", 1) or 1
                avg_wkts = (wdata.get("wickets", 0) or 0) / inn
                bowl_pts = _bowling_fantasy_estimate(avg_wkts, wdata.get("economy", 8.0))
                score = _clamp(score * 0.55 + _clamp(bowl_pts) * 0.45)

        insight = f"Career: avg {bdata.get('average')}, SR {bdata.get('strike_rate')}, {bdata.get('innings')} innings"
        return score, insight

    # ── STAGE 2b: CAREER TRAJECTORY (ADVANCED) ─────────────────────────────
    def _stage_career_trajectory(self, player: str, role: str) -> Tuple[str, float, str]:
        """
        Season-by-season batting_by_season data se dekhta hai ki player ka
        career upar (rising), neeche (declining), ya stable ja raha hai.
        Bowlers ke liye batting_by_season directly kaam nahi karta (wo
        batting-specific hai), isliye unke liye neutral trajectory maani
        jaati hai jab tak season-wise bowling function available na ho.

        Returns: (trend_label, score_0_100, insight)
        """
        if not self.stats_ok or role == "BOWL":
            return "stable", NEUTRAL_SCORE, "Trajectory analysis batting-only (bowler — neutral)"

        seasons = _safe(batting_by_season, player, default=[])
        if not seasons or (seasons and "error" in seasons[0]):
            return "stable", NEUTRAL_SCORE, "Insufficient season history"

        # Kam se kam 2 seasons chahiye trend nikalne ke liye
        valid = [s for s in seasons if s.get("innings", 0) >= 2]
        if len(valid) < 2:
            return "stable", NEUTRAL_SCORE, "Not enough seasons with sufficient innings"

        # Last up to 4 seasons ka average dekho, simple linear direction
        recent_seasons = valid[-4:]
        avgs = [s.get("average", 0.0) for s in recent_seasons]
        first_half = avgs[: len(avgs) // 2] or avgs[:1]
        second_half = avgs[len(avgs) // 2:] or avgs[-1:]
        first_avg = sum(first_half) / len(first_half)
        second_avg = sum(second_half) / len(second_half)

        delta_pct = ((second_avg - first_avg) / first_avg * 100) if first_avg else 0.0

        if delta_pct > 15:
            trend, score = "rising", 75.0
        elif delta_pct < -15:
            trend, score = "declining", 30.0
        else:
            trend, score = "stable", 55.0

        insight = (
            f"Seasons {recent_seasons[0]['season']}→{recent_seasons[-1]['season']}: "
            f"avg {round(first_avg,1)} → {round(second_avg,1)} ({'+' if delta_pct >= 0 else ''}{round(delta_pct,1)}%) — {trend}"
        )
        return trend, score, insight

    # ── STAGE 3: VENUE FORM ────────────────────────────────────────────────
    def _stage_venue_form(self, player: str, role: str, venue: str, match_type: Optional[str] = None) -> Tuple[float, str]:
        if not self.stats_ok or not venue or venue == "Unknown":
            return NEUTRAL_SCORE, "Venue data unavailable"

        if role == "BOWL":
            data = _safe(bowling_at_venue, player, venue, match_type=match_type)
            if not data or "error" in data:
                return NEUTRAL_SCORE, f"No bowling data at {venue}"
            inn = data.get("innings", 1) or 1
            avg_wkts = (data.get("wickets", 0) or 0) / inn
            pts = _bowling_fantasy_estimate(avg_wkts, data.get("economy", 8.0))
            insight = f"{venue}: {data.get('wickets')} wkts in {inn} innings, eco {data.get('economy')}"
            return _clamp(pts), insight

        data = _safe(batting_at_venue, player, venue, match_type=match_type)
        if not data or "error" in data:
            return NEUTRAL_SCORE, f"No batting data at {venue}"
        pts = _batting_fantasy_estimate(data.get("average", 0.0), data.get("strike_rate", 0.0))
        insight = f"{venue}: avg {data.get('average')}, SR {data.get('strike_rate')} in {data.get('innings')} innings"
        return _clamp(pts), insight

    # ── STAGE 4: OPPOSITION FORM (+ reused for STAGE 10 MATCHUP) ───────────
    def _stage_opposition_form(
        self, player: str, role: str, opposition_players: List[Dict[str, str]]
    ) -> Tuple[float, str, List[str]]:
        if not self.stats_ok or not opposition_players:
            return NEUTRAL_SCORE, "No opposition squad resolved", []

        bonus = 0.0
        details: List[str] = []
        BALLS_THRESHOLD = 6

        if role in ("BAT", "WK", "AR"):
            opp_bowlers = [p for p in opposition_players if p.get("role") in ("BOWL", "AR")][:5]
            for bowler in opp_bowlers:
                h2h = _safe(batsman_vs_bowler, player, bowler["player_name"])
                if not h2h or "error" in h2h or h2h.get("balls", 0) < BALLS_THRESHOLD:
                    continue
                dom = h2h.get("dominance", "even")
                runs, sr, dis = h2h.get("runs", 0), h2h.get("strike_rate", 0), h2h.get("dismissals", 0)
                if dom == "batsman_dominates":
                    bonus += 5.0
                    details.append(f"vs {bowler['player_name']}: dominates ({runs}r, SR {sr:.0f})")
                elif dom == "batsman_slight_edge":
                    bonus += 2.5
                    details.append(f"vs {bowler['player_name']}: slight edge ({runs}r)")
                elif dom == "bowler_dominates":
                    bonus -= 4.0
                    details.append(f"vs {bowler['player_name']}: danger ({dis}x out)")
                elif dom == "bowler_slight_edge":
                    bonus -= 2.0
        else:
            opp_batters = [p for p in opposition_players if p.get("role") in ("BAT", "WK", "AR")][:5]
            for batter in opp_batters:
                h2h = _safe(batsman_vs_bowler, batter["player_name"], player)
                if not h2h or "error" in h2h or h2h.get("balls", 0) < BALLS_THRESHOLD:
                    continue
                dom = h2h.get("dominance", "even")
                runs, dis = h2h.get("runs", 0), h2h.get("dismissals", 0)
                if dom == "bowler_dominates":
                    bonus += 5.0
                    details.append(f"vs {batter['player_name']}: dominates ({dis} dismissals)")
                elif dom == "bowler_slight_edge":
                    bonus += 2.5
                    details.append(f"vs {batter['player_name']}: slight edge")
                elif dom == "batsman_dominates":
                    bonus -= 3.0
                    details.append(f"vs {batter['player_name']}: gets hit ({runs}r)")

        score = _clamp(50.0 + bonus * 4)
        insight = " | ".join(details[:3]) if details else "Insufficient H2H data (< 6 balls faced)"
        return score, insight, details

    # ── STAGE 5: PITCH SUITABILITY (ADVANCED — + pace vs spin character) ──
    def _stage_pitch_suitability(
        self, player: str, role: str, venue: str, match_type: Optional[str]
    ) -> Tuple[float, str]:
        if not self.pitch_ok or not venue or venue == "Unknown":
            return 1.0, "Pitch engine unavailable — neutral 1.0x used"

        verdict = _safe(pitch_ai_verdict, venue, match_type=match_type)
        pitch_type = "BALANCED"
        if verdict and "error" not in verdict:
            pitch_type = (
                verdict.get("classification", {}).get("pitch_type")
                or verdict.get("pitch_type")
                or "BALANCED"
            )

        base_mult = PITCH_ROLE_WEIGHTS.get(pitch_type, {}).get(role, 1.0)
        notes = [f"{venue}: {pitch_type} pitch"]

        # Specialist bonus — spin-heavy pitch + strong middle-overs bowler, ya
        # batting pitch + strong death-overs hitter
        try:
            if pitch_type == "SPIN" and role in ("BOWL", "AR") and self.stats_ok:
                phase = _safe(bowling_by_phase, player)
                if phase and "error" not in phase:
                    dot_pct = phase.get("phases", {}).get("middle", {}).get("dot_pct", 0)
                    if dot_pct > 40:
                        base_mult += 0.10
                        notes.append("middle-overs dot% high — spin specialist bonus")
            if pitch_type == "BATTING" and role in ("BAT", "WK", "AR") and self.stats_ok:
                phase = _safe(batting_by_phase, player)
                if phase and "error" not in phase:
                    death_sr = phase.get("phases", {}).get("death", {}).get("strike_rate", 0)
                    if death_sr > 160:
                        base_mult += 0.08
                        notes.append(f"death SR {death_sr:.0f} — finisher bonus")
        except Exception:
            pass

        # ADVANCED: pace vs spin venue character — bowler ki apni style venue
        # ke dominant wicket-taking-mode se match karti hai to chhota bonus
        try:
            pvs = _safe(pace_vs_spin_analysis, venue, match_type=match_type)
            if pvs and "error" not in pvs and role in ("BOWL", "AR"):
                pace_wkt_pct = pvs.get("pace_wicket_pct", pvs.get("pace_wickets_pct", 0))
                spin_wkt_pct = pvs.get("spin_wicket_pct", pvs.get("spin_wickets_pct", 0))
                if pace_wkt_pct and pace_wkt_pct > 60:
                    base_mult += 0.05
                    notes.append(f"venue pace-friendly ({pace_wkt_pct}% pace wkts)")
                elif spin_wkt_pct and spin_wkt_pct > 42:
                    base_mult += 0.05
                    notes.append(f"venue spin-friendly ({spin_wkt_pct}% spin wkts)")
        except Exception:
            pass

        insight = " | ".join(notes) + f" → {role} multiplier {round(base_mult, 2)}x"
        return round(base_mult, 2), insight

    # ── STAGE 6: WEATHER SUITABILITY ───────────────────────────────────────
    def _stage_weather_suitability(
        self, role: str, venue: str, city: Optional[str], toss_decision: Optional[str] = None
    ) -> Tuple[float, str]:
        """Weather + dew update happens after toss information is known.

        Pre-match prediction remains the neutral baseline; once toss and bat/field
        decision are known, this stage re-weights the model to reflect the new
        match context. This follows the pipeline:
            Pre-match -> Playing XI -> Toss -> Bat/Field -> Weather/Dew -> Final
        """
        if not self.ai_features_ok or not venue or venue == "Unknown":
            return 1.0, "Weather data unavailable — neutral 1.0x used"

        weather = _safe(feature_weather_analysis, venue, city)
        if not weather:
            return 1.0, "Weather lookup failed"

        historical = weather.get("historical") or {}
        live = weather.get("live") or {}
        dew_label = (historical.get("dew_label") or "medium").lower()
        dew_probability = float(
            live.get(
                "dew_probability",
                historical.get("dew_factor", 5.0) * 10.0
                if isinstance(historical.get("dew_factor", 5.0), (int, float))
                else 50.0,
            )
        )

        mult = 1.0
        if dew_probability >= 65:
            if role in ("BAT", "WK"):
                mult = 1.06
            elif role == "BOWL":
                mult = 0.92
        elif dew_probability <= 35:
            if role == "BOWL":
                mult = 1.04
        elif dew_label in ("high", "heavy"):
            if role in ("BAT", "WK"):
                mult = 1.05
            elif role == "BOWL":
                mult = 0.93
        elif dew_label in ("low", "none"):
            if role == "BOWL":
                mult = 1.03

        if toss_decision:
            toss_decision = toss_decision.lower()
            if toss_decision.startswith("field"):
                if role in ("BAT", "WK"):
                    mult *= 0.97
                elif role in ("BOWL", "AR"):
                    mult *= 1.03
            elif toss_decision.startswith("bat"):
                if role in ("BAT", "WK", "AR"):
                    mult *= 1.03
                elif role == "BOWL":
                    mult *= 0.97

        insight = weather.get("message", f"Dew factor: {dew_label} ({dew_probability:.0f}%)")
        if toss_decision:
            insight += f" | Toss decision: {toss_decision} applied for dynamic update"
        return round(mult, 2), insight

    # ── STAGE 6b: TOSS & MATCH CONTEXT (ADVANCED, optional) ────────────────
    def _stage_toss_context(
        self,
        role: str,
        venue: str,
        match_type: Optional[str],
        team: str,
        toss_winner: Optional[str],
        toss_decision: Optional[str],
    ) -> Tuple[float, str]:
        """
        Agar toss info available hai to venue ka bat-first/field-first win%
        history se ek chhota multiplier deta hai. Toss info na ho to neutral.
        """
        if not toss_winner or not toss_decision:
            return 1.0, "No toss info supplied — neutral 1.0x used"

        decision = toss_decision.lower()
        team_batting_first = (
            (toss_winner == team and decision.startswith("bat"))
            or (toss_winner != team and decision.startswith("field"))
        )

        mult = 1.0
        if decision.startswith("field"):
            mult = 1.04 if role in ("BOWL", "AR") else 0.98
        elif decision.startswith("bat"):
            mult = 1.04 if role in ("BAT", "WK", "AR") else 0.98

        if not self.pitch_ok or not venue or venue == "Unknown":
            insight = f"Toss: {toss_winner} chose to {toss_decision} — dynamic post-toss adjustment applied"
            return round(mult, 2), insight

        impact = _safe(toss_impact_full, venue, match_type=match_type)
        if not impact or "error" in impact:
            insight = (
                f"Toss: {toss_winner} chose to {toss_decision} — venue history unavailable, "
                "default post-toss adjustment used"
            )
            return round(mult, 2), insight

        bat_first_pct = impact.get("bat_first_win_pct", 50.0)
        field_first_pct = impact.get("field_first_win_pct", 50.0)

        if team_batting_first and bat_first_pct > 55:
            mult = 1.04 if role in ("BAT", "WK", "AR") else 0.98
        elif not team_batting_first and field_first_pct > 55:
            mult = 1.04 if role in ("BOWL", "AR") else 0.98

        insight = (
            f"Toss: {toss_winner} chose to {toss_decision} — venue bat-first win% "
            f"{bat_first_pct}, field-first win% {field_first_pct}"
        )
        return round(mult, 2), insight

    # ── STAGE 7: ROLE ───────────────────────────────────────────────────────
    def _stage_role(self, player: str, given_role: Optional[str]) -> str:
        from backend.role_config import normalize_role
        if given_role:
            norm = normalize_role(given_role)
            if norm:
                return norm
        try:
            from backend.database import get_player_by_id
            pl = get_player_by_id(player)
            if pl and pl.get("role"):
                norm = normalize_role(pl.get("role"))
                if norm:
                    return norm
        except Exception:
            pass
        return "BAT"

    # ── STAGE 8 & 9: BATTING POSITION / BOWLING PHASE ──────────────────────
    def infer_batting_position_probability(self, recent_positions: List[int]) -> Dict[str, Any]:
        """Recent batting-order history to opening / top-order / middle-order probability.

        Example: [1,1,1,2,1,1,3,1,1,4] => opening probability is high.
        """
        if not recent_positions:
            return {"opening": 0.0, "top_order": 0.0, "middle_order": 0.0, "primary_role": "unknown", "summary": "No batting-position data"}

        counts = {"opening": 0, "top_order": 0, "middle_order": 0, "finisher": 0}
        for position in recent_positions:
            if position is None:
                continue
            pos = int(position)
            if pos <= 2:
                counts["opening"] += 1
            elif pos <= 4:
                counts["top_order"] += 1
            elif pos <= 7:
                counts["middle_order"] += 1
            else:
                counts["finisher"] += 1

        total = max(1, sum(counts.values()))
        opening_pct = (counts["opening"] / total) * 100.0
        top_pct = (counts["top_order"] / total) * 100.0
        middle_pct = (counts["middle_order"] / total) * 100.0
        finisher_pct = (counts["finisher"] / total) * 100.0

        outcome = {
            "opening": round(opening_pct, 1),
            "top_order": round(top_pct, 1),
            "middle_order": round(middle_pct, 1),
            "finisher": round(finisher_pct, 1),
        }

        if opening_pct >= max(top_pct, middle_pct, finisher_pct):
            primary = "opening"
        elif top_pct >= max(middle_pct, finisher_pct):
            primary = "top_order"
        elif middle_pct >= finisher_pct:
            primary = "middle_order"
        else:
            primary = "finisher"

        summary = (
            f"Player has high probability of {primary.replace('_',' ')} "
            f"based on recent batting positions {recent_positions}."
        )
        outcome["primary_role"] = primary
        outcome["summary"] = summary
        return outcome

    def infer_bowling_phase_profile(
        self,
        phase_data: Dict[str, Dict[str, float]],
        opposition_structure: Optional[Dict[str, float]] = None,
    ) -> Dict[str, Any]:
        """Bowler phase intelligence based on wickets, economy, dot-ball %, boundary %, and opposition profile."""
        if not phase_data:
            return {
                "best_phase": "unknown",
                "phase_scores": {},
                "powerplay_wickets": 0,
                "middle_wickets": 0,
                "death_wickets": 0,
                "summary": "No phase-wise bowling data",
            }

        phase_scores: Dict[str, Dict[str, float]] = {}
        for phase in ("powerplay", "middle", "death"):
            entry = phase_data.get(phase, {})
            wickets = float(entry.get("wickets", 0.0))
            economy = float(entry.get("economy", 9.9))
            dot_pct = float(entry.get("dot_pct", 0.0))
            boundary_pct = float(entry.get("boundary_pct", 0.0))
            wicket_component = wickets * 14.0
            economy_component = max(0.0, (12.0 - economy) * 7.5)
            dot_component = dot_pct * 0.7
            boundary_component = max(0.0, (25.0 - boundary_pct) * 1.5)
            score = wicket_component + economy_component + dot_component + boundary_component
            phase_scores[phase] = {
                "wickets": wickets,
                "economy": economy,
                "dot_pct": dot_pct,
                "boundary_pct": boundary_pct,
                "score": round(score, 1),
            }

        best_phase = max(phase_scores, key=lambda p: phase_scores[p]["score"])
        phase_scores["best_phase"] = best_phase

        opp_match = 0.0
        if opposition_structure:
            top_order = float(opposition_structure.get("top_order", 0) or 0)
            middle = float(opposition_structure.get("middle", 0) or 0)
            death = float(opposition_structure.get("death", 0) or 0)
            if best_phase == "powerplay":
                opp_match = 1.0 + (top_order / 100.0) * 0.6
            elif best_phase == "middle":
                opp_match = 1.0 + ((top_order + middle) / 100.0) * 0.5
            elif best_phase == "death":
                opp_match = 1.0 + (death / 100.0) * 0.7

        summary = (
            f"Bowler phase profile: {best_phase} is strongest with "
            f"{phase_scores[best_phase]['wickets']} wickets, economy {phase_scores[best_phase]['economy']}, "
            f"dot-ball {phase_scores[best_phase]['dot_pct']}%, boundary {phase_scores[best_phase]['boundary_pct']}%. "
            f"Against an opposition structure of {opposition_structure}, this phase matches the batting profile."
        )

        return {
            "best_phase": best_phase,
            "phase_scores": phase_scores,
            "powerplay_wickets": phase_scores.get("powerplay", {}).get("wickets", 0),
            "middle_wickets": phase_scores.get("middle", {}).get("wickets", 0),
            "death_wickets": phase_scores.get("death", {}).get("wickets", 0),
            "opposition_match_score": round(opp_match, 2),
            "summary": summary,
        }

    def _stage_position_phase(
        self, player: str, role: str, venue: str
    ) -> Tuple[Optional[str], Optional[str], float, str]:
        if not self.stats_ok:
            return None, None, NEUTRAL_SCORE, "Stats unavailable"

        batting_pos = None
        bowling_phase_label = None
        fit_score = NEUTRAL_SCORE
        insight_parts = []

        if role in ("BAT", "WK", "AR"):
            phase_data = _safe(batting_by_phase, player)
            if phase_data and "error" not in phase_data:
                strongest = phase_data.get("phases", {}).get("strongest_phase")
                batting_pos = strongest
                venue_pos = _safe(batting_position_advantage, venue) if self.pitch_ok and venue != "Unknown" else None
                if strongest == "powerplay":
                    fit_score = 65.0
                    insight_parts.append("Powerplay-strong batter")
                    if venue_pos and venue_pos.get("opener_advantage"):
                        fit_score += 15.0
                        insight_parts.append(f"— {venue} favours openers too")
                elif strongest == "death":
                    fit_score = 65.0
                    insight_parts.append("Death-overs finisher")
                else:
                    fit_score = 55.0
                    insight_parts.append("Middle-order anchor")
                    if venue_pos and venue_pos.get("middle_order_importance"):
                        fit_score += 15.0
                        insight_parts.append(f"— {venue} rewards middle order")

            position_history = []
            if self._cache is not None:
                position_history = self._cache.get(f"position::{player}") or []
            if not position_history:
                try:
                    from backend.database import read_session
                    with read_session() as conn:
                        rows = conn.execute(
                            """
                            SELECT batting_order FROM playing_xi
                            WHERE LOWER(player_name)=LOWER(?) AND batting_order IS NOT NULL
                            ORDER BY updated_at DESC LIMIT 20
                            """,
                            (player,),
                        ).fetchall()
                        position_history = [int(r[0]) for r in rows if r and r[0] is not None]
                    if self._cache is not None:
                        self._cache.set(f"position::{player}", position_history)
                except Exception:
                    position_history = []

            if position_history:
                pos_probs = self.infer_batting_position_probability(position_history)
                if pos_probs["primary_role"] == "opening":
                    fit_score = max(fit_score, 75.0)
                    insight_parts.append(f"Opening probability {pos_probs['opening']}%")
                elif pos_probs["primary_role"] == "top_order":
                    fit_score = max(fit_score, 68.0)
                    insight_parts.append(f"Top-order probability {pos_probs['top_order']}%")
                elif pos_probs["primary_role"] == "middle_order":
                    fit_score = max(fit_score, 62.0)
                    insight_parts.append(f"Middle-order probability {pos_probs['middle_order']}%")
                else:
                    fit_score = max(fit_score, 58.0)
                    insight_parts.append(f"Finisher probability {pos_probs['finisher']}%")

        if role in ("BOWL", "AR"):
            bphase_data = _safe(bowling_by_phase, player)
            if bphase_data and "error" not in bphase_data:
                phase_table = bphase_data.get("phases", {})
                bowling_phase_profile = self.infer_bowling_phase_profile(
                    phase_table,
                    opposition_structure={"top_order": 55, "middle": 30, "death": 15},
                )
                best = bowling_phase_profile.get("best_phase")
                bowling_phase_label = best
                phase_summary = bowling_phase_profile.get("summary", "")
                label = {
                    "powerplay": "New-ball bowler",
                    "middle": "Middle-overs stock bowler",
                    "death": "Death-overs specialist",
                }.get(best, "")
                if label:
                    insight_parts.append(label)
                    insight_parts.append(phase_summary)
                    fit_score = max(fit_score, 60.0) if fit_score != NEUTRAL_SCORE else 60.0

        insight = " | ".join(insight_parts) if insight_parts else "Insufficient ball-by-ball data"
        return batting_pos, bowling_phase_label, _clamp(fit_score), insight

    # ── STAGE 10: MATCHUP ───────────────────────────────────────────────────
    def _stage_matchup(self, opposition_score: float, matchup_details: List[str]) -> Tuple[float, str]:
        deviation = opposition_score - 50.0
        amplified = 50.0 + deviation * 1.3
        score = _clamp(amplified)
        insight = matchup_details[0] if matchup_details else "No standout individual matchup found"
        return score, insight

    # ── STAGE 11: CONSISTENCY + FLOOR/CEILING (ADVANCED — real Monte Carlo) ─
    def _stage_consistency_and_projection_range(
        self, player: str, role: str, recent_form_score: float, credits: float = 8.5
    ) -> Dict[str, Any]:
        """
        Agar advanced_fantasy.py available hai, real Monte-Carlo simulation
        (10,000 runs) chalata hai player ke predicted_pts (= recent_form_score,
        jo already ek fantasy-pts-estimate scale par hai) ke around, aur floor/
        ceiling/p10/p50/p90/bust%/boom% return karta hai.

        Fallback (agar advanced_fantasy na mile): simple heuristic
        consistency_rating stats.py se.
        """
        if self.advanced_fantasy_ok and self._mc is not None:
            af_player = _AFPlayer(
                name=player,
                role=role if role in ("WK", "BAT", "AR", "BOWL") else "BAT",
                team="",
                credits=credits,
                form=recent_form_score,
                predicted_pts=max(recent_form_score, 5.0),
                is_playing=True,
            )
            af_player.floor = PointsCalculator.estimate_floor(af_player)
            af_player.ceiling = PointsCalculator.estimate_ceiling(af_player)
            sim = _safe(self._mc.simulate_player, af_player)
            if sim:
                return {
                    "consistency_score": round(sim.consistency_score, 1),
                    "insight": (
                        f"Monte-Carlo (10k runs): mean {sim.mean_pts} pts, "
                        f"p10 {sim.p10} / p50 {sim.p50} / p90 {sim.p90}, "
                        f"bust {sim.bust_pct}%, boom {sim.boom_pct}%"
                    ),
                    "floor_pts": round(af_player.floor, 1),
                    "ceiling_pts": round(af_player.ceiling, 1),
                    "p10_pts": sim.p10,
                    "p50_pts": sim.p50,
                    "p90_pts": sim.p90,
                    "bust_pct": sim.bust_pct,
                    "boom_pct": sim.boom_pct,
                }

        # Fallback heuristic — koi Monte Carlo nahi mila
        if not self.stats_ok:
            return {"consistency_score": NEUTRAL_SCORE, "insight": "Stats unavailable", "floor_pts": 0.0,
                    "ceiling_pts": 0.0, "p10_pts": 0.0, "p50_pts": 0.0, "p90_pts": 0.0, "bust_pct": 0.0, "boom_pct": 0.0}

        if role == "BOWL":
            data = _safe(bowling_recent_form, player, last_n=10)
            if not data or "error" in data:
                return {"consistency_score": NEUTRAL_SCORE, "insight": "No recent bowling data", "floor_pts": 0.0,
                        "ceiling_pts": 0.0, "p10_pts": 0.0, "p50_pts": 0.0, "p90_pts": 0.0, "bust_pct": 0.0, "boom_pct": 0.0}
            wkts = data.get("wickets", [])
            useful = sum(1 for w in wkts if w >= 1)
            score = _clamp((useful / len(wkts) * 100) if wkts else NEUTRAL_SCORE)
            return {
                "consistency_score": score,
                "insight": f"Took a wicket in {useful}/{len(wkts)} recent matches (heuristic — no Monte Carlo)",
                "floor_pts": round(recent_form_score * 0.25, 1),
                "ceiling_pts": round(recent_form_score * 1.8, 1),
                "p10_pts": round(recent_form_score * 0.3, 1),
                "p50_pts": round(recent_form_score, 1),
                "p90_pts": round(recent_form_score * 1.6, 1),
                "bust_pct": 0.0, "boom_pct": 0.0,
            }

        data = _safe(batting_recent_form, player, last_n=10)
        if not data or "error" in data:
            return {"consistency_score": NEUTRAL_SCORE, "insight": "No recent batting data", "floor_pts": 0.0,
                    "ceiling_pts": 0.0, "p10_pts": 0.0, "p50_pts": 0.0, "p90_pts": 0.0, "bust_pct": 0.0, "boom_pct": 0.0}
        rating = data.get("consistency_rating", 5.0)
        score = _clamp(rating * 10)
        n_scores = len(data.get("scores", []))
        return {
            "consistency_score": score,
            "insight": f"Scored 20+ in ~{round(rating * n_scores / 10)}/{n_scores} recent innings (heuristic — no Monte Carlo)",
            "floor_pts": round(recent_form_score * 0.2, 1),
            "ceiling_pts": round(recent_form_score * 2.0, 1),
            "p10_pts": round(recent_form_score * 0.25, 1),
            "p50_pts": round(recent_form_score, 1),
            "p90_pts": round(recent_form_score * 1.8, 1),
            "bust_pct": 0.0, "boom_pct": 0.0,
        }

    # ── AVAILABILITY OVERRIDE (ADVANCED) ────────────────────────────────────
    def _stage_availability(self, player: str) -> Tuple[str, str]:
        """
        fantasy_team.get_player_status se injury/playing status check karo.
        Ye stage additive score nahi deta — final score par HARD cap lagata
        hai (analyze_player() mein apply hota hai), isliye alag rakha gaya hai.
        """
        if not self.fantasy_team_ok:
            return "available", "Status tracking unavailable — assumed available"

        status = _safe(get_player_status, player, default={})
        if not status:
            return "available", "No status flags found"

        if status.get("is_injured"):
            return "out", status.get("news") or "Flagged as injured"
        if status.get("is_playing") is False:
            return "out", status.get("news") or "Flagged as not playing"
        if status.get("news"):
            return "doubtful", status["news"]
        return "available", "No injury/exclusion flags"

    # ── STAGE 12: EXPECTED OPPORTUNITY ─────────────────────────────────────
    def _stage_expected_opportunity(self, player: str, team: str) -> Tuple[float, str]:
        if not self.ai_features_ok or not team:
            return 70.0, "Playing-XI prediction unavailable — default 70%"

        pred = _safe(feature_playing_xi_prediction, team)
        if not pred or "error" in pred:
            return 70.0, "No recent lineup history found"

        for p in pred.get("all_candidates", []):
            if p.get("player", "").lower() == player.lower():
                pct = p.get("playing_probability_pct", 70)
                note = p.get("note", "")
                insight = f"Played {p.get('appearances')}/{p.get('of_last_n')} recent matches ({pct}%)"
                if note:
                    insight += f" — ⚠️ {note}"
                return float(pct), insight

        return 40.0, "Not in recent playing-XI history — fringe/bench risk"

    # ── STAGE 13: FANTASY PROJECTION ────────────────────────────────────────
    def _stage_fantasy_projection(
        self,
        recent_score: float,
        career_score: float,
        venue_score: float,
        mc_mean_pts: Optional[float],
        pitch_mult: float,
        weather_mult: float,
        toss_mult: float,
        opportunity_pct: float,
    ) -> Tuple[float, str]:
        blended = recent_score * 0.40 + career_score * 0.20 + venue_score * 0.25
        if mc_mean_pts:
            # Monte-Carlo mean ko bhi blend mein shaamil karo — real
            # simulated distribution heuristic blend se zyada reliable hai.
            blended = blended * 0.6 + mc_mean_pts * 0.4

        adjusted = blended * pitch_mult * weather_mult * toss_mult * (opportunity_pct / 100.0)
        projected_pts = round(max(0.0, adjusted), 1)
        insight = (
            f"Blended base {round(blended,1)} pts x pitch {pitch_mult} x weather {weather_mult} "
            f"x toss {toss_mult} x playing-chance {opportunity_pct:.0f}% ≈ {projected_pts} pts"
        )
        return projected_pts, insight

    # ── STAGE 14: FINAL PLAYER SCORE ────────────────────────────────────────
    @staticmethod
    def _normalize_pitch_score(multiplier: float) -> float:
        """Pitch suitability multiplier ko 0-100 score mein normalize karo."""
        if multiplier <= 0:
            return 0.0
        return _clamp((multiplier / 1.35) * 100.0, 0.0, 100.0)

    def _stage_final_score(
        self, scores: Dict[str, float], pitch_mult: float, weather_mult: float, toss_mult: float
    ) -> float:
        normalized = dict(scores)
        normalized.setdefault("recent_form", scores.get("recent_form_score", 0.0))
        normalized.setdefault("venue_form", scores.get("venue_form_score", 0.0))
        normalized.setdefault("opposition_form", scores.get("opposition_form_score", 0.0))
        normalized.setdefault("pitch_suitability", self._normalize_pitch_score(pitch_mult))
        normalized.setdefault("expected_batting_opportunity", scores.get("expected_batting_opportunity", scores.get("expected_opportunity", 0.0)))
        normalized.setdefault("expected_bowling_opportunity", scores.get("expected_bowling_opportunity", scores.get("expected_opportunity", 0.0)))
        normalized.setdefault("consistency", scores.get("consistency_score", 0.0))
        normalized.setdefault("matchup", scores.get("matchup_score", 0.0))
        normalized.setdefault("historical_performance", scores.get("historical_performance", scores.get("career_form", scores.get("career_trajectory", 0.0))))
        normalized.setdefault("team_probability", scores.get("team_probability", scores.get("expected_opportunity", scores.get("expected_opportunity_pct", 0.0))))

        weighted = sum(normalized.get(key, 0.0) * weight for key, weight in PIPELINE_WEIGHTS.items())
        final = weighted * weather_mult * toss_mult
        return round(_clamp(final, 1.0, 100.0), 2)

    @staticmethod
    def _confidence_label(report_scores: Dict[str, float]) -> str:
        score_aliases = {
            "recent_form": ("recent_form",),
            "career_form": ("historical_performance", "career_form"),
            "venue_form": ("venue_form",),
            "opposition_form": ("opposition_form",),
        }

        neutral_count = 0
        for primary_key, aliases in score_aliases.items():
            value = None
            for alias in (primary_key, *aliases):
                if alias in report_scores:
                    value = report_scores[alias]
                    break
            if value is None:
                continue
            if abs(value - NEUTRAL_SCORE) < 0.01:
                neutral_count += 1

        if neutral_count == 0:
            return "high"
        if neutral_count <= 2:
            return "medium"
        return "low"

    @staticmethod
    def _generate_narrative(r: "PlayerIntelligenceReport") -> str:
        """
        Sirf one-line summary nahi — ek poora paragraph-style human-readable
        explanation, jo sabhi stages cover karta hai. UI mein "Why this
        score?" tooltip/expander ke liye perfect.
        """
        lines = []
        lines.append(
            f"{r.player_name} ({r.role}) ka final intelligence score {r.final_score}/100 hai, "
            f"{r.confidence} confidence ke saath."
        )
        lines.append(f"Recent form: {r.recent_form_insight}.")
        lines.append(f"Career baseline: {r.career_form_insight}; trajectory — {r.career_trajectory} ({r.career_trajectory_insight}).")
        lines.append(f"Venue history: {r.venue_form_insight}.")
        lines.append(f"Opposition ke against: {r.opposition_form_insight}.")
        lines.append(f"Pitch fit: {r.pitch_suitability_insight}.")
        lines.append(f"Weather/dew factor: {r.weather_suitability_insight}.")
        if r.toss_context_insight and "No toss info" not in r.toss_context_insight:
            lines.append(f"Toss context: {r.toss_context_insight}.")
        if r.batting_position or r.bowling_phase:
            lines.append(f"Role fit: {r.position_phase_insight}.")
        lines.append(f"Key matchup: {r.matchup_insight}.")
        lines.append(
            f"Consistency: {r.consistency_insight}. Projected range roughly {r.floor_pts}-{r.ceiling_pts} pts "
            f"(floor-ceiling), median ~{r.p50_pts} pts."
        )
        if r.availability_status != "available":
            lines.append(f"⚠️ Availability concern ({r.availability_status}): {r.availability_insight}.")
        lines.append(f"Expected opportunity: {r.expected_opportunity_insight}.")
        lines.append(f"Overall fantasy projection: {r.fantasy_projection_insight}.")
        return " ".join(lines)

    # ─────────────────────────────────────────────────────────────────────
    # PUBLIC API
    # ─────────────────────────────────────────────────────────────────────

    def analyze_player(
        self,
        player_name: str,
        team: str,
        opponent_team: str,
        venue: str = "Unknown",
        city: Optional[str] = None,
        match_type: Optional[str] = None,
        role: Optional[str] = None,
        credits: float = 8.5,
        opposition_players: Optional[List[Dict[str, str]]] = None,
        toss_winner: Optional[str] = None,
        toss_decision: Optional[str] = None,
        use_cache: bool = True,
    ) -> PlayerIntelligenceReport:
        """
        Ek single player ke liye poori advanced pipeline chalao.

        opposition_players: [{"player_name": "...", "role": "BOWL"}, ...] —
        agar nahi diya to opponent_team ke squad se auto-resolve karega.
        """
        cache_key = (
            f"player::{player_name}::{team}::{opponent_team}::{venue}::{city}::"
            f"{match_type}::{toss_winner}::{toss_decision}"
        )
        if use_cache and self._cache is not None:
            cached = self._cache.get(cache_key)
            if cached is not None:
                return cached

        resolved_role = self._stage_role(player_name, role)

        if opposition_players is None and self.ai_features_ok and opponent_team:
            squads = _safe(resolve_team_squads, team, opponent_team, venue)
            opp_names = (squads or {}).get("team2_players", [])
            if opp_names:
                roles, _credits = _safe(_roles_and_credits, opp_names, default=({}, {}))
                opposition_players = [
                    {"player_name": n, "role": roles.get(n, "BAT")} for n in opp_names
                ]
        opposition_players = opposition_players or []

        report = PlayerIntelligenceReport(
            player_name=player_name, role=resolved_role, team=team,
            opponent_team=opponent_team, venue=venue,
        )

        # 1. Recent Form
        report.recent_form_score, report.recent_form_insight = self._stage_recent_form(player_name, resolved_role, match_type=match_type)
        # 2. Career Form
        report.career_form_score, report.career_form_insight = self._stage_career_form(player_name, resolved_role, match_type=match_type)
        # 2b. Career Trajectory
        report.career_trajectory, report.career_trajectory_score, report.career_trajectory_insight = (
            self._stage_career_trajectory(player_name, resolved_role)
        )
        # 3. Venue Form
        report.venue_form_score, report.venue_form_insight = self._stage_venue_form(player_name, resolved_role, venue, match_type=match_type)
        # 4. Opposition Form
        report.opposition_form_score, report.opposition_form_insight, matchup_details = self._stage_opposition_form(
            player_name, resolved_role, opposition_players
        )
        # 5. Pitch Suitability
        report.pitch_suitability_mult, report.pitch_suitability_insight = self._stage_pitch_suitability(
            player_name, resolved_role, venue, match_type
        )

        # 6. Toss & match context: this happens after the initial pre-match forecast
        # and acts as a dynamic post-toss update, not as a base prediction input.
        report.toss_context_mult, report.toss_context_insight = self._stage_toss_context(
            resolved_role, venue, match_type, team, toss_winner, toss_decision
        )
        # 6a. Weather + dew update: after toss/bat-field decision is known.
        report.weather_suitability_mult, report.weather_suitability_insight = self._stage_weather_suitability(
            resolved_role, venue, city, toss_decision
        )
        # 7. Role -> already resolved
        # 8/9. Batting Position / Bowling Phase
        report.batting_position, report.bowling_phase, report.position_phase_fit_score, report.position_phase_insight = (
            self._stage_position_phase(player_name, resolved_role, venue)
        )
        # 10. Matchup
        report.matchup_score, report.matchup_insight = self._stage_matchup(
            report.opposition_form_score, matchup_details
        )
        # 11. Consistency + Monte-Carlo floor/ceiling
        mc = self._stage_consistency_and_projection_range(
            player_name, resolved_role, report.recent_form_score, credits
        )
        report.consistency_score = mc["consistency_score"]
        report.consistency_insight = mc["insight"]
        report.floor_pts = mc["floor_pts"]
        report.ceiling_pts = mc["ceiling_pts"]
        report.p10_pts = mc["p10_pts"]
        report.p50_pts = mc["p50_pts"]
        report.p90_pts = mc["p90_pts"]
        report.bust_pct = mc["bust_pct"]
        report.boom_pct = mc["boom_pct"]

        # Availability override
        report.availability_status, report.availability_insight = self._stage_availability(player_name)

        # 12. Expected Opportunity
        report.expected_opportunity_pct, report.expected_opportunity_insight = self._stage_expected_opportunity(
            player_name, team
        )
        if report.availability_status == "out":
            report.expected_opportunity_pct = min(report.expected_opportunity_pct, 10.0)
        elif report.availability_status == "doubtful":
            report.expected_opportunity_pct = min(report.expected_opportunity_pct, 55.0)

        # 13. Fantasy Projection
        report.fantasy_projection_pts, report.fantasy_projection_insight = self._stage_fantasy_projection(
            report.recent_form_score, report.career_form_score, report.venue_form_score,
            report.p50_pts, report.pitch_suitability_mult, report.weather_suitability_mult,
            report.toss_context_mult, report.expected_opportunity_pct,
        )
        fantasy_projection_norm = _clamp(report.fantasy_projection_pts / FANTASY_PROJECTION_SCALE * 100)

        # 14. Final Player Score: exact simple formula requested by product logic
        additive_scores = {
            "recent_form": report.recent_form_score,
            "venue_form": report.venue_form_score,
            "opposition_form": report.opposition_form_score,
            "pitch_suitability": self._normalize_pitch_score(report.pitch_suitability_mult),
            "expected_batting_opportunity": report.expected_opportunity_pct,
            "expected_bowling_opportunity": report.expected_opportunity_pct,
            "consistency": report.consistency_score,
            "matchup": report.matchup_score,
            "historical_performance": max(report.career_form_score, report.career_trajectory_score),
            "team_probability": report.expected_opportunity_pct,
        }
        report.final_score = self._stage_final_score(
            additive_scores, report.pitch_suitability_mult, report.weather_suitability_mult, report.toss_context_mult
        )

        # Availability HARD OVERRIDE — chahe stats kitne bhi acche ho
        if report.availability_status == "out":
            report.final_score = round(min(report.final_score, 15.0), 2)
        elif report.availability_status == "doubtful":
            report.final_score = round(report.final_score * 0.75, 2)

        report.confidence = self._confidence_label(additive_scores)

        report.summary = (
            f"{player_name} ({resolved_role}) → Final Score {report.final_score}/100 "
            f"[{report.confidence} confidence] | Projected ~{report.fantasy_projection_pts} fantasy pts "
            f"(range {report.floor_pts}-{report.ceiling_pts}) | Playing chance {report.expected_opportunity_pct:.0f}%"
        )
        report.narrative = self._generate_narrative(report)

        if use_cache and self._cache is not None:
            self._cache.set(cache_key, report)

        return report

    def rank_players(
        self,
        team: str,
        opponent_team: str,
        venue: str = "Unknown",
        city: Optional[str] = None,
        match_type: Optional[str] = None,
        players: Optional[List[str]] = None,
        toss_winner: Optional[str] = None,
        toss_decision: Optional[str] = None,
    ) -> List[PlayerIntelligenceReport]:
        """
        Poore squad (team) ke liye — final_score ke descending order mein
        sorted reports. `players` na diya jaye to squad auto-resolve hota hai.
        """
        if players is None and self.ai_features_ok:
            squads = _safe(resolve_team_squads, team, opponent_team, venue)
            players = (squads or {}).get("team1_players", [])
        players = players or []

        opp_players_cache: Optional[List[Dict[str, str]]] = None
        if self.ai_features_ok and opponent_team:
            squads = _safe(resolve_team_squads, team, opponent_team, venue)
            opp_names = (squads or {}).get("team2_players", [])
            if opp_names:
                roles, _credits = _safe(_roles_and_credits, opp_names, default=({}, {}))
                opp_players_cache = [{"player_name": n, "role": roles.get(n, "BAT")} for n in opp_names]

        reports = []
        for name in players:
            reports.append(
                self.analyze_player(
                    player_name=name, team=team, opponent_team=opponent_team,
                    venue=venue, city=city, match_type=match_type,
                    opposition_players=opp_players_cache,
                    toss_winner=toss_winner, toss_decision=toss_decision,
                )
            )
        reports.sort(key=lambda r: r.final_score, reverse=True)
        return reports

    # ── ADVANCED: MATCH-LEVEL ORCHESTRATION ─────────────────────────────────

    def analyze_match(
        self,
        team1: str,
        team2: str,
        venue: str = "Unknown",
        city: Optional[str] = None,
        match_type: Optional[str] = None,
        toss_winner: Optional[str] = None,
        toss_decision: Optional[str] = None,
        top_n_captain_pool: int = 6,
    ) -> Dict[str, Any]:
        """
        Poora match ek call mein analyze karo:
          - Dono teams ke squads rank karo (final_score ke basis par)
          - Combined pool se captain/vice-captain recommend karo
          - Cross-team differentials nikalo (low-ownership-style hidden gems —
            yahan "high final_score but low expected_opportunity" wale players)
          - Ek match-level summary text banao

        Ye function hi asli "central intelligence layer" ka demonstration
        hai — sab kuch is ek engine se compute hota hai, alag-alag jagah
        duplicate logic nahi likhna padta.
        """
        team1_reports = self.rank_players(
            team=team1, opponent_team=team2, venue=venue, city=city,
            match_type=match_type, toss_winner=toss_winner, toss_decision=toss_decision,
        )
        team2_reports = self.rank_players(
            team=team2, opponent_team=team1, venue=venue, city=city,
            match_type=match_type, toss_winner=toss_winner, toss_decision=toss_decision,
        )

        combined = team1_reports + team2_reports
        combined.sort(key=lambda r: r.final_score, reverse=True)

        # Captain/VC recommendation — top pool mein se available players
        captain_pool = [r for r in combined if r.availability_status == "available"][:top_n_captain_pool]
        captain = captain_pool[0] if captain_pool else (combined[0] if combined else None)
        vice_captain = captain_pool[1] if len(captain_pool) > 1 else (combined[1] if len(combined) > 1 else None)

        # Differentials — high score, lekin kam playing-probability wale
        # players (jo generic ownership-based selection mein miss ho jaate)
        differentials = [
            r for r in combined
            if r.final_score >= 60 and r.expected_opportunity_pct < 60 and r.availability_status == "available"
        ]
        differentials.sort(key=lambda r: r.final_score, reverse=True)

        # Availability alerts — injured/doubtful high-value players
        alerts = [r for r in combined if r.availability_status != "available"]

        summary_lines = [
            f"{team1} vs {team2} @ {venue}: {len(combined)} players analyzed.",
        ]
        if captain:
            summary_lines.append(
                f"Suggested Captain: {captain.player_name} ({captain.team}) — score {captain.final_score}."
            )
        if vice_captain:
            summary_lines.append(
                f"Suggested Vice-Captain: {vice_captain.player_name} ({vice_captain.team}) — score {vice_captain.final_score}."
            )
        if differentials:
            summary_lines.append(
                f"{len(differentials)} differential pick(s) found (high score, low ownership-risk)."
            )
        if alerts:
            summary_lines.append(f"⚠️ {len(alerts)} availability alert(s) — check injury/exclusion notes.")

        return {
            "team1": team1,
            "team2": team2,
            "venue": venue,
            "team1_ranked": [r.stage_breakdown() for r in team1_reports],
            "team2_ranked": [r.stage_breakdown() for r in team2_reports],
            "captain_recommendation": captain.stage_breakdown() if captain else None,
            "vice_captain_recommendation": vice_captain.stage_breakdown() if vice_captain else None,
            "differentials": [r.stage_breakdown() for r in differentials[:5]],
            "availability_alerts": [r.stage_breakdown() for r in alerts],
            "summary": " ".join(summary_lines),
        }

    def clear_cache(self) -> None:
        if self._cache is not None:
            self._cache.clear()


# ─────────────────────────────────────────────────────────────────────────────
# CONVENIENCE MODULE-LEVEL FUNCTIONS (chat_assistant.py / api.py se easy call)
# ─────────────────────────────────────────────────────────────────────────────

_ENGINE_SINGLETON: Optional[PlayerIntelligenceEngine] = None


def get_engine() -> PlayerIntelligenceEngine:
    global _ENGINE_SINGLETON
    if _ENGINE_SINGLETON is None:
        _ENGINE_SINGLETON = PlayerIntelligenceEngine()
    return _ENGINE_SINGLETON


def get_player_intelligence(
    player_name: str,
    team: str,
    opponent_team: str,
    venue: str = "Unknown",
    city: Optional[str] = None,
    match_type: Optional[str] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
) -> Dict[str, Any]:
    """Ek single call se player ka poora intelligence report (dict form) lo."""
    report = get_engine().analyze_player(
        player_name=player_name, team=team, opponent_team=opponent_team,
        venue=venue, city=city, match_type=match_type,
        toss_winner=toss_winner, toss_decision=toss_decision,
    )
    return report.stage_breakdown()


def rank_squad_intelligence(
    team: str,
    opponent_team: str,
    venue: str = "Unknown",
    city: Optional[str] = None,
    match_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Poore squad ka ranked intelligence report (list of dicts)."""
    reports = get_engine().rank_players(
        team=team, opponent_team=opponent_team, venue=venue, city=city, match_type=match_type,
    )
    return [r.stage_breakdown() for r in reports]


def get_match_intelligence(
    team1: str,
    team2: str,
    venue: str = "Unknown",
    city: Optional[str] = None,
    match_type: Optional[str] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
) -> Dict[str, Any]:
    """Poore match ka intelligence report — captain/vc/differentials/alerts sab ek saath."""
    return get_engine().analyze_match(
        team1=team1, team2=team2, venue=venue, city=city, match_type=match_type,
        toss_winner=toss_winner, toss_decision=toss_decision,
    )


# ─────────────────────────────────────────────────────────────────────────────
# SELF-TEST (sirf direct run karne par chalega: `python player_intelligence_engine.py`)
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("PlayerIntelligenceEngine module status:")
    print(f"  stats.py available:              {_HAS_STATS}")
    print(f"  pitch_engine.py available:       {_HAS_PITCH}")
    print(f"  ai_features.py available:        {_HAS_AI_FEATURES}")
    print(f"  historical_analysis.py available:{_HAS_HISTORICAL}")
    print(f"  fantasy_team.py available:       {_HAS_FANTASY_TEAM}")
    print(f"  advanced_fantasy.py available:   {_HAS_ADVANCED_FANTASY}")

    try:
        engine = PlayerIntelligenceEngine()
        report = engine.analyze_player(
            player_name="V Kohli", team="India", opponent_team="Pakistan",
            venue="Dubai International Stadium", city="Dubai", match_type="T20",
        )
        print("\n--- Sample analyze_player() output ---")
        print(report.summary)
        print(report.narrative)
    except Exception as e:
        print(f"\nSelf-test skipped (DB likely not connected in this environment): {e}")

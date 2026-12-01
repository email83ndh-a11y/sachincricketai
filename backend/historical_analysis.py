"""
historical_analysis.py — Historical Analysis Engine v1.0
Cricket AI Project

IS FILE KA KAAM:
  Purani match history se 3 cheezein analyze karta hai:

  1. BATSMAN vs BOWLER H2H
     → Kohli ne Bumrah ke against kitne runs, kya SR, kaun dominant?

  2. PLAYER vs PITCH TYPE
     → Batting pitch pe avg 45, Spin pitch pe avg 18?
     → Yeh batata hai ki is pitch pe is player ko lagana chahiye ya nahi

  3. PLAYER vs VENUE
     → Wankhede pe avg 67 vs Chepauk pe avg 31

  4. FANTASY SCORE PREDICTOR (MAIN OUTPUT)
     → Teeno ko combine karke ek final fantasy score nikalta hai
     → Best 11 players suggest karta hai

USAGE:
  from historical_analysis import HistoricalAnalysisEngine

  engine = HistoricalAnalysisEngine()

  # Ek match ke liye best team
  result = engine.analyze_match(
      team1="Mumbai Indians",
      team2="Chennai Super Kings",
      venue="Wankhede Stadium",
      pitch_type="BATTING"
  )

  print(result["best_xi"])
  print(result["captain_pick"])
  print(result["key_matchups"])

INTEGRATES WITH:
  stats.py    → batsman_vs_bowler(), batting_at_venue(), bowling_at_venue(),
                batting_by_phase(), bowling_by_phase(), batting_recent_form()
  database.py → get_connection()
"""

from __future__ import annotations

import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

# ── Internal imports ──────────────────────────────────────────────────────────
try:
    from database import get_connection, release_connection, _PGCompatConnection

    def _get_conn():
        """Pool se sqlite-style .execute() wala connection lo (raw
        get_connection() ke paas .execute() nahi hota, aur .close() call
        karne se connection pool se permanently destroy ho jaata tha —
        isliye yahan bhi stats.py/pitch_engine.py jaisa hi wrapper use karo)."""
        raw = get_connection()
        raw.autocommit = True
        return _PGCompatConnection(raw)

    def _close_conn(conn):
        try:
            release_connection(conn._conn)
        except Exception:
            pass

    _DB_OK = True
except ImportError:
    _DB_OK = False

try:
    from backend.stats import (
        batsman_vs_bowler,
        batting_at_venue,
        batting_by_phase,
        batting_career,
        batting_recent_form,
        bowling_at_venue,
        bowling_by_phase,
        bowling_career,
        bowling_recent_form,
        venue_stats,
    )

    _STATS_OK = True
except ImportError:
    _STATS_OK = False

logger = logging.getLogger("historical_analysis")
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s | %(levelname)s | [HA] %(message)s"
)

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

# Pitch type → which stats matter more
PITCH_ROLE_WEIGHTS = {
    "BATTING": {"BAT": 1.35, "WK": 1.20, "AR": 1.10, "BOWL": 0.75},
    "BOWLING": {"BAT": 0.78, "WK": 0.88, "AR": 1.00, "BOWL": 1.35},
    "SPIN": {"BAT": 0.85, "WK": 0.92, "AR": 1.05, "BOWL": 1.30},
    "PACE": {"BAT": 0.82, "WK": 0.90, "AR": 1.00, "BOWL": 1.32},
    "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
}

# Fantasy score weights — teeno factors ka contribution
SCORE_WEIGHTS = {
    "venue_history": 0.30,  # Venue pe past performance
    "h2h_matchup": 0.25,  # Batsman vs Bowler H2H
    "recent_form": 0.30,  # Last 5 matches form
    "career_baseline": 0.15,  # Career average
}

# Dream11 scoring (reference)
D11_SCORING = {
    "run": 1.0,
    "boundary_4": 1.0,
    "boundary_6": 2.0,
    "half_century": 8.0,
    "century": 16.0,
    "duck": -2.0,
    "wicket": 25.0,
    "lbw_bowled_bonus": 8.0,
    "3wkt_bonus": 4.0,
    "4wkt_bonus": 8.0,
    "5wkt_bonus": 16.0,
    "maiden": 4.0,
    "playing_xi": 4.0,
}

# Dream11 team constraints
TEAM_CONSTRAINTS = {
    "total_players": 11,
    "max_from_one_team": 7,
    "min_from_one_team": 4,
    "min_bat": 3,
    "max_bat": 6,
    "min_bowl": 3,
    "max_bowl": 6,
    "min_ar": 1,
    "wk_count": 1,
    "max_credits": 100.0,
}


# ─────────────────────────────────────────────────────────────────────────────
# DATA CLASSES
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class PlayerAnalysis:
    """Ek player ka poora analysis result."""

    player_name: str
    role: str  # BAT / BOWL / AR / WK
    team: str
    credits: float

    # Score components (0-100 scale)
    venue_score: float = 0.0  # Venue pe historical performance
    h2h_score: float = 0.0  # H2H matchup advantage/disadvantage
    form_score: float = 0.0  # Recent form (last 5 matches)
    career_score: float = 0.0  # Career baseline

    # Final composite score (fantasy expected points)
    fantasy_score: float = 0.0
    pitch_multiplier: float = 1.0

    # Human-readable insights
    venue_insight: str = ""  # "Wankhede pe avg 67, 5 innings"
    h2h_insight: str = ""  # "Bumrah ke against: 45 runs, bowler dominant"
    form_insight: str = ""  # "Last 5: 67, 23, 45, 12, 89 — Hot form"
    pitch_insight: str = ""  # "Batting pitch pe SR 165 — ideal"

    # Captain/VC flags
    is_captain_pick: bool = False
    is_vc_pick: bool = False
    is_differential: bool = False
    captain_reason: str = ""

    # Raw data for UI
    recent_scores: List[int] = field(default_factory=list)
    venue_avg: float = 0.0
    career_avg: float = 0.0
    h2h_dominance: str = "unknown"  # batsman_dominates / even / bowler_dominates

    def to_dict(self) -> Dict[str, Any]:
        return {
            "player_name": self.player_name,
            "role": self.role,
            "team": self.team,
            "credits": self.credits,
            "fantasy_score": round(self.fantasy_score, 1),
            "score_breakdown": {
                "venue": round(self.venue_score, 1),
                "h2h": round(self.h2h_score, 1),
                "form": round(self.form_score, 1),
                "career": round(self.career_score, 1),
                "pitch_mult": round(self.pitch_multiplier, 2),
            },
            "insights": {
                "venue": self.venue_insight,
                "h2h": self.h2h_insight,
                "form": self.form_insight,
                "pitch": self.pitch_insight,
            },
            "is_captain_pick": self.is_captain_pick,
            "is_vc_pick": self.is_vc_pick,
            "is_differential": self.is_differential,
            "captain_reason": self.captain_reason,
            "recent_scores": self.recent_scores,
            "venue_avg": round(self.venue_avg, 1),
            "career_avg": round(self.career_avg, 1),
            "h2h_dominance": self.h2h_dominance,
        }


@dataclass
class MatchupReport:
    """Kisi ek batsman-bowler pairing ka H2H report."""

    batsman: str
    bowler: str
    runs: int = 0
    balls: int = 0
    dismissals: int = 0
    strike_rate: float = 0.0
    average: float = 0.0
    dot_pct: float = 0.0
    boundary_pct: float = 0.0
    dominance: str = "unknown"
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "batsman": self.batsman,
            "bowler": self.bowler,
            "runs": self.runs,
            "balls": self.balls,
            "dismissals": self.dismissals,
            "strike_rate": self.strike_rate,
            "average": self.average,
            "dot_pct": self.dot_pct,
            "boundary_pct": self.boundary_pct,
            "dominance": self.dominance,
            "summary": self.summary,
        }


@dataclass
class MatchAnalysisResult:
    """Ek poore match ka analysis result."""

    team1: str
    team2: str
    venue: str
    pitch_type: str

    # All players scored
    all_players: List[PlayerAnalysis] = field(default_factory=list)

    # Best XI recommendation
    best_xi: List[PlayerAnalysis] = field(default_factory=list)

    # Captain/VC picks
    captain_pick: Optional[PlayerAnalysis] = None
    vc_pick: Optional[PlayerAnalysis] = None
    top_3_captains: List[Dict] = field(default_factory=list)

    # Key matchups (dangerous/exploitable ones)
    key_matchups: List[MatchupReport] = field(default_factory=list)

    # Differentials (low-ownership, high-upside)
    differentials: List[PlayerAnalysis] = field(default_factory=list)

    # Venue summary
    venue_summary: Dict[str, Any] = field(default_factory=dict)

    # Analysis notes
    analysis_notes: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "match": {
                "team1": self.team1,
                "team2": self.team2,
                "venue": self.venue,
                "pitch_type": self.pitch_type,
            },
            "best_xi": [p.to_dict() for p in self.best_xi],
            "captain_pick": self.captain_pick.to_dict() if self.captain_pick else None,
            "vc_pick": self.vc_pick.to_dict() if self.vc_pick else None,
            "top_3_captains": self.top_3_captains,
            "key_matchups": [m.to_dict() for m in self.key_matchups],
            "differentials": [p.to_dict() for p in self.differentials],
            "venue_summary": self.venue_summary,
            "all_players": [p.to_dict() for p in self.all_players],
            "analysis_notes": self.analysis_notes,
        }


# ─────────────────────────────────────────────────────────────────────────────
# HELPER FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────


def _safe(n: float, d: float, default: float = 0.0) -> float:
    return n / d if d else default


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _batting_fantasy_estimate(
    avg_runs: float, avg_sr: float, avg_fours: float = 0, avg_sixes: float = 0
) -> float:
    """Career stats se expected Dream11 batting points estimate karo."""
    pts = avg_runs * D11_SCORING["run"]
    pts += avg_fours * D11_SCORING["boundary_4"]
    pts += avg_sixes * D11_SCORING["boundary_6"]

    if avg_runs >= 50:
        pts += D11_SCORING["century"] * 0.12
    elif avg_runs >= 35:
        pts += D11_SCORING["half_century"] * 0.22
    elif avg_runs >= 20:
        pts += D11_SCORING["half_century"] * 0.07

    if avg_sr >= 170:
        pts += 6.0
    elif avg_sr >= 150:
        pts += 4.0
    elif avg_sr >= 130:
        pts += 2.0
    elif 0 < avg_sr < 70:
        pts -= 6.0

    duck_prob = max(0.0, 0.12 - avg_runs * 0.002)
    pts += duck_prob * D11_SCORING["duck"]
    pts += D11_SCORING["playing_xi"]
    return round(_clamp(pts, 4.0, 140.0), 1)


def _bowling_fantasy_estimate(
    avg_wickets: float, avg_economy: float, avg_maidens: float = 0
) -> float:
    """Career stats se expected Dream11 bowling points estimate karo."""
    pts = avg_wickets * D11_SCORING["wicket"]
    pts += avg_wickets * 0.25 * D11_SCORING["lbw_bowled_bonus"]
    pts += avg_maidens * D11_SCORING["maiden"]

    if avg_wickets >= 2.0:
        pts += D11_SCORING["5wkt_bonus"] * 0.04
        pts += D11_SCORING["4wkt_bonus"] * 0.10
        pts += D11_SCORING["3wkt_bonus"] * 0.18
    elif avg_wickets >= 1.5:
        pts += D11_SCORING["3wkt_bonus"] * 0.12

    if avg_economy < 5.0:
        pts += 6.0
    elif avg_economy < 6.0:
        pts += 4.0
    elif avg_economy < 7.0:
        pts += 2.0
    elif avg_economy > 10.0:
        pts -= 6.0
    elif avg_economy > 9.0:
        pts -= 4.0
    elif avg_economy > 8.0:
        pts -= 2.0

    pts += D11_SCORING["playing_xi"]
    return round(_clamp(pts, 4.0, 120.0), 1)


def _form_to_score(recent_scores: List[int], role: str) -> Tuple[float, str]:
    """
    Recent form ko 0-100 score mein convert karo.
    Returns (score, insight_string)
    """
    if not recent_scores:
        return 0.0, "No recent data"

    # Weighted avg — recent match ko zyada weight
    weights = [1.0 / (i + 1) for i in range(len(recent_scores))]
    weighted_avg = _safe(
        sum(s * w for s, w in zip(recent_scores, weights)), sum(weights)
    )

    # Normalize to 0-100 (100 runs = full score for batsman)
    if role in ("BAT", "WK", "AR"):
        score = _clamp(weighted_avg / 100.0 * 100.0, 0.0, 100.0)
    else:
        # Bowlers: runs per wicket inverted (acha matlab kam runs)
        score = _clamp(weighted_avg, 0.0, 100.0)

    # Form trend label
    last_3 = recent_scores[:3]
    avg_last3 = sum(last_3) / len(last_3) if last_3 else 0
    if avg_last3 > 45:
        label = "🔥 Excellent form"
    elif avg_last3 > 25:
        label = "✅ Good form"
    elif avg_last3 > 10:
        label = "⚠️ Average form"
    else:
        label = "❌ Poor form"

    scores_str = ", ".join(str(s) for s in recent_scores[:5])
    insight = f"Last {len(recent_scores[:5])} scores: {scores_str} — {label}"

    return score, insight


# ─────────────────────────────────────────────────────────────────────────────
# MAIN ENGINE
# ─────────────────────────────────────────────────────────────────────────────


class HistoricalAnalysisEngine:
    """
    Main engine jo historical data se fantasy team banata hai.

    KAISE KAAM KARTA HAI:
      1. Dono teams ke players fetch karo DB se
      2. Har player ke liye:
         a. Venue pe performance check karo
         b. H2H matchups analyze karo (batsman vs opposition bowlers)
         c. Recent form dekho (last 5 matches)
         d. Career baseline lo
      3. Teeno ko combine karke fantasy_score nikalo
      4. Pitch multiplier lagao (batting pitch → batters ko boost)
      5. Best XI select karo (Dream11 constraints ke saath)
      6. Captain/VC suggest karo
    """

    def __init__(self):
        self._db_available = _DB_OK
        self._stats_available = _STATS_OK
        if not _STATS_OK:
            logger.warning("stats.py not found — limited analysis")

    # ─── STEP 1: VENUE ANALYSIS ───────────────────────────────────────────────

    def _analyze_venue(
        self, player_name: str, role: str, venue: str
    ) -> Tuple[float, float, str]:
        """
        Player ka venue pe historical performance analyze karo.
        Returns: (score_0_to_100, venue_avg, insight_string)
        """
        if not self._stats_available:
            return 0.0, 0.0, "Stats unavailable"

        try:
            if role in ("BAT", "WK", "AR"):
                data = batting_at_venue(player_name, venue)
                if "error" in data:
                    return 0.0, 0.0, f"No venue data at {venue}"

                avg = data.get("average", 0.0)
                sr = data.get("strike_rate", 0.0)
                inn = data.get("innings", 0)
                highest = data.get("highest", 0)

                # Score: avg aur SR dono consider karo
                bat_pts = _batting_fantasy_estimate(avg, sr)
                score = _clamp(bat_pts, 0.0, 100.0)

                insight = (
                    f"{venue} pe {inn} innings: avg {avg:.0f}, "
                    f"SR {sr:.0f}, highest {highest}"
                )
                return score, avg, insight

            else:  # BOWL
                data = bowling_at_venue(player_name, venue)
                if "error" in data:
                    return 0.0, 0.0, f"No bowling data at {venue}"

                wkts = data.get("wickets", 0)
                econ = data.get("economy", 8.0)
                avg = data.get("average", 0.0)
                inn = data.get("innings", 0)

                avg_wkts_per_match = _safe(wkts, inn) if inn else 0.0
                bowl_pts = _bowling_fantasy_estimate(avg_wkts_per_match, econ)
                score = _clamp(bowl_pts, 0.0, 100.0)

                insight = (
                    f"{venue} pe {inn} matches: {wkts} wickets, "
                    f"eco {econ:.1f}, avg {avg:.0f}"
                )
                return score, avg_wkts_per_match * 25, insight

        except Exception as e:
            logger.debug(f"_analyze_venue({player_name}, {venue}): {e}")
            return 0.0, 0.0, "Error fetching venue data"

    # ─── STEP 2: H2H MATCHUP ANALYSIS ────────────────────────────────────────

    def _analyze_h2h(
        self, player_name: str, role: str, opposition_players: List[Dict]
    ) -> Tuple[float, str, str]:
        """
        Player ka opposition ke against H2H analyze karo.
        Returns: (score, dominance_label, insight_string)

        BAT/WK: Opposite team ke bowlers ke against kitne runs
        BOWL:   Opposite team ke batsmen ke against kitne wickets
        """
        if not self._stats_available:
            return 0.0, "unknown", "H2H data unavailable"

        h2h_bonus = 0.0
        matchup_details = []
        balls_threshold = 6  # Minimum balls for H2H to be meaningful

        try:
            if role in ("BAT", "WK", "AR"):
                # Opposition ke bowlers ke against check karo
                opp_bowlers = [
                    p for p in opposition_players if p.get("role") in ("BOWL", "AR")
                ][:5]

                for bowler in opp_bowlers:
                    h2h = batsman_vs_bowler(player_name, bowler["player_name"])
                    if "error" in h2h or h2h.get("balls", 0) < balls_threshold:
                        continue

                    dom = h2h.get("dominance", "even")
                    sr = h2h.get("strike_rate", 0)
                    runs = h2h.get("runs", 0)
                    dis = h2h.get("dismissals", 0)

                    if dom == "batsman_dominates":
                        h2h_bonus += 5.0
                        matchup_details.append(
                            f"vs {bowler['player_name']}: dominates ({runs}r, SR {sr:.0f})"
                        )
                    elif dom == "batsman_slight_edge":
                        h2h_bonus += 2.5
                        matchup_details.append(
                            f"vs {bowler['player_name']}: slight edge ({runs}r)"
                        )
                    elif dom == "bowler_dominates":
                        h2h_bonus -= 4.0
                        matchup_details.append(
                            f"vs {bowler['player_name']}: danger ({dis} times out)"
                        )
                    elif dom == "bowler_slight_edge":
                        h2h_bonus -= 2.0

            else:  # BOWL / AR
                # Opposition ke batsmen ke against check karo
                opp_batters = [
                    p
                    for p in opposition_players
                    if p.get("role") in ("BAT", "WK", "AR")
                ][:5]

                for batter in opp_batters:
                    h2h = batsman_vs_bowler(batter["player_name"], player_name)
                    if "error" in h2h or h2h.get("balls", 0) < balls_threshold:
                        continue

                    dom = h2h.get("dominance", "even")
                    wkts = h2h.get("dismissals", 0)
                    runs = h2h.get("runs", 0)

                    if dom == "bowler_dominates":
                        h2h_bonus += 5.0
                        matchup_details.append(
                            f"vs {batter['player_name']}: dominates ({wkts} dismissals)"
                        )
                    elif dom == "bowler_slight_edge":
                        h2h_bonus += 2.5
                        matchup_details.append(
                            f"vs {batter['player_name']}: slight edge"
                        )
                    elif dom == "batsman_dominates":
                        h2h_bonus -= 3.0
                        matchup_details.append(
                            f"vs {batter['player_name']}: gets hit ({runs} runs)"
                        )

        except Exception as e:
            logger.debug(f"_analyze_h2h({player_name}): {e}")
            return 0.0, "unknown", "H2H analysis error"

        # Normalize bonus to 0-100 range
        h2h_score = _clamp(50.0 + h2h_bonus * 4, 0.0, 100.0)

        if h2h_bonus > 8:
            dominance = (
                "batsman_dominates" if role in ("BAT", "WK") else "bowler_dominates"
            )
        elif h2h_bonus > 3:
            dominance = "slight_edge"
        elif h2h_bonus < -6:
            dominance = "opponent_dominates"
        else:
            dominance = "even"

        if matchup_details:
            insight = " | ".join(matchup_details[:3])
        else:
            insight = "Insufficient H2H data (< 6 balls faced)"

        return h2h_score, dominance, insight

    # ─── STEP 3: RECENT FORM ANALYSIS ────────────────────────────────────────

    def _analyze_form(
        self, player_name: str, role: str
    ) -> Tuple[float, List[int], str]:
        """
        Last 5 matches ki performance analyze karo.
        Returns: (score_0_to_100, recent_scores_list, insight_string)
        """
        if not self._stats_available:
            return 0.0, [], "Form data unavailable"

        try:
            if role in ("BAT", "WK", "AR"):
                data = batting_recent_form(player_name, last_n=5)
                if "error" in data:
                    return 0.0, [], "No recent batting data"

                scores = data.get("scores", [])
                score, insight = _form_to_score(scores, role)

                # Phase specialist bonus
                phase_data = batting_by_phase(player_name)
                if "error" not in phase_data:
                    phases = phase_data.get("phases", {})
                    strongest = phases.get("strongest_phase", "")
                    if strongest:
                        insight += f" | Best phase: {strongest}"

                return score, scores, insight

            else:  # BOWL / AR
                data = bowling_recent_form(player_name, last_n=5)
                if "error" in data:
                    return 0.0, [], "No recent bowling data"

                wickets = data.get("wickets", [])
                econ = data.get("economy_rate", 8.0)
                avg_wkts = data.get("avg_wickets_per_match", 0.0)

                # Convert wickets to a score
                wkt_score = _clamp(avg_wkts * 35, 0.0, 100.0)
                econ_bonus = 0.0
                if econ < 6.0:
                    econ_bonus = 15.0
                elif econ < 7.5:
                    econ_bonus = 8.0
                elif econ > 9.5:
                    econ_bonus = -10.0

                score = _clamp(wkt_score + econ_bonus, 0.0, 100.0)
                wkts_str = ", ".join(str(w) for w in wickets[:5])

                label = (
                    "🔥 Hot"
                    if avg_wkts >= 2
                    else ("✅ Good" if avg_wkts >= 1.2 else "⚠️ Inconsistent")
                )
                insight = f"Last 5 wickets: {wkts_str} | Avg {avg_wkts:.1f}/match, Eco {econ:.1f} — {label}"

                return score, wickets, insight

        except Exception as e:
            logger.debug(f"_analyze_form({player_name}): {e}")
            return 0.0, [], "Form analysis error"

    # ─── STEP 4: CAREER BASELINE ──────────────────────────────────────────────

    def _analyze_career(self, player_name: str, role: str) -> Tuple[float, float, str]:
        """
        Career stats se baseline score nikalo.
        Returns: (score_0_to_100, career_avg, insight_string)
        """
        if not self._stats_available:
            return 0.0, 0.0, "Career data unavailable"

        try:
            if role in ("BAT", "WK"):
                data = batting_career(player_name)
                if "error" in data:
                    return 0.0, 0.0, "No career batting data"

                avg = data.get("average", 0.0)
                sr = data.get("strike_rate", 0.0)
                inn = data.get("innings", 0)
                fours = _safe(data.get("fours", 0), inn) if inn else 0
                sixes = _safe(data.get("sixes", 0), inn) if inn else 0

                pts = _batting_fantasy_estimate(avg, sr, fours, sixes)
                score = _clamp(pts, 0.0, 100.0)
                insight = f"Career: avg {avg:.0f}, SR {sr:.0f}, {inn} innings"
                return score, avg, insight

            elif role == "BOWL":
                data = bowling_career(player_name)
                if "error" in data:
                    return 0.0, 0.0, "No career bowling data"

                wkts = data.get("wickets", 0)
                inn = data.get("innings", 1)
                econ = data.get("economy", 8.0)
                avg_wkts = _safe(wkts, inn)
                maidens = _safe(data.get("maidens", 0), inn)

                pts = _bowling_fantasy_estimate(avg_wkts, econ, maidens)
                score = _clamp(pts, 0.0, 100.0)
                insight = (
                    f"Career: {wkts} wkts in {inn} matches, "
                    f"eco {econ:.1f}, avg wkts/match {avg_wkts:.1f}"
                )
                return score, avg_wkts * 25, insight

            else:  # AR
                bat_data = batting_career(player_name)
                bowl_data = bowling_career(player_name)

                bat_avg = (
                    bat_data.get("average", 0.0) if "error" not in bat_data else 0.0
                )
                bat_sr = (
                    bat_data.get("strike_rate", 0.0) if "error" not in bat_data else 0.0
                )
                bowl_wkts = (
                    _safe(bowl_data.get("wickets", 0), bowl_data.get("innings", 1))
                    if "error" not in bowl_data
                    else 0.0
                )
                bowl_econ = (
                    bowl_data.get("economy", 8.0) if "error" not in bowl_data else 8.0
                )

                bat_pts = _batting_fantasy_estimate(bat_avg, bat_sr)
                bowl_pts = _bowling_fantasy_estimate(bowl_wkts, bowl_econ)
                pts = bat_pts * 0.55 + bowl_pts * 0.45
                score = _clamp(pts, 0.0, 100.0)

                insight = (
                    f"AR Career: Bat avg {bat_avg:.0f} | "
                    f"Bowl {bowl_wkts:.1f} wkts/match, eco {bowl_econ:.1f}"
                )
                return score, (bat_avg + bowl_wkts * 25) / 2, insight

        except Exception as e:
            logger.debug(f"_analyze_career({player_name}): {e}")
            return 0.0, 0.0, "Career analysis error"

    # ─── STEP 5: PITCH TYPE ANALYSIS ─────────────────────────────────────────

    def _pitch_specialist_check(
        self, player_name: str, role: str, pitch_type: str
    ) -> Tuple[float, str]:
        """
        Check karo ki player is specific pitch type pe specialist hai ya nahi.
        Returns: (multiplier, insight_string)

        Example:
          - Spinner on spin pitch → multiplier 1.3 + "Spin specialist"
          - Aggressive batsman on batting pitch → multiplier 1.2
          - Pace bowler on batting pitch → multiplier 0.8
        """
        base_mult = PITCH_ROLE_WEIGHTS.get(pitch_type, {}).get(role, 1.0)
        insight = f"Pitch multiplier for {role} on {pitch_type} pitch: {base_mult}x"

        if not self._stats_available:
            return base_mult, insight

        try:
            # Spin pitch → spinner ko extra bonus
            if pitch_type == "SPIN" and role in ("BOWL", "AR"):
                phase_data = bowling_by_phase(player_name)
                if "error" not in phase_data:
                    phases = phase_data.get("phases", {})
                    mid_dots = phases.get("middle", {}).get("dot_pct", 0)
                    if mid_dots > 40:
                        base_mult += 0.10
                        insight += " | High middle-overs dot% — spin specialist bonus"

            # Batting pitch → death hitter ko extra bonus
            if pitch_type == "BATTING" and role in ("BAT", "WK", "AR"):
                phase_data = batting_by_phase(player_name)
                if "error" not in phase_data:
                    phases = phase_data.get("phases", {})
                    death_sr = phases.get("death", {}).get("strike_rate", 0)
                    if death_sr > 160:
                        base_mult += 0.08
                        insight += f" | Death SR {death_sr:.0f} — finisher bonus"

        except Exception as e:
            logger.debug(f"_pitch_specialist_check({player_name}): {e}")

        return round(base_mult, 2), insight

    # ─── STEP 6: SCORE COMBINATION ────────────────────────────────────────────

    def _compute_fantasy_score(
        self,
        venue_score: float,
        h2h_score: float,
        form_score: float,
        career_score: float,
        pitch_mult: float,
    ) -> float:
        """
        Teeno components ko weights ke saath combine karo.
        Formula:
          raw = venue*0.30 + h2h*0.25 + form*0.30 + career*0.15
          final = raw * pitch_multiplier
        """
        w = SCORE_WEIGHTS
        raw = (
            venue_score * w["venue_history"]
            + h2h_score * w["h2h_matchup"]
            + form_score * w["recent_form"]
            + career_score * w["career_baseline"]
        )
        final = raw * pitch_mult
        return round(_clamp(final, 1.0, 100.0), 2)

    # ─── STEP 7: ANALYZE SINGLE PLAYER ───────────────────────────────────────

    def analyze_player(
        self,
        player: Dict[str, Any],
        venue: str,
        pitch_type: str,
        opposition_players: List[Dict],
    ) -> PlayerAnalysis:
        """
        Ek player ka poora analysis — sab 4 factors combine karo.
        """
        name = player["player_name"]
        role = player.get("role", "BAT")
        team = player.get("team", "")
        creds = float(player.get("credits", 8.0))

        # 1. Venue analysis
        venue_score, venue_avg, venue_insight = self._analyze_venue(name, role, venue)

        # 2. H2H matchup analysis
        h2h_score, h2h_dom, h2h_insight = self._analyze_h2h(
            name, role, opposition_players
        )

        # 3. Recent form
        form_score, recent_scores, form_insight = self._analyze_form(name, role)

        # 4. Career baseline
        career_score, career_avg, career_insight = self._analyze_career(name, role)

        # 5. Pitch multiplier
        pitch_mult, pitch_insight = self._pitch_specialist_check(name, role, pitch_type)

        # 6. Combine
        fantasy_score = self._compute_fantasy_score(
            venue_score, h2h_score, form_score, career_score, pitch_mult
        )

        return PlayerAnalysis(
            player_name=name,
            role=role,
            team=team,
            credits=creds,
            venue_score=venue_score,
            h2h_score=h2h_score,
            form_score=form_score,
            career_score=career_score,
            fantasy_score=fantasy_score,
            pitch_multiplier=pitch_mult,
            venue_insight=venue_insight,
            h2h_insight=h2h_insight,
            form_insight=form_insight,
            pitch_insight=pitch_insight,
            recent_scores=recent_scores[:5],
            venue_avg=venue_avg,
            career_avg=career_avg,
            h2h_dominance=h2h_dom,
        )

    # ─── STEP 8: KEY MATCHUPS ─────────────────────────────────────────────────

    def _find_key_matchups(
        self,
        team1_batters: List[Dict],
        team2_bowlers: List[Dict],
    ) -> List[MatchupReport]:
        """
        Important matchups identify karo:
        - Batsman dominates → use karo as captain
        - Bowler dominates → batsman ko avoid karo as captain
        """
        if not self._stats_available:
            return []

        reports = []
        for batter in team1_batters[:5]:
            for bowler in team2_bowlers[:4]:
                try:
                    h2h = batsman_vs_bowler(
                        batter["player_name"], bowler["player_name"]
                    )
                    if "error" in h2h or h2h.get("balls", 0) < 8:
                        continue

                    dom = h2h.get("dominance", "even")
                    if dom in ("even", "unknown"):
                        continue  # Only interesting matchups

                    runs = h2h.get("runs", 0)
                    sr = h2h.get("strike_rate", 0)
                    dis = h2h.get("dismissals", 0)
                    dot = h2h.get("dot_pct", 0)

                    if dom == "batsman_dominates":
                        summary = (
                            f"{batter['player_name']} hammers {bowler['player_name']}: "
                            f"{runs} runs, SR {sr:.0f} — pick {batter['player_name']} as C/VC"
                        )
                    elif dom == "batsman_slight_edge":
                        summary = (
                            f"{batter['player_name']} has edge over {bowler['player_name']}: "
                            f"{runs} runs in {h2h.get('balls', 0)} balls"
                        )
                    elif dom == "bowler_dominates":
                        summary = (
                            f"{bowler['player_name']} dangerous vs {batter['player_name']}: "
                            f"{dis} dismissals, {dot:.0f}% dots — avoid {batter['player_name']} as C"
                        )
                    else:
                        summary = f"{bowler['player_name']} slight edge vs {batter['player_name']}"

                    reports.append(
                        MatchupReport(
                            batsman=batter["player_name"],
                            bowler=bowler["player_name"],
                            runs=runs,
                            balls=h2h.get("balls", 0),
                            dismissals=dis,
                            strike_rate=sr,
                            average=h2h.get("average", 0),
                            dot_pct=dot,
                            boundary_pct=h2h.get("boundary_pct", 0),
                            dominance=dom,
                            summary=summary,
                        )
                    )
                except Exception:
                    continue

        # Sort: most extreme matchups first
        reports.sort(
            key=lambda r: abs(50 - (100 if "dominates" in r.dominance else 30)),
            reverse=True,
        )
        return reports[:8]

    # ─── STEP 9: BEST XI SELECTION ────────────────────────────────────────────

    def _select_best_xi(
        self,
        all_players: List[PlayerAnalysis],
        team1: str,
        team2: str,
    ) -> List[PlayerAnalysis]:
        """
        Fantasy score ke basis pe best 11 players select karo.
        Dream11 constraints follow karo:
          - 11 players total
          - 1 WK
          - 3-6 BAT
          - 3-6 BOWL
          - 1+ AR
          - Max 7 from one team
          - Max 100 credits
        """
        # Score ke basis pe sort karo
        sorted_players = sorted(
            all_players, key=lambda p: p.fantasy_score, reverse=True
        )

        selected: List[PlayerAnalysis] = []
        role_count = {"BAT": 0, "BOWL": 0, "AR": 0, "WK": 0}
        team_count = {team1: 0, team2: 0}
        total_credits = 0.0

        C = TEAM_CONSTRAINTS

        # WK pehle select karo (sirf 1 slot)
        for p in sorted_players:
            if p.role == "WK":
                selected.append(p)
                role_count["WK"] += 1
                team_count[p.team] = team_count.get(p.team, 0) + 1
                total_credits += p.credits
                break

        # Baaki players greedy select karo
        for p in sorted_players:
            if len(selected) >= 11:
                break
            if p in selected:
                continue

            r = p.role
            if r == "WK":
                continue  # WK already selected

            # Role constraints check
            if r == "BAT" and role_count["BAT"] >= C["max_bat"]:
                continue
            if r == "BOWL" and role_count["BOWL"] >= C["max_bowl"]:
                continue

            # Team constraint
            team_c = team_count.get(p.team, 0)
            if team_c >= C["max_from_one_team"]:
                continue

            # Credits check
            if total_credits + p.credits > C["max_credits"]:
                continue

            selected.append(p)
            role_count[r] = role_count.get(r, 0) + 1
            team_count[p.team] = team_c + 1
            total_credits += p.credits

        # Minimum constraints check — agar nahi poora hua toh relax karo
        if role_count.get("AR", 0) < C["min_ar"] and len(selected) < 11:
            # AR koi nahi mila, forcefully add best AR
            for p in sorted_players:
                if p.role == "AR" and p not in selected:
                    if len(selected) < 11:
                        selected.append(p)
                        break

        return selected[:11]

    # ─── STEP 10: CAPTAIN / VC SELECTION ─────────────────────────────────────

    def _select_captain_vc(
        self,
        best_xi: List[PlayerAnalysis],
        key_matchups: List[MatchupReport],
    ) -> Tuple[PlayerAnalysis, PlayerAnalysis, List[Dict]]:
        """
        Captain aur VC select karo.
        Logic:
          1. H2H mein dominant batsman → C preference
          2. Highest fantasy_score → C
          3. Form + venue combination → VC
        """
        if not best_xi:
            raise ValueError("Best XI empty — cannot select captain")

        # Matchup-favorable players ko boost do
        h2h_boost: Dict[str, float] = {}
        for m in key_matchups:
            if m.dominance == "batsman_dominates":
                h2h_boost[m.batsman] = h2h_boost.get(m.batsman, 0) + 8.0
            elif m.dominance == "batsman_slight_edge":
                h2h_boost[m.batsman] = h2h_boost.get(m.batsman, 0) + 3.0

        # Captain score = fantasy_score + h2h_boost + venue bonus
        def captain_score(p: PlayerAnalysis) -> float:
            base = p.fantasy_score
            base += h2h_boost.get(p.player_name, 0)
            if p.venue_score > 70:
                base += 5.0  # Venue pe consistent performer
            return base

        sorted_xi = sorted(best_xi, key=captain_score, reverse=True)

        captain = sorted_xi[0]
        vc = sorted_xi[1] if len(sorted_xi) > 1 else sorted_xi[0]

        captain.is_captain_pick = True
        vc.is_vc_pick = True

        # Reason generate karo
        cap_reason_parts = []
        if h2h_boost.get(captain.player_name, 0) > 5:
            cap_reason_parts.append("H2H mein dominant hai")
        if captain.venue_score > 70:
            cap_reason_parts.append(f"Venue pe strong (avg {captain.venue_avg:.0f})")
        if captain.form_score > 70:
            cap_reason_parts.append("Excellent recent form")
        captain.captain_reason = (
            " + ".join(cap_reason_parts) or "Top scorer in analysis"
        )

        top_3 = [
            {
                "player": p.player_name,
                "team": p.team,
                "role": p.role,
                "captain_score": round(captain_score(p), 1),
                "reason": (
                    f"H2H boost: +{h2h_boost.get(p.player_name, 0):.0f} | "
                    f"Venue: {p.venue_score:.0f}/100 | Form: {p.form_score:.0f}/100"
                ),
            }
            for p in sorted_xi[:3]
        ]

        return captain, vc, top_3

    # ─── MAIN: ANALYZE MATCH ─────────────────────────────────────────────────

    def analyze_match(
        self,
        team1: str,
        team2: str,
        venue: str,
        pitch_type: str = "BALANCED",
        match_id: Optional[int] = None,
    ) -> MatchAnalysisResult:
        """
        MAIN FUNCTION — Ek match ka poora analysis karo.

        Args:
            team1:       Team 1 ka naam
            team2:       Team 2 ka naam
            venue:       Match venue
            pitch_type:  BATTING / BOWLING / SPIN / PACE / BALANCED
            match_id:    Optional — specific match ke liye (DB se playing XI lene)

        Returns:
            MatchAnalysisResult — best XI, captain, matchups, insights
        """
        result = MatchAnalysisResult(
            team1=team1, team2=team2, venue=venue, pitch_type=pitch_type
        )
        notes = result.analysis_notes

        notes.append(f"Match: {team1} vs {team2} at {venue} ({pitch_type} pitch)")

        # ── Players fetch karo ──────────────────────────────────────────────
        squad = self._fetch_squad(match_id, team1, team2)
        if not squad:
            notes.append("⚠️ Squad data not found in DB — add data first")
            return result

        team1_players = [p for p in squad if p.get("team") == team1]
        team2_players = [p for p in squad if p.get("team") == team2]
        notes.append(
            f"Squad fetched: {len(team1_players)} + {len(team2_players)} players"
        )

        # ── Venue summary ───────────────────────────────────────────────────
        if self._stats_available:
            try:
                venue_data = venue_stats(venue)
                if "error" not in venue_data:
                    result.venue_summary = venue_data
                    avg1st = venue_data.get("avg_first_innings_score", 0)
                    bat_win = venue_data.get("bat_first_win_pct", 50)
                    strat = venue_data.get("recommended_strategy", "Unknown")
                    notes.append(
                        f"Venue: avg 1st innings {avg1st:.0f}, "
                        f"bat-first wins {bat_win:.0f}% — {strat}"
                    )
            except Exception:
                pass

        # ── Har player ka analysis ───────────────────────────────────────────
        all_analyzed: List[PlayerAnalysis] = []

        for player in team1_players:
            opp = team2_players  # Team1 players face Team2 bowlers/batters
            pa = self.analyze_player(player, venue, pitch_type, opp)
            all_analyzed.append(pa)

        for player in team2_players:
            opp = team1_players
            pa = self.analyze_player(player, venue, pitch_type, opp)
            all_analyzed.append(pa)

        result.all_players = sorted(
            all_analyzed, key=lambda p: p.fantasy_score, reverse=True
        )
        notes.append(f"Analysis complete: {len(all_analyzed)} players scored")

        # ── Key matchups find karo ───────────────────────────────────────────
        t1_batters = [p for p in team1_players if p.get("role") in ("BAT", "WK", "AR")]
        t2_bowlers = [p for p in team2_players if p.get("role") in ("BOWL", "AR")]
        result.key_matchups = self._find_key_matchups(t1_batters, t2_bowlers)

        # Reverse matchups bhi check karo
        t2_batters = [p for p in team2_players if p.get("role") in ("BAT", "WK", "AR")]
        t1_bowlers = [p for p in team1_players if p.get("role") in ("BOWL", "AR")]
        result.key_matchups += self._find_key_matchups(t2_batters, t1_bowlers)
        result.key_matchups = result.key_matchups[:8]  # Top 8 only

        notes.append(f"Key matchups identified: {len(result.key_matchups)}")

        # ── Best XI select karo ──────────────────────────────────────────────
        result.best_xi = self._select_best_xi(all_analyzed, team1, team2)
        notes.append(
            f"Best XI selected: "
            f"{sum(1 for p in result.best_xi if p.team == team1)} from {team1}, "
            f"{sum(1 for p in result.best_xi if p.team == team2)} from {team2}"
        )

        # ── Captain / VC ─────────────────────────────────────────────────────
        if result.best_xi:
            try:
                cap, vc, top3 = self._select_captain_vc(
                    result.best_xi, result.key_matchups
                )
                result.captain_pick = cap
                result.vc_pick = vc
                result.top_3_captains = top3
                notes.append(f"Captain: {cap.player_name} | VC: {vc.player_name}")
            except Exception as e:
                notes.append(f"Captain selection error: {e}")

        # ── Differentials ────────────────────────────────────────────────────
        result.differentials = [
            p
            for p in all_analyzed
            if p.form_score > 60 and p.career_score < 50 and p not in result.best_xi
        ][:3]

        if result.differentials:
            diff_names = ", ".join(p.player_name for p in result.differentials)
            notes.append(f"Differentials (high form, low ownership): {diff_names}")

        return result

    # ─── DB HELPER: FETCH SQUAD ───────────────────────────────────────────────

    def _fetch_squad(
        self, match_id: Optional[int], team1: str, team2: str
    ) -> List[Dict[str, Any]]:
        """
        DB se playing XI fetch karo.
        Agar match_id diya hai → specific match ke players
        Warna → recent matches se players fetch karo
        """
        if not self._db_available:
            logger.warning("DB unavailable — returning empty squad")
            return []

        conn = None
        try:
            conn = _get_conn()

            if match_id:
                rows = conn.execute(
                    """
                    SELECT DISTINCT
                        pms.player_name,
                        pms.team,
                        COALESCE(p.role, 'BAT')            AS role,
                        COALESCE(p.dream11_credit, 8.0)     AS credits
                    FROM player_match_stats pms
                    LEFT JOIN players p ON p.name = pms.player_name
                    WHERE pms.match_id = ?
                    ORDER BY pms.team, p.dream11_credit DESC
                """,
                    (match_id,),
                ).fetchall()
            else:
                # Recent match between these two teams se players fetch karo
                rows = conn.execute(
                    """
                    SELECT DISTINCT
                        pms.player_name,
                        pms.team,
                        COALESCE(p.role, 'BAT')            AS role,
                        COALESCE(p.dream11_credit, 8.0)     AS credits
                    FROM player_match_stats pms
                    LEFT JOIN players p ON p.name = pms.player_name
                    JOIN matches m ON pms.match_id = m.match_id
                    WHERE (m.team1 = ? AND m.team2 = ?)
                       OR (m.team1 = ? AND m.team2 = ?)
                    ORDER BY m.date DESC, pms.team, p.dream11_credit DESC
                    LIMIT 44
                """,
                    (team1, team2, team2, team1),
                ).fetchall()

            if not rows:
                return []

            squad = []
            seen = set()
            for r in rows:
                name = r["player_name"]
                if name in seen:
                    continue
                seen.add(name)

                role = r["role"] or "BAT"
                if role not in ("BAT", "WK", "AR", "BOWL"):
                    role = "BAT"

                squad.append(
                    {
                        "player_name": name,
                        "team": r["team"],
                        "role": role,
                        "credits": float(r["credits"] or 8.0),
                    }
                )

            return squad

        except Exception as e:
            logger.error(f"_fetch_squad error: {e}")
            return []
        finally:
            if conn is not None:
                _close_conn(conn)


# ─────────────────────────────────────────────────────────────────────────────
# CONVENIENCE FUNCTIONS (Direct use ke liye)
# ─────────────────────────────────────────────────────────────────────────────


def quick_player_report(player_name: str, role: str, venue: str) -> Dict[str, Any]:
    """
    Ek player ka quick 3-factor report.
    stats.py direct use karta hai — no DB needed.

    Usage:
        report = quick_player_report("V Kohli", "BAT", "Wankhede")
        print(report)
    """
    if not _STATS_OK:
        return {"error": "stats.py not available"}

    report: Dict[str, Any] = {
        "player": player_name,
        "role": role,
        "venue": venue,
    }

    # Venue performance
    if role in ("BAT", "WK", "AR"):
        ven = batting_at_venue(player_name, venue)
        report["venue_stats"] = ven if "error" not in ven else {"note": "No venue data"}
    else:
        ven = bowling_at_venue(player_name, venue)
        report["venue_stats"] = ven if "error" not in ven else {"note": "No venue data"}

    # Recent form
    if role in ("BAT", "WK", "AR"):
        form = batting_recent_form(player_name, last_n=5)
        report["recent_form"] = (
            {
                "scores": form.get("scores", []),
                "average": form.get("average", 0),
                "sr": form.get("strike_rate", 0),
            }
            if "error" not in form
            else {"note": "No form data"}
        )
    else:
        form = bowling_recent_form(player_name, last_n=5)
        report["recent_form"] = (
            {
                "wickets": form.get("wickets", []),
                "economy": form.get("economy_rate", 0),
                "avg_wkts": form.get("avg_wickets_per_match", 0),
            }
            if "error" not in form
            else {"note": "No form data"}
        )

    # Phase analysis
    if role in ("BAT", "WK", "AR"):
        phase = batting_by_phase(player_name)
        report["phase_analysis"] = (
            phase.get("phases", {}) if "error" not in phase else {}
        )
    else:
        phase = bowling_by_phase(player_name)
        report["phase_analysis"] = (
            phase.get("phases", {}) if "error" not in phase else {}
        )

    return report


def h2h_report(batsman: str, bowler: str) -> Dict[str, Any]:
    """
    Batsman vs Bowler ka detailed H2H report.

    Usage:
        report = h2h_report("V Kohli", "J Bumrah")
        print(report["dominance"])  # "batsman_dominates" / "bowler_dominates" / "even"
        print(report["summary"])
    """
    if not _STATS_OK:
        return {"error": "stats.py not available"}

    data = batsman_vs_bowler(batsman, bowler)
    if "error" in data:
        return data

    dom = data.get("dominance", "even")
    sr = data.get("strike_rate", 0)
    avg = data.get("average", 0)
    runs = data.get("runs", 0)
    dis = data.get("dismissals", 0)
    balls = data.get("balls", 0)

    if dom == "batsman_dominates":
        summary = f"{batsman} hammers {bowler}: {runs} runs in {balls} balls (SR {sr:.0f}) — {dis} times out"
    elif dom == "batsman_slight_edge":
        summary = f"{batsman} handles {bowler} well: avg {avg:.0f}, SR {sr:.0f}"
    elif dom == "bowler_dominates":
        summary = f"{bowler} is a nightmare for {batsman}: dismissed {dis} times, SR only {sr:.0f}"
    elif dom == "bowler_slight_edge":
        summary = (
            f"{bowler} has slight edge vs {batsman}: {dis} dismissals, SR {sr:.0f}"
        )
    else:
        summary = f"Even contest: {runs} runs in {balls} balls, {dis} dismissals"

    data["summary"] = summary
    data["fantasy_verdict"] = (
        f"{'Pick' if 'batsman' in dom else 'Avoid'} {batsman} as captain when facing {bowler}"
        if dom != "even"
        else f"Standard pick — no strong H2H advantage for {batsman} vs {bowler}"
    )
    return data


def pitch_player_fit(player_name: str, role: str, pitch_type: str) -> Dict[str, Any]:
    """
    Player ka pitch type ke saath fit kaise hai?

    Usage:
        fit = pitch_player_fit("Rashid Khan", "BOWL", "SPIN")
        print(fit["verdict"])  # "Excellent fit — Spin specialist on spin pitch"
    """
    mult = PITCH_ROLE_WEIGHTS.get(pitch_type, {}).get(role, 1.0)

    if mult >= 1.25:
        verdict_label = "Excellent fit"
    elif mult >= 1.10:
        verdict_label = "Good fit"
    elif mult >= 0.95:
        verdict_label = "Neutral"
    elif mult >= 0.85:
        verdict_label = "Below average"
    else:
        verdict_label = "Poor fit — avoid as captain"

    result: Dict[str, Any] = {
        "player": player_name,
        "role": role,
        "pitch_type": pitch_type,
        "multiplier": mult,
        "verdict": f"{verdict_label} — {role} on {pitch_type} pitch (x{mult})",
    }

    if _STATS_OK:
        try:
            if role in ("BAT", "WK", "AR"):
                phase = batting_by_phase(player_name)
                if "error" not in phase:
                    phases = phase.get("phases", {})
                    strongest = phases.get("strongest_phase", "unknown")
                    result["strongest_batting_phase"] = strongest
            else:
                phase = bowling_by_phase(player_name)
                if "error" not in phase:
                    phases = phase.get("phases", {})
                    best = phases.get("best_phase", "unknown")
                    result["best_bowling_phase"] = best
        except Exception:
            pass

    return result


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE TEST
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":

    logging.basicConfig(level=logging.INFO)

    print("\n" + "═" * 60)
    print("  HISTORICAL ANALYSIS ENGINE — TEST RUN")
    print("═" * 60)

    engine = HistoricalAnalysisEngine()

    # Test 1: Full match analysis
    print("\n📊 MATCH ANALYSIS: MI vs CSK @ Wankhede (Batting Pitch)")
    print("─" * 60)
    result = engine.analyze_match(
        team1="Mumbai Indians",
        team2="Chennai Super Kings",
        venue="Wankhede Stadium",
        pitch_type="BATTING",
    )

    print("\n📋 ANALYSIS NOTES:")
    for note in result.analysis_notes:
        print(f"  → {note}")

    if result.best_xi:
        print("\n✅ BEST XI (sorted by fantasy score):")
        for i, p in enumerate(result.best_xi, 1):
            cap_flag = (
                " [C]" if p.is_captain_pick else (" [VC]" if p.is_vc_pick else "")
            )
            print(
                f"  {i:>2}. {p.player_name:<22} {p.role:^5} "
                f"Score: {p.fantasy_score:>5.1f} | "
                f"V:{p.venue_score:>4.0f} H:{p.h2h_score:>4.0f} "
                f"F:{p.form_score:>4.0f}{cap_flag}"
            )

    if result.captain_pick:
        print(f"\n🏆 CAPTAIN:  {result.captain_pick.player_name}")
        print(f"   Reason:   {result.captain_pick.captain_reason}")
    if result.vc_pick:
        print(f"🥈 VC:       {result.vc_pick.player_name}")

    if result.key_matchups:
        print("\n⚔️  KEY MATCHUPS:")
        for m in result.key_matchups[:4]:
            print(f"  • {m.summary}")

    # Test 2: Quick H2H
    print("\n" + "─" * 60)
    print("📈 H2H TEST: Kohli vs Bumrah")
    h2h = h2h_report("V Kohli", "J Bumrah")
    if "error" not in h2h:
        print(f"  Dominance: {h2h.get('dominance')}")
        print(f"  Summary:   {h2h.get('summary')}")
        print(f"  Verdict:   {h2h.get('fantasy_verdict')}")
    else:
        print(f"  {h2h}")

    # Test 3: Pitch fit
    print("\n" + "─" * 60)
    print("🏏 PITCH FIT TEST: Bowler on Spin Pitch")
    fit = pitch_player_fit("Rashid Khan", "BOWL", "SPIN")
    print(f"  Player:   {fit['player']}")
    print(f"  Verdict:  {fit['verdict']}")

    print("\n" + "═" * 60)
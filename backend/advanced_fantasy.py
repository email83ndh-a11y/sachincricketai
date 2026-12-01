"""
advanced_fantasy.py — Advanced Fantasy Cricket Engine v2.0
Cricket AI Project

Features:
  ✅ AdvancedFantasyEngine    — Core engine with full lifecycle management
  ✅ Grand League Optimizer   — Ownership-adjusted scoring for GL contests
  ✅ Monte Carlo Simulation   — 10,000-run point distribution simulator
  ✅ Differential Finder      — Low-ownership, high-ceiling differential picks
  ✅ Stack Analyzer           — Team/match-up stacking recommendations
  ✅ Lineup Diversifier       — Multiple unique teams with controlled overlap
  ✅ Bankroll Manager         — Contest entry allocation by expected value
  ✅ Captain Optimizer        — EV-maximizing captain/VC selection
  ✅ Risk-Reward Matrix       — Per-player risk vs ceiling analysis
  ✅ Head-to-Head Optimizer   — Conservative picks for H2H contests
  ✅ Correlation Engine       — Player correlation tracking (avoid/stack)
  ✅ Exposure Tracker         — Ownership % cap across multiple lineups
  ✅ Matchup Scorer           — Pitch + opponent + venue composite score
  ✅ Late Swap Advisor        — Pre-lock adjustment recommendations
  ✅ Points Calculator        — Dream11 / MyTeam11 scoring formulas
  ✅ Full type hints + logging

Integrates with:
    fantasy_team.py     → select_best_xi(), recommend_captain(), score_all_players
    prediction_engine.py → score_all_players(), differential_picks()
    pitch_engine.py     → get_pitch_report()
"""

from __future__ import annotations

import itertools
import logging
import math
import random
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("advanced_fantasy")


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

DREAM11_SCORING = {
    # Batting
    "run": 0.5,
    "boundary_4": 1.0,
    "boundary_6": 2.0,
    "half_century": 8.0,
    "century": 16.0,
    "duck": -2.0,
    # Bowling
    "wicket": 25.0,
    "lbw_bowled": 8.0,  # bonus
    "maiden": 4.0,
    "3_wickets": 4.0,  # bonus
    "4_wickets": 8.0,
    "5_wickets": 16.0,
    # Fielding
    "catch": 8.0,
    "stumping": 12.0,
    "run_out": 6.0,
    # Misc
    "playing_xi": 4.0,
}

MYTEAM11_SCORING = {
    **DREAM11_SCORING,
    "run": 1.0,  # higher per-run
    "boundary_6": 3.0,
    "wicket": 20.0,
    "catch": 10.0,
}

CONTEST_TYPES = {"GRAND_LEAGUE", "HEAD_TO_HEAD", "SMALL_LEAGUE", "MEGA_CONTEST"}
ROLES = {"WK", "BAT", "AR", "BOWL"}

# Correlation thresholds
POSITIVE_CORR_THRESHOLD = 0.3  # stack these together
NEGATIVE_CORR_THRESHOLD = -0.2  # avoid combining these


# ─────────────────────────────────────────────────────────────────────────────
# DATA CLASSES
# ─────────────────────────────────────────────────────────────────────────────


@dataclass
class Player:
    name: str
    role: str
    team: str
    credits: float = 8.5
    form: float = 0.0  # 0-100
    predicted_pts: float = 0.0
    ceiling: float = 0.0  # best-case points
    floor: float = 0.0  # worst-case points
    ownership_pct: float = 0.0  # public ownership estimate
    risk_score: int = 50  # 0=safe, 100=risky
    confidence: str = "medium"  # low | medium | high
    batting_order: Optional[int] = None
    bowling_order: Optional[int] = None
    is_playing: bool = True
    is_injured: bool = False
    news: str = ""

    @property
    def expected_value(self) -> float:
        """Points per credit — core efficiency metric."""
        return self.predicted_pts / self.credits if self.credits else 0.0

    @property
    def is_differential(self) -> bool:
        return self.ownership_pct < 20.0

    @property
    def upside(self) -> float:
        return self.ceiling - self.predicted_pts

    @property
    def downside(self) -> float:
        return self.predicted_pts - self.floor

    def captain_ev(self, multiplier: float = 2.0) -> float:
        return self.predicted_pts * multiplier

    def gl_value(self) -> float:
        """Grand League value: rewards high ceiling + low ownership."""
        own_factor = max(0.5, 1.0 - (self.ownership_pct / 100))
        return self.ceiling * own_factor

    def h2h_value(self) -> float:
        """H2H value: rewards floor + consistency."""
        return self.floor * (1 + (1 - self.risk_score / 100))


@dataclass
class FantasyLineup:
    players: List[Player] = field(default_factory=list)
    captain: Optional[Player] = None
    vice_captain: Optional[Player] = None
    platform: str = "DREAM11"
    contest_type: str = "GRAND_LEAGUE"

    @property
    def total_credits(self) -> float:
        return sum(p.credits for p in self.players)

    @property
    def total_predicted_pts(self) -> float:
        base = sum(p.predicted_pts for p in self.players)
        cap_bonus = self.captain.predicted_pts if self.captain else 0
        vc_bonus = self.vice_captain.predicted_pts * 0.5 if self.vice_captain else 0
        return base + cap_bonus + vc_bonus

    @property
    def role_breakdown(self) -> Dict[str, int]:
        count: Dict[str, int] = defaultdict(int)
        for p in self.players:
            count[p.role] += 1
        return dict(count)

    @property
    def team_breakdown(self) -> Dict[str, int]:
        count: Dict[str, int] = defaultdict(int)
        for p in self.players:
            count[p.team] += 1
        return dict(count)

    @property
    def avg_ownership(self) -> float:
        if not self.players:
            return 0.0
        return sum(p.ownership_pct for p in self.players) / len(self.players)

    def overlap_with(self, other: "FantasyLineup") -> int:
        """How many players are shared with another lineup."""
        self_names = {p.name for p in self.players}
        other_names = {p.name for p in other.players}
        return len(self_names & other_names)

    def to_dict(self) -> dict:
        return {
            "players": [p.name for p in self.players],
            "captain": self.captain.name if self.captain else None,
            "vice_captain": self.vice_captain.name if self.vice_captain else None,
            "total_credits": round(self.total_credits, 1),
            "predicted_pts": round(self.total_predicted_pts, 1),
            "avg_ownership": round(self.avg_ownership, 1),
            "roles": self.role_breakdown,
            "teams": self.team_breakdown,
        }


@dataclass
class SimulationResult:
    player_name: str
    mean_pts: float
    std_dev: float
    p10: float  # 10th percentile (floor scenario)
    p50: float  # median
    p90: float  # 90th percentile (ceiling scenario)
    bust_pct: float  # % runs where player scores < 20 pts
    boom_pct: float  # % runs where player scores > 80 pts

    @property
    def consistency_score(self) -> float:
        """Lower std_dev relative to mean = more consistent."""
        if self.mean_pts == 0:
            return 0.0
        return max(0.0, 100.0 - (self.std_dev / self.mean_pts * 100))


# ─────────────────────────────────────────────────────────────────────────────
# POINTS CALCULATOR
# ─────────────────────────────────────────────────────────────────────────────


class PointsCalculator:
    """
    Calculates fantasy points from raw scorecard stats.
    Supports Dream11 and MyTeam11 scoring systems.
    """

    SCORING_SYSTEMS = {
        "DREAM11": DREAM11_SCORING,
        "MYTEAM11": MYTEAM11_SCORING,
    }

    @classmethod
    def calculate(
        cls,
        platform: str,
        runs: int = 0,
        fours: int = 0,
        sixes: int = 0,
        wickets: int = 0,
        catches: int = 0,
        stumpings: int = 0,
        run_outs: int = 0,
        maidens: int = 0,
        lbw_bowled_wickets: int = 0,
        did_play: bool = True,
        duck: bool = False,
    ) -> float:
        s = cls.SCORING_SYSTEMS.get(platform.upper(), DREAM11_SCORING)
        pts = 0.0

        if did_play:
            pts += s["playing_xi"]

        # Batting
        pts += runs * s["run"]
        pts += fours * s["boundary_4"]
        pts += sixes * s["boundary_6"]
        if runs >= 100:
            pts += s["century"]
        elif runs >= 50:
            pts += s["half_century"]
        if duck and runs == 0:
            pts += s["duck"]

        # Bowling
        pts += wickets * s["wicket"]
        pts += lbw_bowled_wickets * s["lbw_bowled"]
        pts += maidens * s["maiden"]
        if wickets >= 5:
            pts += s["5_wickets"]
        elif wickets >= 4:
            pts += s["4_wickets"]
        elif wickets >= 3:
            pts += s["3_wickets"]

        # Fielding
        pts += catches * s["catch"]
        pts += stumpings * s["stumping"]
        pts += run_outs * s["run_out"]

        return round(pts, 1)

    @classmethod
    def estimate_ceiling(cls, player: Player, platform: str = "DREAM11") -> float:
        """Estimate best-case points based on role and batting/bowling position."""
        if not player.is_playing:
            return 0.0

        base = player.predicted_pts

        if player.role == "BAT":
            # Opener with great form: century possible
            if player.batting_order and player.batting_order <= 2 and player.form > 70:
                return base * 2.2
            elif player.batting_order and player.batting_order <= 4:
                return base * 1.8
            return base * 1.5

        elif player.role == "WK":
            bonus = 12.0 if player.batting_order and player.batting_order <= 3 else 6.0
            return base * 1.6 + bonus

        elif player.role == "BOWL":
            # 5-wicket haul scenario
            if player.bowling_order and player.bowling_order <= 2 and player.form > 65:
                return base * 2.5
            return base * 1.8

        elif player.role == "AR":
            return base * 2.0  # all-rounders can contribute in both innings

        return base * 1.5

    @classmethod
    def estimate_floor(cls, player: Player) -> float:
        """Estimate worst-case points (bad day but played)."""
        if not player.is_playing:
            return 0.0
        base = player.predicted_pts

        if player.role == "BAT":
            # Could score a duck
            return max(4.0, base * 0.2)
        elif player.role == "WK":
            return max(4.0, base * 0.25)
        elif player.role == "BOWL":
            # Could go wicketless
            return max(4.0, base * 0.25)
        elif player.role == "AR":
            return max(4.0, base * 0.3)
        return max(4.0, base * 0.2)


# ─────────────────────────────────────────────────────────────────────────────
# MONTE CARLO SIMULATOR
# ─────────────────────────────────────────────────────────────────────────────


class MonteCarloSimulator:
    """
    Simulates player point distributions using 10,000 runs.
    Models the inherent randomness in cricket performance.
    """

    def __init__(self, n_simulations: int = 10_000, seed: Optional[int] = None):
        self.n_simulations = n_simulations
        if seed is not None:
            random.seed(seed)

    def simulate_player(self, player: Player) -> SimulationResult:
        """
        Simulate point distribution for a single player.
        Uses a right-skewed distribution to model cricket scoring:
        - Most often: around predicted_pts (floor to median)
        - Sometimes: boom game (high ceiling)
        - Occasionally: total bust
        """
        if not player.is_playing:
            return SimulationResult(
                player_name=player.name,
                mean_pts=0.0,
                std_dev=0.0,
                p10=0.0,
                p50=0.0,
                p90=0.0,
                bust_pct=100.0,
                boom_pct=0.0,
            )

        results = []
        floor = player.floor or PointsCalculator.estimate_floor(player)
        ceiling = player.ceiling or PointsCalculator.estimate_ceiling(player)
        predicted = player.predicted_pts
        std = (ceiling - floor) / 4.0  # approximate std

        # Risk adjustment
        risk_factor = player.risk_score / 100.0  # 0=safe, 1=risky
        bust_prob = 0.05 + risk_factor * 0.20  # 5%-25% bust chance
        boom_prob = 0.05 + (1 - risk_factor) * 0.10  # 5%-15% boom chance

        for _ in range(self.n_simulations):
            roll = random.random()
            if roll < bust_prob:
                # Bust game: scored between floor/2 and floor
                pts = random.uniform(max(0, floor / 2), floor)
            elif roll > (1 - boom_prob):
                # Boom game: scored between predicted and ceiling
                pts = random.gauss((predicted + ceiling) / 2, std * 0.5)
                pts = max(predicted, min(ceiling, pts))
            else:
                # Normal game
                pts = random.gauss(predicted, std * 0.6)
                pts = max(floor, min(ceiling, pts))
            results.append(pts)

        results.sort()
        n = len(results)
        mean = sum(results) / n
        variance = sum((x - mean) ** 2 for x in results) / n
        std_dev = math.sqrt(variance)

        bust_count = sum(1 for r in results if r < 20)
        boom_count = sum(1 for r in results if r > 80)

        return SimulationResult(
            player_name=player.name,
            mean_pts=round(mean, 1),
            std_dev=round(std_dev, 1),
            p10=round(results[int(n * 0.10)], 1),
            p50=round(results[int(n * 0.50)], 1),
            p90=round(results[int(n * 0.90)], 1),
            bust_pct=round(bust_count / n * 100, 1),
            boom_pct=round(boom_count / n * 100, 1),
        )

    def simulate_lineup(
        self,
        lineup: FantasyLineup,
        n_simulations: int = 10_000,
    ) -> Dict[str, Any]:
        """
        Simulate total points distribution for an entire lineup.
        Returns expected value, variance, and percentile outcomes.
        """
        player_sims: Dict[str, SimulationResult] = {}
        for p in lineup.players:
            player_sims[p.name] = self.simulate_player(p)

        cap_mult = 2.0  # captain multiplier
        vc_mult = 1.5

        team_totals = []
        for i in range(n_simulations):
            total = 0.0
            for p in lineup.players:
                sim = player_sims[p.name]
                idx = int(random.random() * self.n_simulations)
                # Approximate per-sim point from the distribution shape
                roll = random.random()
                if roll < sim.bust_pct / 100:
                    pts = random.uniform(0, sim.p10)
                elif roll > (1 - sim.boom_pct / 100):
                    pts = random.uniform(sim.p90, sim.p90 * 1.2)
                else:
                    pts = random.gauss(sim.mean_pts, sim.std_dev * 0.6)
                    pts = max(0, pts)

                # Apply captain/vc multiplier
                if lineup.captain and p.name == lineup.captain.name:
                    pts *= cap_mult
                elif lineup.vice_captain and p.name == lineup.vice_captain.name:
                    pts *= vc_mult

                total += pts
            team_totals.append(total)

        team_totals.sort()
        n = len(team_totals)
        mean = sum(team_totals) / n

        return {
            "lineup": lineup.to_dict(),
            "mean_pts": round(mean, 1),
            "p10": round(team_totals[int(n * 0.10)], 1),
            "p25": round(team_totals[int(n * 0.25)], 1),
            "p50": round(team_totals[int(n * 0.50)], 1),
            "p75": round(team_totals[int(n * 0.75)], 1),
            "p90": round(team_totals[int(n * 0.90)], 1),
            "player_sims": {
                name: {
                    "mean": s.mean_pts,
                    "floor": s.p10,
                    "ceiling": s.p90,
                    "bust_pct": s.bust_pct,
                    "boom_pct": s.boom_pct,
                    "consistency": round(s.consistency_score, 1),
                }
                for name, s in player_sims.items()
            },
        }


# ─────────────────────────────────────────────────────────────────────────────
# CORRELATION ENGINE
# ─────────────────────────────────────────────────────────────────────────────


class CorrelationEngine:
    """
    Tracks how players' performances correlate.
    High positive correlation = good to stack together.
    Negative correlation = don't combine (e.g., bat vs bowl in same match).
    """

    # Role-based correlation priors
    ROLE_CORRELATIONS: Dict[Tuple[str, str], float] = {
        ("BAT", "BAT"): 0.40,  # same batting lineup — correlated
        ("BAT", "WK"): 0.35,
        ("BAT", "AR"): 0.30,
        ("BAT", "BOWL"): -0.15,  # batting vs bowling — weakly negative
        ("WK", "WK"): 0.20,
        ("WK", "AR"): 0.25,
        ("WK", "BOWL"): -0.10,
        ("AR", "AR"): 0.30,
        ("AR", "BOWL"): 0.10,
        ("BOWL", "BOWL"): 0.35,  # same bowling attack — correlated
    }

    def get_pair_correlation(
        self,
        p1: Player,
        p2: Player,
        same_team: bool,
    ) -> float:
        """
        Correlation between two players' points.
        Same-team players are more positively correlated.
        """
        key = tuple(sorted([p1.role, p2.role]))  # type: ignore[arg-type]
        base_corr = self.ROLE_CORRELATIONS.get(key, 0.0)

        if same_team:
            # Same team means more correlated (when team bats well, all bat well)
            return min(0.8, base_corr + 0.3)
        else:
            # Opposition players often negatively correlated
            return max(-0.5, base_corr - 0.2)

    def score_stack(self, players: List[Player]) -> Dict[str, Any]:
        """
        Score a proposed player stack for correlation.
        High positive correlation = good GL stack.
        """
        if len(players) < 2:
            return {"stack_score": 50, "reason": "Need at least 2 players"}

        total_corr = 0.0
        pairs = 0
        team_counts: Dict[str, int] = defaultdict(int)

        for p in players:
            team_counts[p.team] += 1

        for p1, p2 in itertools.combinations(players, 2):
            same_team = p1.team == p2.team
            corr = self.get_pair_correlation(p1, p2, same_team)
            total_corr += corr
            pairs += 1

        avg_corr = total_corr / pairs if pairs > 0 else 0.0

        # Find dominant team
        dominant_team = max(team_counts, key=lambda t: team_counts[t])
        stack_size = team_counts[dominant_team]

        score = 50 + avg_corr * 50  # map [-1,1] to [0, 100]

        return {
            "stack_score": round(score, 1),
            "avg_correlation": round(avg_corr, 3),
            "dominant_team": dominant_team,
            "stack_size": stack_size,
            "team_breakdown": dict(team_counts),
            "recommendation": (
                "Strong stack — good for GL"
                if avg_corr > 0.3
                else (
                    "Moderate stack"
                    if avg_corr > 0.0
                    else "Diversified lineup — safer for H2H"
                )
            ),
        }


# ─────────────────────────────────────────────────────────────────────────────
# GRAND LEAGUE OPTIMIZER
# ─────────────────────────────────────────────────────────────────────────────


class GrandLeagueOptimizer:
    """
    Optimizes lineup selection specifically for large-field Grand League contests.

    GL Strategy:
    - Prefer low-ownership (differential) players over chalk
    - Maximize ceiling over floor
    - Use correlation stacking
    - Diversify captain picks across multiple lineups
    """

    def __init__(self, correlation_engine: Optional[CorrelationEngine] = None):
        self.corr_engine = correlation_engine or CorrelationEngine()

    def gl_score(self, player: Player) -> float:
        """
        GL-adjusted score: rewards ceiling × uniqueness.
        """
        ceiling = player.ceiling or (player.predicted_pts * 1.6)
        own_penalty = player.ownership_pct / 100.0  # 0-1
        own_factor = 1.0 - (own_penalty * 0.5)  # max 50% penalty for 100% owned
        return ceiling * own_factor

    def rank_players_for_gl(self, players: List[Player]) -> List[Player]:
        """Sort players by GL value (ceiling × uniqueness)."""
        return sorted(players, key=self.gl_score, reverse=True)

    def find_differentials(
        self,
        players: List[Player],
        max_ownership: float = 25.0,
        min_predicted_pts: float = 50.0,
        top_n: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        Find differential picks: low-owned but high-upside players.
        These are the players that win GL contests.
        """
        diffs = [
            p
            for p in players
            if p.ownership_pct <= max_ownership
            and p.predicted_pts >= min_predicted_pts
            and p.is_playing
        ]
        diffs.sort(key=lambda p: p.ceiling / max(p.ownership_pct, 1), reverse=True)

        return [
            {
                "player": p.name,
                "role": p.role,
                "team": p.team,
                "predicted_pts": round(p.predicted_pts, 1),
                "ceiling": round(p.ceiling, 1),
                "ownership_pct": p.ownership_pct,
                "gl_score": round(self.gl_score(p), 1),
                "upside": round(p.upside, 1),
                "credits": p.credits,
                "reason": self._differential_reason(p),
            }
            for p in diffs[:top_n]
        ]

    def _differential_reason(self, player: Player) -> str:
        reasons = []
        if player.ownership_pct < 10:
            reasons.append("very low ownership")
        elif player.ownership_pct < 20:
            reasons.append("low public ownership")
        if player.ceiling > player.predicted_pts * 1.8:
            reasons.append("explosive ceiling")
        if player.role == "AR" and player.form > 65:
            reasons.append("in-form all-rounder")
        if player.batting_order and player.batting_order <= 3:
            reasons.append("opening/top-order exposure")
        if player.bowling_order and player.bowling_order == 1:
            reasons.append("primary wicket-taker")
        if not reasons:
            reasons.append("value pick")
        return ", ".join(reasons).capitalize() + "."

    def recommend_captain_gl(
        self,
        players: List[Player],
        top_n: int = 5,
    ) -> List[Dict[str, Any]]:
        """
        GL captain recommendations: maximize ceiling × low-ownership × EV.
        """
        eligible = [p for p in players if p.is_playing]
        eligible.sort(
            key=lambda p: p.ceiling * (1 - p.ownership_pct / 200), reverse=True
        )

        return [
            {
                "player": p.name,
                "role": p.role,
                "ceiling_as_cap": round(p.ceiling * 2.0, 1),
                "ownership_pct": p.ownership_pct,
                "is_differential": p.is_differential,
                "risk_score": p.risk_score,
                "gl_captain_score": round(p.ceiling * (1 - p.ownership_pct / 200), 2),
            }
            for p in eligible[:top_n]
        ]


# ─────────────────────────────────────────────────────────────────────────────
# HEAD-TO-HEAD OPTIMIZER
# ─────────────────────────────────────────────────────────────────────────────


class H2HOptimizer:
    """
    Optimizes lineup for 1v1 Head-to-Head contests.

    H2H Strategy:
    - Maximize floor (minimize bust risk)
    - Prefer high-confidence players
    - Avoid low-ownership differentials (risky)
    - Captain = highest floor + consistency
    """

    def h2h_score(self, player: Player) -> float:
        confidence_bonus = {"high": 1.2, "medium": 1.0, "low": 0.8}.get(
            player.confidence, 1.0
        )
        return player.floor * confidence_bonus * (1 - player.risk_score / 200)

    def rank_players_for_h2h(self, players: List[Player]) -> List[Player]:
        return sorted(players, key=self.h2h_score, reverse=True)

    def recommend_captain_h2h(
        self,
        players: List[Player],
        top_n: int = 3,
    ) -> List[Dict[str, Any]]:
        eligible = [p for p in players if p.is_playing and p.confidence != "low"]
        eligible.sort(key=self.h2h_score, reverse=True)

        return [
            {
                "player": p.name,
                "role": p.role,
                "floor_as_cap": round(p.floor * 2.0, 1),
                "confidence": p.confidence,
                "risk_score": p.risk_score,
                "ownership_pct": p.ownership_pct,
                "h2h_score": round(self.h2h_score(p), 2),
            }
            for p in eligible[:top_n]
        ]


# ─────────────────────────────────────────────────────────────────────────────
# EXPOSURE TRACKER
# ─────────────────────────────────────────────────────────────────────────────


class ExposureTracker:
    """
    Tracks player exposure across multiple lineups.
    Helps ensure diversification and prevent over-reliance on any one player.
    """

    def __init__(self, max_exposure_pct: float = 60.0):
        self.max_exposure_pct = max_exposure_pct
        self._counts: Dict[str, int] = defaultdict(int)
        self._total_lineups: int = 0

    def register_lineup(self, lineup: FantasyLineup) -> None:
        self._total_lineups += 1
        for p in lineup.players:
            self._counts[p.name] += 1

    def get_exposure(self, player_name: str) -> float:
        if self._total_lineups == 0:
            return 0.0
        return self._counts[player_name] / self._total_lineups * 100

    def is_overexposed(self, player_name: str) -> bool:
        return self.get_exposure(player_name) >= self.max_exposure_pct

    def report(self) -> List[Dict[str, Any]]:
        if self._total_lineups == 0:
            return []
        return sorted(
            [
                {
                    "player": name,
                    "lineups": count,
                    "exposure_pct": round(count / self._total_lineups * 100, 1),
                    "overexposed": count / self._total_lineups * 100
                    >= self.max_exposure_pct,
                }
                for name, count in self._counts.items()
            ],
            key=lambda x: x["exposure_pct"],
            reverse=True,
        )


# ─────────────────────────────────────────────────────────────────────────────
# LINEUP DIVERSIFIER
# ─────────────────────────────────────────────────────────────────────────────


class LineupDiversifier:
    """
    Generates a portfolio of unique lineups with controlled overlap.
    Ensures each lineup is sufficiently different from others.
    """

    def __init__(
        self,
        max_overlap: int = 8,  # max shared players between any two lineups
        max_exposure_pct: float = 70.0,
    ):
        self.max_overlap = max_overlap
        self.exposure_tracker = ExposureTracker(max_exposure_pct)

    def _is_too_similar(
        self, lineup: FantasyLineup, existing: List[FantasyLineup]
    ) -> bool:
        return any(lineup.overlap_with(e) > self.max_overlap for e in existing)

    def diversify(
        self,
        base_lineup: FantasyLineup,
        player_pool: List[Player],
        n_lineups: int = 5,
        platform: str = "DREAM11",
        gl_optimizer: Optional[GrandLeagueOptimizer] = None,
    ) -> List[FantasyLineup]:
        """
        Generate n_lineups unique lineups from a base lineup + player pool.
        """
        from fantasy_team import PLATFORM_RULES  # type: ignore[import]

        rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
        base_xi = list(base_lineup.players)
        base_xi_sorted = sorted(base_xi, key=lambda p: p.predicted_pts)

        result_lineups = [base_lineup]
        self.exposure_tracker.register_lineup(base_lineup)

        non_xi = [
            p
            for p in player_pool
            if p.name not in {x.name for x in base_xi} and p.is_playing
        ]
        if gl_optimizer:
            non_xi = gl_optimizer.rank_players_for_gl(non_xi)

        used_cap_options: set = set()
        used_cap_options.add(base_lineup.captain.name if base_lineup.captain else "")

        for i in range(1, n_lineups):
            if not non_xi:
                break

            # Swap the weakest player in current lineup for someone from pool
            swap_idx = i % len(base_xi_sorted)
            swap_out = base_xi_sorted[swap_idx]
            swap_in_idx = i % len(non_xi)
            swap_in = non_xi[swap_in_idx]

            new_players = [swap_in if p.name == swap_out.name else p for p in base_xi]
            new_players_sorted = sorted(
                new_players, key=lambda p: p.predicted_pts, reverse=True
            )

            # Pick a different captain each time
            cap_candidates = [
                p for p in new_players_sorted[:5] if p.name not in used_cap_options
            ]
            captain = cap_candidates[0] if cap_candidates else new_players_sorted[0]
            vc_candidates = [
                p for p in new_players_sorted[:5] if p.name != captain.name
            ]
            vc = vc_candidates[0] if vc_candidates else new_players_sorted[1]

            new_lineup = FantasyLineup(
                players=new_players,
                captain=captain,
                vice_captain=vc,
                platform=platform,
                contest_type=base_lineup.contest_type,
            )

            if self._is_too_similar(new_lineup, result_lineups):
                # Try next swap option
                swap_in_idx = (i + 1) % len(non_xi)
                swap_in = non_xi[swap_in_idx]
                new_players = [
                    swap_in if p.name == swap_out.name else p for p in base_xi
                ]
                new_lineup.players = new_players

            used_cap_options.add(captain.name)
            result_lineups.append(new_lineup)
            self.exposure_tracker.register_lineup(new_lineup)

        return result_lineups


# ─────────────────────────────────────────────────────────────────────────────
# MATCHUP SCORER
# ─────────────────────────────────────────────────────────────────────────────


class MatchupScorer:
    """
    Scores how favorable a matchup is for each player
    based on pitch type, opposition, and venue.
    """

    PITCH_ROLE_BOOST: Dict[str, Dict[str, float]] = {
        "BATTING": {"BAT": 1.30, "WK": 1.20, "AR": 1.10, "BOWL": 0.80},
        "BOWLING": {"BAT": 0.80, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
        "SPIN": {"BAT": 0.90, "WK": 0.90, "AR": 1.05, "BOWL": 1.25},
        "PACE": {"BAT": 0.90, "WK": 0.90, "AR": 1.05, "BOWL": 1.25},
        "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
        "GREEN": {"BAT": 0.85, "WK": 0.90, "AR": 0.95, "BOWL": 1.35},
        "DRY": {"BAT": 1.10, "WK": 1.00, "AR": 1.00, "BOWL": 1.10},
    }

    OPPOSITION_STRENGTH: Dict[str, float] = {
        "WEAK": 1.20,  # easy opposition = more runs/wickets
        "MODERATE": 1.00,
        "STRONG": 0.85,
    }

    def score_matchup(
        self,
        player: Player,
        pitch_type: str = "BALANCED",
        opposition_strength: str = "MODERATE",
        home_ground: bool = False,
    ) -> Dict[str, Any]:
        pitch_mult = self.PITCH_ROLE_BOOST.get(
            pitch_type.upper(), self.PITCH_ROLE_BOOST["BALANCED"]
        ).get(player.role, 1.0)

        opp_mult = self.OPPOSITION_STRENGTH.get(opposition_strength.upper(), 1.0)
        home_mult = 1.05 if home_ground else 1.0

        composite = player.predicted_pts * pitch_mult * opp_mult * home_mult
        matchup_score = (
            min(100, composite / player.predicted_pts * 50)
            if player.predicted_pts
            else 50
        )

        return {
            "player": player.name,
            "base_pts": round(player.predicted_pts, 1),
            "matchup_adjusted": round(composite, 1),
            "pitch_multiplier": pitch_mult,
            "opposition_factor": opp_mult,
            "home_advantage": home_mult,
            "matchup_score": round(matchup_score, 1),
            "favorable": matchup_score > 55,
        }


# ─────────────────────────────────────────────────────────────────────────────
# BANKROLL MANAGER
# ─────────────────────────────────────────────────────────────────────────────


class BankrollManager:
    """
    Recommends how to allocate entry budget across different contest types.
    Uses Kelly-inspired allocation to maximize long-term EV.
    """

    CONTEST_EV_PROFILE: Dict[str, Dict[str, float]] = {
        "GRAND_LEAGUE": {"ev_multiplier": 3.0, "win_prob": 0.01, "variance": "HIGH"},
        "SMALL_LEAGUE": {"ev_multiplier": 1.5, "win_prob": 0.10, "variance": "MEDIUM"},
        "HEAD_TO_HEAD": {"ev_multiplier": 1.8, "win_prob": 0.45, "variance": "LOW"},
        "MEGA_CONTEST": {
            "ev_multiplier": 5.0,
            "win_prob": 0.002,
            "variance": "VERY_HIGH",
        },
    }

    def allocate(
        self,
        total_budget: float,
        risk_profile: str = "MODERATE",  # CONSERVATIVE | MODERATE | AGGRESSIVE
        n_lineups: int = 5,
    ) -> Dict[str, Any]:
        """
        Recommend contest entry allocation for a given budget.
        """
        if risk_profile == "CONSERVATIVE":
            alloc = {"HEAD_TO_HEAD": 0.60, "SMALL_LEAGUE": 0.30, "GRAND_LEAGUE": 0.10}
        elif risk_profile == "AGGRESSIVE":
            alloc = {"GRAND_LEAGUE": 0.50, "MEGA_CONTEST": 0.25, "SMALL_LEAGUE": 0.25}
        else:  # MODERATE
            alloc = {"HEAD_TO_HEAD": 0.30, "SMALL_LEAGUE": 0.40, "GRAND_LEAGUE": 0.30}

        breakdown = {}
        for contest, pct in alloc.items():
            amount = total_budget * pct
            profile = self.CONTEST_EV_PROFILE.get(contest, {})
            breakdown[contest] = {
                "amount": round(amount, 2),
                "pct": round(pct * 100, 1),
                "ev_ratio": profile.get("ev_multiplier", 1.0),
                "variance": profile.get("variance", "MEDIUM"),
                "suggested_entries": max(
                    1, int(amount / (total_budget / max(n_lineups, 1)))
                ),
            }

        return {
            "total_budget": total_budget,
            "risk_profile": risk_profile,
            "allocation": breakdown,
            "note": (
                "Conservative: focus on H2H for steady returns. "
                if risk_profile == "CONSERVATIVE"
                else (
                    "Aggressive: swing for GL/Mega prizes with high variance. "
                    if risk_profile == "AGGRESSIVE"
                    else "Moderate: balanced mix of guaranteed return + upside. "
                )
            ),
        }


# ─────────────────────────────────────────────────────────────────────────────
# LATE SWAP ADVISOR
# ─────────────────────────────────────────────────────────────────────────────


class LateSwapAdvisor:
    """
    Analyzes a locked lineup and recommends swaps
    based on last-minute news (injuries, playing XI changes, toss).
    """

    def advise(
        self,
        lineup: FantasyLineup,
        available_players: List[Player],
        updated_statuses: Optional[Dict[str, dict]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Returns swap recommendations for players in the lineup
        who are now risky (not playing, injured, etc.).
        """
        if updated_statuses is None:
            updated_statuses = {}

        recommendations = []
        players_in_lineup = {p.name: p for p in lineup.players}

        for name, status in updated_statuses.items():
            if name not in players_in_lineup:
                continue

            player_in_lineup = players_in_lineup[name]
            if not status.get("is_playing", True) or status.get("is_injured", False):
                # Find best replacement of same role
                replacements = [
                    p
                    for p in available_players
                    if p.role == player_in_lineup.role
                    and p.name not in players_in_lineup
                    and p.is_playing
                ]
                replacements.sort(key=lambda p: p.predicted_pts, reverse=True)

                recommendations.append(
                    {
                        "action": "SWAP_OUT",
                        "player_out": name,
                        "reason": (
                            "Not in playing XI"
                            if not status.get("is_playing", True)
                            else "Injured"
                        ),
                        "urgent": True,
                        "replacements": [
                            {
                                "player": r.name,
                                "role": r.role,
                                "pts": r.predicted_pts,
                                "credits": r.credits,
                            }
                            for r in replacements[:3]
                        ],
                    }
                )

        return recommendations


# ─────────────────────────────────────────────────────────────────────────────
# ADVANCED FANTASY ENGINE (Main Class)
# ─────────────────────────────────────────────────────────────────────────────


class AdvancedFantasyEngine:
    """
    Main orchestrator for advanced fantasy cricket analysis.

    Usage:
        engine = AdvancedFantasyEngine()
        engine.load_players(player_data_list)

        # GL Analysis
        diffs = engine.find_differentials()
        cap_recs = engine.gl_captain_recommendations()
        lineups = engine.generate_portfolio(n=5, contest_type="GRAND_LEAGUE")

        # Simulation
        sim = engine.simulate_player("V Kohli")
        team_sim = engine.simulate_lineup(lineup)

        # Matchup
        matchups = engine.score_all_matchups(pitch_type="BATTING")
    """

    def __init__(self, platform: str = "DREAM11", n_simulations: int = 10_000):
        self.platform = platform.upper()
        self.players: List[Player] = []

        # Sub-modules
        self.simulator = MonteCarloSimulator(n_simulations=n_simulations)
        self.gl_optimizer = GrandLeagueOptimizer()
        self.h2h_optimizer = H2HOptimizer()
        self.correlation_engine = CorrelationEngine()
        self.matchup_scorer = MatchupScorer()
        self.bankroll_manager = BankrollManager()
        self.late_swap_advisor = LateSwapAdvisor()
        self.exposure_tracker = ExposureTracker()
        self.diversifier = LineupDiversifier()

        self._simulation_cache: Dict[str, SimulationResult] = {}

    # ── Player Management ─────────────────────────────────────────────────────

    def load_players(self, player_data: List[dict]) -> None:
        """
        Load players from a list of dicts.
        Each dict should have: name, role, team, credits, predicted_pts, etc.
        """
        self.players = []
        for d in player_data:
            player = Player(
                name=d["name"],
                role=d.get("role", "BAT"),
                team=d.get("team", ""),
                credits=d.get("credits", 8.5),
                form=d.get("form", 50.0),
                predicted_pts=d.get("predicted_pts", 40.0),
                ownership_pct=d.get("ownership_pct", 30.0),
                risk_score=d.get("risk_score", 50),
                confidence=d.get("confidence", "medium"),
                batting_order=d.get("batting_order"),
                bowling_order=d.get("bowling_order"),
                is_playing=d.get("is_playing", True),
                is_injured=d.get("is_injured", False),
                news=d.get("news", ""),
            )
            # Auto-compute ceiling/floor if not provided
            player.ceiling = d.get("ceiling") or PointsCalculator.estimate_ceiling(
                player
            )
            player.floor = d.get("floor") or PointsCalculator.estimate_floor(player)
            self.players.append(player)

        logger.info(f"Loaded {len(self.players)} players into AdvancedFantasyEngine")

    def add_player(self, player: Player) -> None:
        self.players.append(player)

    def get_player(self, name: str) -> Optional[Player]:
        for p in self.players:
            if p.name == name:
                return p
        return None

    def active_players(self) -> List[Player]:
        return [p for p in self.players if p.is_playing and not p.is_injured]

    # ── Simulation ────────────────────────────────────────────────────────────

    def simulate_player(self, player_name: str) -> Optional[SimulationResult]:
        """Run Monte Carlo simulation for a single player."""
        player = self.get_player(player_name)
        if not player:
            logger.warning(f"Player not found: {player_name}")
            return None
        if player_name not in self._simulation_cache:
            self._simulation_cache[player_name] = self.simulator.simulate_player(player)
        return self._simulation_cache[player_name]

    def simulate_all_players(self) -> List[Dict[str, Any]]:
        """Run simulations for all players, sorted by mean points."""
        results = []
        for player in self.active_players():
            sim = self.simulator.simulate_player(player)
            self._simulation_cache[player.name] = sim
            results.append(
                {
                    "player": player.name,
                    "role": player.role,
                    "team": player.team,
                    "mean_pts": sim.mean_pts,
                    "floor_p10": sim.p10,
                    "ceiling_p90": sim.p90,
                    "bust_pct": sim.bust_pct,
                    "boom_pct": sim.boom_pct,
                    "consistency": round(sim.consistency_score, 1),
                }
            )
        return sorted(results, key=lambda x: x["mean_pts"], reverse=True)

    def simulate_lineup(self, lineup: FantasyLineup) -> Dict[str, Any]:
        """Simulate total point distribution for a full lineup."""
        return self.simulator.simulate_lineup(lineup)

    # ── Grand League Tools ────────────────────────────────────────────────────

    def find_differentials(
        self,
        max_ownership: float = 25.0,
        min_pts: float = 50.0,
        top_n: int = 5,
    ) -> List[Dict[str, Any]]:
        return self.gl_optimizer.find_differentials(
            self.active_players(), max_ownership, min_pts, top_n
        )

    def gl_captain_recommendations(self, top_n: int = 5) -> List[Dict[str, Any]]:
        return self.gl_optimizer.recommend_captain_gl(self.active_players(), top_n)

    def h2h_captain_recommendations(self, top_n: int = 3) -> List[Dict[str, Any]]:
        return self.h2h_optimizer.recommend_captain_h2h(self.active_players(), top_n)

    # ── Matchup Analysis ──────────────────────────────────────────────────────

    def score_all_matchups(
        self,
        pitch_type: str = "BALANCED",
        opposition_strength: str = "MODERATE",
        home_team: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        results = []
        for player in self.active_players():
            home = home_team is not None and player.team == home_team
            results.append(
                self.matchup_scorer.score_matchup(
                    player, pitch_type, opposition_strength, home
                )
            )
        return sorted(results, key=lambda x: x["matchup_adjusted"], reverse=True)

    # ── Correlation & Stacking ────────────────────────────────────────────────

    def analyze_stack(self, player_names: List[str]) -> Dict[str, Any]:
        """Score a proposed player stack."""
        players = [p for p in self.players if p.name in player_names]
        return self.correlation_engine.score_stack(players)

    def suggest_stacks(
        self,
        stack_sizes: List[int] = (3, 4),
        min_stack_score: float = 60.0,
    ) -> List[Dict[str, Any]]:
        """Find the best team stacks from the player pool."""
        active = self.active_players()

        # Group by team
        by_team: Dict[str, List[Player]] = defaultdict(list)
        for p in active:
            by_team[p.team].append(p)

        stacks = []
        for team, team_players in by_team.items():
            team_players.sort(key=lambda p: p.predicted_pts, reverse=True)
            for size in stack_sizes:
                if len(team_players) < size:
                    continue
                top_players = team_players[:size]
                result = self.correlation_engine.score_stack(top_players)
                if result["stack_score"] >= min_stack_score:
                    stacks.append(
                        {
                            "team": team,
                            "stack": [p.name for p in top_players],
                            "stack_size": size,
                            "stack_score": result["stack_score"],
                            "avg_corr": result["avg_correlation"],
                            "total_pts": round(
                                sum(p.predicted_pts for p in top_players), 1
                            ),
                            "recommendation": result["recommendation"],
                        }
                    )

        return sorted(stacks, key=lambda s: s["stack_score"], reverse=True)

    # ── Portfolio Generation ──────────────────────────────────────────────────

    def generate_portfolio(
        self,
        base_lineup: FantasyLineup,
        n_lineups: int = 5,
        contest_type: str = "GRAND_LEAGUE",
    ) -> List[Dict[str, Any]]:
        """
        Generate a diversified portfolio of lineups.
        """
        gl_opt = self.gl_optimizer if contest_type == "GRAND_LEAGUE" else None

        lineups = self.diversifier.diversify(
            base_lineup=base_lineup,
            player_pool=self.active_players(),
            n_lineups=n_lineups,
            platform=self.platform,
            gl_optimizer=gl_opt,
        )

        return [
            {
                **lineup.to_dict(),
                "lineup_no": i + 1,
                "overlap_with_base": lineup.overlap_with(lineups[0]),
            }
            for i, lineup in enumerate(lineups)
        ]

    # ── Exposure Report ───────────────────────────────────────────────────────

    def exposure_report(self) -> List[Dict[str, Any]]:
        return self.exposure_tracker.report()

    # ── Late Swap ─────────────────────────────────────────────────────────────

    def get_late_swap_advice(
        self,
        lineup: FantasyLineup,
        updated_statuses: Dict[str, dict],
    ) -> List[Dict[str, Any]]:
        return self.late_swap_advisor.advise(
            lineup, self.active_players(), updated_statuses
        )

    # ── Bankroll ──────────────────────────────────────────────────────────────

    def allocate_bankroll(
        self,
        budget: float,
        risk_profile: str = "MODERATE",
        n_lineups: int = 5,
    ) -> Dict[str, Any]:
        return self.bankroll_manager.allocate(budget, risk_profile, n_lineups)

    # ── Risk-Reward Matrix ────────────────────────────────────────────────────

    def risk_reward_matrix(self) -> List[Dict[str, Any]]:
        """
        Build a risk vs reward matrix for all players.
        Useful for visualizing player selection tradeoffs.
        """
        active = self.active_players()
        matrix = []
        for p in active:
            ceiling = p.ceiling or PointsCalculator.estimate_ceiling(p)
            floor = p.floor or PointsCalculator.estimate_floor(p)
            matrix.append(
                {
                    "player": p.name,
                    "role": p.role,
                    "team": p.team,
                    "floor": round(floor, 1),
                    "predicted": round(p.predicted_pts, 1),
                    "ceiling": round(ceiling, 1),
                    "risk_score": p.risk_score,
                    "upside": round(ceiling - p.predicted_pts, 1),
                    "downside": round(p.predicted_pts - floor, 1),
                    "ev_per_credit": round(p.expected_value, 2),
                    "ownership_pct": p.ownership_pct,
                    "gl_value": round(p.gl_value(), 1),
                    "h2h_value": round(p.h2h_value(), 1),
                    "quadrant": self._risk_reward_quadrant(p),
                }
            )
        return sorted(matrix, key=lambda x: x["gl_value"], reverse=True)

    @staticmethod
    def _risk_reward_quadrant(player: Player) -> str:
        """
        Classify player into one of four quadrants:
        HIGH FLOOR HIGH CEILING | LOW FLOOR HIGH CEILING
        HIGH FLOOR LOW CEILING  | LOW FLOOR LOW CEILING
        """
        mid = player.predicted_pts
        high_ceiling = (player.ceiling or mid * 1.5) > mid * 1.6
        high_floor = (player.floor or mid * 0.3) > mid * 0.35

        if high_ceiling and high_floor:
            return "SAFE_UPSIDE"  # Best picks: reliable + explosive
        elif high_ceiling and not high_floor:
            return "HIGH_RISK_HIGH_REWARD"  # GL differentials
        elif not high_ceiling and high_floor:
            return "SAFE_FLOOR"  # H2H safe picks
        else:
            return "AVOID"  # Low ceiling, low floor

    # ── Summary ───────────────────────────────────────────────────────────────

    def match_summary(self) -> Dict[str, Any]:
        """High-level summary of the match fantasy landscape."""
        active = self.active_players()
        by_role: Dict[str, list] = defaultdict(list)
        for p in active:
            by_role[p.role].append(p)

        return {
            "total_players": len(active),
            "by_role": {r: len(ps) for r, ps in by_role.items()},
            "top_predicted": sorted(
                active, key=lambda p: p.predicted_pts, reverse=True
            )[:3],
            "top_gl": sorted(active, key=lambda p: p.gl_value(), reverse=True)[:3],
            "top_h2h": sorted(active, key=lambda p: p.h2h_value(), reverse=True)[:3],
            "differentials": [p.name for p in active if p.is_differential][:5],
            "must_picks": [
                p.name
                for p in active
                if p.ownership_pct > 70 and p.confidence == "high"
            ][:3],
            "avoid": [p.name for p in active if p.risk_score > 75 or not p.is_playing][
                :3
            ],
        }


# ─────────────────────────────────────────────────────────────────────────────
# QUICK TEST
# ─────────────────────────────────────────────────────────────────────────────

# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC ADAPTER — used by backend/api.py: POST /fantasy/advanced
# ─────────────────────────────────────────────────────────────────────────────


ADVANCED_SCORE_WEIGHTS = {
    "recent_form": 0.30,
    "opponent": 0.20,
    "historical": 0.15,
    "venue": 0.10,
    "opportunity": 0.10,
    "consistency": 0.10,
    "context": 0.05,
}


def _bounded_score(value: Optional[float], scale: float = 60.0) -> Optional[float]:
    if value is None:
        return None
    return round(max(0.0, min(100.0, float(value) / scale * 100.0)), 1)


def _parse_match_date(value: Any) -> Optional[Any]:
    try:
        from datetime import datetime

        if hasattr(value, "date"):
            return value.date() if hasattr(value, "date") else value
        text = str(value or "").replace("Z", "+00:00")
        return datetime.fromisoformat(text).date()
    except Exception:
        return None


def _advanced_player_profiles(
    players: List[dict],
    team1: str,
    team2: str,
    venue: Optional[str],
) -> Dict[str, dict]:
    """Build transparent historical profiles in one bulk database query.

    Missing history is kept explicit. No synthetic opponent, venue, or form
    numbers are inserted into the profile.
    """
    from datetime import date
    from backend.database import read_session

    names = [p["name"] for p in players if p.get("name")]
    profiles = {
        name: {
            "matches": [], "opponent_matches": [], "venue_matches": [],
            "recent_matches": [], "data_quality": "Insufficient Data",
        }
        for name in names
    }
    if not names:
        return profiles

    placeholders = ",".join("?" for _ in names)
    try:
        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT pms.player_name, pms.team, pms.runs, pms.balls_faced,
                       pms.wickets, pms.overs_bowled, pms.runs_conceded,
                       pms.got_out, pms.fantasy_points, m.date, m.venue,
                       m.team1, m.team2
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE pms.player_name IN ({placeholders})
                ORDER BY m.date DESC
                """,
                names,
            ).fetchall()
    except Exception as exc:
        logger.warning("advanced historical profile query failed: %s", exc)
        return profiles

    team1_key, team2_key = team1.casefold(), team2.casefold()
    venue_key = (venue or "").casefold()
    for row in rows:
        item = dict(row)
        name = item.get("player_name")
        if name not in profiles:
            continue
        player_team = str(item.get("team") or "").casefold()
        match_teams = f"{item.get('team1', '')} {item.get('team2', '')}".casefold()
        opponent_key = team2_key if team1_key in player_team else team1_key
        is_opponent_match = opponent_key and opponent_key in match_teams
        is_venue_match = bool(venue_key and venue_key in str(item.get("venue") or "").casefold())
        profiles[name]["matches"].append(item)
        if is_opponent_match:
            profiles[name]["opponent_matches"].append(item)
        if is_venue_match:
            profiles[name]["venue_matches"].append(item)

    today = date.today()
    for name, profile in profiles.items():
        matches = profile["matches"]
        recent = matches[:10]
        profile["recent_matches"] = recent
        fps = [float(r.get("fantasy_points") or 0) for r in matches]
        recent_fps = [float(r.get("fantasy_points") or 0) for r in recent]
        opp_fps = [float(r.get("fantasy_points") or 0) for r in profile["opponent_matches"]]
        venue_fps = [float(r.get("fantasy_points") or 0) for r in profile["venue_matches"]]

        def avg(values: List[float]) -> Optional[float]:
            return round(sum(values) / len(values), 1) if values else None

        def low_rate(values: List[float]) -> Optional[float]:
            return round(sum(v < 20 for v in values) / len(values) * 100, 1) if values else None

        overall_avg = avg(fps)
        recent_avg = avg(recent_fps)
        opp_avg = avg(opp_fps)
        venue_avg = avg(venue_fps)
        profile["matches_count"] = len(matches)
        profile["overall_avg_fp"] = overall_avg
        profile["recent_avg_fp"] = recent_avg
        profile["opponent_avg_fp"] = opp_avg
        profile["venue_avg_fp"] = venue_avg
        profile["recent_form_score"] = _bounded_score(recent_avg)
        profile["historical_score"] = _bounded_score(overall_avg)
        profile["opponent_score"] = _bounded_score(opp_avg)
        profile["venue_score"] = _bounded_score(venue_avg)
        avg_balls = avg([float(r.get("balls_faced") or 0) for r in recent])
        avg_overs = avg([float(r.get("overs_bowled") or 0) for r in recent])
        profile["opportunity_score"] = round(max(
            _bounded_score(avg_balls, 30.0) or 0.0,
            _bounded_score(avg_overs, 4.0) or 0.0,
        ), 1) if recent else None
        profile["low_return_rate"] = low_rate(recent_fps)
        profile["opponent_low_return_rate"] = low_rate(opp_fps)
        profile["runs_vs_opponent"] = sum(int(r.get("runs") or 0) for r in profile["opponent_matches"])
        profile["wickets_vs_opponent"] = sum(int(r.get("wickets") or 0) for r in profile["opponent_matches"])
        profile["strike_rate_vs_opponent"] = round(
            sum(float(r.get("runs") or 0) for r in profile["opponent_matches"])
            / max(1, sum(float(r.get("balls_faced") or 0) for r in profile["opponent_matches"])) * 100,
            1,
        ) if opp_fps else None
        profile["economy_vs_opponent"] = round(
            sum(float(r.get("runs_conceded") or 0) for r in profile["opponent_matches"])
            / max(1.0, sum(float(r.get("overs_bowled") or 0) for r in profile["opponent_matches"])),
            2,
        ) if opp_fps else None

        if len(recent_fps) >= 4:
            mean = sum(recent_fps) / len(recent_fps)
            variance = sum((v - mean) ** 2 for v in recent_fps) / len(recent_fps)
            profile["consistency_score"] = round(
                max(0.0, min(100.0, 100 - (variance ** 0.5 / max(mean, 1) * 100))),
                1,
            )
        else:
            profile["consistency_score"] = None

        profile["opponent_failure_penalty"] = 0.0
        if len(opp_fps) >= 3:
            repeated_failure = (profile["opponent_low_return_rate"] or 0) >= 60
            materially_worse = overall_avg and opp_avg is not None and opp_avg < overall_avg * 0.80
            if repeated_failure or materially_worse:
                profile["opponent_failure_penalty"] = round(min(25.0, (profile["opponent_low_return_rate"] or 0) * 0.25 + (10 if materially_worse else 0)), 1)

        dated = [(r, _parse_match_date(r.get("date"))) for r in recent]
        dated = [(r, d) for r, d in dated if d]
        matches_14 = sum((today - d).days <= 14 for _, d in dated)
        matches_30 = sum((today - d).days <= 30 for _, d in dated)
        recent_three = recent_fps[:3]
        prior_three = recent_fps[3:6]
        decline = (sum(prior_three) / len(prior_three) - sum(recent_three) / len(recent_three)) if len(recent_three) == 3 and len(prior_three) == 3 else 0.0
        profile["workload_matches_14d"] = matches_14
        profile["workload_matches_30d"] = matches_30
        profile["workload_decline"] = round(max(0.0, decline), 1)
        profile["workload_penalty"] = round(min(15.0, decline * 0.25), 1) if matches_14 >= 4 and decline > 0 else 0.0
        profile["workload_status"] = "High workload + decline" if profile["workload_penalty"] else ("High workload, stable output" if matches_14 >= 4 else "Normal workload")
        profile["data_quality"] = "Strong" if len(matches) >= 10 else ("Moderate" if len(matches) >= 3 else "Insufficient Data")

    return profiles


def get_advanced_team(
    team1: str,
    team2: str,
    venue: Optional[str] = None,
    contest_type: str = "grand_league",
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Build an "advanced" fantasy team for team1 vs team2.

    Layers Grand-League / Head-to-Head differential analytics, Monte-Carlo
    simulation, risk-reward quadrants and stack suggestions on top of the
    base-XI produced by fantasy_team.select_best_xi().
    """
    from backend.database import get_team_composition
    from backend.fantasy_team import (
        PLATFORM_RULES,
        _greedy_select,
        _local_improve,
        _score_players_for_match,
        compute_risk_score,
        estimate_ownership,
        get_player_status,
        select_best_xi,
    )

    must_include = must_include or []
    must_exclude = must_exclude or []

    def _flatten(comp: dict) -> List[str]:
        names: List[str] = []
        for players in comp.get("by_role", {}).values():
            names.extend(p["name"] for p in players)
        return names

    def _credits(comp: dict) -> Dict[str, float]:
        creds: Dict[str, float] = {}
        for players in comp.get("by_role", {}).values():
            for p in players:
                creds[p["name"]] = p.get("dream11_credit", 8.5)
        return creds

    def _roles(comp: dict) -> Dict[str, str]:
        roles: Dict[str, str] = {}
        for role, players in comp.get("by_role", {}).items():
            for p in players:
                roles[p["name"]] = role
        return roles

    t1_comp = get_team_composition(team1)
    t2_comp = get_team_composition(team2)

    team1_players = _flatten(t1_comp)
    team2_players = _flatten(t2_comp)

    if not team1_players or not team2_players:
        return {"error": f"Squad not found for {team1 if not team1_players else team2}"}

    player_credits = {**_credits(t1_comp), **_credits(t2_comp)}
    player_roles = {**_roles(t1_comp), **_roles(t2_comp)}

    platform = "MYTEAM11" if contest_type == "head2head" else "DREAM11"

    base_xi = select_best_xi(
        team1_name=team1,
        team1_players=team1_players,
        team2_name=team2,
        team2_players=team2_players,
        venue=venue or "Unknown",
        player_roles=player_roles,
        player_credits=player_credits,
        platform=platform,
        must_include=must_include,
        must_exclude=must_exclude,
    )

    if "error" in base_xi:
        return base_xi

    detailed_xi = base_xi.get("detailed", [])
    xi_names = base_xi.get("best_xi", [p.get("player") for p in detailed_xi])

    # Score the full available squad for analysis. The selected XI alone cannot
    # produce useful differentials or replacement suggestions.
    full_scores = list(base_xi.get("candidate_pool") or [])
    if not full_scores:
        try:
            full_scores = _score_players_for_match(
                team1,
                team1_players,
                team2,
                team2_players,
                venue or "Unknown",
                "BALANCED",
                player_roles,
                player_credits,
            )
        except Exception as e:
            logger.warning(f"full squad scoring failed: {e}")
            full_scores = []

    score_by_name = {p.get("player"): p for p in full_scores if p.get("player")}
    for p in full_scores:
        name = p["player"]
        p["role"] = player_roles.get(name, "BAT")
        p["credit"] = player_credits.get(name, 8.5)
        p["ownership_pct"] = estimate_ownership(name, p.get("predicted_pts", 0), full_scores)
        p["risk_score"] = compute_risk_score(p)
        status = get_player_status(name)
        p["is_playing"] = status.get("is_playing", True) and not status.get("is_injured", False)

    # Keep selected-XI metadata authoritative, then add selector alternates.
    for p in detailed_xi:
        name = p.get("player")
        score_by_name[name] = {
            **score_by_name.get(name, {}),
            **p,
            "role": p.get("role") or player_roles.get(name, "BAT"),
            "credit": p.get("credit") or player_credits.get(name, 8.5),
            "adjusted_pts": p.get("adjusted_pts") or p.get("predicted_pts") or 0,
            "is_playing": p.get("is_playing", True),
        }
    for p in base_xi.get("alternates", []):
        name = p.get("player")
        if name and name not in score_by_name:
            score_by_name[name] = {
                **p,
                "role": p.get("role") or player_roles.get(name, "BAT"),
                "credit": p.get("credit") or player_credits.get(name, 8.5),
                "predicted_pts": p.get("predicted_pts") or 0,
                "adjusted_pts": p.get("predicted_pts") or 0,
                "ownership_pct": p.get("ownership_pct", 30),
                "risk_score": 50,
                "is_playing": True,
            }

    profile_inputs = [
        {
            "name": name,
            "role": value.get("role") or player_roles.get(name, "BAT"),
        }
        for name, value in score_by_name.items()
    ]
    profiles = _advanced_player_profiles(profile_inputs, team1, team2, venue)
    ranked_pool = []
    for name, p in score_by_name.items():
        profile = profiles.get(name, {})
        predicted = float(p.get("adjusted_pts") or p.get("predicted_pts") or 0)
        fallback_historical = _bounded_score(predicted, 80.0)
        if profile.get("historical_score") is None:
            profile["historical_score"] = fallback_historical
            profile["prediction_fallback_used"] = True
        else:
            profile["prediction_fallback_used"] = False
        if profile.get("opportunity_score") is None:
            profile["opportunity_score"] = _bounded_score(predicted, 90.0)
        if profile.get("consistency_score") is None:
            profile["consistency_score"] = 50.0

        components = {
            "recent_form": profile.get("recent_form_score"),
            "opponent": profile.get("opponent_score"),
            "historical": profile.get("historical_score"),
            "venue": profile.get("venue_score"),
            "opportunity": profile.get("opportunity_score"),
            "consistency": profile.get("consistency_score"),
            "context": max(0.0, 100.0 - float(p.get("risk_score") or 50)),
        }
        available_weight = sum(ADVANCED_SCORE_WEIGHTS[key] for key, value in components.items() if value is not None)
        selection_score = sum(
            float(value) * ADVANCED_SCORE_WEIGHTS[key]
            for key, value in components.items()
            if value is not None
        ) / max(available_weight, 0.01)
        selection_probability = max(
            0.0,
            min(100.0, selection_score - float(profile.get("opponent_failure_penalty") or 0) - float(profile.get("workload_penalty") or 0)),
        )
        profile["selection_probability"] = round(selection_probability, 1)
        profile["overall_selection_score"] = round(selection_score, 1)
        profile["risk_level"] = (
            "SAFE" if selection_probability >= 70 and float(profile.get("opponent_failure_penalty") or 0) < 8
            else "HIGH RISK" if selection_probability < 45 or float(profile.get("opponent_failure_penalty") or 0) >= 15
            else "DIFFERENTIAL"
        )
        profile["captain_probability"] = round(min(100.0, selection_probability * 0.65 + float(profile.get("opportunity_score") or 50) * 0.20 + float(profile.get("consistency_score") or 50) * 0.15), 1)
        profile["vice_captain_probability"] = round(min(100.0, selection_probability * 0.70 + float(profile.get("consistency_score") or 50) * 0.20 + float(profile.get("opportunity_score") or 50) * 0.10), 1)
        profile["reason"] = (
            f"Recent form {profile.get('recent_avg_fp') if profile.get('recent_avg_fp') is not None else 'Insufficient Data'} FP; "
            f"vs opponent {profile.get('opponent_avg_fp') if profile.get('opponent_avg_fp') is not None else 'Insufficient Data'} FP; "
            f"{profile['risk_level'].replace('_', ' ').title()} risk."
        )
        p["advanced_profile"] = profile
        p["adjusted_pts"] = selection_probability
        ranked_pool.append(p)

    ranked_pool.sort(key=lambda item: item.get("adjusted_pts", 0), reverse=True)
    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
    advanced_xi = _greedy_select(
        ranked_pool,
        player_roles,
        player_credits,
        platform=platform,
        must_include=must_include,
        must_exclude=must_exclude,
        budget=rules["credits"],
    )
    if len(advanced_xi) == 11:
        advanced_xi = _local_improve(
            advanced_xi,
            ranked_pool,
            player_roles,
            player_credits,
            rules,
            budget=rules["credits"],
            must_incl=set(must_include),
        )
        xi_names = [p["player"] for p in advanced_xi]
        detailed_xi = [
            {**p, "player": p["player"], "adjusted_pts": p.get("advanced_profile", {}).get("selection_probability", p.get("adjusted_pts", 0))}
            for p in advanced_xi
        ]
        base_xi["best_xi"] = xi_names
        base_xi["captain"] = xi_names[0]
        base_xi["vice_captain"] = xi_names[1]

    # ── Feed the full candidate pool into the AdvancedFantasyEngine ──
    engine = AdvancedFantasyEngine(platform=platform, n_simulations=3000)
    player_pool = []
    for p in score_by_name.values():
        name = p.get("player")
        player_pool.append(
            {
                "name": name,
                "role": p.get("role") or player_roles.get(name, "BAT"),
                "team": team1 if name in team1_players else team2,
                "credits": p.get("credit") or player_credits.get(name, 8.5),
                "form": p.get("form", 55.0),
                "predicted_pts": p.get("adjusted_pts") or p.get("predicted_pts") or 40.0,
                "ownership_pct": p.get("ownership_pct", 30.0),
                "risk_score": p.get("risk_score", 50),
                "confidence": p.get("confidence", "medium"),
                "is_playing": p.get("is_playing", True),
            }
        )
    engine.load_players(player_pool)

    try:
        differentials = engine.find_differentials(max_ownership=35, min_pts=30, top_n=6)
    except Exception as e:
        logger.warning(f"find_differentials failed: {e}")
        differentials = []

    try:
        if contest_type == "head2head":
            captain_recs = engine.h2h_captain_recommendations(top_n=5)
        else:
            captain_recs = engine.gl_captain_recommendations(top_n=5)
    except Exception as e:
        logger.warning(f"captain recommendations failed: {e}")
        captain_recs = []

    try:
        risk_reward = engine.risk_reward_matrix()
    except Exception as e:
        logger.warning(f"risk_reward_matrix failed: {e}")
        risk_reward = []

    try:
        stacks = engine.suggest_stacks()
    except Exception as e:
        logger.warning(f"suggest_stacks failed: {e}")
        stacks = []

    try:
        sim_results = engine.simulate_all_players()
        simulation = {
            "team_mean_pts": round(sum(r["mean_pts"] for r in sim_results), 1),
            "team_floor_p10": round(sum(r["floor_p10"] for r in sim_results), 1),
            "team_ceiling_p90": round(sum(r["ceiling_p90"] for r in sim_results), 1),
            "players": sim_results,
        }
    except Exception as e:
        logger.warning(f"simulate_all_players failed: {e}")
        simulation = {}

    def _profile_entry(player: dict) -> Dict[str, Any]:
        profile = player.get("advanced_profile", {})
        recent_rows = profile.get("recent_matches", [])
        return {
            "player": player.get("player"),
            "team": team1 if player.get("player") in team1_players else team2,
            "role": player.get("role") or player_roles.get(player.get("player"), "BAT"),
            "selection_probability": profile.get("selection_probability"),
            "overall_selection_score": profile.get("overall_selection_score"),
            "predicted_pts": round(float(player.get("predicted_pts") or 0), 1),
            "recent_form_score": profile.get("recent_form_score"),
            "opponent_performance_score": profile.get("opponent_score"),
            "venue_performance_score": profile.get("venue_score"),
            "historical_score": profile.get("historical_score"),
            "opportunity_score": profile.get("opportunity_score"),
            "consistency_score": profile.get("consistency_score"),
            "risk_level": profile.get("risk_level", "HIGH RISK"),
            "captain_probability": profile.get("captain_probability"),
            "vice_captain_probability": profile.get("vice_captain_probability"),
            "data_quality": profile.get("data_quality", "Insufficient Data"),
            "matches_analyzed": profile.get("matches_count", 0),
            "recent_matches": [
                {
                    "date": str(row.get("date") or ""),
                    "runs": row.get("runs", 0),
                    "wickets": row.get("wickets", 0),
                    "fantasy_points": row.get("fantasy_points", 0),
                }
                for row in recent_rows[:10]
            ],
            "reason": profile.get("reason", "Insufficient Data"),
        }

    player_ranking = [_profile_entry(player) for player in ranked_pool]
    selected_profiles = [entry for entry in player_ranking if entry["player"] in set(xi_names)]
    captain_candidates = sorted(player_ranking, key=lambda item: item.get("captain_probability") or 0, reverse=True)[:5]
    vice_captain_candidates = sorted(player_ranking, key=lambda item: item.get("vice_captain_probability") or 0, reverse=True)[:5]
    captain_player = max(selected_profiles, key=lambda item: item.get("captain_probability") or 0, default=None)
    vc_pool = [item for item in selected_profiles if not captain_player or item["player"] != captain_player["player"]]
    vice_captain_player = max(vc_pool, key=lambda item: item.get("vice_captain_probability") or 0, default=None)
    if captain_player:
        base_xi["captain"] = captain_player["player"]
    if vice_captain_player:
        base_xi["vice_captain"] = vice_captain_player["player"]

    opponent_analysis = [
        {
            "player": item["player"],
            "opponent": team2 if item["player"] in team1_players else team1,
            "matches": profiles.get(item["player"], {}).get("opponent_matches", []).__len__(),
            "avg_fantasy_points": profiles.get(item["player"], {}).get("opponent_avg_fp"),
            "runs": profiles.get(item["player"], {}).get("runs_vs_opponent", 0),
            "wickets": profiles.get(item["player"], {}).get("wickets_vs_opponent", 0),
            "strike_rate": profiles.get(item["player"], {}).get("strike_rate_vs_opponent"),
            "economy": profiles.get(item["player"], {}).get("economy_vs_opponent"),
            "failure_penalty": profiles.get(item["player"], {}).get("opponent_failure_penalty", 0),
            "last_5": [
                {"date": str(row.get("date") or ""), "fantasy_points": row.get("fantasy_points", 0), "runs": row.get("runs", 0), "wickets": row.get("wickets", 0)}
                for row in profiles.get(item["player"], {}).get("opponent_matches", [])[:5]
            ],
        }
        for item in player_ranking
    ]
    failure_players = [
        item for item in player_ranking
        if (profiles.get(item["player"], {}).get("opponent_failure_penalty", 0) or 0) > 0
        or (profiles.get(item["player"], {}).get("low_return_rate") or 0) >= 60
    ]
    recent_form_analysis = sorted(player_ranking, key=lambda item: item.get("recent_form_score") or 0, reverse=True)
    workload_analysis = [
        {
            "player": item["player"],
            "matches_14d": profiles.get(item["player"], {}).get("workload_matches_14d", 0),
            "matches_30d": profiles.get(item["player"], {}).get("workload_matches_30d", 0),
            "performance_decline": profiles.get(item["player"], {}).get("workload_decline", 0),
            "penalty": profiles.get(item["player"], {}).get("workload_penalty", 0),
            "status": profiles.get(item["player"], {}).get("workload_status", "Insufficient Data"),
        }
        for item in player_ranking
    ]
    safe_picks = [item for item in player_ranking if item["risk_level"] == "SAFE"][:8]
    differential_picks_ranked = [item for item in player_ranking if item["risk_level"] == "DIFFERENTIAL"][:8]
    high_risk_picks = [item for item in player_ranking if item["risk_level"] == "HIGH RISK"][:8]

    def _alternative(style: str, score_adjuster) -> Dict[str, Any]:
        variant_pool = []
        for player in ranked_pool:
            variant = dict(player)
            variant["adjusted_pts"] = score_adjuster(player)
            variant_pool.append(variant)
        variant_xi = _greedy_select(variant_pool, player_roles, player_credits, platform=platform, budget=rules["credits"], ignore_live_status=True)
        if len(variant_xi) < 11:
            return {"name": style, "players": [], "risk_level": "HIGH RISK", "strength_score": 0}
        variant_profiles = [_profile_entry(player) for player in variant_xi]
        cap = max(variant_profiles, key=lambda item: item.get("captain_probability") or 0)
        vc = max((item for item in variant_profiles if item["player"] != cap["player"]), key=lambda item: item.get("vice_captain_probability") or 0)
        return {
            "name": style,
            "players": [item["player"] for item in variant_profiles],
            "strength_score": round(sum(item.get("selection_probability") or 0 for item in variant_profiles) / 11, 1),
            "captain": cap["player"],
            "vice_captain": vc["player"],
            "differentials": [item["player"] for item in variant_profiles if item["risk_level"] == "DIFFERENTIAL"][:3],
            "risk_level": "SAFE" if style == "Safe Team" else "DIFFERENTIAL" if style == "High-Risk Differential Team" else "BALANCED",
        }

    alternative_teams = [
        _alternative("Safe Team", lambda player: (player.get("advanced_profile", {}).get("selection_probability") or 0) + (player.get("advanced_profile", {}).get("consistency_score") or 0) * 0.15),
        _alternative("Balanced Team", lambda player: player.get("advanced_profile", {}).get("selection_probability") or 0),
        _alternative("High-Risk Differential Team", lambda player: (player.get("advanced_profile", {}).get("selection_probability") or 0) + (100 - float(player.get("ownership_pct") or 50)) * 0.20),
    ]

    def _recommendation_entry(player_name: str, fallback_reason: str, *, score: Optional[float] = None, ownership: Optional[float] = None, predicted: Optional[float] = None, role: Optional[str] = None, team: Optional[str] = None, confidence: Optional[str] = None) -> Dict[str, Any]:
        base = {
            "player": player_name,
            "role": role,
            "team": team,
            "reason": fallback_reason,
            "confidence": confidence,
            "ownership_pct": ownership,
            "predicted_pts": predicted,
        }
        if score is not None:
            base["score"] = score
        return {k: v for k, v in base.items() if v is not None}

    recommendations: List[Dict[str, Any]] = []
    seen_names: set[str] = set()
    for item in captain_recs:
        player = item.get("player")
        if not player or player in seen_names:
            continue
        seen_names.add(player)
        recommendations.append(
            _recommendation_entry(
                player,
                "Best captain/VC option for this matchup.",
                score=item.get("gl_captain_score") or item.get("h2h_score"),
                ownership=item.get("ownership_pct"),
                predicted=item.get("ceiling_as_cap") or item.get("floor_as_cap"),
                role=item.get("role"),
                confidence=item.get("confidence"),
            )
        )

    for item in differentials:
        player = item.get("player")
        if not player or player in seen_names:
            continue
        seen_names.add(player)
        recommendations.append(
            _recommendation_entry(
                player,
                item.get("reason", "High-upside differential pick."),
                score=item.get("gl_score"),
                ownership=item.get("ownership_pct"),
                predicted=item.get("predicted_pts"),
                role=item.get("role"),
                team=item.get("team"),
            )
        )

    risky_players = [p for p in risk_reward if p.get("player") and p.get("player") not in seen_names]
    for item in risky_players[:4]:
        player = item.get("player")
        if not player:
            continue
        seen_names.add(player)
        recommendations.append(
            _recommendation_entry(
                player,
                f"Risk-reward quadrant: {item.get('quadrant', 'balanced')}",
                score=item.get("gl_value") or item.get("h2h_value"),
                ownership=item.get("ownership_pct"),
                predicted=item.get("predicted"),
                role=item.get("role"),
                team=item.get("team"),
            )
        )

    if not recommendations:
        for p in detailed_xi[:5]:
            player = p.get("player")
            if player:
                recommendations.append(
                    {
                        "player": player,
                        "role": p.get("role") or player_roles.get(player, "BAT"),
                        "team": p.get("team", team1 if player in team1_players else team2),
                        "reason": "Core XI member with strong projected fantasy value.",
                        "predicted_pts": p.get("adjusted_pts") or p.get("predicted_pts"),
                    }
                )

    diff_picks = [
        {
            "player": p.get("player"),
            "role": p.get("role"),
            "team": p.get("team"),
            "predicted_pts": p.get("predicted_pts"),
            "ownership_pct": p.get("ownership_pct"),
            "ceiling": p.get("ceiling"),
            "reason": p.get("reason", "High-upside differential pick."),
        }
        for p in differentials
    ]

    xi_name_set = set(xi_names)
    avoid_picks = [
        {
            "player": item.get("player"),
            "role": item.get("role"),
            "team": item.get("team"),
            "risk_score": item.get("risk_score"),
            "predicted_pts": item.get("predicted"),
            "reason": f"{item.get('quadrant', 'AVOID')} profile or high downside.",
        }
        for item in risk_reward
        if item.get("player") and (
            item.get("quadrant") == "AVOID" or float(item.get("risk_score") or 0) >= 75
        )
    ][:5]

    swap_options = []
    for item in risk_reward:
        player = item.get("player")
        if not player or player in xi_name_set:
            continue
        same_role_xi = [
            p for p in detailed_xi
            if (p.get("role") or player_roles.get(p.get("player"), "BAT")) == item.get("role")
        ]
        weakest = min(
            (float(p.get("adjusted_pts") or p.get("predicted_pts") or 0) for p in same_role_xi),
            default=0,
        )
        if float(item.get("predicted") or 0) > weakest:
            swap_options.append({
                "player": player,
                "role": item.get("role"),
                "team": item.get("team"),
                "predicted_pts": item.get("predicted"),
                "replace_role": item.get("role"),
                "reason": "Higher projected value than the weakest selected player in this role.",
            })
    swap_options = swap_options[:5]

    team_summary = base_xi.get("team_summary") or {}
    avg_points = 0.0
    if detailed_xi:
        avg_points = round(sum(float(p.get("adjusted_pts") or p.get("predicted_pts") or 0) for p in detailed_xi) / len(detailed_xi), 1)

    analysis = {
        "summary": {
            "team1": team1,
            "team2": team2,
            "venue": venue or "Unknown",
            "contest_type": contest_type,
            "captain": base_xi.get("captain"),
            "vice_captain": base_xi.get("vice_captain"),
            "avg_projected_points": avg_points,
            "credits_used": team_summary.get("credits_used"),
            "balance_score": team_summary.get("balance_score"),
            "differential_count": len(diff_picks),
            "candidate_pool_size": len(player_pool),
            "avoid_count": len(avoid_picks),
            "swap_count": len(swap_options),
            "team_mean_pts": simulation.get("team_mean_pts") if isinstance(simulation, dict) else None,
            "team_floor_p10": simulation.get("team_floor_p10") if isinstance(simulation, dict) else None,
            "team_ceiling_p90": simulation.get("team_ceiling_p90") if isinstance(simulation, dict) else None,
            "risk_profile": "head_to_head" if contest_type == "head2head" else "grand_league",
            "weights": ADVANCED_SCORE_WEIGHTS,
            "best_xi_size": len(selected_profiles),
        },
        "best_playing_xi": selected_profiles,
        "captain": captain_player,
        "vice_captain": vice_captain_player,
        "captain_candidates": captain_candidates,
        "vice_captain_candidates": vice_captain_candidates,
        "player_selection_ranking": player_ranking,
        "opponent_analysis": opponent_analysis,
        "failure_players": failure_players,
        "recent_form_analysis": recent_form_analysis,
        "workload_analysis": workload_analysis,
        "safe_picks": safe_picks,
        "differential_picks_ranked": differential_picks_ranked,
        "high_risk_picks": high_risk_picks,
        "alternative_teams": alternative_teams,
        "recommendations": recommendations,
        "differential_picks": diff_picks,
        "avoid_picks": avoid_picks,
        "swap_options": swap_options,
        "captain_recommendations": captain_recs,
        "risk_reward": risk_reward,
        "stacks": stacks,
        "simulation": simulation,
        "message": (
            f"{team1} vs {team2} @ {venue or 'Unknown'} — {len(recommendations)} key picks identified with "
            f"{len(diff_picks)} differential options and a captain profile tuned for {contest_type}."
        ),
    }

    return {
        "team1": team1,
        "team2": team2,
        "venue": venue or "Unknown",
        "contest_type": contest_type,
        "base_xi": base_xi,
        "xi": xi_names,
        "captain": base_xi.get("captain"),
        "vice_captain": base_xi.get("vice_captain"),
        "differentials": differentials,
        "differential_picks": diff_picks,
        "avoid_picks": avoid_picks,
        "swap_options": swap_options,
        "captain_recommendations": captain_recs,
        "recommendations": recommendations,
        "risk_reward": risk_reward,
        "stacks": stacks,
        "simulation": simulation,
        "analysis": analysis,
        "best_playing_xi": selected_profiles,
        "player_selection_ranking": player_ranking,
        "opponent_analysis": opponent_analysis,
        "failure_players": failure_players,
        "recent_form_analysis": recent_form_analysis,
        "workload_analysis": workload_analysis,
        "safe_picks": safe_picks,
        "differential_picks_ranked": differential_picks_ranked,
        "high_risk_picks": high_risk_picks,
        "alternative_teams": alternative_teams,
        "message": analysis["message"],
    }


if __name__ == "__main__":
    # Sample players for testing
    sample_players = [
        {
            "name": "V Kohli",
            "role": "BAT",
            "team": "RCB",
            "credits": 10.5,
            "predicted_pts": 85,
            "ownership_pct": 65,
            "form": 80,
            "confidence": "high",
            "batting_order": 3,
        },
        {
            "name": "RG Sharma",
            "role": "BAT",
            "team": "MI",
            "credits": 10.0,
            "predicted_pts": 78,
            "ownership_pct": 55,
            "form": 72,
            "confidence": "high",
            "batting_order": 1,
        },
        {
            "name": "JJ Bumrah",
            "role": "BOWL",
            "team": "MI",
            "credits": 9.5,
            "predicted_pts": 72,
            "ownership_pct": 60,
            "form": 75,
            "confidence": "high",
            "bowling_order": 1,
        },
        {
            "name": "HH Pandya",
            "role": "AR",
            "team": "MI",
            "credits": 9.0,
            "predicted_pts": 65,
            "ownership_pct": 45,
            "form": 60,
            "confidence": "medium",
            "batting_order": 5,
            "bowling_order": 2,
        },
        {
            "name": "G Maxwell",
            "role": "AR",
            "team": "RCB",
            "credits": 9.0,
            "predicted_pts": 70,
            "ownership_pct": 35,
            "form": 68,
            "confidence": "medium",
            "batting_order": 4,
        },
        {
            "name": "KL Rahul",
            "role": "WK",
            "team": "MI",
            "credits": 9.5,
            "predicted_pts": 74,
            "ownership_pct": 50,
            "form": 70,
            "confidence": "high",
            "batting_order": 2,
        },
        {
            "name": "Mohammed Siraj",
            "role": "BOWL",
            "team": "RCB",
            "credits": 8.5,
            "predicted_pts": 58,
            "ownership_pct": 30,
            "form": 62,
            "confidence": "medium",
            "bowling_order": 2,
        },
        {
            "name": "Y Chahal",
            "role": "BOWL",
            "team": "RCB",
            "credits": 8.0,
            "predicted_pts": 55,
            "ownership_pct": 25,
            "form": 65,
            "confidence": "medium",
            "bowling_order": 3,
        },
        {
            "name": "T Natarajan",
            "role": "BOWL",
            "team": "MI",
            "credits": 8.0,
            "predicted_pts": 52,
            "ownership_pct": 20,
            "form": 58,
            "confidence": "low",
            "bowling_order": 3,
        },
        {
            "name": "Faf du Plessis",
            "role": "BAT",
            "team": "RCB",
            "credits": 9.0,
            "predicted_pts": 68,
            "ownership_pct": 40,
            "form": 65,
            "confidence": "medium",
            "batting_order": 1,
        },
        {
            "name": "A Tare",
            "role": "WK",
            "team": "RCB",
            "credits": 7.5,
            "predicted_pts": 45,
            "ownership_pct": 15,
            "form": 50,
            "confidence": "low",
            "batting_order": 7,
        },
        {
            "name": "Shahbaz Ahmed",
            "role": "AR",
            "team": "RCB",
            "credits": 8.0,
            "predicted_pts": 50,
            "ownership_pct": 12,
            "form": 55,
            "confidence": "low",
            "batting_order": 6,
            "bowling_order": 4,
        },
    ]

    engine = AdvancedFantasyEngine(platform="DREAM11", n_simulations=5000)
    engine.load_players(sample_players)

    print("\n" + "=" * 60)
    print("  ADVANCED FANTASY ENGINE — DEMO")
    print("=" * 60)

    print("\n🎯 DIFFERENTIAL PICKS (GL):")
    for d in engine.find_differentials(max_ownership=30, min_pts=45):
        print(
            f"  {d['player']:<20} Own: {d['ownership_pct']}%  Ceiling: {d['ceiling']}  GL Score: {d['gl_score']}"
        )

    print("\n👑 CAPTAIN PICKS (GL):")
    for c in engine.gl_captain_recommendations(top_n=3):
        print(
            f"  {c['player']:<20} Ceiling as C: {c['ceiling_as_cap']}  Own: {c['ownership_pct']}%  Differential: {c['is_differential']}"
        )

    print("\n🛡️ CAPTAIN PICKS (H2H):")
    for c in engine.h2h_captain_recommendations(top_n=3):
        print(
            f"  {c['player']:<20} Floor as C: {c['floor_as_cap']}  Confidence: {c['confidence']}"
        )

    print("\n📊 MATCHUP SCORES (BATTING pitch):")
    for m in engine.score_all_matchups(pitch_type="BATTING")[:5]:
        fav = "✅" if m["favorable"] else "⚠️"
        print(
            f"  {fav} {m['player']:<20} Base: {m['base_pts']}  Adjusted: {m['matchup_adjusted']}"
        )

    print("\n🔗 STACK SUGGESTIONS:")
    for s in engine.suggest_stacks()[:2]:
        print(
            f"  {s['team']} {s['stack_size']}-man: {s['stack']}  Score: {s['stack_score']}"
        )

    print("\n🎲 MONTE CARLO (V Kohli):")
    sim = engine.simulate_player("V Kohli")
    if sim:
        print(f"  Mean: {sim.mean_pts}  Floor(P10): {sim.p10}  Ceiling(P90): {sim.p90}")
        print(
            f"  Bust%: {sim.bust_pct}%  Boom%: {sim.boom_pct}%  Consistency: {round(sim.consistency_score,1)}"
        )

    print("\n📉 RISK-REWARD MATRIX (Top 5):")
    for r in engine.risk_reward_matrix()[:5]:
        print(
            f"  {r['player']:<20} Floor:{r['floor']}  Pred:{r['predicted']}  Ceil:{r['ceiling']}  {r['quadrant']}"
        )

    print("\n💰 BANKROLL (₹500 budget, MODERATE):")
    alloc = engine.allocate_bankroll(500, "MODERATE")
    for contest, info in alloc["allocation"].items():
        print(
            f"  {contest:<16} ₹{info['amount']}  ({info['pct']}%)  Variance: {info['variance']}"
        )

    print()
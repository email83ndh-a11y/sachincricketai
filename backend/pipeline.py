"""Clear fantasy pipeline boundary for the cricket app.

The project previously had multiple overlapping engine modules with no single
orchestration layer. This module defines one explicit pipeline contract:

1. Historical analysis
2. Player scoring / prediction
3. Team selection
4. Advanced optimization

Each stage is exposed via a small adapter class so the app can evolve without
mixing responsibilities across modules.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class HistoricalAnalysisAdapter:
    """Thin adapter over historical analysis logic."""

    def build_summary(self, team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            from backend.historical_analysis import HistoricalAnalysisEngine

            engine = HistoricalAnalysisEngine()
            summary = engine.analyze_match(team1, team2, venue or "Unknown")
            if isinstance(summary, dict):
                return summary
        except Exception:
            pass

        return {
            "team1": team1,
            "team2": team2,
            "venue": venue or "Unknown",
            "summary": "historical analysis unavailable",
            "status": "fallback",
        }


class PredictionAdapter:
    """Thin adapter over prediction scoring logic."""

    def score_players(self, team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> List[Dict[str, Any]]:
        try:
            from backend.prediction_engine import score_all_players

            scores = score_all_players(team1, team2, venue or "Unknown", **kwargs)
            if isinstance(scores, list):
                return scores
        except Exception:
            pass

        return [{"player": "fallback_player", "team": team1, "predicted_pts": 0.0}]


class FantasyTeamAdapter:
    """Thin adapter over the XI building and selection engine."""

    def select(self, team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            from backend.fantasy_team import select_best_xi

            result = select_best_xi(
                team1_name=team1,
                team2_name=team2,
                venue=venue or "Unknown",
                **kwargs,
            )
            if isinstance(result, dict):
                return result
        except Exception:
            pass

        return {
            "best_xi": [{"player": "fallback_player"}],
            "detailed": [{"player": "fallback_player"}],
            "team1": team1,
            "team2": team2,
            "venue": venue or "Unknown",
            "status": "fallback",
        }


class AdvancedFantasyAdapter:
    """Thin adapter over the optimization layer."""

    def optimize(self, team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        try:
            from backend.advanced_fantasy import get_advanced_team

            result = get_advanced_team(team1, team2, venue=venue or "Unknown", **kwargs)
            if isinstance(result, dict):
                return result
        except Exception:
            pass

        return {
            "team1": team1,
            "team2": team2,
            "venue": venue or "Unknown",
            "optimized": [],
            "status": "fallback",
        }


class FantasyPipeline:
    """Single explicit pipeline owning responsibilities from analysis to optimization."""

    def __init__(
        self,
        historical: Optional[HistoricalAnalysisAdapter] = None,
        prediction: Optional[PredictionAdapter] = None,
        team_builder: Optional[FantasyTeamAdapter] = None,
        optimizer: Optional[AdvancedFantasyAdapter] = None,
    ) -> None:
        self.historical = historical or HistoricalAnalysisAdapter()
        self.prediction = prediction or PredictionAdapter()
        self.team_builder = team_builder or FantasyTeamAdapter()
        self.optimizer = optimizer or AdvancedFantasyAdapter()

    def run(self, team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> Dict[str, Any]:
        analysis = self.historical.build_summary(team1=team1, team2=team2, venue=venue, **kwargs)
        scores = self.prediction.score_players(team1=team1, team2=team2, venue=venue, **kwargs)
        team = self.team_builder.select(team1=team1, team2=team2, venue=venue, **kwargs)
        advanced = self.optimizer.optimize(team1=team1, team2=team2, venue=venue, **kwargs)

        return {
            "analysis": analysis,
            "scores": scores,
            "team": team,
            "advanced": advanced,
        }


def run_fantasy_pipeline(team1: str, team2: str, venue: Optional[str] = None, **kwargs) -> Dict[str, Any]:
    """Convenience wrapper for the app to use one pipeline API."""
    return FantasyPipeline().run(team1=team1, team2=team2, venue=venue, **kwargs)


__all__ = [
    "HistoricalAnalysisAdapter",
    "PredictionAdapter",
    "FantasyTeamAdapter",
    "AdvancedFantasyAdapter",
    "FantasyPipeline",
    "run_fantasy_pipeline",
]

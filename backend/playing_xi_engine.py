"""Playing XI prediction engine.

This module produces a simple, explainable XI-confidence score for each player in
team selection. It intentionally stays lightweight and uses the project's
existing heuristics and historical DB data instead of adding a heavy ML stack.

Output fields:
- Player
- XI probability
- Role
- Expected position
- Expected overs
- Expected batting position
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple



@dataclass
class PlayerXIProjection:
    player: str
    role: str
    playing_probability_pct: float
    expected_position: int
    expected_overs: float
    expected_batting_position: int
    source: str = "heuristic"

    @property
    def confidence(self) -> str:
        if self.playing_probability_pct >= 85:
            return "high"
        if self.playing_probability_pct >= 65:
            return "medium"
        return "low"

    def as_dict(self) -> Dict[str, float | int | str]:
        return {
            "player": self.player,
            "role": self.role,
            "playing_probability_pct": round(self.playing_probability_pct, 1),
            "expected_position": self.expected_position,
            "expected_overs": round(self.expected_overs, 1),
            "expected_batting_position": self.expected_batting_position,
            "confidence": self.confidence,
        }


def _normalize_role(role: Optional[str]) -> str:
    value = str(role or "BAT").strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "WICKET_KEEPER": "WK",
        "WICKET_KEEPERS": "WK",
        "KEEPER": "WK",
        "KEEPERS": "WK",
        "BATTER": "BAT",
        "BATTERS": "BAT",
        "BATSMAN": "BAT",
        "BATSMEN": "BAT",
        "BOWLER": "BOWL",
        "BOWLERS": "BOWL",
        "FAST_BOWLER": "BOWL",
        "SPINNER": "BOWL",
        "ALL_ROUNDER": "AR",
        "ALL_ROUNDERS": "AR",
        "ALLROUNDER": "AR",
    }
    mapped = aliases.get(value, value)
from backend.role_config import normalize_role as _normalize_role

def _position_guess(role: str, probability: float) -> Tuple[int, int, float]:
    role = _normalize_role(role) or "BAT"
    if role == "WK":
        expected_position = 7
        bat_pos = 6
        overs = 0.0
    elif role == "BAT":
        expected_position = 4
        bat_pos = 4 if probability >= 70 else 6
        overs = 0.0
    elif role == "AR":
        expected_position = 5
        bat_pos = 6
        overs = 2.0 if probability >= 75 else 4.0
    else:
        expected_position = 8
        bat_pos = 8
        overs = 4.0 if probability >= 70 else 6.0
    return expected_position, bat_pos, overs


def predict_player_playing_xi(
    player: str,
    team: str,
    opponent: Optional[str] = None,
    last_n: int = 5,
    role: Optional[str] = None,
) -> PlayerXIProjection:
    """Return a single player's XI probability + expected role/position info."""
    team_name = (team or "").strip()
    if not team_name:
        raise ValueError("team is required")

    norm_role = _normalize_role(role)
    if not norm_role:
        try:
            from backend.database import get_player_by_id
            pl = get_player_by_id(player)
            if pl and pl.get("role"):
                norm_role = _normalize_role(pl.get("role"))
        except Exception:
            pass
    role = norm_role or "BAT"

    try:
        from backend.ai_features import feature_playing_xi_prediction

        data = feature_playing_xi_prediction(team_name, opponent=opponent, last_n=last_n)
    except Exception:
        data = {"all_candidates": []}

    candidate = None
    if data and isinstance(data.get("all_candidates"), list):
        search_key = player.lower().strip()
        for item in data["all_candidates"]:
            name = str(item.get("player", "")).lower().strip()
            if name == search_key or player.lower() in name or name in player.lower():
                candidate = item
                break
    if candidate is None:
        base_probability = 72.0
        if role == "WK":
            base_probability = 80.0
        elif role == "BOWL":
            base_probability = 76.0
        elif role == "AR":
            base_probability = 70.0
        probability = max(10.0, min(99.0, base_probability))
    else:
        probability = float(candidate.get("playing_probability_pct", 72.0) or 72.0)

    expected_position, expected_batting_position, expected_overs = _position_guess(role, probability)
    return PlayerXIProjection(
        player=player,
        role=role,
        playing_probability_pct=probability,
        expected_position=expected_position,
        expected_overs=expected_overs,
        expected_batting_position=expected_batting_position,
        source="live" if candidate is not None else "heuristic",
    )


def predict_team_xi(
    team: str,
    opponent: Optional[str] = None,
    players: Optional[Sequence[str]] = None,
    last_n: int = 5,
) -> List[PlayerXIProjection]:
    """Predict XI confidence for a full squad, sorted by XI inclusion confidence."""
    if players is None:
        try:
            from backend.ai_features import feature_playing_xi_prediction

            data = feature_playing_xi_prediction(team, opponent=opponent, last_n=last_n)
            items = data.get("all_candidates", []) if data and isinstance(data.get("all_candidates"), list) else []
            players = [str(item.get("player", "")) for item in items if item.get("player")]
        except Exception:
            players = []

    predictions = [predict_player_playing_xi(p, team, opponent=opponent, last_n=last_n) for p in players]
    predictions.sort(key=lambda x: x.playing_probability_pct, reverse=True)
    return predictions


def render_xi_table(projections: Iterable[PlayerXIProjection]) -> str:
    rows = list(projections)
    if not rows:
        return "No XI projections available."
    header = f"{'Player':<18} {'XI Prob.':>8} {'Role':>6} {'Bat Pos':>8} {'Overs':>8}"
    lines = [header, "-" * len(header)]
    for row in rows[:10]:
        lines.append(
            f"{row.player:<18} {row.playing_probability_pct:>7.0f}% {row.role:>6} {row.expected_batting_position:>8} {row.expected_overs:>7.1f}"
        )
    return "\n".join(lines)


def penalize_low_xi_confidence(
    players: List[dict],
    team: str,
    opponent: Optional[str] = None,
    last_n: int = 5,
) -> List[dict]:
    """Apply a XI-availability penalty to a player list before selection."""
    prob_map = {
        p.player: p.playing_probability_pct for p in predict_team_xi(team, opponent=opponent, players=[x.get("player", "") for x in players], last_n=last_n)
    }
    for row in players:
        player_name = str(row.get("player") or row.get("name") or "")
        xi_prob = prob_map.get(player_name, 75.0)
        row["playing_xi_certainty"] = xi_prob / 100.0
        row["expected_xi_probability"] = xi_prob
        row["expected_position"] = int(max(1, min(11, round(row.get("expected_position", 1)))))
        row["expected_overs"] = float(row.get("expected_overs", 0.0) or 0.0)
        row["expected_batting_position"] = int(max(1, min(11, row.get("expected_batting_position", 1))))

        if xi_prob < 60:
            row["adjusted_pts"] = float(row.get("adjusted_pts", row.get("predicted_pts", 0.0)) * 0.70)
        elif xi_prob < 75:
            row["adjusted_pts"] = float(row.get("adjusted_pts", row.get("predicted_pts", 0.0)) * 0.88)
        elif xi_prob < 85:
            row["adjusted_pts"] = float(row.get("adjusted_pts", row.get("predicted_pts", 0.0)) * 0.96)
    return players

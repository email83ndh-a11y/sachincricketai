"""Match scenario engine for fantasy cricket.

This module defines a small, explainable scenario taxonomy for a single match:
A) High-scoring match
B) Low-scoring match
C) Batting-first advantage
D) Chasing advantage
E) Spin-dominant match
F) Pace-dominant match

Each scenario is scored on a 0..100 basis using venue, pitch, weather, toss, and
historical match context. The engine also assigns the best-fit scenario for a
specific team or team-list so the front-end can show a team-level narrative.
"""

from __future__ import annotations

from typing import Dict, List, Optional


SCENARIOS = {
    "A": "High-scoring match",
    "B": "Low-scoring match",
    "C": "Batting first advantage",
    "D": "Chasing advantage",
    "E": "Spin-dominant match",
    "F": "Pace-dominant match",
}


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


def _normalize_text(value: Optional[str]) -> str:
    return (value or "").strip().lower()


def evaluate_match_scenario(
    venue: Optional[str] = None,
    pitch_type: Optional[str] = None,
    weather: Optional[str] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    match_type: Optional[str] = "T20",
    dew_probability: Optional[float] = None,
    historical_chasing_win_pct: Optional[float] = None,
    historical_batting_first_win_pct: Optional[float] = None,
) -> Dict[str, object]:
    """Return scenario scores and the winner scenario for a match context."""
    venue_name = _normalize_text(venue)
    pitch_name = _normalize_text(pitch_type)
    weather_name = _normalize_text(weather)
    toss_name = _normalize_text(toss_decision)

    dew = _safe_float(dew_probability, 35.0)
    chase_pct = _safe_float(historical_chasing_win_pct, 50.0)
    bat_first_pct = _safe_float(historical_batting_first_win_pct, 50.0)

    scores = {
        "A": 45.0,
        "B": 45.0,
        "C": 50.0,
        "D": 50.0,
        "E": 40.0,
        "F": 40.0,
    }

    if "batt" in pitch_name or pitch_name in {"balanced", "batting"}:
        scores["A"] += 18
    if "spin" in pitch_name:
        scores["B"] += 10
    if "pace" in pitch_name:
        scores["A"] += 8
    if weather_name in {"clear", "hot", "sunny"}:
        scores["A"] += 6
    if weather_name in {"overcast", "rain", "rain_risk"}:
        scores["B"] += 8
    if dew >= 60:
        scores["A"] += 18
        scores["D"] += 10
    if dew <= 30:
        scores["B"] += 12

    if toss_name.startswith("bat"):
        scores["C"] += 18
    if toss_name.startswith("field"):
        scores["D"] += 18
    if bat_first_pct > 55:
        scores["C"] += 12
    if chase_pct > 55:
        scores["D"] += 12

    if "spin" in pitch_name:
        scores["E"] += 28
        scores["A"] -= 5
    if "pace" in pitch_name:
        scores["F"] += 28
        scores["B"] -= 4
    if "bengaluru" in venue_name or "chinnaswamy" in venue_name:
        scores["A"] += 8
        scores["F"] += 8
    if "chepauk" in venue_name or "chennai" in venue_name:
        scores["E"] += 18
    if "mumbai" in venue_name or "wankhede" in venue_name:
        scores["A"] += 10
        scores["F"] += 6

    match_key = (match_type or "T20").upper()
    if match_key.startswith("T20"):
        scores["A"] += 4
        scores["D"] += 4
    elif match_key.startswith("ODI"):
        scores["A"] += 2
    elif match_key.startswith("TEST"):
        scores["B"] += 8
        scores["E"] += 6

    for code in list(scores):
        scores[code] = max(0.0, min(100.0, round(scores[code], 1)))

    winning_code = max(scores, key=scores.get)
    winning_label = SCENARIOS[winning_code]

    return {
        "scenario_code": winning_code,
        "scenario_name": winning_label,
        "scores": scores,
        "details": {
            "venue": venue or "Unknown",
            "pitch_type": pitch_type or "BALANCED",
            "weather": weather or "CLEAR",
            "toss_decision": toss_decision or "unknown",
            "dew_probability": round(dew, 1),
            "batting_first_win_pct": round(bat_first_pct, 1),
            "chasing_win_pct": round(chase_pct, 1),
        },
    }


def assign_team_scenario(
    team_players: List[str],
    venue: Optional[str] = None,
    pitch_type: Optional[str] = None,
    weather: Optional[str] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    match_type: Optional[str] = "T20",
    dew_probability: Optional[float] = None,
    historical_chasing_win_pct: Optional[float] = None,
    historical_batting_first_win_pct: Optional[float] = None,
) -> Dict[str, object]:
    """Return the relevant scenario for an entire team / team list."""
    base = evaluate_match_scenario(
        venue=venue,
        pitch_type=pitch_type,
        weather=weather,
        toss_winner=toss_winner,
        toss_decision=toss_decision,
        match_type=match_type,
        dew_probability=dew_probability,
        historical_chasing_win_pct=historical_chasing_win_pct,
        historical_batting_first_win_pct=historical_batting_first_win_pct,
    )

    team_role_bias = {
        "A": "Batter-heavy lineup preferred",
        "B": "Bowler-friendly / low-score setup",
        "C": "Top-order batters and powerplay hitters gain",
        "D": "Chasers and finishers gain",
        "E": "Spin bowlers and wicket-taking middle overs gain",
        "F": "Pace bowlers and death-over hitters gain",
    }

    return {
        "team_scenario_code": base["scenario_code"],
        "team_scenario_name": base["scenario_name"],
        "team_scenario_bias": team_role_bias.get(base["scenario_code"], "Balanced approach"),
        "scores": base["scores"],
        "details": base["details"],
    }


def describe_team_scenario(team_name: Optional[str], scenario: Dict[str, object]) -> str:
    """Readable, UI-friendly string."""
    code = scenario.get("team_scenario_code", "A")
    name = scenario.get("team_scenario_name", SCENARIOS.get(code, "High-scoring match"))
    bias = scenario.get("team_scenario_bias", "Balanced approach")
    return f"{team_name or 'This team'} is best suited for: {name}. {bias}."

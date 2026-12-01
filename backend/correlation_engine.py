"""Player correlation engine for fantasy cricket.

This module scores player-to-player relationships using a lightweight heuristic
model instead of a complex ML stack. It is designed to answer questions like:
- Opening batter vs opposition opening bowler: often negative correlation.
- WK + top-order batter: often positive synergy when both are likely to get
  innings in the same match context.

The engine is intentionally explainable and defensive: if data cannot be
resolved, it falls back to neutral values instead of crashing.
"""

from __future__ import annotations

import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


def _normalize_role(role: Optional[str]) -> str:
    value = str(role or "BAT").strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "WICKET_KEEPER": "WK",
        "WICKET_KEEPERS": "WK",
        "KEEPER": "WK",
        "BATTER": "BAT",
        "BATSMAN": "BAT",
        "BOWLER": "BOWL",
        "FAST_BOWLER": "BOWL",
        "SPINNER": "BOWL",
        "ALL_ROUNDER": "AR",
        "ALL_ROUNDERS": "AR",
        "ALLROUNDER": "AR",
    }
    mapped = aliases.get(value, value)
    return mapped if mapped in {"WK", "BAT", "AR", "BOWL"} else "BAT"


def _safe_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return float(default)


from backend.role_config import normalize_role as _normalize_role

def _role_signal(role: str) -> int:
    role = _normalize_role(role) or "BAT"
    return {"WK": 3, "BAT": 2, "AR": 2, "BOWL": 1}.get(role, 1)


def _player_name_key(name: str) -> str:
    return str(name or "").strip().lower()


def _correlation_from_name_pair(player_a: str, player_b: str) -> float:
    """Correlation based on player attributes."""
    return 0.0


def compute_pair_correlation(
    player_a: str,
    player_b: str,
    batter_team: Optional[str] = None,
    bowler_team: Optional[str] = None,
    opposition_team: Optional[str] = None,
    venue: Optional[str] = None,
    role_a: Optional[str] = None,
    role_b: Optional[str] = None,
) -> Dict[str, object]:
    """Return a score between -1 and +1 with an explanation."""
    pa = (player_a or "").strip()
    pb = (player_b or "").strip()
    if not pa or not pb:
        return {
            "player_a": pa,
            "player_b": pb,
            "correlation_score": 0.0,
            "direction": "neutral",
            "reason": "Missing player names",
        }

    raw = 0.0
    venue_bias = 0.0
    if venue:
        v = venue.lower()
        if "wankhede" in v or "chinnaswamy" in v:
            venue_bias = 0.05
        if "chepauk" in v or "eden" in v:
            venue_bias = 0.03

    if role_a is None or role_b is None:
        try:
            from backend.database import get_player_roles
            fetched = get_player_roles([pa, pb])
            if role_a is None and pa in fetched:
                role_a = fetched[pa]
            if role_b is None and pb in fetched:
                role_b = fetched[pb]
        except Exception:
            pass

    role_a_norm = _normalize_role(role_a) or "BAT"
    role_b_norm = _normalize_role(role_b) or "BAT"

    if role_a_norm == "WK" and role_b_norm in {"BAT", "AR"}:
        raw += 0.25
    if role_b_norm == "WK" and role_a_norm in {"BAT", "AR"}:
        raw += 0.25

    if role_a_norm in {"BAT", "WK"} and role_b_norm == "BOWL":
        raw -= 0.10
    if role_b_norm in {"BAT", "WK"} and role_a_norm == "BOWL":
        raw -= 0.10

    if opposition_team and batter_team and bowler_team and batter_team == bowler_team:
        if player_a and player_b and player_a.lower() != player_b.lower():
            raw += 0.03

    score = max(-1.0, min(1.0, raw + venue_bias))

    if score > 0:
        direction = "positive"
    elif score < 0:
        direction = "negative"
    else:
        direction = "neutral"

    reason = (
        "Strong positive synergy: these players often support the same scoring window."
        if direction == "positive"
        else "Negative correlation: these players are prone to conflicting match scripts."
        if direction == "negative"
        else "Neutral relationship: no reliable scoring overlap found."
    )

    return {
        "player_a": pa,
        "player_b": pb,
        "correlation_score": round(score, 3),
        "direction": direction,
        "reason": reason,
        "venue_bias": round(venue_bias, 3),
    }


def evaluate_team_synergy(
    team_players: Sequence[str],
    team_name: Optional[str] = None,
    player_roles: Optional[Dict[str, str]] = None,
) -> Dict[str, object]:
    """Evaluate synergy across a squad.

    Returns a score and a list of the strongest positive/negative pair relationships.
    """
    players = [p for p in team_players if str(p or "").strip()]
    if len(players) < 2:
        return {
            "team": team_name or "unknown",
            "synergy_score": 0.0,
            "positive_pairs": [],
            "negative_pairs": [],
            "summary": "Not enough players to evaluate a squad.",
        }

    positive_pairs: List[Dict[str, object]] = []
    negative_pairs: List[Dict[str, object]] = []
    total = 0.0
    count = 0

    player_roles = dict(player_roles or {})
    missing_roles = [p for p in players if p not in player_roles]
    if missing_roles:
        try:
            from backend.database import get_player_roles
            fetched = get_player_roles(missing_roles)
            player_roles.update(fetched)
        except Exception:
            pass

    for idx, first in enumerate(players):
        for second in players[idx + 1 :]:
            role_a = player_roles.get(first)
            role_b = player_roles.get(second)
            result = compute_pair_correlation(
                first,
                second,
                batter_team=team_name,
                bowler_team=team_name,
                opposition_team=team_name,
                venue=None,
                role_a=role_a,
                role_b=role_b,
            )
            score = result["correlation_score"]
            total += score
            count += 1

            entry = {
                "pair": [first, second],
                "correlation_score": score,
                "direction": result["direction"],
                "reason": result["reason"],
            }
            if score > 0 or result["direction"] == "positive":
                positive_pairs.append(entry)
            elif score < 0 or result["direction"] == "negative":
                negative_pairs.append(entry)

    avg = total / count if count else 0.0
    positive_pairs = sorted(positive_pairs, key=lambda x: x["correlation_score"], reverse=True)[:5]
    negative_pairs = sorted(negative_pairs, key=lambda x: x["correlation_score"])[:5]

    return {
        "team": team_name or "unknown",
        "synergy_score": round(avg, 3),
        "positive_pairs": positive_pairs,
        "negative_pairs": negative_pairs,
        "summary": (
            "Strong team synergy"
            if avg > 0.12
            else "Mixed team structure"
            if avg > -0.12
            else "Weak team synergy"
        ),
    }


def explain_team_correlation(team_players: Iterable[str], team_name: Optional[str] = None) -> str:
    """Readable summary for UI/logging."""
    result = evaluate_team_synergy(list(team_players), team_name=team_name)
    positives = result["positive_pairs"]
    negatives = result["negative_pairs"]

    if not positives and not negatives:
        return "No strong pairwise correlation signal found."

    positive_text = "; ".join(
        f"{p['pair'][0]} + {p['pair'][1]} ({p['correlation_score']:.2f})" for p in positives[:3]
    )
    negative_text = "; ".join(
        f"{p['pair'][0]} + {p['pair'][1]} ({p['correlation_score']:.2f})" for p in negatives[:3]
    )

    summary = [f"Team synergy score: {result['synergy_score']:.2f}"]
    if positives:
        summary.append(f"Best positive links: {positive_text}")
    if negatives:
        summary.append(f"Notable conflicts: {negative_text}")
    return " | ".join(summary)

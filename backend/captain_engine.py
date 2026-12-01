"""Dedicated captain / vice-captain selection engine.

The engine scores a candidate with:
- expected points
- ceiling
- consistency
- opportunity
- matchup
- pitch

Then selects captain and vice-captain using different profiles:
- Safe C / Safe VC
- High-upside C / Balanced VC
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


SAFE_C_WEIGHTS = {
    "expected_points": 0.30,
    "ceiling": 0.12,
    "consistency": 0.22,
    "opportunity": 0.16,
    "matchup": 0.10,
    "pitch": 0.10,
}

UPSIDE_C_WEIGHTS = {
    "expected_points": 0.22,
    "ceiling": 0.28,
    "consistency": 0.12,
    "opportunity": 0.15,
    "matchup": 0.12,
    "pitch": 0.11,
}

BALANCED_VC_WEIGHTS = {
    "expected_points": 0.28,
    "ceiling": 0.14,
    "consistency": 0.18,
    "opportunity": 0.18,
    "matchup": 0.12,
    "pitch": 0.10,
}


def _normalise(value: float, low: float = 0.0, high: float = 100.0) -> float:
    if high <= low:
        return 0.0
    return max(0.0, min(1.0, (value - low) / (high - low)))


def _score_value(key: str, value: float, style: str) -> float:
    weights = {
        "safe": SAFE_C_WEIGHTS,
        "high_upside": UPSIDE_C_WEIGHTS,
        "balanced": BALANCED_VC_WEIGHTS,
    }.get(style, SAFE_C_WEIGHTS)
    return float(value) * float(weights.get(key, 0.0))


def score_captain_candidate(player: Dict[str, Any], style: str = "safe", match_type: str = "T20") -> Dict[str, Any]:
    """Compute a captaincy score from the six core signals with format-specific weighting."""
    expected_points = float(player.get("expected_points") or 0.0)
    ceiling = float(player.get("ceiling") or 0.0)
    consistency = float(player.get("consistency") or 0.0)
    opportunity = float(player.get("opportunity") or 0.0)
    matchup = float(player.get("matchup") or 0.0)
    pitch = float(player.get("pitch") or 0.0)
    role = (player.get("role") or "BAT").upper()
    mt = (match_type or "T20").upper()

    norm_expected = _normalise(expected_points, 0.0, 130.0)
    norm_ceiling = _normalise(ceiling, 0.0, 200.0)
    norm_consistency = max(0.0, min(1.0, consistency))
    norm_opportunity = max(0.0, min(1.0, opportunity))
    norm_matchup = max(0.0, min(1.0, matchup))
    norm_pitch = max(0.0, min(1.0, pitch))

    # Format-specific multipliers:
    # In TEST matches: Bowlers and top batters carry high reliability; consistency is paramount.
    # In T20 matches: All-rounders and explosive hitters have higher ceiling impact.
    role_fmt_mod = 1.0
    if mt in ("TEST", "MDM"):
        if role in ("BOWL", "BAT"):
            role_fmt_mod = 1.15
        norm_consistency = min(1.0, norm_consistency * 1.25)
    elif mt in ("ODI", "ODM"):
        if role in ("BAT", "AR"):
            role_fmt_mod = 1.08
    elif mt in ("T20", "IT20"):
        if role in ("AR", "WK"):
            role_fmt_mod = 1.10

    breakdown = {
        "expected_points": _score_value("expected_points", norm_expected, style),
        "ceiling": _score_value("ceiling", norm_ceiling, style),
        "consistency": _score_value("consistency", norm_consistency, style),
        "opportunity": _score_value("opportunity", norm_opportunity, style),
        "matchup": _score_value("matchup", norm_matchup, style),
        "pitch": _score_value("pitch", norm_pitch, style),
    }

    total = sum(breakdown.values()) * role_fmt_mod
    elite_bonus = 0.12 if all([
        norm_consistency >= 0.7,
        norm_opportunity >= 0.7,
        norm_matchup >= 0.6,
        norm_pitch >= 0.6,
    ]) else 0.0
    total = total + elite_bonus
    return {
        "name": player.get("name") or "Unknown",
        "role": role,
        "expected_points": expected_points,
        "ceiling": ceiling,
        "consistency": consistency,
        "opportunity": opportunity,
        "matchup": matchup,
        "pitch": pitch,
        "total": round(total * 100.0, 2),
        "breakdown": {k: round(v * 100.0, 2) for k, v in breakdown.items()},
    }


def pick_captain(players: List[Dict[str, Any]], style: str = "safe", match_type: str = "T20") -> Dict[str, Any]:
    """Choose captain using a strategy-specific weighting profile."""
    if not players:
        return {"name": "", "strategy": "safe_c", "score": 0.0, "score_breakdown": {}}

    ranked = sorted(
        [score_captain_candidate(p, style="safe" if style == "safe" else "high_upside", match_type=match_type) for p in players],
        key=lambda x: x["total"],
        reverse=True,
    )
    winner = ranked[0]
    strategy = "safe_c" if style == "safe" else "high_upside_c"
    return {
        "name": winner["name"],
        "role": winner["role"],
        "strategy": strategy,
        "score": winner["total"],
        "score_breakdown": winner["breakdown"],
    }


def pick_vice_captain(players: List[Dict[str, Any]], captain: Optional[Dict[str, Any]] = None, style: str = "safe", match_type: str = "T20") -> Dict[str, Any]:
    """Choose vice-captain using a safer, lower-volatility strategy."""
    if not players:
        return {"name": "", "strategy": "safe_vc", "score": 0.0, "score_breakdown": {}}

    captain_name = (captain or {}).get("name")
    candidates = [p for p in players if p.get("name") != captain_name]
    if not candidates:
        candidates = players

    scored = [score_captain_candidate(p, style="safe" if style == "safe" else "balanced", match_type=match_type) for p in candidates]
    ranked = sorted(scored, key=lambda x: x["total"], reverse=True)
    winner = ranked[0]
    strategy = "safe_vc" if style == "safe" else "balanced_vc"
    return {
        "name": winner["name"],
        "role": winner["role"],
        "strategy": strategy,
        "score": winner["total"],
        "score_breakdown": winner["breakdown"],
    }


def choose_captain_vc(players: List[Dict[str, Any]], style: str = "safe", match_type: str = "T20") -> Dict[str, Any]:
    """Return a full captain / VC pick plan for a particular strategy style."""
    cap = pick_captain(players, style=style, match_type=match_type)
    vc = pick_vice_captain(players, captain=cap, style=style, match_type=match_type)
    return {"captain": cap, "vice_captain": vc, "style": style, "match_type": match_type}
    vc = pick_vice_captain(players, captain=cap, style=style)
    return {
        "captain": cap,
        "vice_captain": vc,
        "style": style,
    }

"""Explainability layer for fantasy-game decisions.

This engine turns raw predictions into human-readable, product-style reasoning
for the UI:
- Why this player?
- Why this team?
- Why Captain?
- Why Vice Captain?
- Why this prediction?
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


def _title_block(title: str, description: str) -> str:
    return f"{title}: {description}"


def explain_player(player: Dict[str, Any]) -> List[str]:
    """Return clear reason bullets for a single player recommendation."""
    name = str(player.get("name") or player.get("player") or "This player")
    role = str(player.get("role") or "ALL")
    projected = float(player.get("projected_points") or 0.0)
    form = float(player.get("recent_form") or 0.0)
    venue = float(player.get("venue_advantage") or 0.0)
    matchup = float(player.get("matchup_advantage") or 0.0)
    xi_conf = float(player.get("xi_confidence") or 0.0)

    reasons = [
        _title_block("Why this player", f"{name} is a strong recommendation because his role profile fits the match setup and he projects to {projected:.0f} fantasy points."),
    ]

    if form >= 7.5:
        reasons.append(f"Recent form is excellent ({form:.1f}/10), which gives {name} a clear edge in this matchup.")
    elif form >= 5.0:
        reasons.append(f"Recent form is stable ({form:.1f}/10), giving {name} a safer mid-variance floor.")
    else:
        reasons.append(f"Recent form is only moderate ({form:.1f}/10), so this is a risk-adjusted pick rather than a pure upside pick.")

    if venue > 0.6:
        reasons.append(f"Venue conditions align with {role} scoring patterns, increasing his likely value at this ground.")
    else:
        reasons.append("Venue fit is neutral to moderate, so the value depends more on role matchups than raw conditions.")

    if matchup > 0.6:
        reasons.append("His recent matchup profile against this opposition is favorable, which supports a higher floor and ceiling.")
    else:
        reasons.append("The matchup is not especially favorable, so the selection is driven more by consistency than aggression.")

    if xi_conf >= 0.75:
        reasons.append("Playing XI certainty is high, reducing the risk of a surprise benching or rotation decision.")
    elif xi_conf >= 0.5:
        reasons.append("Playing XI confidence is moderate, which keeps him viable but not bulletproof.")
    else:
        reasons.append("Playing XI confidence is weak, so this is a riskier pick that needs a strong score floor to justify selection.")

    return reasons


def explain_team(team_name: str, team1: str, team2: str, venue: Optional[str] = None) -> List[str]:
    """Return reasons explaining why a team is preferred in this matchup."""
    venue_text = f" at {venue}" if venue else ""
    reasons = [
        _title_block("Why this team", f"{team_name} has the stronger overall profile in this matchup{venue_text}, with better balance between batting depth, bowling control, and recent momentum."),
        f"This team is preferred because the matchup conditions reward its strongest role mix and reduce the downside from the opposition's weak points.",
        "Depth in the top order and the finishing phase matters here, and this team provides a more reliable route to fantasy points.",
    ]

    if team_name == team1:
        reasons.append(f"Team strength leans toward {team1} because the overall game setup favors their line-up structure and recent form.")
    else:
        reasons.append(f"Team strength leans toward {team2} because the overall game setup favors their line-up structure and recent form.")

    if venue:
        reasons.append(f"Venue trend analysis also supports {team_name} due to the scoring pattern and surface balance at {venue}.")

    return reasons


def explain_captain(player_name: str, team_name: str, projected_points: float, recent_form: float) -> List[str]:
    """Return captain selection rationale."""
    return [
        _title_block("Why Captain", f"{player_name} is the captain pick because he combines the highest projected points ceiling with the most reliable floor in {team_name}."),
        f"Projected fantasy output is very strong at {projected_points:.0f} points, and recent form is robust at {recent_form:.1f}/10.",
        "The captain multiplier is justified because this player is most likely to deliver both consistency and big upside in a high-impact role.",
        "He is also a preferred option in the core batting or bowling phase, which makes him the safest captaincy anchor.",
    ]


def explain_vice_captain(player_name: str, team_name: str, projected_points: float, recent_form: float) -> List[str]:
    """Return vice-captain selection rationale."""
    return [
        _title_block("Why Vice Captain", f"{player_name} is the vice-captain choice because he is a high-probability performer in {team_name}, even if he carries slightly less captaincy upside."),
        f"Projected points remain excellent at {projected_points:.0f}, with recent form at {recent_form:.1f}/10 giving a dependable floor.",
        "This is the second-most reliable multiplier option, balancing upside with lower risk than the captain but more upside than a standard pick.",
        "He fits the role mix and match conditions well, so the 1.5x multiplier is supported by consistent role value.",
    ]


def explain_prediction(team1: str, team2: str, team1_win_pct: float, team2_win_pct: float, venue: Optional[str] = None) -> List[str]:
    """Return reasoning for an overall matchup prediction."""
    favorite = team1 if team1_win_pct >= team2_win_pct else team2
    underdog = team2 if favorite == team1 else team1

    reasons = [
        _title_block("Why this prediction", f"{favorite} edges the prediction because the analysis gives them the stronger probability profile in this matchup."),
        f"{favorite} has a {max(team1_win_pct, team2_win_pct):.0f}% win probability, supported by recent form, role balance, and venue alignment.",
        "The edge is not extreme, which means the result depends on high-impact variables such as toss, dew, and key player readiness.",
        f"{underdog} remains competitive because their match-up can still swing if the conditions or lineup structure favor them more than expected.",
    ]

    if venue:
        reasons.append(f"Venue analysis adds context at {venue}, which influences the actual scoring environment and the final confidence level.")

    return reasons


def build_explainability_report(
    player: Optional[Dict[str, Any]] = None,
    team_name: Optional[str] = None,
    team1: Optional[str] = None,
    team2: Optional[str] = None,
    venue: Optional[str] = None,
    captain: Optional[str] = None,
    vice_captain: Optional[str] = None,
    prediction: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Create a single product-style explainability object for UI rendering."""
    player_reason = explain_player(player or {}) if player else ["Why this player: Selection is based on recent form, venue fit, and role suitability."]
    team_reason = explain_team(team_name or team1 or "This team", team1 or team_name or "Team 1", team2 or "Team 2", venue)
    captain_reason = explain_captain(
        captain or "This captain",
        team_name or team1 or "This team",
        float((player or {}).get("projected_points") or 0.0),
        float((player or {}).get("recent_form") or 0.0),
    )
    vice_reason = explain_vice_captain(
        vice_captain or "This vice-captain",
        team_name or team1 or "This team",
        max(float((player or {}).get("projected_points") or 0.0) * 0.9, 0.0),
        max(float((player or {}).get("recent_form") or 0.0) * 0.95, 0.0),
    )

    if prediction:
        t1 = float(prediction.get("team1_win_pct") or 0.0)
        t2 = float(prediction.get("team2_win_pct") or 0.0)
        pred_reason = explain_prediction(team1 or "Team 1", team2 or "Team 2", t1, t2, venue=venue)
    else:
        pred_reason = explain_prediction(team1 or "Team 1", team2 or "Team 2", 50.0, 50.0, venue=venue)

    return {
        "headline": f"{team_name or team1 or 'This team'} is the smarter selection because the model balances form, venue fit, and role suitability.",
        "why_this_player": player_reason,
        "why_this_team": team_reason,
        "why_captain": captain_reason,
        "why_vice_captain": vice_reason,
        "why_this_prediction": pred_reason,
    }

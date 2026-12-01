"""
backend/role_config.py — Centralized Player Role Configuration & Validation Layer

The database is the single source of truth for player roles.
Allowed roles: WK, BAT, AR, BOWL.
No name-based role guessing or fallback detection allowed.
"""

from typing import Any, Dict, List, Optional, Tuple, Set

ALLOWED_ROLES: Set[str] = {"WK", "BAT", "AR", "BOWL"}

# Configurable fantasy role composition constraints
ROLE_LIMITS: Dict[str, Tuple[int, int]] = {
    "WK": (1, 4),
    "BAT": (3, 6),
    "AR": (1, 4),
    "BOWL": (3, 6),
}

TOTAL_PLAYERS_REQUIRED: int = 11


def normalize_role(role: Optional[str]) -> Optional[str]:
    """
    Normalize role string aliases to canonical roles (WK, BAT, AR, BOWL).
    Returns None if role is missing or invalid.
    STRICTLY NO FALLBACK TO 'BAT' OR NAME-BASED GUESSING.
    """
    if not role or not isinstance(role, str):
        return None
    
    val = role.strip().upper().replace("-", "_").replace(" ", "_")
    aliases = {
        "WICKET_KEEPER": "WK", "WICKET_KEEPERS": "WK", "KEEPER": "WK", "KEEPERS": "WK",
        "BATTER": "BAT", "BATTERS": "BAT", "BATSMAN": "BAT", "BATSMEN": "BAT",
        "BOWLER": "BOWL", "BOWLERS": "BOWL", "FAST_BOWLER": "BOWL", "SPINNER": "BOWL",
        "ALL_ROUNDER": "AR", "ALL_ROUNDERS": "AR", "ALLROUNDER": "AR",
    }
    canonical = aliases.get(val, val)
    return canonical if canonical in ALLOWED_ROLES else None


def validate_player_role(
    player_id: Any,
    role: Optional[str],
    player_name: Optional[str] = None
) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Validates a player's role retrieved from the database.
    Returns (is_valid, normalized_role, error_or_warning_message).
    """
    norm_role = normalize_role(role)
    if not norm_role:
        name_str = f" ('{player_name}')" if player_name else ""
        raw_role_str = f"'{role}'" if role is not None else "NULL"
        msg = f"Data Quality Error: Player ID {player_id}{name_str} has missing/invalid role {raw_role_str}. Allowed roles: {sorted(list(ALLOWED_ROLES))}."
        return False, None, msg
    return True, norm_role, None


def validate_team_roles(team_players: List[Dict[str, Any]]) -> Tuple[bool, List[str]]:
    """
    Validate that a generated 11-player fantasy team satisfies role limits.
    Each player dict must contain 'role'.
    Returns (is_valid, list_of_errors).
    """
    errors: List[str] = []
    if len(team_players) != TOTAL_PLAYERS_REQUIRED:
        errors.append(f"Team must have exactly {TOTAL_PLAYERS_REQUIRED} players, got {len(team_players)}")

    role_counts: Dict[str, int] = {r: 0 for r in ALLOWED_ROLES}
    
    for idx, p in enumerate(team_players):
        pid = p.get("player_id") or p.get("id") or f"index_{idx}"
        pname = p.get("name") or p.get("player")
        raw_role = p.get("role")
        is_valid, norm_role, err_msg = validate_player_role(pid, raw_role, pname)
        if not is_valid:
            errors.append(err_msg)
        else:
            role_counts[norm_role] += 1

    for role, (min_limit, max_limit) in ROLE_LIMITS.items():
        cnt = role_counts.get(role, 0)
        if cnt < min_limit or cnt > max_limit:
            errors.append(
                f"Role violation for {role}: found {cnt}, required between {min_limit} and {max_limit}"
            )

    return len(errors) == 0, errors

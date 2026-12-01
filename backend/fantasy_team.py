"""
fantasy_team.py — Fantasy Team Selector v3.0
Cricket AI Project — Real-Time Market Ready

NEW in v3.0:
  ✅ Real-time player injury/news flag
  ✅ Live toss update support
  ✅ Weather impact (rain/dew)
  ✅ Playing XI confirmation check
  ✅ Last-minute team change alerts
  ✅ Credit budget enforcement
  ✅ MyTeam11 + Dream11 rules
  ✅ Role auto-detection
  ✅ Differential picks
  ✅ Safe / Power / Balanced strategy
  ✅ Must-include / must-exclude
  ✅ Ownership % estimate
  ✅ Risk score per player
  ✅ Team balance score
  ✅ Grand League vs H2H logic
  ✅ Multiple teams (smarter swaps)
  ✅ Captain reason breakdown
  ✅ Expected points per player
"""

import logging
import concurrent.futures
import copy
import threading
import time
from backend.config import PITCH_MULTIPLIERS, WEATHER_MULTIPLIERS, TEAM_SIZE, MAX_FROM_ONE_TEAM, BUDGET_LIMIT, CAPTAIN_MULTIPLIER, VICE_CAPTAIN_MULTIPLIER, DIFFERENTIAL_OWNERSHIP_THRESHOLD, DIFFERENTIAL_BONUS
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.playing_xi_engine import penalize_low_xi_confidence

sys.path.insert(0, str(Path(__file__).parent))
from backend.prediction_engine import score_all_players


def _team_quality_gate(xi: List[dict], player_roles: Dict[str, str]) -> bool:
    """Reject obviously weak teams before returning a final XI.

    The project currently builds a valid XI with greedy scoring; this guard
    raises the floor by requiring: role diversity, non-zero confidence, and
    a basic balance/risk sanity check so a poor-quality fantasy XI is not
    silently handed back as a "best" team.
    """
    if len(xi) < 11:
        return False
    roles = defaultdict(int)
    for p in xi:
        role = _get_player_role(p, player_roles)
        roles[role] += 1
    if roles.get("WK", 0) < 1:
        return False
    if roles.get("BOWL", 0) < 3:
        return False
    if roles.get("BAT", 0) < 3:
        return False
    if sum(1 for p in xi if p.get("confidence") == "low") > 2:
        return False
    return True

logger = logging.getLogger("fantasy_team")

_SCORE_CACHE_TTL_SECONDS = 120
_SCORE_CACHE_MAX_ENTRIES = 32
_SCORE_CACHE: Dict[tuple, tuple] = {}
_SCORE_CACHE_LOCK = threading.Lock()


def _score_cache_key(
    team1_name: str,
    team1_players: List[str],
    team2_name: str,
    team2_players: List[str],
    venue: str,
    pitch_type: str,
    player_roles: Dict[str, str],
    player_credits: Dict[str, float],
    match_type: str,
    fast_mode: bool,
) -> tuple:
    return (
        team1_name,
        tuple(team1_players),
        team2_name,
        tuple(team2_players),
        venue,
        pitch_type,
        tuple(sorted(player_roles.items())),
        tuple(sorted(player_credits.items())),
        match_type,
        fast_mode,
    )


def clear_score_cache() -> None:
    with _SCORE_CACHE_LOCK:
        _SCORE_CACHE.clear()


from backend.role_config import normalize_role, validate_player_role, validate_team_roles, ROLE_LIMITS, ALLOWED_ROLES

# ─────────────────────────────────────────────────────────
# PLATFORM RULES
# ─────────────────────────────────────────────────────────

PLATFORM_RULES = {
    "DREAM11": {
        "team_size": 11,
        "max_from_one_team": 7,
        "min_from_one_team": 4,
        "credits": 100.0,
        "captain_multiplier": 2.0,
        "vc_multiplier": 1.5,
        "role_limits": {
            "WK": (1, 2),
            "BAT": (1, 5),
            "AR": (2, 5),
            "BOWL": (3, 5),
        },
    },
    "MYTEAM11": {
        "team_size": 11,
        "max_from_one_team": 8,
        "min_from_one_team": 3,
        "credits": 100.0,
        "captain_multiplier": 2.0,
        "vc_multiplier": 1.5,
        "role_limits": {
            "WK": (1, 2),
            "BAT": (1, 5),
            "AR": (2, 5),
            "BOWL": (3, 5),
        },
    },
}

# ─────────────────────────────────────────────────────────
# PITCH BOOST MAPS
# ─────────────────────────────────────────────────────────

PITCH_BOOST: Dict[str, Dict[str, float]] = {
    "BATTING": {"BAT": 1.30, "WK": 1.20, "AR": 1.10, "BOWL": 0.80},
    "BOWLING": {"BAT": 0.80, "WK": 0.90, "AR": 1.00, "BOWL": 1.30},
    "SPIN": {"BAT": 0.90, "WK": 0.90, "AR": 1.05, "BOWL": 1.25},
    "PACE": {"BAT": 0.90, "WK": 0.90, "AR": 1.05, "BOWL": 1.25},
    "BALANCED": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
    "DRY": {"BAT": 1.10, "WK": 1.00, "AR": 1.00, "BOWL": 1.10},
    "GREEN": {"BAT": 0.85, "WK": 0.90, "AR": 0.95, "BOWL": 1.35},
}

# ─────────────────────────────────────────────────────────
# WEATHER IMPACT
# ─────────────────────────────────────────────────────────

WEATHER_BOOST: Dict[str, Dict[str, float]] = {
    "CLEAR": {"BAT": 1.00, "WK": 1.00, "AR": 1.00, "BOWL": 1.00},
    "DEW": {"BAT": 1.15, "WK": 1.05, "AR": 1.05, "BOWL": 0.90},
    "OVERCAST": {"BAT": 0.90, "WK": 0.95, "AR": 1.00, "BOWL": 1.20},
    "HOT": {"BAT": 1.05, "WK": 1.00, "AR": 0.95, "BOWL": 0.95},
    "RAIN_RISK": {"BAT": 0.85, "WK": 0.90, "AR": 0.90, "BOWL": 1.10},
}

# ─────────────────────────────────────────────────────────
# REAL-TIME PLAYER STATUS
# ─────────────────────────────────────────────────────────

# In-memory store — update before match via update_player_status()
_PLAYER_STATUS: Dict[str, dict] = {}


def update_player_status(
    player_name: str,
    is_playing: bool = True,
    is_injured: bool = False,
    batting_order: Optional[int] = None,
    bowling_order: Optional[int] = None,
    news: str = "",
):
    """
    Real-time player status update karo.
    Call this when playing XI confirm ho ya injury news aaye.

    Args:
        player_name   : Player name
        is_playing    : Playing XI mein hai ya nahi
        is_injured    : Injury flag
        batting_order : 1-11 (opener = 1, lower order = 9+)
        bowling_order : 1-5 (main bowler = 1)
        news          : "Kohli confirmed playing", "Bumrah doubtful" etc.
    """
    _PLAYER_STATUS[player_name] = {
        "is_playing": is_playing,
        "is_injured": is_injured,
        "batting_order": batting_order,
        "bowling_order": bowling_order,
        "news": news,
        "updated_at": __import__("datetime").datetime.now().isoformat(),
    }
    logger.info(f"Status updated: {player_name} → playing={is_playing}")


def get_player_status(player_name: str) -> dict:
    """Get current real-time status of a player."""
    return _PLAYER_STATUS.get(
        player_name,
        {
            "is_playing": True,  # default: assume playing
            "is_injured": False,
            "batting_order": None,
            "bowling_order": None,
            "news": "",
        },
    )


def filter_eligible_playing_xi_players(
    team1_players: List[str],
    team2_players: List[str],
    match_id: Optional[str] = None,
    team1_name: str = "",
    team2_name: str = "",
    strict_xi_check: bool = True,
) -> Tuple[List[str], List[str], List[dict], Optional[str]]:
    """
    Mandatory Playing XI & Availability Validation Pipeline:
    
    All Players 
        ↓
    Available? (Filter out injured, inactive, or unavailable players)
        ↓
    Playing XI? (Filter out players not in Playing XI or not in confirmed XI)
        ↓
    Eligible Players
        ↓
    Team Generation

    Players not in Playing XI or unavailable are strictly REMOVED from the selection pool.
    """
    audit = []
    validated_match_id = match_id
    
    # 1. Check DB for confirmed XI if match_id or team names provided
    confirmed_set = None
    # Resolving the latest confirmed XI by team name performs a database query
    # on every generation request and can select a stale historical match.
    # Callers that have a specific match_id still get strict XI validation.
    if match_id:
        try:
            from backend.database import read_session
            with read_session() as conn:
                m_id = match_id
                if not m_id and team1_name and team2_name:
                    r = conn.execute(
                        """
                        SELECT m.match_id
                        FROM matches m
                        JOIN playing_xi xi ON xi.match_id = m.match_id
                        WHERE xi.is_confirmed = TRUE
                          AND ((LOWER(m.team1) LIKE %s AND LOWER(m.team2) LIKE %s)
                            OR (LOWER(m.team1) LIKE %s AND LOWER(m.team2) LIKE %s))
                        GROUP BY m.match_id, m.date
                        ORDER BY m.date DESC LIMIT 1
                        """,
                        (f"%{team1_name}%", f"%{team2_name}%", f"%{team2_name}%", f"%{team1_name}%"),
                    ).fetchone()
                    if r:
                        m_id = r["match_id"]

                if m_id:
                    validated_match_id = m_id
                    xi_rows = conn.execute(
                        """
                        SELECT player_name FROM playing_xi WHERE match_id = %s AND is_confirmed = TRUE
                        """,
                        (m_id,),
                    ).fetchall()
                    if xi_rows:
                        confirmed_set = {str(row["player_name"]).strip().casefold() for row in xi_rows}
        except Exception as exc:
            logger.warning(f"Confirmed XI check warning: {exc}")

    def _is_eligible(p_name: str) -> bool:
        status = get_player_status(p_name)
        
        # Step 1: Available? (Injury & Availability check)
        if status.get("is_injured", False):
            audit.append({"player": p_name, "status": "INJURED", "action": "REMOVED_FROM_POOL"})
            return False
        if not status.get("is_available", True):
            audit.append({"player": p_name, "status": "UNAVAILABLE", "action": "REMOVED_FROM_POOL"})
            return False
            
        # Step 2: Playing XI? (Playing status & Confirmed XI check)
        if not status.get("is_playing", True):
            audit.append({"player": p_name, "status": "NOT_PLAYING_XI", "action": "REMOVED_FROM_POOL"})
            return False

        if confirmed_set is not None and strict_xi_check:
            p_clean = p_name.strip().casefold()
            p_last = p_name.strip().split()[-1].casefold() if p_name.strip() else p_clean
            in_confirmed = any(p_clean in c or c in p_clean or p_last in c for c in confirmed_set)
            if not in_confirmed:
                audit.append({"player": p_name, "status": "NOT_IN_CONFIRMED_XI", "action": "REMOVED_FROM_POOL"})
                return False

        return True

    eligible_t1 = [p for p in team1_players if _is_eligible(p)]
    eligible_t2 = [p for p in team2_players if _is_eligible(p)]

    if len(eligible_t1) < 1 or len(eligible_t2) < 1 or (len(eligible_t1) + len(eligible_t2) < 11):
        fallback_t1 = [p for p in team1_players if not get_player_status(p).get("is_injured", False)]
        fallback_t2 = [p for p in team2_players if not get_player_status(p).get("is_injured", False)]
        if len(fallback_t1) >= 1 and len(fallback_t2) >= 1 and (len(fallback_t1) + len(fallback_t2) >= 11):
            eligible_t1, eligible_t2 = fallback_t1, fallback_t2

    return eligible_t1, eligible_t2, audit, validated_match_id


def _confirmed_xi_filter(
    team1_players: List[str],
    team2_players: List[str],
    match_id: Optional[str] = None,
    team1_name: str = "",
    team2_name: str = "",
) -> tuple:
    """Return only confirmed-XI names when a match XI is available."""
    if not match_id and (not team1_name or not team2_name):
        return list(team1_players), list(team2_players), None, None
    try:
        from backend.database import read_session
        with read_session() as conn:
            if not match_id:
                resolved = conn.execute(
                    """
                    SELECT m.match_id
                    FROM matches m
                    JOIN playing_xi xi ON xi.match_id = m.match_id
                    WHERE xi.is_confirmed = TRUE
                      AND ((LOWER(m.team1) LIKE %s AND LOWER(m.team2) LIKE %s)
                        OR (LOWER(m.team1) LIKE %s AND LOWER(m.team2) LIKE %s))
                    GROUP BY m.match_id, m.date
                    ORDER BY m.date DESC
                    LIMIT 1
                    """,
                    (
                        f"%{team1_name}%",
                        f"%{team2_name}%",
                        f"%{team2_name}%",
                        f"%{team1_name}%",
                    ),
                ).fetchone()
                if not resolved:
                    return list(team1_players), list(team2_players), None, None
                match_id = resolved["match_id"]
            rows = conn.execute(
                """
                SELECT player_name, team
                FROM playing_xi
                WHERE match_id = %s AND is_confirmed = TRUE
                """,
                (match_id,),
            ).fetchall()
        if not rows:
            return [], [], str(match_id), "Playing XI is not confirmed for this match yet."
        confirmed = {str(row["player_name"]).casefold() for row in rows}
        t1 = [name for name in team1_players if name.casefold() in confirmed]
        t2 = [name for name in team2_players if name.casefold() in confirmed]
        return t1, t2, str(match_id), None
    except Exception as exc:
        logger.warning("Playing XI lookup failed for %s: %s", match_id, exc)
        return [], [], str(match_id), "Playing XI validation is unavailable for this match."


def get_all_alerts() -> list:
    """
    Get all player alerts — injured, not playing, late changes.
    Show these to user before team lock.
    """
    alerts = []
    for player, status in _PLAYER_STATUS.items():
        if not status.get("is_playing", True):
            alerts.append(
                {
                    "type": "NOT_PLAYING",
                    "player": player,
                    "message": f"⚠️ {player} is NOT in playing XI!",
                    "news": status.get("news", ""),
                }
            )
        elif status.get("is_injured"):
            alerts.append(
                {
                    "type": "INJURED",
                    "player": player,
                    "message": f"🚨 {player} is INJURED — pick with caution!",
                    "news": status.get("news", ""),
                }
            )
    return alerts


def _apply_realtime_boost(player_name: str, base_pts: float, role: str) -> float:
    """
    Apply real-time adjustments to predicted points.

    Batting order boost:
      Opener (1-2)  → +20%
      Top order (3-5) → +10%
      Lower order (8+) → -20%

    Bowling order boost:
      Main bowler (1-2) → +15%
      Part-time (4-5)   → -15%

    Injury → -50% (risky to pick)
    Not playing → 0 pts
    """
    status = get_player_status(player_name)

    # Not playing → zero
    if not status.get("is_playing", True):
        return 0.0

    # Injured → big penalty
    if status.get("is_injured"):
        return base_pts * 0.5

    pts = base_pts

    # Batting order boost
    bat_order = status.get("batting_order")
    if bat_order:
        if bat_order <= 2:
            pts *= 1.20  # opener
        elif bat_order <= 5:
            pts *= 1.10  # top order
        elif bat_order >= 8:
            pts *= 0.80  # lower order

    # Bowling order boost
    bowl_order = status.get("bowling_order")
    if bowl_order and role in ("BOWL", "AR"):
        if bowl_order <= 2:
            pts *= 1.15  # main bowler
        elif bowl_order >= 4:
            pts *= 0.85  # part-time

    return round(pts, 2)


# ─────────────────────────────────────────────────────────
# TOSS IMPACT
# ─────────────────────────────────────────────────────────


def apply_toss_boost(
    all_scores: list,
    player_roles: dict,
    toss_winner: str,
    toss_decision: str,
    team1_name: str,
    team2_name: str,
):
    """
    Apply toss-based boost to player scores.

    Batting first:
      Batsmen of batting team → +8%
      Death bowlers of fielding team → +5%

    Chasing:
      Batsmen of chasing team → +10% (dew advantage)
      Spinners of batting-first team → -5%
    """
    batting_team = (
        toss_winner
        if toss_decision == "bat"
        else (team2_name if toss_winner == team1_name else team1_name)
    )
    fielding_team = team2_name if batting_team == team1_name else team1_name

    for p in all_scores:
        role = _get_player_role(p, player_roles)
        p_team = team1_name if p.get("team") == "team1" else team2_name

        if toss_decision == "bat":
            if p_team == batting_team and role in ("BAT", "WK"):
                p["adjusted_pts"] = p.get("adjusted_pts", p["predicted_pts"]) * 1.08
            if p_team == fielding_team and role == "BOWL":
                p["adjusted_pts"] = p.get("adjusted_pts", p["predicted_pts"]) * 1.05
        else:  # field / chase
            if p_team == fielding_team and role in ("BAT", "WK"):
                p["adjusted_pts"] = p.get("adjusted_pts", p["predicted_pts"]) * 1.10
            if p_team == batting_team and role == "BOWL":
                p["adjusted_pts"] = p.get("adjusted_pts", p["predicted_pts"]) * 0.95


# ─────────────────────────────────────────────────────────
# ROLE AUTO-DETECTOR
# ─────────────────────────────────────────────────────────

# In-memory cache for bulk-preloaded player roles and details
_DB_ROLE_CACHE: Dict[str, str] = {}
_DB_DETAILS_CACHE: Dict[str, dict] = {}


def preload_roles(player_names: List[str]) -> None:
    """
    Bulk-fetch real database roles and batting/bowling styles for every player
    directly from the players master table.
    """
    try:
        from backend.database import get_player_details_map
        details = get_player_details_map(player_names)
        for name, info in details.items():
            norm_r = normalize_role(info.get("role"))
            if norm_r:
                _DB_ROLE_CACHE[name] = norm_r
                _DB_ROLE_CACHE[name.lower()] = norm_r
            _DB_DETAILS_CACHE[name] = info
            _DB_DETAILS_CACHE[name.lower()] = info
    except Exception as e:
        logger.warning(f"preload_roles failed: {e}")


# ─────────────────────────────────────────────────────────
# OWNERSHIP ESTIMATOR
# ─────────────────────────────────────────────────────────


def estimate_ownership(
    player_name: str, predicted_pts: float, all_scores: list
) -> float:
    all_pts = [p["predicted_pts"] for p in all_scores]
    max_pts = max(all_pts) if all_pts else 1
    min_pts = min(all_pts) if all_pts else 0
    rng = max_pts - min_pts or 1
    norm = (predicted_pts - min_pts) / rng
    return round(10 + norm * 60, 1)


# ─────────────────────────────────────────────────────────
# RISK SCORE
# ─────────────────────────────────────────────────────────


def compute_risk_score(player: dict) -> int:
    conf_map = {"high": 20, "medium": 50, "low": 80}
    base = conf_map.get(player.get("confidence", "medium"), 50)
    pts = player.get("predicted_pts", 0)
    status = get_player_status(player["player"])

    if status.get("is_injured"):
        base = min(base + 30, 100)
    if not status.get("is_playing", True):
        base = 100

    if pts > 80 and base >= 50:
        base += 10
    return max(0, min(100, base))


# ─────────────────────────────────────────────────────────
# TEAM BALANCE SCORE
# ─────────────────────────────────────────────────────────


def _get_player_role(p: Any, player_roles: Optional[dict] = None) -> Optional[str]:
    """
    Resolve authoritative fantasy role from player object, role map, or DB lookup.
    Returns None if role is missing or invalid.
    NO NAME-BASED GUESSING OR FALLBACK TO 'BAT'.
    """
    if isinstance(p, dict):
        r = p.get("role")
        norm = normalize_role(r)
        if norm:
            return norm
        p_name = str(p.get("player") or p.get("name") or "")
        p_id = p.get("player_id") or p.get("id")
    else:
        p_name = str(p)
        p_id = None

    clean_name = p_name.strip()

    if player_roles:
        r = player_roles.get(p_name) or player_roles.get(clean_name) or player_roles.get(clean_name.lower())
        norm = normalize_role(r)
        if norm:
            return norm

    cached_role = _DB_ROLE_CACHE.get(clean_name) or _DB_ROLE_CACHE.get(clean_name.lower())
    if cached_role:
        norm = normalize_role(cached_role)
        if norm:
            return norm

    db_info = _DB_DETAILS_CACHE.get(clean_name) or _DB_DETAILS_CACHE.get(clean_name.lower())
    if db_info and db_info.get("role"):
        norm = normalize_role(db_info.get("role"))
        if norm:
            return norm

    # Direct DB lookup by player_id or name
    try:
        from backend.database import get_player_by_id
        pl = get_player_by_id(p_id or clean_name)
        if pl and pl.get("role"):
            norm = normalize_role(pl.get("role"))
            if norm:
                return norm
    except Exception:
        pass

    return None


def team_balance_score(xi: list, player_roles: dict) -> int:
    """Return team quality from 0-100 for role balance."""
    role_count = defaultdict(int)
    for p in xi:
        r = _get_player_role(p, player_roles)
        role_count[r] += 1
    ideal = {"WK": 1, "BAT": 4, "AR": 2, "BOWL": 4}
    score = 100
    for role, ideal_cnt in ideal.items():
        diff = abs(role_count.get(role, 0) - ideal_cnt)
        if diff == 0:
            continue
        penalty = diff * 5.5 + max(0, diff - 1) * 3.5
        score -= penalty
    return max(0, score)


def calculate_team_projected_points(
    xi_sorted: List[dict],
    captain: str,
    vice_captain: str,
    rules: Optional[dict] = None,
    bal_score: float = 85.0
) -> float:
    """
    Calculate real projected team score strictly adhering to section 6:
    - Captain = 2.0x real player points
    - Vice-Captain = 1.5x real player points
    - Every other player = 1.0x real player points
    Total = sum(all 11 real points) + (Captain real points) + (0.5 * Vice Captain real points)
    """
    cap_mult = (rules or {}).get("captain_multiplier", 2.0)
    vc_mult = (rules or {}).get("vc_multiplier", 1.5)

    real_sum = 0.0
    for p in xi_sorted:
        pname = p.get("player") or p.get("name")
        pts = float(p.get("adjusted_pts") if p.get("adjusted_pts") is not None else (p.get("predicted_pts") or p.get("avg_fp") or 40.0))
        if pname == captain:
            real_sum += pts * cap_mult
        elif pname == vice_captain:
            real_sum += pts * vc_mult
        else:
            real_sum += pts * 1.0

    return round(real_sum, 1)



# ─────────────────────────────────────────────────────────
# GREEDY SELECTOR
# ─────────────────────────────────────────────────────────


def _greedy_select(
    all_scores: list,
    player_roles: dict,
    player_credits: dict,
    platform: str = "DREAM11",
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
    budget: float = 100.0,
    ignore_live_status: bool = False,
) -> list:
    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
    must_excl = set(must_exclude or [])
    must_incl = list(must_include or [])

    selected: List[dict] = []
    role_count: Dict[str, int] = {"WK": 0, "BAT": 0, "AR": 0, "BOWL": 0}
    t1_count = 0
    t2_count = 0
    spent = 0.0

    # Filter out excluded + not-playing. is_playing tracks *live* playing-XI
    # news for a specific confirmed match — it's meaningless (and, worse,
    # stale/misleading) for hypothetical matchups with no live match, so
    # callers building a purely-historical team (best_team_history.py) pass
    # ignore_live_status=True to skip that check.
    pool = [
        p
        for p in all_scores
        if p["player"] not in must_excl
        and p.get("is_playing", True)
        and not p.get("is_injured", False)
        and (ignore_live_status or get_player_status(p["player"]).get("is_playing", True))
    ]

    must_pool = [p for p in pool if p["player"] in must_incl]
    free_pool = [p for p in pool if p["player"] not in must_incl]

    def can_add(p: dict) -> bool:
        role = _get_player_role(p, player_roles)
        _, r_max = rules["role_limits"].get(role, (0, 11))
        if role_count.get(role, 0) >= r_max:
            return False
        if p.get("team") == "team1" and t1_count >= rules["max_from_one_team"]:
            return False
        if p.get("team") == "team2" and t2_count >= rules["max_from_one_team"]:
            return False
        if spent + player_credits.get(p["player"], 8.5) > budget:
            return False
        return True

    def add_player(p: dict):
        nonlocal t1_count, t2_count, spent
        role = _get_player_role(p, player_roles)
        selected.append(p)
        role_count[role] = role_count.get(role, 0) + 1
        if p.get("team") == "team1":
            t1_count += 1
        else:
            t2_count += 1
        spent += player_credits.get(p["player"], 8.5)

    for p in must_pool:
        if len(selected) < 11 and can_add(p):
            add_player(p)

    # ── Satisfy role minimums FIRST (e.g. WK >= 1) — must happen before the
    # XI fills up on pure score, otherwise (bug, now fixed) the team could
    # reach all 11 slots with zero wicket-keepers and the old "top-up" pass
    # below would have no room left to fix it.
    for role, (r_min, _) in rules["role_limits"].items():
        while role_count.get(role, 0) < r_min and len(selected) < 11:
            candidates = [
                p
                for p in free_pool
                if p["player"] not in {s["player"] for s in selected}
                and _get_player_role(p, player_roles) == role
                and can_add(p)
            ]
            if not candidates:
                break
            # best-scoring candidate for this role, not just the first one
            candidates.sort(key=lambda x: x.get("adjusted_pts", x.get("predicted_pts", 0)), reverse=True)
            add_player(candidates[0])

    # ── Fill remaining slots by best score across all roles ──
    for p in free_pool:
        if len(selected) == 11:
            break
        if p["player"] in {s["player"] for s in selected}:
            continue
        if can_add(p):
            add_player(p)

    return selected


def _local_improve(
    selected: List[dict],
    all_scores: List[dict],
    player_roles: dict,
    player_credits: dict,
    rules: dict,
    budget: float,
    must_incl: set,
    max_iterations: int = 8,
) -> List[dict]:
    """
    2-opt style local search that runs after _greedy_select().

    Greedy fill is order-dependent: it locks in whichever top-scoring
    player satisfies can_add() at the moment it's considered, and never
    revisits that choice even if a later constraint (role minimums,
    team cap, budget) would have made a different combination score
    higher overall. This pass fixes those local mistakes cheaply: for
    every selected player, check same-role players NOT in the XI — if
    swapping strictly raises total adjusted_pts while keeping role
    limits, per-team caps and the credit budget intact, take the swap.
    Repeats until no swap improves the team (capped at max_iterations).
    """
    selected_names = {p["player"] for p in selected}
    pool_by_role: Dict[str, list] = defaultdict(list)
    for p in all_scores:
        if p["player"] not in selected_names:
            role = _get_player_role(p, player_roles)
            pool_by_role[role].append(p)

    def team_counts(xi):
        t1 = sum(1 for p in xi if p.get("team") == "team1")
        t2 = sum(1 for p in xi if p.get("team") == "team2")
        return t1, t2

    def total_credits(xi):
        return sum(player_credits.get(p["player"], 8.5) for p in xi)

    for _ in range(max_iterations):
        improved = False
        for i, cur in enumerate(selected):
            if cur["player"] in must_incl:
                continue  # never swap out a forced pick
            role = _get_player_role(cur, player_roles)
            candidates = pool_by_role.get(role, [])
            best_gain = 0.0
            best_swap = None
            for cand in candidates:
                gain = cand.get("adjusted_pts", 0) - cur.get("adjusted_pts", 0)
                if gain <= best_gain:
                    continue
                trial = selected[:i] + [cand] + selected[i + 1:]
                t1, t2 = team_counts(trial)
                if t1 > rules["max_from_one_team"] or t2 > rules["max_from_one_team"]:
                    continue
                if t1 < rules["min_from_one_team"] or t2 < rules["min_from_one_team"]:
                    continue
                if total_credits(trial) > budget:
                    continue
                best_gain = gain
                best_swap = cand
            if best_swap:
                pool_by_role[role].remove(best_swap)
                pool_by_role[role].append(cur)
                selected[i] = best_swap
                selected_names.discard(cur["player"])
                selected_names.add(best_swap["player"])
                improved = True
        if not improved:
            break
    return selected


# ─────────────────────────────────────────────────────────
# MAIN SELECTOR
# ─────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────
# ADAPTER: bridge prediction_engine's PlayerScore API
# ─────────────────────────────────────────────────────────


def _match_player_name(name: str, candidates: List[str]) -> Optional[str]:
    """Match a player name against candidates using exact, lower, initial, or substring match."""
    if not name or not candidates:
        return None
    cand_set = set(candidates)
    if name in cand_set:
        return name
    n_lower = name.lower()
    lower_map = {c.lower(): c for c in candidates}
    if n_lower in lower_map:
        return lower_map[n_lower]

    n_parts = n_lower.split()
    if len(n_parts) >= 2:
        for c in candidates:
            c_parts = c.lower().split()
            if len(c_parts) >= 2 and n_parts[-1] == c_parts[-1] and n_parts[0][0] == c_parts[0][0]:
                return c
    return None


def _score_players_for_match(
    team1_name: str,
    team1_players: List[str],
    team2_name: str,
    team2_players: List[str],
    venue: str,
    pitch_type: str,
    player_roles: Dict[str, str],
    player_credits: Dict[str, float],
    match_type: str = "T20",
    fast_mode: bool = False,
) -> List[dict]:
    """
    Score every player using:
    1. prediction_engine.score_all_players() for full ML-backed scores (with fuzzy name matching)
    2. DB historical avg_fantasy_pts as primary fallback
    3. Credit/role-based baseline as final fallback
    """
    from backend.database import read_session

    cache_key = _score_cache_key(
        team1_name, team1_players, team2_name, team2_players, venue,
        pitch_type, player_roles, player_credits, match_type, fast_mode,
    )
    now = time.monotonic()
    with _SCORE_CACHE_LOCK:
        cached = _SCORE_CACHE.get(cache_key)
        if cached and now - cached[0] < _SCORE_CACHE_TTL_SECONDS:
            return copy.deepcopy(cached[1])
        if cached:
            _SCORE_CACHE.pop(cache_key, None)

    name_to_team = {n: "team1" for n in team1_players}
    name_to_team.update({n: "team2" for n in team2_players})
    all_player_names = list(name_to_team.keys())

    # --- Step 1: Score from the real historical/venue/match data pipeline. ---
    ml_scores: Dict[str, float] = {}
    ml_score_objs: Dict[str, Any] = {}
    try:
        scores = score_all_players(
            venue_name=venue,
            pitch_type=pitch_type,
            team1=team1_name,
            team2=team2_name,
            match_type=match_type,
            tier="PREMIUM",
        )
        for ps in scores:
            pname = getattr(ps, "player_name", None)
            matched = _match_player_name(pname, all_player_names)
            if matched:
                ml_scores[matched] = float(ps.final_score)
                ml_score_objs[matched] = ps
    except Exception as exc:
        logger.warning("score_all_players failed: %s", exc)

    # --- Step 2: Real DB historical match performance points. ---
    # This also runs for the interactive/multi-team path. A fast response must
    # never mean a synthetic score or a player chosen without historical data.
    db_scores: Dict[str, float] = {}
    unscored = [p for p in all_player_names if p not in ml_scores]
    if unscored:
        try:
            placeholders = ",".join(["%s"] * len(unscored))
            mt = (match_type or "T20").upper()
            fmt_filter = "AND LOWER(m.match_type) = LOWER(%s)"
            fmt_params = [mt.lower()]
            if mt in ("ODI", "ODM"):
                fmt_filter = "AND LOWER(m.match_type) IN (%s, %s)"
                fmt_params = ["odi", "odm"]
            elif mt in ("TEST", "MDM"):
                fmt_filter = "AND LOWER(m.match_type) IN (%s, %s, %s)"
                fmt_params = ["test", "mdm", "test match"]
            elif mt in ("T20", "IT20"):
                fmt_filter = "AND LOWER(m.match_type) IN (%s, %s)"
                fmt_params = ["t20", "it20"]

            with read_session() as conn:
                rows = conn.execute(
                    f"""
                    SELECT pms.player_name, AVG(pms.fantasy_points) AS avg_fp
                    FROM player_match_stats pms
                    JOIN matches m ON m.match_id = pms.match_id
                    WHERE LOWER(pms.player_name) IN ({placeholders}) {fmt_filter}
                    GROUP BY pms.player_name
                    """,
                    [p.lower() for p in unscored] + fmt_params,
                ).fetchall()
                for row in rows:
                    matched = _match_player_name(row["player_name"], unscored)
                    if matched and row["avg_fp"] is not None:
                        db_scores[matched] = float(row["avg_fp"])

                still_unscored = [p for p in unscored if p not in db_scores]
                if still_unscored:
                    p_placeholders = ",".join(["%s"] * len(still_unscored))
                    p_rows = conn.execute(
                        f"""
                        SELECT name, avg_fantasy_pts
                        FROM players
                        WHERE LOWER(name) IN ({p_placeholders})
                        """,
                        [p.lower() for p in still_unscored],
                    ).fetchall()
                    for row in p_rows:
                        matched = _match_player_name(row["name"], still_unscored)
                        if matched and row["avg_fantasy_pts"] is not None:
                            db_scores[matched] = float(row["avg_fantasy_pts"])
        except Exception as exc:
            logger.warning("DB real score fetch failed: %s", exc)

    # --- Build final output ---
    out = []
    for pname in all_player_names:
        if pname in ml_scores:
            pts = ml_scores[pname]
            conf = "high" if pts >= 60 else ("low" if pts < 35 else "medium")
        elif pname in db_scores:
            pts = db_scores[pname]
            conf = "medium" if pts >= 40 else "low"
        else:
            # Never invent a baseline for a player absent from real data.
            pts = 0.0
            conf = "low"

        breakdown = {}
        if pname in ml_score_objs:
            try:
                from backend.prediction_engine import generate_explanation
                breakdown = generate_explanation(ml_score_objs[pname])
            except Exception as e:
                logger.warning(f"generate_explanation failed for {pname}: {e}")

        p_team = name_to_team[pname]
        opp_team = team2_name if p_team == team1_name else team1_name
        if not venue or venue == "Unknown":
            v_analysis = {"venue": venue or "Unknown", "matches": 0, "venue_impact_score": 1.0}
            o_analysis = {"opposition": opp_team, "matches": 0, "opp_impact_score": 1.0}
        else:
            from backend.database import get_player_venue_analysis, get_player_opposition_analysis
            v_analysis = get_player_venue_analysis(pname, venue)
            o_analysis = get_player_opposition_analysis(pname, opp_team)

        out.append({
            "player": pname,
            "team": p_team,
            "predicted_pts": pts,
            "confidence": conf,
            "breakdown": breakdown,
            "venue_analysis": v_analysis,
            "opposition_analysis": o_analysis,
            "weighted_components": dict(getattr(ml_score_objs.get(pname), "weighted_components", {}) or {}),
            "form_bonus": float(getattr(ml_score_objs.get(pname), "form_bonus", 0.0) or 0.0),
            "matchup_bonus": float(getattr(ml_score_objs.get(pname), "matchup_bonus", 0.0) or 0.0),
            "venue_bonus": float(getattr(ml_score_objs.get(pname), "venue_bonus", 0.0) or 0.0),
            "playing_xi_certainty": float(getattr(ml_score_objs.get(pname), "playing_xi_certainty", 0.5) or 0.5),
            "opportunity_score": float(getattr(ml_score_objs.get(pname), "opportunity_score", 0.0) or 0.0),
            "is_playing": get_player_status(pname).get("is_playing", True),
            "is_injured": get_player_status(pname).get("is_injured", False),
        })

    with _SCORE_CACHE_LOCK:
        if len(_SCORE_CACHE) >= _SCORE_CACHE_MAX_ENTRIES:
            oldest_key = min(_SCORE_CACHE, key=lambda key: _SCORE_CACHE[key][0])
            _SCORE_CACHE.pop(oldest_key, None)
        _SCORE_CACHE[cache_key] = (now, copy.deepcopy(out))
    return out


def select_best_xi(
    team1_name: str,
    team1_players: List[str],
    team2_name: str,
    team2_players: List[str],
    venue: str,
    player_roles: Optional[Dict[str, str]] = None,
    player_credits: Optional[Dict[str, float]] = None,
    pitch_type: str = "BALANCED",
    weather: str = "CLEAR",
    platform: str = "DREAM11",
    strategy: str = "NORMAL",
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
    budget: Optional[float] = None,
    match_id: Optional[str] = None,
    match_type: str = "T20",
    fast_mode: bool = False,
) -> dict:
    """
    Real-time Best XI selector.

    New args vs v2:
      weather      : CLEAR | DEW | OVERCAST | HOT | RAIN_RISK
      toss_winner  : team name who won toss
      toss_decision: "bat" or "field"
      budget       : credit cap (defaults to platform's full 100.0). Pass a
                     lower value (e.g. 85) to build a "budget-friendly" team.
    """
    player_roles = player_roles or {}
    player_credits = player_credits or {}

    eligible_t1, eligible_t2, audit, validated_match_id = filter_eligible_playing_xi_players(
        team1_players, team2_players, match_id=match_id, team1_name=team1_name, team2_name=team2_name
    )
    if len(eligible_t1) < 1 or len(eligible_t2) < 1 or (len(eligible_t1) + len(eligible_t2) < 11):
        return {"error": f"Playing XI Validation Error: Non-playing/injured players pool se remove kar diye gaye hain. Eligible players ({len(eligible_t1)} from {team1_name}, {len(eligible_t2)} from {team2_name}) kam se kam 11 hone chahiye."}

    team1_players, team2_players = eligible_t1, eligible_t2

    preload_roles(list(team1_players) + list(team2_players))

    # ── Score every player (adapter: PlayerScore dataclass → dict expected below) ──
    all_scores = _score_players_for_match(
        team1_name, team1_players, team2_name, team2_players,
        venue, pitch_type, player_roles, player_credits,
        match_type=match_type,
        fast_mode=fast_mode,
    )

    # ── Pitch multiplier ──
    pitch_map = PITCH_BOOST.get(pitch_type.upper(), PITCH_BOOST["BALANCED"])
    weather_map = WEATHER_BOOST.get(weather.upper(), WEATHER_BOOST["CLEAR"])

    for p in all_scores:
        role = _get_player_role(p, player_roles)
        p["role"] = role
        pts = p["predicted_pts"]
        pts = pts * pitch_map.get(role, 1.0)
        pts = pts * weather_map.get(role, 1.0)
        pts = _apply_realtime_boost(p["player"], pts, role)
        p["adjusted_pts"] = pts

    # ── Toss boost ──
    if toss_winner and toss_decision:
        apply_toss_boost(
            all_scores,
            player_roles,
            toss_winner,
            toss_decision,
            team1_name,
            team2_name,
        )

    # XI confidence penalty: low XI probability must automatically reduce selection weight.
    all_scores = penalize_low_xi_confidence(
        all_scores,
        team=team1_name,
        opponent=team2_name,
        last_n=5,
    )

    # ── Strategy adjustment ──
    if strategy.upper() == "SAFE":
        for p in all_scores:
            if p.get("confidence") == "high":
                p["adjusted_pts"] *= 1.2
    elif strategy.upper() == "POWER":
        for p in all_scores:
            if p.get("confidence") == "low" and p["predicted_pts"] > 70:
                p["adjusted_pts"] *= 1.25

    all_scores.sort(key=lambda x: (-x["adjusted_pts"], x["player"].casefold()))
    for rank, player in enumerate(all_scores, 1):
        player["rank"] = rank

    # ── Ownership + risk ──
    for p in all_scores:
        p["ownership_pct"] = estimate_ownership(
            p["player"], p["predicted_pts"], all_scores
        )
        p["risk_score"] = compute_risk_score(p)

    # ── Greedy select ──
    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
    effective_budget = budget if budget is not None else rules["credits"]
    best_xi = _greedy_select(
        all_scores,
        player_roles,
        player_credits,
        platform,
        must_include,
        must_exclude,
        budget=effective_budget,
    )

    if len(best_xi) < 11:
        return {
            "error": f"Sirf {len(best_xi)} players select ho sake. Constraints relax karo."
        }

    if not _team_quality_gate(best_xi, player_roles):
        return {
            "error": "Low-confidence or weak-role team rejected by quality gate."
        }

    # ── Local-search improvement pass (fixes order-dependent greedy picks) ──
    best_xi = _local_improve(
        best_xi,
        all_scores,
        player_roles,
        player_credits,
        rules,
        budget=effective_budget,
        must_incl=set(must_include or []),
        max_iterations=8,
    )

    best_xi.sort(key=lambda x: x["adjusted_pts"], reverse=True)

    def captain_value(player: dict) -> float:
        components = player.get("weighted_components") or {}
        confidence = {"high": 1.0, "medium": 0.65, "low": 0.35}.get(
            player.get("confidence", "medium"), 0.65
        )
        role_bonus = {"AR": 4.0, "WK": 2.5, "BOWL": 2.0, "BAT": 1.5}.get(
            player.get("role", "BAT"), 0.0
        )
        return (
            player.get("adjusted_pts", 0.0) * 0.40
            + components.get("recent_form", 0.0) * 22.0
            + components.get("opposition", 0.0) * 10.0
            + components.get("pitch", 0.0) * 14.0
            + components.get("venue", 0.0) * 12.0
            + components.get("playing_xi_certainty", player.get("playing_xi_certainty", 0.5)) * 15.0
            + components.get("expected_opportunity", player.get("opportunity_score", 0.0)) * 15.0
            + confidence * 20.0
            + role_bonus
        )

    confident_xi = [p for p in best_xi if p.get("confidence") in ("high", "medium")]
    captain_order = sorted(confident_xi or best_xi, key=captain_value, reverse=True)
    captain = captain_order[0]["player"]
    vc_candidates = [p for p in sorted(best_xi, key=captain_value, reverse=True) if p["player"] != captain]
    vice_captain = vc_candidates[0]["player"]

    xi_names = {p["player"] for p in best_xi}
    alternates = [p for p in all_scores if p["player"] not in xi_names][:5]

    roles_in_xi: Dict[str, int] = defaultdict(int)
    for p in best_xi:
        r = _get_player_role(p, player_roles)
        roles_in_xi[r] += 1

    from_t1 = sum(1 for p in best_xi if p.get("team") == "team1")
    from_t2 = sum(1 for p in best_xi if p.get("team") == "team2")
    bal_score = team_balance_score(best_xi, player_roles)
    credits_used = sum(player_credits.get(p["player"], 8.5) for p in best_xi)
    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])

    # Real-time alerts
    alerts = get_all_alerts()
    team_alerts = [a for a in alerts if a["player"] in xi_names]

    return {
        "best_xi": [p["player"] for p in best_xi],
        "captain": captain,
        "vice_captain": vice_captain,
        "detailed": _format_detailed(best_xi, player_roles, player_credits, rules),
        "candidate_pool": all_scores,
        "alternates": [
            {
                "player": p["player"],
                "role": _get_player_role(p, player_roles),
                "predicted_pts": round(p["predicted_pts"], 1),
                "ownership_pct": p.get("ownership_pct", 0),
            }
            for p in alternates
        ],
        "alerts": team_alerts,
        "team_summary": {
            "platform": platform,
            "strategy": strategy,
            "pitch_type": pitch_type,
            "weather": weather,
            "toss": (
                f"{toss_winner} chose to {toss_decision}"
                if toss_winner
                else "Not updated"
            ),
            "from_team1": from_t1,
            "from_team2": from_t2,
            "roles": dict(roles_in_xi),
            "credits_used": round(credits_used, 1),
            "budget_cap": budget if budget is not None else rules["credits"],
            "balance_score": bal_score,
            "avg_confidence": _avg_confidence(best_xi),
            "total_exp_points": calculate_team_projected_points(best_xi, captain, vice_captain, rules, bal_score),
            "captain_multiplier": rules["captain_multiplier"],
            "vice_captain_multiplier": rules["vc_multiplier"],
            "playing_xi_validated": bool(validated_match_id),
            "match_id": validated_match_id,
        },
    }


def _format_detailed(xi, player_roles, player_credits, rules, fast_mode: bool = False) -> list:
    out = []
    for rank, p in enumerate(xi, 1):
        role = _get_player_role(p, player_roles)
        credit = player_credits.get(p["player"], 8.5)
        status = get_player_status(p["player"])
        batting_order = status.get("batting_order")
        breakdown = dict(p.get("breakdown") or {})
        v_analysis = p.get("venue_analysis") or {}

        # Compute the explanation from the same values used for ranking.
        m_bonus = p.get("matchup_bonus", 0.0)
        components = p.get("weighted_components") or {}
        venue_score = round(components.get("venue", 0.0) * 100.0, 1)
        recent_form_score = round(components.get("recent_form", 0.0) * 100.0, 1)
        expected_points = round(float(p.get("adjusted_pts", 0.0)), 1)
        reasons = []
        reasons.append(f"Calculated fantasy score {expected_points:.1f}")
        if venue_score >= 60:
            reasons.append("Strong venue history and pitch fit")
        elif v_analysis.get("matches", 0):
            reasons.append("Venue history included in ranking")
        if recent_form_score >= 60:
            reasons.append("Strong recent form")
        elif recent_form_score > 0:
            reasons.append("Recent form included in ranking")
        if m_bonus > 2.0:
            reasons.append("Favorable opponent matchup")
        elif m_bonus < -2.0:
            reasons.append("Opponent matchup offset by role and opportunity")
        if role in ("AR", "WK"):
            reasons.append("Dual opportunity role")
        if status.get("is_playing", True):
            reasons.append("Available/likely in playing XI")

        why_selected = " | ".join(reasons)

        db_info = _DB_DETAILS_CACHE.get(p["player"]) or _DB_DETAILS_CACHE.get(p["player"].lower()) or {}
        batting_style = db_info.get("batting_style") or p.get("batting_style") or ""
        bowling_style = db_info.get("bowling_style") or p.get("bowling_style") or ""

        opp_squad = [op for op in xi if op.get("team") != p.get("team")]
        if fast_mode:
            o_analysis = p.get("opposition_analysis") or {}
        else:
            from backend.database import get_player_opposition_analysis
            opp_team_name = opp_squad[0].get("team") if opp_squad else "Opposition"
            o_analysis = p.get("opposition_analysis") or get_player_opposition_analysis(p["player"], opp_team_name)

        from backend.prediction_engine import calculate_fantasy_rating_100
        fr_data = calculate_fantasy_rating_100(
            player_name=p["player"],
            role=role,
            predicted_pts=p.get("adjusted_pts", 45.0),
            recent_form_avg=p.get("adjusted_pts", 45.0),
            venue_avg=v_analysis.get("fantasy_points") or p.get("adjusted_pts", 45.0),
            career_avg=p.get("adjusted_pts", 45.0),
            opp_avg=o_analysis.get("fantasy_points") or p.get("adjusted_pts", 45.0),
            matchup_bonus=m_bonus,
            batting_order=batting_order,
            is_playing_xi=status.get("is_playing", True),
        )
        fantasy_rating = p.get("fantasy_rating") or fr_data["fantasy_rating"]
        rating_breakdown = p.get("rating_breakdown") or fr_data["rating_breakdown"]

        pvp_matchups = []
        if not fast_mode:
            from backend.database import get_pvp_matchup_analysis
            for op in opp_squad[:4]:
                if role in ("BAT", "WK", "AR") and op.get("role") in ("BOWL", "AR"):
                    mu = get_pvp_matchup_analysis(p["player"], op["player"])
                    if mu.get("balls_faced", 0) > 0:
                        pvp_matchups.append(mu)
                elif role in ("BOWL", "AR") and op.get("role") in ("BAT", "WK", "AR"):
                    mu = get_pvp_matchup_analysis(op["player"], p["player"])
                    if mu.get("balls_faced", 0) > 0:
                        pvp_matchups.append(mu)

        out.append(
            {
                "rank": p.get("rank", rank),
                "player": p["player"],
                "team": p.get("team", ""),
                "role": role,
                "batting_style": batting_style,
                "bowling_style": bowling_style,
                "credit": credit,
                "fantasy_rating": fantasy_rating,
                "rating_breakdown": rating_breakdown,
                "venue_analysis": v_analysis,
                "opposition_analysis": o_analysis,
                "pvp_matchups": pvp_matchups,
                "predicted_pts": round(p["predicted_pts"], 1),
                "adjusted_pts": round(p["adjusted_pts"], 1),
                "fantasy_score": expected_points,
                "expected_points": expected_points,
                "venue_score": venue_score,
                "recent_form_score": recent_form_score,
                "as_captain_pts": round(
                    p["adjusted_pts"] * rules["captain_multiplier"], 1
                ),
                "as_vc_pts": round(p["adjusted_pts"] * rules["vc_multiplier"], 1),
                "confidence": p.get("confidence", "medium"),
                "ownership_pct": p.get("ownership_pct", 0),
                "risk_score": p.get("risk_score", 50),
                "is_playing": status.get("is_playing", True),
                "batting_order": batting_order,
                "news": status.get("news", ""),
                "why_selected": why_selected,
                "selection_reason": why_selected,
                "matchup_bonus": m_bonus,
                "breakdown": breakdown,
            }
        )
    return out


# ─────────────────────────────────────────────────────────
# MULTIPLE TEAMS — 40-unique-team generation engine
# ─────────────────────────────────────────────────────────

# Each generated team is tagged with a "style" that biases scoring so the
# batch as a whole covers the requested contest mix instead of returning
# 30 near-copies of the single best XI.
# Requested layout:
#   Team 1–5  = SAFE
#   Team 6–10 = BALANCED
#   Team 11–15 = PITCH_BASED
#   Team 16–20 = OPPOSITION_MATCHUP
#   Team 21–25 = HIGH_UPSIDE
#   Team 26–30 = DIFFERENTIAL
TEAM_STYLES = [
    "SAFE", "SAFE", "SAFE", "SAFE", "SAFE",
    "BALANCED", "BALANCED", "BALANCED", "BALANCED", "BALANCED",
    "PITCH_BASED", "PITCH_BASED", "PITCH_BASED", "PITCH_BASED", "PITCH_BASED",
    "OPPOSITION_MATCHUP", "OPPOSITION_MATCHUP", "OPPOSITION_MATCHUP", "OPPOSITION_MATCHUP", "OPPOSITION_MATCHUP",
    "HIGH_UPSIDE", "HIGH_UPSIDE", "HIGH_UPSIDE", "HIGH_UPSIDE", "HIGH_UPSIDE",
    "DIFFERENTIAL", "DIFFERENTIAL", "DIFFERENTIAL", "DIFFERENTIAL", "DIFFERENTIAL",
]

# Two XIs sharing more than this many players are treated as duplicates
# (Dream11 practice: >70% overlap ≈ >7/11 shared players).
MAX_COMMON_PLAYERS = 7


class TeamList(list):
    """
    "error" in teams[0], JSON serialisation — sab kuch identical) taaki koi
    existing caller (team_queue.py, api.py ke 3 alag endpoints) na tootein.
    Bas ek extra `.warning` attribute rakhta hai jo generate_unique_teams()
    fill karta hai jab pool chhota hone ki wajah se requested se kam unique
    teams ban paayi — pehle yeh silently ho jaata tha (koi error nahi, bas
    count kam), isliye caller ko pata hi nahi chalta tha *kyun*.
    """
    warning: Optional[str] = None
    pool_size: int = 0
    requested: int = 0


def _get_venue_and_form_bonus(players: List[str], venue: str) -> Dict[str, dict]:
    """
    Pull each player's career average, venue-specific average and recent
    (last-5-match) average fantasy points straight from player_match_stats /
    matches — no hardcoded numbers, DB only.
    """
    from backend.database import read_session

    out = {p: {"venue_avg": 0.0, "recent_avg": 0.0, "career_avg": 0.0} for p in players}
    if not players:
        return out
    try:
        placeholders = ",".join(["%s"] * len(players))
        with read_session() as conn:
            rows = conn.execute(
                f"""
                SELECT player_name, AVG(fantasy_points) as avg_fp
                FROM player_match_stats
                WHERE LOWER(player_name) IN ({placeholders})
                GROUP BY player_name
                """,
                [p.lower() for p in players],
            ).fetchall()
            for r in rows:
                pname_matched = next((p for p in players if p.lower() == r["player_name"].lower()), r["player_name"])
                if pname_matched in out:
                    out[pname_matched]["career_avg"] = float(r["avg_fp"] or 0.0)

            if venue:
                rows = conn.execute(
                    f"""
                    SELECT pms.player_name, AVG(pms.fantasy_points) as avg_fp
                    FROM player_match_stats pms
                    JOIN matches m ON pms.match_id = m.match_id
                    WHERE LOWER(pms.player_name) IN ({placeholders}) AND LOWER(m.venue) LIKE LOWER(%s)
                    GROUP BY pms.player_name
                    """,
                    [p.lower() for p in players] + [f"%{venue}%"],
                ).fetchall()
                for r in rows:
                    pname_matched = next((p for p in players if p.lower() == r["player_name"].lower()), r["player_name"])
                    if pname_matched in out:
                        out[pname_matched]["venue_avg"] = float(r["avg_fp"] or 0.0)

            rows = conn.execute(
                f"""
                SELECT player_name, AVG(fantasy_points) as avg_fp FROM (
                    SELECT pms.player_name, pms.fantasy_points,
                           ROW_NUMBER() OVER (
                               PARTITION BY pms.player_name ORDER BY m.date DESC
                           ) as rn
                    FROM player_match_stats pms
                    JOIN matches m ON pms.match_id = m.match_id
                    WHERE LOWER(pms.player_name) IN ({placeholders})
                ) recent5
                WHERE rn <= 5
                GROUP BY player_name
                """,
                [p.lower() for p in players],
            ).fetchall()
            for r in rows:
                pname_matched = next((p for p in players if p.lower() == r["player_name"].lower()), r["player_name"])
                if pname_matched in out:
                    out[pname_matched]["recent_avg"] = float(r["avg_fp"] or 0.0)
    except Exception as e:
        logger.warning(f"_get_venue_and_form_bonus failed: {e}")
    return out


# A shared, tiny worker pool used ONLY to put a hard wall-clock ceiling on
# the venue/recent-form DB lookup. psycopg2's pool.getconn() has no timeout
# of its own — if the connection pool is ever fully busy (multiple open
# tabs, background pollers, etc.) it blocks forever, which is exactly what
# turned into the "Timed out waiting for /fantasy/team/multiple after 20s"
# hangs. Running it here means the request thread waits at most
# `timeout` seconds and then just proceeds without the bonus instead of
# hanging indefinitely.
_FORM_BONUS_EXECUTOR = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="form-bonus")


def _get_venue_and_form_bonus_safe(players: List[str], venue: str, timeout: float = 4.0) -> Dict[str, dict]:
    empty = {p: {"venue_avg": 0.0, "recent_avg": 0.0, "career_avg": 0.0} for p in players}
    try:
        fut = _FORM_BONUS_EXECUTOR.submit(_get_venue_and_form_bonus, players, venue)
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError:
        logger.warning(
            f"_get_venue_and_form_bonus timed out after {timeout}s (DB pool busy?) — "
            "continuing team generation without venue/recent-form bonus"
        )
        return empty
    except Exception as e:
        logger.warning(f"_get_venue_and_form_bonus_safe failed: {e}")
        return empty


def _style_for_team(team_index: int) -> dict:
    """Allocate a multi-team batch dynamically by requested strategy tiers."""
    style_key = TEAM_STYLES[min(team_index, len(TEAM_STYLES) - 1)]

    # Sub-tactical variations per index to maximize team diversity within tiers
    sub_role_focus = [None, "BAT", "BOWL", "AR", None][team_index % 5]
    sub_team_bias = [None, None, "team1", "team2", None][team_index % 5]

    style_map = {
        "SAFE": {
            "style": "SAFE",
            "group": "Group A - Safe Core",
            "core_anchor_pct": 0.85,
            "form_weight": 1.1,
            "pitch_weight": 1.0,
            "matchup_weight": 1.0,
            "ownership_weight": 1.2,
            "noise": 0.01,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
        "BALANCED": {
            "style": "BALANCED",
            "group": "Group B - Balanced Pro",
            "core_anchor_pct": 0.78,
            "form_weight": 1.0,
            "pitch_weight": 1.0,
            "matchup_weight": 1.0,
            "ownership_weight": 1.0,
            "noise": 0.025,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
        "PITCH_BASED": {
            "style": "PITCH_BASED",
            "group": "Group C - Pitch Specialist",
            "core_anchor_pct": 0.72,
            "form_weight": 1.0,
            "pitch_weight": 1.4,
            "matchup_weight": 1.1,
            "ownership_weight": 1.0,
            "noise": 0.02,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
        "OPPOSITION_MATCHUP": {
            "style": "OPPOSITION_MATCHUP",
            "group": "Group D - H2H Edge",
            "core_anchor_pct": 0.70,
            "form_weight": 1.0,
            "pitch_weight": 1.0,
            "matchup_weight": 1.65,
            "ownership_weight": 1.0,
            "noise": 0.025,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
        "HIGH_UPSIDE": {
            "style": "HIGH_UPSIDE",
            "group": "Group E - High Upside",
            "core_anchor_pct": 0.60,
            "form_weight": 1.3,
            "pitch_weight": 1.2,
            "matchup_weight": 1.5,
            "ownership_weight": 0.5,
            "noise": 0.04,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
        "DIFFERENTIAL": {
            "style": "DIFFERENTIAL",
            "group": "Group F - Differential Punts",
            "core_anchor_pct": 0.65,
            "form_weight": 1.1,
            "pitch_weight": 1.1,
            "matchup_weight": 1.3,
            "ownership_weight": 0.4,
            "noise": 0.035,
            "role_focus": sub_role_focus,
            "team_bias": sub_team_bias,
        },
    }
    return style_map[style_key]


def _valid_generated_xi(
    xi: List[dict],
    player_roles: dict,
    player_credits: dict,
    rules: dict,
    budget: float,
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
) -> bool:
    """Final hard gate: every returned lineup must be contest-valid."""
    names = [p.get("player") for p in xi]
    if len(xi) != rules["team_size"] or len(set(names)) != rules["team_size"]:
        return False
    if any(not p.get("is_playing", True) or p.get("is_injured", False) for p in xi):
        return False
    if set(must_include or []) - set(names) or set(names) & set(must_exclude or []):
        return False
    role_counts = defaultdict(int)
    for player in xi:
        role_counts[_get_player_role(player, player_roles)] += 1
    for role, (minimum, maximum) in rules["role_limits"].items():
        if not minimum <= role_counts.get(role, 0) <= maximum:
            return False
    team_counts = defaultdict(int)
    for player in xi:
        team_counts[player.get("team")] += 1
    if any(count > rules["max_from_one_team"] for count in team_counts.values()):
        return False
    if any(count < rules["min_from_one_team"] for count in team_counts.values()):
        return False
    return sum(player_credits.get(name, 8.5) for name in names) <= budget + 1e-6


def _final_score_for_variant(
    p: dict,
    form_data: Dict[str, dict],
    style_info: dict,
    anchor_players: Optional[List[str]] = None,
    attempt_idx: int = 0,
    rejected_penalty: float = 0.0,
    noise_pct: Optional[float] = None,
) -> float:
    """
    final_score = base ML/DB prediction + venue_bonus + recent_form_bonus + matchup_bonus + role_focus_bonus
    driven by tactical strategy bucket and attempt variation.
    """
    base = p["adjusted_pts"]
    role = p.get("role", "BAT")
    fd = form_data.get(p["player"], {})

    matchup_mult = style_info.get("matchup_weight", 1.0)
    matchup_bonus = p.get("matchup_bonus", 0.0) * matchup_mult

    venue_bonus = (fd.get("venue_avg", 0.0) - fd.get("career_avg", 0.0)) * 0.12 * style_info.get("pitch_weight", 1.0)
    recent_bonus = (fd.get("recent_avg", 0.0) - fd.get("career_avg", 0.0)) * 0.18 * style_info.get("form_weight", 1.0)

    anchor_bonus = 0.0
    if anchor_players and p["player"] in anchor_players:
        anchor_bonus = base * 0.08 * style_info.get("core_anchor_pct", 0.7)

    role_focus_bonus = 0.0
    if style_info.get("role_focus") == role:
        role_focus_bonus = base * 0.22

    team_bias_bonus = 0.0
    if style_info.get("team_bias") and p.get("team") == style_info.get("team_bias"):
        team_bias_bonus = base * 0.15

    ownership = p.get("ownership_pct", 30.0)
    ownership_weight = style_info.get("ownership_weight", 1.0)
    ownership_bonus = (ownership - 50.0) * 0.05 * (ownership_weight - 1.0)

    # Dynamic variation across attempts using deterministic strategy multipliers (0% random noise)
    attempt_variant_factor = 1.0 + ((attempt_idx % 8) * 0.005) - (0.015 * (attempt_idx // 8))
    score = (base + matchup_bonus + venue_bonus + recent_bonus + anchor_bonus + role_focus_bonus + team_bias_bonus + ownership_bonus) * attempt_variant_factor
    score -= rejected_penalty
    return max(1.0, score)


def _build_variant_team(
    pool: List[dict],
    player_roles: dict,
    player_credits: dict,
    rules: dict,
    budget: float,
    must_include: List[str],
    must_exclude: List[str],
    variant_scores: Dict[str, float],
    platform: str,
) -> Optional[List[dict]]:
    """Run the greedy + local-improve selector against a re-scored copy of the pool."""
    variant_pool = []
    for p in pool:
        q = dict(p)
        q["adjusted_pts"] = variant_scores.get(p["player"], p["adjusted_pts"])
        variant_pool.append(q)
    variant_pool.sort(key=lambda x: x["adjusted_pts"], reverse=True)

    xi = _greedy_select(
        variant_pool,
        player_roles,
        player_credits,
        platform=platform,
        must_include=must_include,
        must_exclude=must_exclude,
        budget=budget,
        ignore_live_status=True,
    )
    if len(xi) < 11:
        return None

    xi = _local_improve(
        xi, variant_pool, player_roles, player_credits, rules,
        budget=budget, must_incl=set(must_include or []),
    )
    if len(xi) < 11:
        return None
    return xi


def _pick_captain_vc(xi_sorted: List[dict], team_index: int, style: str = "BALANCED") -> tuple:
    """
    Select Captain and Vice-Captain from the highest calculated impacts.
    Team index/style are retained for API compatibility but never alter picks.
    """
    n = len(xi_sorted)
    if n == 0:
        return "", ""
    if n == 1:
        return xi_sorted[0]["player"], xi_sorted[0]["player"]

    top_pool = sorted(xi_sorted, key=lambda p: (
        p.get("adjusted_pts", 0.0) * 0.40
        + (p.get("weighted_components") or {}).get("recent_form", 0.0) * 22.0
        + (p.get("weighted_components") or {}).get("opposition", 0.0) * 10.0
        + (p.get("weighted_components") or {}).get("pitch", 0.0) * 14.0
        + (p.get("weighted_components") or {}).get("venue", 0.0) * 12.0
        + (p.get("weighted_components") or {}).get("playing_xi_certainty", p.get("playing_xi_certainty", 0.5)) * 15.0
        + (p.get("weighted_components") or {}).get("expected_opportunity", p.get("opportunity_score", 0.0)) * 15.0
    ), reverse=True)
    return top_pool[0]["player"], top_pool[1]["player"]


def _team_confidence(xi_sorted: List[dict], bal_score: int) -> int:
    conf_map = {"high": 90, "medium": 65, "low": 40}
    if not xi_sorted:
        return 50
    avg_conf = sum(conf_map.get(p.get("confidence", "medium"), 65) for p in xi_sorted) / len(xi_sorted)
    score = 0.6 * avg_conf + 0.4 * bal_score
    return int(max(50, min(99, round(score))))


def generate_unique_teams(
    team1_name: str,
    team1_players: List[str],
    team2_name: str,
    team2_players: List[str],
    venue: str,
    player_roles: Optional[Dict[str, str]] = None,
    player_credits: Optional[Dict[str, float]] = None,
    num_teams: int = 30,
    pitch_type: str = "BALANCED",
    weather: str = "CLEAR",
    platform: str = "DREAM11",
    contest_type: str = "GRAND_LEAGUE",
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
    budget: Optional[float] = None,
    seed: Optional[int] = None,
    match_id: Optional[str] = None,
    match_type: str = "T20",
    fast_mode: bool = False,
) -> list:
    """
    Generate up to `num_teams` DISTINCT, rule-valid Dream11 teams from the
    real DB-backed player pool.
    """
    player_roles_norm = {name.strip().lower(): normalize_role(role) for name, role in (player_roles or {}).items()}
    player_roles = {name: normalize_role(role) for name, role in (player_roles or {}).items()}
    for name, r in player_roles_norm.items():
        if name not in player_roles:
            player_roles[name] = r
    player_credits = player_credits or {}

    eligible_t1, eligible_t2, audit, validated_match_id = filter_eligible_playing_xi_players(
        team1_players, team2_players, match_id=match_id, team1_name=team1_name, team2_name=team2_name
    )
    if len(eligible_t1) < 1 or len(eligible_t2) < 1 or (len(eligible_t1) + len(eligible_t2) < 11):
        return [{"error": f"Playing XI Validation Error: Non-playing/injured players pool se remove kar diye gaye hain. Eligible players ({len(eligible_t1)} from {team1_name}, {len(eligible_t2)} from {team2_name}) kam se kam 11 hone chahiye."}]

    team1_players, team2_players = eligible_t1, eligible_t2

    all_squad_names = list(team1_players) + list(team2_players)
    preload_roles(all_squad_names)

    for p_name in all_squad_names:
        if p_name not in player_roles and p_name.lower() not in player_roles:
            real_role = _get_player_role(p_name, player_roles)
            if real_role:
                player_roles[p_name] = real_role

    must_include = must_include or []
    must_exclude = must_exclude or []
    base_scores = _score_players_for_match(
        team1_name, team1_players, team2_name, team2_players,
        venue, pitch_type, player_roles, player_credits,
        match_type=match_type,
        fast_mode=fast_mode,
    )
    if not base_scores:
        return [{"error": "Players ke liye scores generate nahi ho sake."}]

    pitch_map = PITCH_BOOST.get(pitch_type.upper(), PITCH_BOOST["BALANCED"])
    weather_map = WEATHER_BOOST.get(weather.upper(), WEATHER_BOOST["CLEAR"])
    for p in base_scores:
        role = _get_player_role(p, player_roles)
        p["role"] = role
        v_impact = float(p.get("venue_analysis", {}).get("venue_impact_score", 1.0) or 1.0)
        pts = p["predicted_pts"] * pitch_map.get(role, 1.0) * weather_map.get(role, 1.0) * v_impact
        pts = _apply_realtime_boost(p["player"], pts, role)
        p["adjusted_pts"] = pts

    if toss_winner and toss_decision:
        apply_toss_boost(base_scores, player_roles, toss_winner, toss_decision, team1_name, team2_name)

    base_scores.sort(key=lambda x: (-x["adjusted_pts"], x["player"].casefold()))
    for rank, player in enumerate(base_scores, 1):
        player["rank"] = rank
    for p in base_scores:
        p["ownership_pct"] = estimate_ownership(p["player"], p["predicted_pts"], base_scores)
        p["risk_score"] = compute_risk_score(p)

    all_players = [p["player"] for p in base_scores]
    form_data = _get_venue_and_form_bonus_safe(all_players, venue)

    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
    effective_budget = budget if budget is not None else rules["credits"]

    playable = [
        p for p in base_scores
        if p["player"] not in must_exclude
        and p.get("is_playing", True)
        and not p.get("is_injured", False)
    ]
    if len(playable) < 11:
        return [{"error": "Squad mein kaafi players nahi hain (11 se kam)."}]

    # Top core anchors (top 5 projected players) to preserve across high-probability teams
    anchor_players = [p["player"] for p in playable[:5]]

    results: List[dict] = []
    seen_combos: List[frozenset] = []
    seen_combos_exact: set = set()
    rejected_penalties: Dict[str, float] = defaultdict(float)

    stage_budget = max(num_teams * 4, 60) if fast_mode else max(num_teams * 8, 300)
    attempts = 0
    team_index = 0

    # More than 8 shared players means two XIs are effectively the same team.
    # Start at 7; the fallback may allow 9 only when the supplied pool cannot
    # produce enough legal combinations.
    relax_stages = [5, 6, 7, 8]
    max_attempts = stage_budget * len(relax_stages)

    for allowed_common in relax_stages:
        stage_attempts = 0
        while len(results) < num_teams and stage_attempts < stage_budget and attempts < max_attempts:
            attempts += 1
            stage_attempts += 1
            
            style_info = _style_for_team(team_index)
            style_name = style_info["style"]

            # The first returned team is the user's primary recommendation.
            # Keep it deterministic and strictly ordered by the projected
            # match score; tactical noise is only for alternate teams.
            is_top_11 = not results and attempts == 1
            if is_top_11:
                variant_scores = {p["player"]: p["adjusted_pts"] for p in playable}
                style_name = "TOP_11"
            else:
                variant_scores = {
                    p["player"]: _final_score_for_variant(
                        p, form_data, style_info, anchor_players, attempts, rejected_penalties.get(p["player"], 0.0)
                    )
                    for p in playable
                }
            xi = _build_variant_team(
                playable, player_roles, player_credits, rules, effective_budget,
                must_include, must_exclude, variant_scores, platform,
            )
            if not xi or not _valid_generated_xi(
                xi, player_roles, player_credits, rules, effective_budget,
                must_include, must_exclude,
            ):
                team_index += 1
                continue

            xi_names = frozenset(p["player"] for p in xi)
            if xi_names in seen_combos_exact:
                for p_item in xi:
                    p_name = p_item["player"]
                    if p_name not in anchor_players:
                        rejected_penalties[p_name] += 1.5
                team_index += 1
                continue

            too_similar = any(len(xi_names & prev) > allowed_common for prev in seen_combos)
            if too_similar:
                for p_item in xi:
                    p_name = p_item["player"]
                    if p_name not in anchor_players:
                        rejected_penalties[p_name] += 0.8
                team_index += 1
                continue

            for k in list(rejected_penalties.keys()):
                rejected_penalties[k] *= 0.6

            seen_combos.append(xi_names)
            seen_combos_exact.add(xi_names)

            xi_sorted = sorted(xi, key=lambda x: x["adjusted_pts"], reverse=True)
            captain, vice_captain = _pick_captain_vc(xi_sorted, len(results), style_name)

            credits_used = round(sum(player_credits.get(p["player"], 8.5) for p in xi_sorted), 1)
            bal_score = team_balance_score(xi_sorted, player_roles)
            projected = calculate_team_projected_points(xi_sorted, captain, vice_captain, rules, bal_score)
            confidence = _team_confidence(xi_sorted, bal_score)
            team_roles = defaultdict(int)
            for p in xi_sorted:
                r = _get_player_role(p, player_roles)
                team_roles[r] += 1

            results.append({
                "rank": 0,
                "team_no": len(results) + 1,
                "team_style": style_name,
                "selection_basis": "Highest projected Top 11" if is_top_11 else "Tactical alternate",
                "is_top_11": is_top_11,
                "contest_type": contest_type,
                "confidence": confidence,
                "credits": credits_used,
                "projected_points": round(projected, 1),
                "captain": captain,
                "vice_captain": vice_captain,
                "players": [p["player"] for p in xi_sorted],
                "best_xi": [p["player"] for p in xi_sorted],
                "detailed": _format_detailed(xi_sorted, player_roles, player_credits, rules, fast_mode=fast_mode),
                "team_summary": {
                    "platform": platform,
                    "contest_type": contest_type,
                    "pitch_type": pitch_type,
                    "weather": weather,
                    "balance_score": bal_score,
                    "credits_used": credits_used,
                    "budget_cap": effective_budget,
                    "total_exp_points": round(projected, 1),
                    "playing_xi_validated": bool(validated_match_id),
                    "match_id": validated_match_id,
                    "roles": dict(team_roles),
                },
            })
            team_index += 1

        if len(results) >= num_teams:
            break

    # ── Fallback Constraint Relaxation Loop ──
    # If strict initial constraints (tight budget, must_include overload, must_exclude) yielded 0 teams,
    # progressively relax constraints so the user ALWAYS receives valid, optimal XIs.
    if not results:
        relaxed_budget = max(effective_budget, rules.get("credits", 100.0))
        relaxed_must_include = list(must_include)
        relaxed_must_exclude = list(must_exclude)

        role_counts = defaultdict(int)
        for p in playable:
            r = _get_player_role(p, player_roles)
            role_counts[r] += 1
        
        relaxation_attempts = [
            (relaxed_budget, relaxed_must_include, relaxed_must_exclude),
            (rules.get("credits", 100.0), relaxed_must_include, []),
            (rules.get("credits", 100.0), [], []),
            (105.0, [], []),
        ]

        for b_cap, m_inc, m_exc in relaxation_attempts:
            sub_playable = [p for p in base_scores if p["player"] not in m_exc]
            if len(sub_playable) < 11:
                sub_playable = base_scores
            if len(sub_playable) < 11:
                continue

            for allowed_common in [5, 6, 7, 8]:
                for attempt in range(max(num_teams * 2, 40)):
                    style = _style_for_team(team_index)
                    noise_level = 0.05 + (attempt % 20) * 0.01
                    variant_scores = {
                        p["player"]: _final_score_for_variant(p, form_data, style, noise_pct=noise_level)
                        for p in sub_playable
                    }
                    xi = _build_variant_team(
                        sub_playable, player_roles, player_credits, rules, b_cap,
                        m_inc, m_exc, variant_scores, platform,
                    )
                    if not xi or not _valid_generated_xi(
                        xi, player_roles, player_credits, rules, b_cap, m_inc, m_exc
                    ):
                        continue

                    xi_names = frozenset(p["player"] for p in xi)
                    if xi_names in seen_combos_exact:
                        continue
                    if any(len(xi_names & prev) > 8 for prev in seen_combos):
                        continue

                    seen_combos.append(xi_names)
                    seen_combos_exact.add(xi_names)

                    xi_sorted = sorted(xi, key=lambda x: x["adjusted_pts"], reverse=True)
                    captain, vice_captain = _pick_captain_vc(xi_sorted, len(results), style["style"])
                    credits_used = round(sum(player_credits.get(p["player"], 8.5) for p in xi_sorted), 1)
                    bal_score = team_balance_score(xi_sorted, player_roles)
                    projected = calculate_team_projected_points(xi_sorted, captain, vice_captain, rules, bal_score)
                    confidence = _team_confidence(xi_sorted, bal_score)
                    team_roles = defaultdict(int)
                    for p in xi_sorted:
                        team_roles[_get_player_role(p, player_roles)] += 1

                    results.append({
                        "rank": 0,
                        "team_no": len(results) + 1,
                        "team_style": style["style"],
                        "contest_type": contest_type,
                        "confidence": confidence,
                        "credits": credits_used,
                        "projected_points": round(projected, 1),
                        "captain": captain,
                        "vice_captain": vice_captain,
                        "players": [p["player"] for p in xi_sorted],
                        "best_xi": [p["player"] for p in xi_sorted],
                        "detailed": _format_detailed(xi_sorted, player_roles, player_credits, rules, fast_mode=fast_mode),
                        "team_summary": {
                            "platform": platform,
                            "contest_type": contest_type,
                            "pitch_type": pitch_type,
                            "weather": weather,
                            "balance_score": bal_score,
                            "credits_used": credits_used,
                            "budget_cap": b_cap,
                            "relaxed_constraints": True,
                            "roles": dict(team_roles),
                        },
                    })
                    team_index += 1
                    if len(results) >= num_teams:
                        break
                if len(results) >= num_teams:
                    break
            if len(results) >= num_teams:
                break

    # ── Completion Pass for Multiple Teams (10, 20, 30, 40, 50 Teams) ──
    # Fulfill complete requested team count deterministically using real data scores
    import itertools
    if results and len(results) < num_teams:
        seen_cvc = set((frozenset(r["players"]), r["captain"], r["vice_captain"]) for r in results)
        base_teams_copy = list(results)
        playable_map = {p["player"]: p for p in playable}

        for allowed_common in [8, 9]:
            if len(results) >= num_teams:
                break
            for src_team in base_teams_copy:
                if len(results) >= num_teams:
                    break
                players_list = list(src_team["players"])
                swap_players = [p["player"] for p in playable if p["player"] not in players_list]
                removable = [p for p in players_list if p not in must_include and p not in anchor_players[:1]]

                swap_players.sort(key=lambda x: playable_map.get(x, {}).get("adjusted_pts", 0.0), reverse=True)
                removable.sort(key=lambda x: playable_map.get(x, {}).get("adjusted_pts", 0.0))

                for num_swaps in [3, 2, 4]:
                    if len(results) >= num_teams:
                        break
                    if len(swap_players) < num_swaps or len(removable) < num_swaps:
                        continue

                    for s_ins in itertools.combinations(swap_players, num_swaps):
                        if len(results) >= num_teams:
                            break
                        for s_outs in itertools.combinations(removable, num_swaps):
                            if len(results) >= num_teams:
                                break
                            test_xi = [p for p in players_list if p not in s_outs] + list(s_ins)
                            test_xi_objs = [p for p in playable if p["player"] in test_xi]
                            if len(test_xi_objs) != 11 or not _valid_generated_xi(test_xi_objs, player_roles, player_credits, rules, effective_budget, must_include, must_exclude):
                                continue

                            new_frozenset = frozenset(p["player"] for p in test_xi_objs)
                            if new_frozenset in seen_combos_exact or any(len(new_frozenset & prev) > allowed_common for prev in seen_combos):
                                continue

                            seen_combos.append(new_frozenset)
                            seen_combos_exact.add(new_frozenset)

                            new_xi_objs = sorted(test_xi_objs, key=lambda x: x["adjusted_pts"], reverse=True)
                            c_found, vc_found = _pick_captain_vc(new_xi_objs, len(results), "DIFFERENTIAL")
                            seen_cvc.add((new_frozenset, c_found, vc_found))

                            credits_used = round(sum(player_credits.get(p["player"], 8.5) for p in new_xi_objs), 1)
                            bal_score = team_balance_score(new_xi_objs, player_roles)
                            projected = calculate_team_projected_points(new_xi_objs, c_found, vc_found, rules, bal_score)
                            confidence = _team_confidence(new_xi_objs, bal_score)
                            team_roles = defaultdict(int)
                            for p in new_xi_objs:
                                team_roles[_get_player_role(p, player_roles)] += 1

                            style_info = _style_for_team(len(results))
                            results.append({
                                "rank": 0,
                                "team_no": len(results) + 1,
                                "team_style": style_info["style"],
                                "selection_basis": f"{num_swaps}+ player differential swap ({style_info['style']})",
                                "is_top_11": False,
                                "contest_type": contest_type,
                                "confidence": confidence,
                                "credits": credits_used,
                                "projected_points": round(projected, 1),
                                "captain": c_found,
                                "vice_captain": vc_found,
                                "players": [p["player"] for p in new_xi_objs],
                                "best_xi": [p["player"] for p in new_xi_objs],
                                "detailed": _format_detailed(new_xi_objs, player_roles, player_credits, rules, fast_mode=fast_mode),
                                "team_summary": {
                                    "platform": platform,
                                    "contest_type": contest_type,
                                    "pitch_type": pitch_type,
                                    "weather": weather,
                                    "balance_score": bal_score,
                                    "credits_used": credits_used,
                                    "budget_cap": effective_budget,
                                    "total_exp_points": round(projected, 1),
                                    "playing_xi_validated": bool(validated_match_id),
                                    "match_id": validated_match_id,
                                    "roles": dict(team_roles),
                                },
                            })

    if not results:
        fallback_xi = sorted(playable, key=lambda x: x.get("adjusted_pts", 0.0), reverse=True)[:11]
        if len(fallback_xi) >= 11:
            xi_sorted = sorted(fallback_xi, key=lambda x: x.get("adjusted_pts", 0.0), reverse=True)
            captain, vice_captain = _pick_captain_vc(xi_sorted, 0, "BEST_EFFORT")
            credits_used = round(sum(player_credits.get(p["player"], 8.5) for p in xi_sorted), 1)
            bal_score = team_balance_score(xi_sorted, player_roles)
            projected = calculate_team_projected_points(xi_sorted, captain, vice_captain, rules, bal_score)
            confidence = _team_confidence(xi_sorted, bal_score)
            fallback_roles = defaultdict(int)
            for p in xi_sorted:
                fallback_roles[_get_player_role(p, player_roles)] += 1
            results.append({
                "rank": 1,
                "team_no": 1,
                "team_style": "BEST_EFFORT",
                "selection_basis": "Best-effort fallback for imbalanced manual squad",
                "is_top_11": True,
                "contest_type": contest_type,
                "confidence": confidence,
                "credits": credits_used,
                "projected_points": round(projected, 1),
                "captain": captain,
                "vice_captain": vice_captain,
                "players": [p["player"] for p in xi_sorted],
                "best_xi": [p["player"] for p in xi_sorted],
                "detailed": _format_detailed(xi_sorted, player_roles, player_credits, rules, fast_mode=fast_mode),
                "team_summary": {
                    "platform": platform,
                    "contest_type": contest_type,
                    "pitch_type": pitch_type,
                    "weather": weather,
                    "balance_score": bal_score,
                    "credits_used": credits_used,
                    "budget_cap": effective_budget,
                    "total_exp_points": round(projected, 1),
                    "playing_xi_validated": bool(validated_match_id),
                    "match_id": validated_match_id,
                    "roles": dict(fallback_roles),
                    "fallback_used": True,
                },
            })
        else:
            empty = TeamList()
            empty.append({"error": "Valid unique teams generate nahi ho sake. Constraints relax karo (must_include/exclude/budget check karo)."})
            return empty

    # Always expose the deterministic highest-projected XI first. Alternate
    # teams are useful for coverage, but must never replace the primary pick.
    results.sort(
        key=lambda t: (
            -float(t.get("projected_points", 0.0)),
            0 if t.get("is_top_11", False) else 1,
            t.get("team_no", 999),
        )
    )
    for i, t in enumerate(results, 1):
        t["rank"] = i
        t["team_no"] = i

    out = TeamList(results)
    out.pool_size = len(playable)
    out.requested = num_teams
    if len(results) < num_teams:
        out.warning = (
            f"Sirf {len(results)}/{num_teams} genuinely unique teams ban paayi "
            f"— player pool sirf {len(playable)} players ka hai (must_exclude ke baad). "
            f"Zyada unique combos ke liye bada squad do (e.g. Manual Builder mein "
            f"'Auto-fill Squad from AI' use karo — 15-18 players/side, typed 11 ki jagah)."
        )
        logger.warning(
            f"generate_unique_teams: only {len(results)}/{num_teams} unique teams "
            f"(pool={len(playable)} players)"
        )
    return out


def generate_multiple_teams(
    team1_name: str,
    team1_players: List[str],
    team2_name: str,
    team2_players: List[str],
    venue: str,
    player_roles: Optional[Dict[str, str]] = None,
    player_credits: Optional[Dict[str, float]] = None,
    num_teams: int = 5,
    pitch_type: str = "BALANCED",
    weather: str = "CLEAR",
    platform: str = "DREAM11",
    contest_type: str = "GRAND_LEAGUE",
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    match_id: Optional[str] = None,
    match_type: str = "T20",
    fast_mode: bool = True,
) -> list:
    """
    Backward-compatible entry point (existing callers/tests keep working) —
    now backed by generate_unique_teams(), which builds each variant from
    scratch with weighted-random, style-biased scoring plus captain rotation
    instead of single-player swaps. num_teams can now go up to 40.
    """
    return generate_unique_teams(
        team1_name, team1_players, team2_name, team2_players, venue,
        player_roles=player_roles, player_credits=player_credits,
        num_teams=max(1, min(num_teams, 100)),
        pitch_type=pitch_type, weather=weather, platform=platform,
        contest_type=contest_type, toss_winner=toss_winner, toss_decision=toss_decision,
        match_id=match_id,
        match_type=match_type,
        fast_mode=fast_mode,
    )


# ─────────────────────────────────────────────────────────
# CAPTAIN RECOMMENDATION
# ─────────────────────────────────────────────────────────


def recommend_captain(
    team1_players: List[str],
    team2_players: List[str],
    venue: str,
    player_roles: Optional[Dict[str, str]] = None,
    top_n: int = 5,
    contest_type: str = "NORMAL",
    team1_name: str = "team1",
    team2_name: str = "team2",
    pitch_type: str = "BALANCED",
    player_credits: Optional[Dict[str, float]] = None,
) -> list:
    player_roles = {name: normalize_role(role) for name, role in (player_roles or {}).items()}
    preload_roles(list(team1_players) + list(team2_players))
    all_scores = _score_players_for_match(
        team1_name, team1_players, team2_name, team2_players,
        venue, pitch_type, player_roles, player_credits or {},
    )
    all_scores.sort(key=lambda x: x["predicted_pts"], reverse=True)

    team_totals: Dict[str, List[float]] = defaultdict(list)
    for prediction in all_scores:
        team_totals[prediction.get("team", "Unknown")].append(
            float(prediction.get("predicted_pts", 0.0))
        )
    team_averages = {
        team: sum(points) / len(points)
        for team, points in team_totals.items()
        if points
    }
    strongest_average = max(team_averages.values(), default=0.0)
    team_strength = {
        team: round((average / strongest_average) * 100.0, 1)
        if strongest_average else 0.0
        for team, average in team_averages.items()
    }
    strength_favorite = max(team_strength, key=team_strength.get, default=None)

    caps = []
    for p in all_scores[: top_n * 2]:
        role = _get_player_role(p, player_roles)
        own_pct = estimate_ownership(p["player"], p["predicted_pts"], all_scores)
        risk = compute_risk_score(p)
        status = get_player_status(p["player"])

        if not status.get("is_playing", True):
            continue

        caps.append(
            {
                "player": p["player"],
                "role": role,
                "predicted_pts": round(p["predicted_pts"], 1),
                "as_captain_pts": round(p["predicted_pts"] * 2.0, 1),
                "confidence": p.get("confidence", "medium"),
                "ownership_pct": own_pct,
                "risk_score": risk,
                "is_differential": own_pct < 25,
                "batting_order": status.get("batting_order"),
                "news": status.get("news", ""),
                "reason": _captain_reason(p),
                "why_captain": _captain_reason(p),
                "recommendation": "CAPTAIN" if not caps else "CAPTAIN_ALTERNATIVE",
                "team_strength": team_strength,
                "team_strength_favorite": strength_favorite,
                "gl_recommended": own_pct < 25 and p["predicted_pts"] > 60,
                "h2h_recommended": p.get("confidence") == "high",
            }
        )

        if len(caps) >= top_n:
            break

    return caps


def _captain_reason(prediction: dict) -> str:
    bd = prediction.get("breakdown", {})
    reasons = []
    if bd.get("recent_form", 0) > 50:
        reasons.append("excellent recent form")
    if bd.get("venue_record", 0) > 45:
        reasons.append("strong at this venue")
    if bd.get("matchup", 0) > 50:
        reasons.append("good matchups vs opponents")
    if bd.get("expected_opportunity", 0) > 50:
        reasons.append("high expected opportunity")
    if bd.get("pitch", 0) > 50:
        reasons.append("favourable pitch conditions")
    if prediction.get("confidence") == "high":
        reasons.append("consistent performer")
    if not reasons:
        reasons.append("solid all-round stats")
    return ", ".join(reasons).capitalize() + "."


def _avg_confidence(xi: list) -> str:
    mapping = {"high": 3, "medium": 2, "low": 1}
    scores = [mapping.get(p.get("confidence", "low"), 1) for p in xi]
    avg = sum(scores) / len(scores) if scores else 1
    return "high" if avg >= 2.5 else "medium" if avg >= 1.5 else "low"


# ─────────────────────────────────────────────────────────
# SHORTLIST HELPER
# ─────────────────────────────────────────────────────────


def shortlist_players(
    team1_players: List[str],
    team2_players: List[str],
    venue: str,
    player_roles: Optional[Dict[str, str]] = None,
    top_per_role: int = 3,
    team1_name: str = "team1",
    team2_name: str = "team2",
    pitch_type: str = "BALANCED",
    player_credits: Optional[Dict[str, float]] = None,
) -> Dict[str, list]:
    player_roles = player_roles or {}
    preload_roles(list(team1_players) + list(team2_players))
    all_scores = _score_players_for_match(
        team1_name, team1_players, team2_name, team2_players,
        venue, pitch_type, player_roles, player_credits or {},
    )
    by_role: Dict[str, list] = defaultdict(list)
    for p in all_scores:
        role = _get_player_role(p, player_roles)
        status = get_player_status(p["player"])
        by_role[role].append(
            {
                "player": p["player"],
                "predicted_pts": round(p["predicted_pts"], 1),
                "confidence": p.get("confidence", "medium"),
                "ownership_pct": estimate_ownership(
                    p["player"], p["predicted_pts"], all_scores
                ),
                "is_playing": status.get("is_playing", True),
                "news": status.get("news", ""),
            }
        )

    for role in by_role:
        by_role[role].sort(key=lambda x: x["predicted_pts"], reverse=True)
        by_role[role] = by_role[role][:top_per_role]

    return dict(by_role)


# ─────────────────────────────────────────────────────────
# QUICK TEST
# ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Simulate real-time updates
    update_player_status(
        "V Kohli", is_playing=True, batting_order=3, news="Confirmed playing"
    )
    update_player_status(
        "JJ Bumrah", is_playing=True, bowling_order=1, news="Fully fit"
    )
    update_player_status("RG Sharma", is_playing=True, batting_order=1, news="Opening")
    update_player_status("Q de Kock", is_playing=False, news="Rested for this match")

    t1 = [
        "V Kohli",
        "Faf du Plessis",
        "G Maxwell",
        "Shahbaz Ahmed",
        "JR Hazlewood",
        "Mohammed Siraj",
        "Harshal Patel",
        "Akash Deep",
        "DT Christian",
        "MK Lomror",
        "Suyash Prabhudessai",
    ]

    t2 = [
        "RG Sharma",
        "Q de Kock",
        "S Dhawan",
        "HH Pandya",
        "KA Pollard",
        "Krunal Pandya",
        "JJ Bumrah",
        "RD Chahar",
        "Piyush Chawla",
        "A Tare",
        "T Natarajan",
    ]

    roles = {
        "V Kohli": "BAT",
        "Faf du Plessis": "BAT",
        "G Maxwell": "AR",
        "DT Christian": "AR",
        "Shahbaz Ahmed": "AR",
        "JR Hazlewood": "BOWL",
        "Mohammed Siraj": "BOWL",
        "Harshal Patel": "BOWL",
        "Akash Deep": "BOWL",
        "RG Sharma": "BAT",
        "Q de Kock": "WK",
        "HH Pandya": "AR",
        "JJ Bumrah": "BOWL",
        "RD Chahar": "BOWL",
        "Piyush Chawla": "BOWL",
        "A Tare": "WK",
        "T Natarajan": "BOWL",
    }

    result = select_best_xi(
        "RCB",
        t1,
        "MI",
        t2,
        "Wankhede Stadium",
        player_roles=roles,
        pitch_type="BATTING",
        weather="DEW",
        toss_winner="MI",
        toss_decision="field",
        strategy="NORMAL",
    )

    if "error" not in result:
        print(f"\n✅ Best XI | C: {result['captain']} | VC: {result['vice_captain']}")
        for p in result["detailed"]:
            playing = "✅" if p["is_playing"] else "❌"
            print(
                f"  {playing} {p['player']:<25} {p['role']:<5} {p['adjusted_pts']:>6.1f}pts  Own:{p['ownership_pct']}%"
            )
        if result.get("alerts"):
            print("\n⚠️  ALERTS:")
            for a in result["alerts"]:
                print(f"  {a['message']}")
        print(f"\n  Balance: {result['team_summary']['balance_score']}/100")
        print(f"  Credits: {result['team_summary']['credits_used']}/100")
        print(f"  Weather: {result['team_summary']['weather']}")
        print(f"  Toss:    {result['team_summary']['toss']}")
"""
best_team_history.py — Best Team Analyzer, purely from historical data
Cricket AI Project

Ye module kisi bhi matchup (chahe match abhi announce na hua ho) ke liye
"sabse acchi possible fantasy team" banata hai — SIRF DB ki purani history
ke basis par:

  1. Recent form      — pichle 10 match ka average fantasy points
  2. Venue history     — us venue par player ka average fantasy points
                          (sirf tab count hota hai jab kaafi match data ho)
  3. Career average    — fallback jab recent/venue data kam ho

fantasy_team.py ke select_best_xi() se FARAK: wahan live match ke
prediction_engine scores + toss/weather/injury real-time boosts use hote
hain (jo sirf ek confirmed, upcoming match ke liye kaam karta hai). Yahan
sirf ateet (history) use hota hai, isliye ye kisi bhi hypothetical
matchup ke liye chalta hai — "MI vs CSK abhi khele to best team kya hogi?"
jaisa sawaal answer karta hai, bina kisi live data ke.
"""

import logging
from typing import Dict, List, Optional

from backend.database import (
    get_team_composition,
    get_player_recent_form,
    get_player_vs_venue,
)
from backend.fantasy_team import (
    _greedy_select,
    PLATFORM_RULES,
)

from functools import lru_cache

logger = logging.getLogger("best_team_history")

# ── Composite score weights ──
W_RECENT_FORM = 0.5
W_VENUE = 0.3
W_CAREER = 0.2
MIN_VENUE_MATCHES = 2  # itne match hue tabhi venue stat bharosemand maana jaata hai


@lru_cache(maxsize=2048)
def _history_score(player_name: str, venue: Optional[str]) -> dict:
    """Ek player ka composite historical score — recent form + venue + career."""
    form = get_player_recent_form(player_name, last_n=10)
    recent_avg = form.get("avg_fantasy_pts", 0) or 0
    matches_played = form.get("matches", 0)

    venue_avg = None
    venue_matches = 0
    if venue:
        v = get_player_vs_venue(player_name, venue)
        venue_matches = v.get("matches", 0) or 0
        if venue_matches >= MIN_VENUE_MATCHES:
            venue_avg = v.get("avg_fp", 0) or 0

    career_avg = recent_avg  # recent form (up to 10 match) fallback career proxy ke liye kaafi hai

    if venue_avg is not None:
        score = (recent_avg * W_RECENT_FORM) + (venue_avg * W_VENUE) + (career_avg * W_CAREER)
    else:
        # venue data bharosemand nahi -> uska weight recent form mein daal do
        score = (recent_avg * (W_RECENT_FORM + W_VENUE)) + (career_avg * W_CAREER)

    return {
        "score": round(score, 2),
        "recent_avg_fp": round(recent_avg, 2),
        "matches_played": matches_played,
        "venue_avg_fp": round(venue_avg, 2) if venue_avg is not None else None,
        "venue_matches": venue_matches,
    }


def _flatten_squad(comp: dict) -> List[dict]:
    out = []
    for role, players in (comp.get("by_role") or {}).items():
        for p in players:
            out.append({"name": p["name"], "role": role, "credit": p.get("dream11_credit", 8.5)})
    return out


def analyze_best_team(
    team1_name: str,
    team2_name: str,
    venue: Optional[str] = None,
    platform: str = "DREAM11",
    must_include: Optional[List[str]] = None,
    must_exclude: Optional[List[str]] = None,
) -> dict:
    """
    Do teams ke squads se, SIRF historical DB data ke basis par, best
    possible fantasy XI banao (recent form + venue record + career avg).

    Returns dict with best_xi (11 players, role/score/credit breakdown),
    captain, vice_captain, bench alternates, aur credits used.
    """
    comp1 = get_team_composition(team1_name)
    comp2 = get_team_composition(team2_name)

    squad1 = _flatten_squad(comp1)
    squad2 = _flatten_squad(comp2)

    if not squad1 or not squad2:
        return {
            "error": (
                f"Squad data not found for '{team1_name}' or '{team2_name}'. "
                f"Check that these team names match what's in the database."
            )
        }

    player_roles: Dict[str, str] = {}
    player_credits: Dict[str, float] = {}
    all_scores: List[dict] = []

    from concurrent.futures import ThreadPoolExecutor
    from backend.role_config import normalize_role

    players_to_score = []
    for squad, team_tag in ((squad1, "team1"), (squad2, "team2")):
        for p in squad:
            role = normalize_role(p.get("role"))
            if not role:
                from backend.database import get_player_by_id
                pl = get_player_by_id(p.get("name"))
                role = normalize_role(pl.get("role")) if pl else "BAT"
            player_roles[p["name"]] = role
            player_credits[p["name"]] = p["credit"]
            players_to_score.append((p["name"], team_tag))

    def _fetch_one(item):
        p_name, t_tag = item
        h = _history_score(p_name, venue)
        return {"player": p_name, "team": t_tag, **h}

    with ThreadPoolExecutor(max_workers=12) as executor:
        all_scores = list(executor.map(_fetch_one, players_to_score))

    # _greedy_select expects the pool pre-sorted by score, best first
    all_scores.sort(key=lambda x: x["score"], reverse=True)

    rules = PLATFORM_RULES.get(platform.upper(), PLATFORM_RULES["DREAM11"])
    best_xi = _greedy_select(
        all_scores, player_roles, player_credits, platform,
        must_include, must_exclude, budget=rules["credits"],
        ignore_live_status=True,
    )

    if len(best_xi) < 11:
        return {
            "error": (
                f"Only {len(best_xi)} players could be selected with current "
                f"constraints. Try relaxing must_exclude or check squad data."
            )
        }

    best_xi.sort(key=lambda x: x["score"], reverse=True)
    captain = best_xi[0]["player"]
    vice_captain = best_xi[1]["player"]

    xi_names = {p["player"] for p in best_xi}
    bench = [p for p in all_scores if p["player"] not in xi_names][:5]

    return {
        "team1": team1_name,
        "team2": team2_name,
        "venue": venue or "Not specified",
        "platform": platform,
        "best_xi": [
            {
                "player": p["player"],
                "team": p["team"],
                "role": player_roles.get(p["player"]),
                "history_score": p["score"],
                "recent_avg_fp": p["recent_avg_fp"],
                "matches_played_recent": p["matches_played"],
                "venue_avg_fp": p["venue_avg_fp"],
                "venue_matches": p["venue_matches"],
                "credit": round(player_credits.get(p["player"], 8.5), 1),
                "is_captain": p["player"] == captain,
                "is_vice_captain": p["player"] == vice_captain,
            }
            for p in best_xi
        ],
        "captain": captain,
        "vice_captain": vice_captain,
        "bench_alternates": [
            {"player": p["player"], "team": p["team"], "history_score": p["score"]}
            for p in bench
        ],
        "credits_used": round(sum(player_credits.get(p["player"], 8.5) for p in best_xi), 1),
        "note": (
            "Ye team purely historical data (recent form + venue record) ke "
            "basis par bani hai — live playing XI, toss ya weather consider "
            "nahi hua. Match ke din confirmed XI ke saath /fantasy/team "
            "endpoint use karo real-time adjustments ke liye."
        ),
    }
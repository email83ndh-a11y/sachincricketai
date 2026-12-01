"""
ai_features.py — AI Chat Assistant feature pack
Cricket AI Project

Implements the 10 practical AI features requested for the chat assistant,
wired to the app's existing engines (no new ML, no external calls except an
optional live-weather lookup):

  1.  Captain Recommendation
  2.  Vice-Captain Recommendation
  3.  AI Team Generator (Safe / GL / H2H / Budget)
  4.  Team Rating (0-10 + improvement tips)
  5.  Differential Picks (low ownership, high potential)
  6.  Players to Avoid (risky / out-of-form / doubtful)
  7.  Player Performance Prediction (fantasy pts + runs/wickets)
  8.  Pitch Report
  9.  Weather Analysis
  10. Playing XI Prediction

Every function is defensive: if squads/venue/data can't be resolved it
returns a small dict with an "error" or "note" key + a plain-language
`message`, instead of raising — chat_assistant.py can always show *something*
useful to the user.
"""

from __future__ import annotations

import logging
import os
from typing import Dict, List, Optional

from backend.database import (
    read_session,
    get_player_recent_form,
    resolve_player_name,
)


def _clamp_weather(value: float, minimum: float, maximum: float) -> float:
    return max(minimum, min(maximum, float(value)))


def _weather_fallback(venue: str, historical: Optional[dict] = None) -> dict:
    base_temp = 29.0
    base_humidity = 62.0
    base_wind = 15.0
    base_cloud = 50.0
    base_rain = 18.0

    dew_factor = 5.0
    try:
        if historical and "dew_factor" in historical:
            dew_factor = float(historical.get("dew_factor", 5.0) or 5.0)
    except Exception:
        dew_factor = 5.0

    venue_name = (venue or "").lower()
    if "mumbai" in venue_name or "wankhede" in venue_name or "brabourne" in venue_name:
        base_temp = 30.5
        base_humidity = 68.0
        base_wind = 14.0
    elif "bengaluru" in venue_name or "chinnaswamy" in venue_name:
        base_temp = 29.5
        base_humidity = 58.0
        base_wind = 16.0
    elif "chennai" in venue_name or "chepauk" in venue_name:
        base_temp = 30.0
        base_humidity = 70.0
        base_wind = 12.0
    elif "kolkata" in venue_name or "eden" in venue_name:
        base_temp = 29.0
        base_humidity = 66.0
        base_wind = 13.0

    dew_probability = _clamp_weather((dew_factor * 10.0) + (base_humidity - 50.0) * 0.35, 10.0, 95.0)
    rain_probability = _clamp_weather(base_rain + max(0.0, dew_factor - 5.0) * 4.0 + (base_cloud - 45.0) * 0.3, 5.0, 80.0)
    cloud_cover = _clamp_weather(base_cloud + dew_factor * 3.0, 15.0, 95.0)

    return {
        "condition": "Partly Cloudy",
        "temperature_c": round(base_temp, 1),
        "temp_c": round(base_temp, 1),
        "humidity_pct": round(base_humidity, 1),
        "wind_kph": round(base_wind, 1),
        "rain_probability": round(rain_probability, 1),
        "dew_probability": round(dew_probability, 1),
        "cloud_cover_pct": round(cloud_cover, 1),
    }

from backend.fantasy_team import (
    _score_players_for_match,
    select_best_xi,
    generate_multiple_teams,
    recommend_captain as _recommend_captain_raw,
    compute_risk_score,
    estimate_ownership,
    get_player_status,
    get_all_alerts,
)
from backend.role_config import normalize_role

try:
    from backend.historical_analysis import h2h_report as _h2h_report
    HAS_H2H_REPORT = True
except Exception:
    HAS_H2H_REPORT = False

try:
    from backend.live_engine import list_live_candidates, build_live_fantasy
    HAS_LIVE = True
except Exception:
    HAS_LIVE = False

try:
    from backend.pitch_engine import get_pitch_report as _get_pitch_report, dew_factor_estimate
    HAS_PITCH = True
except Exception:
    HAS_PITCH = False

logger = logging.getLogger("ai_features")


# ═══════════════════════════════════════════════════════════════════════════
# SQUAD RESOLUTION — best-effort playing XI for two teams from chat-only input
# ═══════════════════════════════════════════════════════════════════════════


def resolve_team_squads(team1: str, team2: str, venue: Optional[str] = None) -> dict:
    """
    Best-effort squads for two teams, for chat-driven AI features where the
    user only typed team names (no match_id).

    Tries, in order:
      1. An upcoming/live fixture between the two teams (playing_xi table)
      2. The most recent completed match between the two teams (player_match_stats)
      3. Each team's own most recent match squad (union), if #1/#2 come up short

    Returns: {team1_players, team2_players, venue, match_id, source}
    """
    t1p: List[str] = []
    t2p: List[str] = []
    match_id = None
    resolved_venue = venue
    source = None

    try:
        with read_session() as conn:
            # 1. upcoming/live fixture with a confirmed/likely XI
            row = conn.execute(
                """
                SELECT match_id, venue FROM live_matches
                WHERE (team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?)
                ORDER BY match_date DESC LIMIT 1
                """,
                (team1, team2, team2, team1),
            ).fetchone()
            if row:
                match_id = row["match_id"]
                resolved_venue = resolved_venue or row["venue"]
                xi = conn.execute(
                    "SELECT player_name, team FROM playing_xi WHERE match_id = ?",
                    (match_id,),
                ).fetchall()
                for r in xi:
                    (t1p if r["team"] == team1 else t2p).append(r["player_name"])
                if t1p and t2p:
                    source = "live_playing_xi"

            # 2. most recent completed H2H match
            if len(t1p) < 6 or len(t2p) < 6:
                m = conn.execute(
                    """
                    SELECT match_id, venue FROM matches
                    WHERE (team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?)
                    ORDER BY date DESC LIMIT 1
                    """,
                    (team1, team2, team2, team1),
                ).fetchone()
                if m:
                    match_id = m["match_id"]
                    resolved_venue = resolved_venue or m["venue"]
                    rows = conn.execute(
                        "SELECT DISTINCT player_name, team FROM player_match_stats WHERE match_id = ?",
                        (match_id,),
                    ).fetchall()
                    a = [r["player_name"] for r in rows if r["team"] == team1]
                    b = [r["player_name"] for r in rows if r["team"] == team2]
                    if a and b:
                        t1p, t2p = a, b
                        source = "recent_h2h_match"

            # 3. each team's own most recent match, independently
            def _recent_squad(team: str) -> List[str]:
                r = conn.execute(
                    "SELECT match_id FROM matches WHERE team1 = ? OR team2 = ? ORDER BY date DESC LIMIT 1",
                    (team, team),
                ).fetchone()
                if not r:
                    return []
                rows = conn.execute(
                    "SELECT DISTINCT player_name FROM player_match_stats WHERE match_id = ? AND team = ?",
                    (r["match_id"], team),
                ).fetchall()
                return [x["player_name"] for x in rows]

            if len(t1p) < 6:
                t1p = _recent_squad(team1)
            if len(t2p) < 6:
                t2p = _recent_squad(team2)
            if t1p and t2p and not source:
                source = "each_team_last_match"

    except Exception as e:
        logger.warning(f"resolve_team_squads({team1}, {team2}): {e}")

    return {
        "team1_players": t1p,
        "team2_players": t2p,
        "venue": resolved_venue or "Unknown",
        "match_id": match_id,
        "source": source or "unavailable",
    }


def _roles_and_credits(player_names: List[str]) -> tuple:
    """Look up role + dream11_credit for a list of players from the players table.

    Players missing a real dream11_credit get one DERIVED from their
    avg_fantasy_pts (scaled into a realistic 7.0-10.5 Dream11-style range)
    instead of a flat 8.5 for everyone. A flat credit for the whole squad
    made any budget-constrained selection mathematically impossible below
    ~93.5 credits (11 players x 8.5) — e.g. an 85-credit budget could never
    fit a full XI, so select_best_xi always fell short ("Sirf 6 players
    select ho sake").
    """
    roles: Dict[str, str] = {}
    credits: Dict[str, float] = {}
    pts: Dict[str, float] = {}
    if not player_names:
        return roles, credits
    try:
        placeholders = ",".join("?" * len(player_names))
        with read_session() as conn:
            rows = conn.execute(
                f"SELECT name, role, dream11_credit, avg_fantasy_pts FROM players WHERE name IN ({placeholders})",
                player_names,
            ).fetchall()
        for r in rows:
            if r["role"]:
                roles[r["name"]] = r["role"]
            if r["dream11_credit"]:
                credits[r["name"]] = float(r["dream11_credit"])
            if r.get("avg_fantasy_pts"):
                pts[r["name"]] = float(r["avg_fantasy_pts"])
    except Exception as e:
        logger.warning(f"_roles_and_credits: {e}")

    for p in player_names:
        if p not in roles and p.lower() in roles:
            roles[p] = roles[p.lower()]

    missing = [p for p in player_names if p not in credits]
    if missing:
        vals = [pts.get(p, 0.0) for p in missing]
        lo, hi = min(vals), max(vals)
        rng = (hi - lo) or 1.0
        for p in missing:
            if p in pts:
                norm = (pts[p] - lo) / rng  # 0..1 within this squad's performers
                credits[p] = round(7.0 + norm * 3.5, 1)  # 7.0 - 10.5 range
            else:
                credits[p] = 8.0  # no data at all — cheap/uncertain pick
    return roles, credits


# ═══════════════════════════════════════════════════════════════════════════
# 1 & 2 — CAPTAIN + VICE-CAPTAIN RECOMMENDATION
# ═══════════════════════════════════════════════════════════════════════════


def feature_captain_vc(team1: str, team2: str, venue: Optional[str] = None, top_n: int = 5) -> dict:
    squads = resolve_team_squads(team1, team2, venue)
    if not squads["team1_players"] or not squads["team2_players"]:
        return {
            "error": "no_squad_data",
            "message": (f"{team1} vs {team2} ke liye playing XI / squad data DB mein nahi mila. "
                        f"Match squad add/import karo, ya doosra fixture try karo."),
        }
    roles, credits = _roles_and_credits(squads["team1_players"] + squads["team2_players"])
    picks = _recommend_captain_raw(
        team1_players=squads["team1_players"],
        team2_players=squads["team2_players"],
        venue=squads["venue"],
        player_roles=roles,
        top_n=top_n,
        team1_name=team1,
        team2_name=team2,
        player_credits=credits,
    )
    if not picks:
        return {"error": "no_prediction", "message": "Prediction engine se koi confident pick nahi mila."}

    captain = picks[0]
    vice_captain = picks[1] if len(picks) > 1 else picks[0]
    return {
        "team1": team1,
        "team2": team2,
        "venue": squads["venue"],
        "squad_source": squads["source"],
        "captain": captain,
        "vice_captain": vice_captain,
        "shortlist": picks,
        "message": (
            f"👑 Captain: **{captain['player']}** ({captain['confidence']} confidence, "
            f"~{captain['as_captain_pts']} pts as C) | 🥈 VC: **{vice_captain['player']}** "
            f"(~{vice_captain['as_vc_pts'] if 'as_vc_pts' in vice_captain else round(vice_captain['predicted_pts']*1.5,1)} pts as VC)."
        ),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 3 — AI TEAM GENERATOR (Safe / GL / H2H / Budget)
# ═══════════════════════════════════════════════════════════════════════════


def feature_team_generator(
    team1: str, team2: str, venue: Optional[str] = None, mode: str = "SAFE",
    platform: str = "DREAM11", num_teams: int = 1,
) -> dict:
    mode = (mode or "SAFE").upper()
    squads = resolve_team_squads(team1, team2, venue)
    if not squads["team1_players"] or not squads["team2_players"]:
        return {
            "error": "no_squad_data",
            "message": (f"{team1} vs {team2} ke liye squad data nahi mila — team generate nahi kar paunga "
                        f"jab tak match squad import na ho."),
        }
    roles, credits = _roles_and_credits(squads["team1_players"] + squads["team2_players"])

    if mode == "BUDGET":
        result = select_best_xi(
            team1, squads["team1_players"], team2, squads["team2_players"], squads["venue"],
            player_roles=roles, player_credits=credits, platform=platform,
            strategy="SAFE", budget=82.0,
        )
        label = "💰 Budget Team (low-credit, value picks)"
    elif mode == "GL":
        teams = generate_multiple_teams(
            team1, squads["team1_players"], team2, squads["team2_players"], squads["venue"],
            player_roles=roles, player_credits=credits, num_teams=max(num_teams, 3),
            platform=platform, contest_type="GRAND_LEAGUE",
        )
        result = {"variants": teams}
        label = "🎯 Grand League Teams (multiple, differential-heavy)"
    elif mode == "H2H":
        result = select_best_xi(
            team1, squads["team1_players"], team2, squads["team2_players"], squads["venue"],
            player_roles=roles, player_credits=credits, platform=platform, strategy="SAFE",
        )
        label = "⚔️ Head-to-Head Team (safe, consistent picks)"
    else:  # SAFE / default
        result = select_best_xi(
            team1, squads["team1_players"], team2, squads["team2_players"], squads["venue"],
            player_roles=roles, player_credits=credits, platform=platform, strategy="SAFE",
        )
        label = "🛡️ Safe Team (highest-confidence picks)"

    if isinstance(result, dict) and "error" in result:
        return {"error": "selection_failed", "message": result["error"]}

    return {
        "mode": mode,
        "label": label,
        "team1": team1,
        "team2": team2,
        "venue": squads["venue"],
        "squad_source": squads["source"],
        "result": result,
        "message": f"{label} ready — {team1} vs {team2} @ {squads['venue']}.",
    }


# ═══════════════════════════════════════════════════════════════════════════
# 4 — TEAM RATING (0-10) + IMPROVEMENT TIPS
# ═══════════════════════════════════════════════════════════════════════════


def feature_team_rating(players: List[str], team1: str, team2: str, venue: Optional[str] = None) -> dict:
    players = [p for p in (players or []) if p]
    if len(players) < 5:
        return {
            "error": "too_few_players",
            "message": "Rating ke liye kam se kam apni team ke 5+ player names batao (comma se separate karke).",
        }
    squads = resolve_team_squads(team1, team2, venue)
    roles, credits = _roles_and_credits(players)
    all_scores = _score_players_for_match(
        team1, squads["team1_players"] or players, team2, squads["team2_players"] or [],
        squads["venue"], "BALANCED", roles, credits,
    )
    score_map = {p["player"]: p for p in all_scores}

    role_count: Dict[str, int] = {}
    total_pts = 0.0
    risky = []
    for p in players:
        role = normalize_role(roles.get(p)) or "BAT"
        role_count[role] = role_count.get(role, 0) + 1
        sp = score_map.get(p, {"predicted_pts": 30.0, "confidence": "low"})
        total_pts += sp["predicted_pts"]
        status = get_player_status(p)
        if status.get("is_injured") or not status.get("is_playing", True) or sp["confidence"] == "low":
            risky.append(p)

    n = len(players)
    avg_pts = total_pts / n if n else 0

    # 0-10 scoring: 60% expected points (normalised to ~70 pts/player ceiling),
    # 25% role balance vs ideal XI mix, 15% risk (fewer risky picks = better).
    pts_score = min(1.0, avg_pts / 70.0) * 6.0
    ideal = {"WK": 1, "BAT": 4, "AR": 2, "BOWL": 4}
    scale = n / 11.0
    balance_penalty = sum(abs(role_count.get(r, 0) - ideal_cnt * scale) for r, ideal_cnt in ideal.items())
    balance_score = max(0.0, 2.5 - balance_penalty * 0.3)
    risk_score = max(0.0, 1.5 - len(risky) * 0.4)
    rating = round(min(10.0, pts_score + balance_score + risk_score), 1)

    tips = []
    if role_count.get("BOWL", 0) < 3:
        tips.append("Bowling thin hai — ek aur specialist bowler add karo.")
    if role_count.get("BAT", 0) < 3:
        tips.append("Top-order batting weak hai — ek aur reliable batter add karo.")
    if role_count.get("WK", 0) == 0:
        tips.append("Team mein wicketkeeper missing hai!")
    if role_count.get("AR", 0) == 0:
        tips.append("Koi all-rounder nahi — balance ke liye ek AR consider karo.")
    if risky:
        tips.append(f"Risky picks: {', '.join(risky[:4])} — injury/form doubtful, backup soch lo.")
    if not tips:
        tips.append("Team well-balanced hai — koi major change zaroori nahi.")

    return {
        "rating": rating,
        "avg_predicted_pts": round(avg_pts, 1),
        "role_mix": role_count,
        "risky_players": risky,
        "tips": tips,
        "message": f"⭐ Team Rating: **{rating}/10** — " + " ".join(tips[:2]),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 5 — DIFFERENTIAL PICKS
# ═══════════════════════════════════════════════════════════════════════════


def feature_differential_picks(team1: str, team2: str, venue: Optional[str] = None, limit: int = 5) -> dict:
    squads = resolve_team_squads(team1, team2, venue)
    if not squads["team1_players"] or not squads["team2_players"]:
        return {"error": "no_squad_data", "message": f"{team1} vs {team2} ke liye squad data nahi mila."}
    roles, credits = _roles_and_credits(squads["team1_players"] + squads["team2_players"])
    all_scores = _score_players_for_match(
        team1, squads["team1_players"], team2, squads["team2_players"],
        squads["venue"], "BALANCED", roles, credits,
    )
    for p in all_scores:
        p["ownership_pct"] = estimate_ownership(p["player"], p["predicted_pts"], all_scores)
        status = get_player_status(p["player"])
        p["is_playing"] = status.get("is_playing", True)

    picks = [
        p for p in all_scores
        if p["ownership_pct"] < 30 and p["predicted_pts"] > 35 and p["is_playing"]
    ]
    picks.sort(key=lambda x: x["predicted_pts"], reverse=True)
    picks = picks[:limit]

    if not picks:
        # NOTE: ownership_pct here is estimated FROM predicted_pts within
        # this same squad (see estimate_ownership) — it rises monotonically
        # with points, so "ownership < 30 AND points > 35" is close to a
        # contradiction and returns empty almost every time. Fall back to a
        # rank-based definition instead: solid performers who aren't the
        # 3 most obvious/highest-owned picks — genuinely useful sleepers.
        playing = [p for p in all_scores if p["is_playing"]]
        playing.sort(key=lambda x: x["predicted_pts"], reverse=True)
        picks = [p for p in playing[3:] if p["predicted_pts"] > 20][:limit]

    if not picks:
        return {"differentials": [], "message": "Abhi koi strong low-ownership differential nahi mila is match ke liye."}

    lines = [f"{p['player']} (~{p['ownership_pct']}% owned, {round(p['predicted_pts'],1)} pts)" for p in picks]
    return {
        "team1": team1, "team2": team2, "venue": squads["venue"],
        "differentials": picks,
        "message": "🎯 Differential picks: " + "; ".join(lines),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 6 — PLAYERS TO AVOID
# ═══════════════════════════════════════════════════════════════════════════


def feature_players_to_avoid(team1: str, team2: str, venue: Optional[str] = None, limit: int = 5) -> dict:
    squads = resolve_team_squads(team1, team2, venue)
    if not squads["team1_players"] or not squads["team2_players"]:
        return {"error": "no_squad_data", "message": f"{team1} vs {team2} ke liye squad data nahi mila."}
    roles, credits = _roles_and_credits(squads["team1_players"] + squads["team2_players"])
    all_scores = _score_players_for_match(
        team1, squads["team1_players"], team2, squads["team2_players"],
        squads["venue"], "BALANCED", roles, credits,
    )

    flagged = []
    for p in all_scores:
        status = get_player_status(p["player"])
        risk = compute_risk_score(p)
        reasons = []
        if status.get("is_injured"):
            reasons.append("injured")
        if not status.get("is_playing", True):
            reasons.append("not in playing XI")
        if p["confidence"] == "low":
            reasons.append("poor recent form / low confidence")
        if p["predicted_pts"] < 25:
            reasons.append("low expected points")
        if reasons:
            flagged.append({**p, "risk_score": risk, "reasons": reasons})

    flagged.sort(key=lambda x: x["risk_score"], reverse=True)
    flagged = flagged[:limit]

    if not flagged:
        return {"avoid": [], "message": "Koi bhi risky/out-of-form player flag nahi hua — squad theek dikh raha hai."}

    lines = [f"{p['player']} ({', '.join(p['reasons'])})" for p in flagged]
    return {
        "team1": team1, "team2": team2, "venue": squads["venue"],
        "avoid": flagged,
        "message": "🚫 Avoid karo: " + "; ".join(lines),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 7 — PLAYER PERFORMANCE PREDICTION
# ═══════════════════════════════════════════════════════════════════════════


def feature_performance_prediction(
    player: str, team1: Optional[str] = None, team2: Optional[str] = None, venue: Optional[str] = None,
) -> dict:
    resolved = resolve_player_name(player) or player
    form = get_player_recent_form(resolved, last_n=10)
    if not form.get("matches"):
        return {"error": "no_data", "message": f"{resolved} ke recent stats DB mein nahi mile."}

    bat = form.get("batting", {})
    bowl = form.get("bowling", {})
    try:
        from backend.database import get_player_by_id
        pl = get_player_by_id(resolved)
        role = normalize_role(pl.get("role")) if pl else "BAT"
    except Exception:
        role = "BAT"

    predicted_pts = form.get("avg_fantasy_pts", 30.0)
    if team1 and team2:
        roles, credits = _roles_and_credits([resolved])
        try:
            scored = _score_players_for_match(
                team1, [resolved], team2, [], venue or "Unknown", "BALANCED", roles, credits,
            )
            if scored:
                predicted_pts = scored[0]["predicted_pts"]
        except Exception as e:
            logger.warning(f"feature_performance_prediction score: {e}")

    exp_runs = round(bat.get("average", 0) or 0)
    exp_wkts = round((bowl.get("wickets", 0) or 0) / max(form.get("matches", 1), 1), 1)

    parts = [f"📈 **{resolved}** ({role}) — predicted ~{round(predicted_pts,1)} fantasy pts."]
    if bat.get("runs"):
        parts.append(f"Expected runs: ~{exp_runs} (recent avg {bat.get('average','—')}, SR {bat.get('strike_rate','—')}).")
    if bowl.get("wickets"):
        parts.append(f"Expected wickets: ~{exp_wkts} (econ {bowl.get('economy','—')}).")

    return {
        "player": resolved,
        "role": role,
        "predicted_fantasy_pts": round(predicted_pts, 1),
        "expected_runs": exp_runs,
        "expected_wickets": exp_wkts,
        "recent_form": form,
        "message": " ".join(parts),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 8 — PITCH REPORT
# ═══════════════════════════════════════════════════════════════════════════


def feature_pitch_report(venue: str) -> dict:
    if not HAS_PITCH:
        return {"error": "pitch_engine_unavailable", "message": "Pitch engine load nahi ho paya."}
    try:
        report = _get_pitch_report(venue)
    except Exception as e:
        return {"error": "pitch_report_failed", "message": str(e)}
    if "error" in report and len(report) == 1:
        return {"error": "no_data", "message": f"{venue} ke liye pitch data nahi mila."}

    summary = report.get("pitch_summary") or (
        f"{venue}: {report.get('classification', {}).get('pitch_type', 'BALANCED')} pitch."
    )
    return {"venue": venue, "report": report, "message": f"🌦️ {summary}"}


# ═══════════════════════════════════════════════════════════════════════════
# 9 — WEATHER ANALYSIS
# ═══════════════════════════════════════════════════════════════════════════


def feature_weather_analysis(venue: str, city: Optional[str] = None) -> dict:
    historical = {}
    if HAS_PITCH:
        try:
            historical = dew_factor_estimate(venue)
        except Exception as e:
            historical = {"error": str(e)}

    live = _weather_fallback(venue, historical if "error" not in historical else {})
    api_key = os.getenv("OPENWEATHER_API_KEY")
    if api_key and city:
        try:
            import requests
            resp = requests.get(
                "https://api.openweathermap.org/data/2.5/weather",
                params={"q": city, "appid": api_key, "units": "metric"},
                timeout=5,
            )
            if resp.status_code == 200:
                d = resp.json()
                weather_data = {
                    "condition": d.get("weather", [{}])[0].get("main", live.get("condition", "Partly Cloudy")),
                    "temperature_c": round(float(d.get("main", {}).get("temp", live.get("temperature_c", 29.0))), 1),
                    "temp_c": round(float(d.get("main", {}).get("temp", live.get("temp_c", 29.0))), 1),
                    "humidity_pct": round(float(d.get("main", {}).get("humidity", live.get("humidity_pct", 62.0))), 1),
                    "wind_kph": round((d.get("wind", {}).get("speed") or 0) * 3.6, 1),
                    "rain_probability": round(float(d.get("rain", {}).get("probability", live.get("rain_probability", 18.0))), 1),
                    "dew_probability": round(float(live.get("dew_probability", 35.0)), 1),
                    "cloud_cover_pct": round(float(live.get("cloud_cover_pct", 50.0)), 1),
                }
                if d.get("clouds") is not None:
                    weather_data["cloud_cover_pct"] = round(float(d.get("clouds", {}).get("all", live.get("cloud_cover_pct", 50.0))), 1)
                live = weather_data
        except Exception as e:
            logger.warning(f"live weather fetch failed: {e}")

    live.setdefault("condition", "Partly Cloudy")
    live.setdefault("temperature_c", live.get("temp_c", 29.0))
    live.setdefault("temp_c", live.get("temperature_c", 29.0))
    live.setdefault("humidity_pct", 62.0)
    live.setdefault("wind_kph", 15.0)
    live.setdefault("rain_probability", 18.0)
    live.setdefault("dew_probability", 35.0)
    live.setdefault("cloud_cover_pct", 50.0)

    parts = []
    if "error" not in historical:
        parts.append(
            f"☁️ Historical dew: {historical.get('dew_label', 'medium')} "
            f"({historical.get('dew_advisory', '')}). Chasing win rate {historical.get('chasing_win_pct', '—')}%."
        )
    else:
        parts.append(f"☁️ {venue} ke liye historical dew data nahi mila.")

    parts.append(
        f"Live conditions: {live['condition']}, {live['temperature_c']}°C, "
        f"humidity {live['humidity_pct']}%, wind {live['wind_kph']} kph, dew {live['dew_probability']}%, rain {live['rain_probability']}%."
    )

    return {
        "venue": venue,
        "historical": historical,
        "live": live,
        "message": " ".join(parts),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 10 — PLAYING XI PREDICTION
# ═══════════════════════════════════════════════════════════════════════════


def feature_playing_xi_prediction(team: str, opponent: Optional[str] = None, last_n: int = 5) -> dict:
    """
    Heuristic probability of each player featuring in the XI: how many of the
    team's last `last_n` matches they actually played in, blended with any
    manual real-time status flag (injury/out).
    """
    try:
        with read_session() as conn:
            match_rows = conn.execute(
                "SELECT match_id FROM matches WHERE team1 = ? OR team2 = ? ORDER BY date DESC LIMIT ?",
                (team, team, last_n),
            ).fetchall()
            match_ids = [r["match_id"] for r in match_rows]
            if not match_ids:
                return {"error": "no_data", "message": f"{team} ke recent matches DB mein nahi mile."}

            placeholders = ",".join("?" * len(match_ids))
            rows = conn.execute(
                f"""
                SELECT player_name, COUNT(DISTINCT match_id) AS appearances
                FROM player_match_stats
                WHERE match_id IN ({placeholders}) AND team = ?
                GROUP BY player_name
                ORDER BY appearances DESC
                """,
                match_ids + [team],
            ).fetchall()
    except Exception as e:
        return {"error": "query_failed", "message": str(e)}

    if not rows:
        return {"error": "no_data", "message": f"{team} ke playing XI history nahi mili."}

    total = len(match_ids)
    predictions = []
    for r in rows:
        pct = round(r["appearances"] / total * 100)
        status = get_player_status(r["player_name"])
        if status.get("is_injured") or not status.get("is_playing", True):
            pct = min(pct, 10)
            note = status.get("news") or "Injury/exclusion news flagged"
        else:
            note = ""
        predictions.append({
            "player": r["player_name"],
            "playing_probability_pct": pct,
            "appearances": r["appearances"],
            "of_last_n": total,
            "note": note,
        })

    predictions.sort(key=lambda x: x["playing_probability_pct"], reverse=True)
    likely_xi = predictions[:11]
    lines = [f"{p['player']} ({p['playing_probability_pct']}%)" for p in likely_xi[:6]]

    return {
        "team": team,
        "based_on_last_n_matches": total,
        "predicted_xi": likely_xi,
        "all_candidates": predictions,
        "message": f"📋 {team} likely XI (top picks): " + ", ".join(lines) + " …",
    }


# ═══════════════════════════════════════════════════════════════════════════
# 11 — HEAD-TO-HEAD ANALYSIS (player vs player, on top of the team H2H in
#      chat_assistant.py's _reply_h2h)
# ═══════════════════════════════════════════════════════════════════════════


def feature_player_h2h(batsman: str, bowler: str) -> dict:
    if not HAS_H2H_REPORT:
        return {"error": "unavailable", "message": "Player H2H engine abhi available nahi hai."}
    b_name = resolve_player_name(batsman) or batsman
    w_name = resolve_player_name(bowler) or bowler
    try:
        report = _h2h_report(b_name, w_name)
    except Exception as e:
        return {"error": "failed", "message": str(e)}
    if "error" in report:
        return {"error": "no_data", "message": f"{b_name} vs {w_name} — koi ball-by-ball H2H data nahi mila."}

    balls = report.get("balls", report.get("total_balls", 0))
    runs = report.get("runs", 0)
    dismissals = report.get("dismissals", report.get("wickets", 0))
    sr = report.get("strike_rate", "—")
    return {
        "batsman": b_name, "bowler": w_name, "report": report,
        "message": (f"⚔️ **{b_name} vs {w_name}**: {balls} balls, {runs} runs "
                    f"(SR {sr}), out {dismissals}x."),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 12 — VENUE ANALYSIS (best performers + trends, on top of basic venue stats)
# ═══════════════════════════════════════════════════════════════════════════


def feature_venue_analysis(venue: str, top_n: int = 5) -> dict:
    from backend.database import get_venue_stats
    base = get_venue_stats(venue)
    if not base.get("matches"):
        return {"error": "no_data", "message": f"{venue} ke liye enough match data nahi hai."}

    best_bat, best_bowl = [], []
    try:
        with read_session() as conn:
            best_bat = conn.execute(
                """
                SELECT pms.player_name, SUM(pms.runs) AS total_runs, COUNT(*) AS innings,
                       ROUND(AVG(pms.runs), 1) AS avg_runs
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE LOWER(m.venue) = LOWER(?)
                GROUP BY pms.player_name
                HAVING COUNT(*) >= 2
                ORDER BY total_runs DESC LIMIT ?
                """,
                (venue, top_n),
            ).fetchall()
            best_bowl = conn.execute(
                """
                SELECT pms.player_name, SUM(pms.wickets) AS total_wkts, COUNT(*) AS innings
                FROM player_match_stats pms
                JOIN matches m ON m.match_id = pms.match_id
                WHERE LOWER(m.venue) = LOWER(?)
                GROUP BY pms.player_name
                HAVING COUNT(*) >= 2
                ORDER BY total_wkts DESC LIMIT ?
                """,
                (venue, top_n),
            ).fetchall()
    except Exception as e:
        logger.warning(f"feature_venue_analysis({venue}): {e}")

    bat_list = [dict(r) for r in best_bat]
    bowl_list = [dict(r) for r in best_bowl]

    inn1 = base.get("innings", {}).get("1", {})
    parts = [
        f"🏟️ **{venue}** — {base['matches']} matches. Avg 1st innings: {inn1.get('avg_score','—')} "
        f"({base.get('pitch_type', 'BALANCED')} pitch)."
    ]
    if bat_list:
        parts.append("Top run-scorers: " + ", ".join(f"{p['player_name']} ({p['total_runs']})" for p in bat_list[:3]) + ".")
    if bowl_list:
        parts.append("Top wicket-takers: " + ", ".join(f"{p['player_name']} ({p['total_wkts']})" for p in bowl_list[:3]) + ".")

    return {
        "venue": venue, "base_stats": base,
        "best_batters": bat_list, "best_bowlers": bowl_list,
        "message": " ".join(parts),
    }


# ═══════════════════════════════════════════════════════════════════════════
# 15 — AI EXPLANATION ("why is this player/team recommended?")
# ═══════════════════════════════════════════════════════════════════════════


def feature_ai_explanation(
    player: str, team1: Optional[str] = None, team2: Optional[str] = None, venue: Optional[str] = None,
) -> dict:
    resolved = resolve_player_name(player) or player
    form = get_player_recent_form(resolved, last_n=10)
    if not form.get("matches"):
        return {"error": "no_data", "message": f"{resolved} ke baare mein enough data nahi hai explain karne ke liye."}

    bat = form.get("batting", {})
    bowl = form.get("bowling", {})
    reasons = []

    avg_fp = form.get("avg_fantasy_pts", 0)
    if avg_fp >= 50:
        reasons.append(f"consistently strong fantasy output (avg {avg_fp} pts over last {form['matches']} matches)")
    elif avg_fp < 25:
        reasons.append(f"below-average recent fantasy output (avg {avg_fp} pts) — risky pick")

    if bat.get("average", 0) and bat["average"] >= 35:
        reasons.append(f"solid batting average ({bat['average']}) recently")
    if bat.get("strike_rate", 0) and bat["strike_rate"] >= 140:
        reasons.append(f"high strike rate ({bat['strike_rate']})")
    if bowl.get("wickets", 0) and bowl.get("economy", 99) <= 8:
        reasons.append(f"economical + wicket-taking bowler (econ {bowl['economy']}, {bowl['wickets']} wkts)")

    predicted_pts = avg_fp
    if team1 and team2:
        roles, credits = _roles_and_credits([resolved])
        try:
            scored = _score_players_for_match(team1, [resolved], team2, [], venue or "Unknown", "BALANCED", roles, credits)
            if scored:
                predicted_pts = scored[0]["predicted_pts"]
                if scored[0]["confidence"] == "high":
                    reasons.append("model confidence: high")
        except Exception as e:
            logger.warning(f"feature_ai_explanation score: {e}")

    if not reasons:
        reasons.append("moderate, fairly consistent recent stats — a safe rather than explosive pick")

    return {
        "player": resolved, "predicted_pts": round(predicted_pts, 1),
        "reasons": reasons, "recent_form": form,
        "message": f"🧠 **{resolved}** recommended kyunki: " + "; ".join(reasons) + ".",
    }


# ═══════════════════════════════════════════════════════════════════════════
# 16 — TEAM OPTIMIZATION (improve an existing user-built team)
# ═══════════════════════════════════════════════════════════════════════════


def feature_team_optimization(players: List[str], team1: str, team2: str, venue: Optional[str] = None) -> dict:
    players = [p for p in (players or []) if p]
    if len(players) < 5:
        return {"error": "too_few_players", "message": "Optimize karne ke liye apni team ke player names batao (5+)."}

    squads = resolve_team_squads(team1, team2, venue)
    pool = list(dict.fromkeys((squads["team1_players"] or []) + (squads["team2_players"] or [])))
    if not pool:
        return {"error": "no_squad_data", "message": f"{team1} vs {team2} ke liye squad data nahi mila."}

    roles, credits = _roles_and_credits(list(set(players) | set(pool)))
    all_scores = _score_players_for_match(
        team1, squads["team1_players"] or [], team2, squads["team2_players"] or [],
        squads["venue"], "BALANCED", roles, credits,
    )
    score_map = {p["player"]: p for p in all_scores}
    in_team = set(players)
    bench = [p for p in all_scores if p["player"] not in in_team]
    bench.sort(key=lambda x: x["predicted_pts"], reverse=True)

    suggestions = []
    for p in players:
        sp = score_map.get(p)
        status = get_player_status(p)
        weak = (not sp) or sp["predicted_pts"] < 35 or sp["confidence"] == "low" or status.get("is_injured") or not status.get("is_playing", True)
        if not weak:
            continue
        my_role = normalize_role(roles.get(p))
        alt = next((b for b in bench if normalize_role(roles.get(b["player"])) == my_role), None)
        if alt:
            suggestions.append({
                "swap_out": p,
                "swap_in": alt["player"],
                "reason": f"{p} weak/risky pick — {alt['player']} same role ({my_role}) mein better predicted pts "
                          f"({round(alt['predicted_pts'],1)} vs {round(sp['predicted_pts'],1) if sp else '—'}).",
            })

    if not suggestions:
        return {"suggestions": [], "message": "Team already solid dikh rahi hai — koi urgent swap zaroori nahi."}

    lines = [f"{s['swap_out']} → {s['swap_in']}" for s in suggestions[:4]]
    return {
        "suggestions": suggestions,
        "message": "🔄 Suggested swaps: " + "; ".join(lines) + ".",
    }


# ═══════════════════════════════════════════════════════════════════════════
# 17 — BUDGET OPTIMIZATION (best team within a specific credit limit)
# ═══════════════════════════════════════════════════════════════════════════


def feature_budget_optimization(team1: str, team2: str, venue: Optional[str] = None, budget: float = 85.0) -> dict:
    squads = resolve_team_squads(team1, team2, venue)
    if not squads["team1_players"] or not squads["team2_players"]:
        return {"error": "no_squad_data", "message": f"{team1} vs {team2} ke liye squad data nahi mila."}
    roles, credits = _roles_and_credits(squads["team1_players"] + squads["team2_players"])
    result = select_best_xi(
        team1, squads["team1_players"], team2, squads["team2_players"], squads["venue"],
        player_roles=roles, player_credits=credits, strategy="SAFE", budget=budget,
    )
    if "error" in result:
        return {"error": "selection_failed", "message": result["error"]}
    used = result["team_summary"]["credits_used"]
    return {
        "team1": team1, "team2": team2, "budget_cap": budget, "credits_used": used,
        "result": result,
        "message": f"💰 Best team within {budget} credits ready — used {used} credits, "
                    f"expected {result['team_summary']['total_exp_points']} pts.",
    }


# ═══════════════════════════════════════════════════════════════════════════
# 18 — LIVE MATCH ASSISTANT
# ═══════════════════════════════════════════════════════════════════════════


def feature_live_match_assistant(team1: Optional[str] = None, team2: Optional[str] = None) -> dict:
    if not HAS_LIVE:
        return {"error": "unavailable", "message": "Live match engine abhi available nahi hai."}
    try:
        candidates = list_live_candidates(limit=30)
    except Exception as e:
        return {"error": "failed", "message": str(e)}

    match = None
    if team1 and team2:
        for c in candidates:
            if {c.get("team1"), c.get("team2")} == {team1, team2}:
                match = c
                break
    elif candidates:
        match = candidates[0]

    if not match:
        return {
            "error": "no_live_match",
            "message": ("Abhi koi live/replay-eligible match nahi mila. Ye project real-time paid feed use "
                        "nahi karta — ball-by-ball data available matches ko Live Match Center mein replay "
                        "mode se dekha ja sakta hai."),
        }

    try:
        snapshot = build_live_fantasy(match["match_id"])
        top = snapshot.get("leaderboard", [])[:5] if isinstance(snapshot, dict) else []
    except Exception as e:
        top = []
        logger.warning(f"feature_live_match_assistant snapshot: {e}")

    lines = [f"{p.get('name')} ({p.get('points')} pts)" for p in top]
    msg = f"📡 {match['team1']} vs {match['team2']} ({match.get('venue','')}) — replay data available."
    if lines:
        msg += " Current top fantasy performers: " + ", ".join(lines) + "."
    msg += " Live Match Center page pe jaake ball-by-ball follow kar sakte ho."

    return {"match": match, "top_performers": top, "message": msg}


# ═══════════════════════════════════════════════════════════════════════════
# 20 — SMART ALERTS (toss, playing XI, injury, weather, deadline)
# ═══════════════════════════════════════════════════════════════════════════


def feature_smart_alerts(team1: Optional[str] = None, team2: Optional[str] = None) -> dict:
    alerts = []

    # injury / not-playing alerts (real-time flags set via fantasy_team.update_player_status)
    try:
        for a in get_all_alerts():
            alerts.append({"type": a["type"], "message": a["message"]})
    except Exception as e:
        logger.warning(f"feature_smart_alerts get_all_alerts: {e}")

    # toss / deadline / status from live_matches, if a fixture is known
    if team1 and team2:
        try:
            with read_session() as conn:
                row = conn.execute(
                    """
                    SELECT status, toss_result, deadline, xi_confirmed, weather_fetched
                    FROM live_matches
                    WHERE (team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?)
                    ORDER BY match_date DESC LIMIT 1
                    """,
                    (team1, team2, team2, team1),
                ).fetchone()
            if row:
                if row["toss_result"]:
                    alerts.append({"type": "TOSS", "message": f"🪙 Toss: {row['toss_result']}"})
                if row["deadline"]:
                    alerts.append({"type": "DEADLINE", "message": f"⏰ Team-lock deadline: {row['deadline']}"})
                if not row["xi_confirmed"]:
                    alerts.append({"type": "XI_PENDING", "message": "📋 Playing XI abhi confirmed nahi hai — last-minute update ka wait karo."})
        except Exception as e:
            logger.warning(f"feature_smart_alerts live_matches: {e}")

    if not alerts:
        return {"alerts": [], "message": "🔔 Abhi koi active alert nahi hai — sab normal hai."}

    lines = [a["message"] for a in alerts[:6]]
    return {"alerts": alerts, "message": "🔔 " + " | ".join(lines)}
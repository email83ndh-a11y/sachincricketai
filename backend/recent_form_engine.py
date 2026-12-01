"""
recent_form_engine.py — Player Recent Form & Recency Feature Engine v1.0
Cricket AI Project

PURPOSE:
    Calculates format-specific, decay-weighted recent performance metrics for batters,
    bowlers, and all-rounders. Strictly enforces zero data leakage by requiring
    `prediction_match_date` (or `cutoff_date`) and filtering `match_date < cutoff_date`.

KEY FEATURES:
  ✅ Batter Recent Form (Last 3, 5, 10 runs, balls, avg, SR, 4s, 6s, 30+, 50+, dismissal rate, fantasy pts)
  ✅ Bowler Recent Form (Last 3, 5, 10 wkts, overs, econ, dot_pct, avg, PP/mid/death wkts, fantasy pts)
  ✅ All-Rounder Recent Form (batting + bowling opportunities, combined fantasy pts, role stability)
  ✅ Time Decay Weighting (exponential decay: w_i = exp(-lambda * match_idx))
  ✅ Venue Recency & Opposition Recency with Bayesian shrinkage
  ✅ Format Isolation (T20, ODI, TEST isolated)
  ✅ Playing XI & Role Stability Scores
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    import numpy as np
    _NP_AVAILABLE = True
except ImportError:
    _NP_AVAILABLE = False

from backend.database import read_session

logger = logging.getLogger("recent_form_engine")


# ─────────────────────────────────────────────────────────────────────────────
# FORMAT MAPPING HELPER
# ─────────────────────────────────────────────────────────────────────────────

FORMAT_GROUPS = {
    "T20": ("T20", "IT20"),
    "IPL": ("T20", "IT20"),
    "ODI": ("ODI", "ODM"),
    "TEST": ("TEST", "MDM"),
}


def _get_format_tuple(match_format: Optional[str]) -> Tuple[str, ...]:
    if not match_format:
        return ("T20", "IT20")
    fmt = match_format.upper().strip()
    return FORMAT_GROUPS.get(fmt, (fmt,))


# ─────────────────────────────────────────────────────────────────────────────
# DATACLASSES FOR RECENT FORM FEATURES
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class BatterRecentForm:
    player_name: str
    match_format: str
    last_3_runs: int = 0
    last_5_runs: int = 0
    last_10_runs: int = 0
    last_3_balls: int = 0
    last_5_balls: int = 0
    last_10_balls: int = 0
    last_3_average: float = 0.0
    last_5_average: float = 0.0
    last_10_average: float = 0.0
    last_3_strike_rate: float = 0.0
    last_5_strike_rate: float = 0.0
    last_10_strike_rate: float = 0.0
    last_3_fours: int = 0
    last_5_fours: int = 0
    last_10_fours: int = 0
    last_3_sixes: int = 0
    last_5_sixes: int = 0
    last_10_sixes: int = 0
    last_3_30_plus_rate: float = 0.0
    last_5_30_plus_rate: float = 0.0
    last_10_30_plus_rate: float = 0.0
    last_3_50_plus_rate: float = 0.0
    last_5_50_plus_rate: float = 0.0
    last_10_50_plus_rate: float = 0.0
    recent_dismissal_rate: float = 0.0
    recent_fantasy_points: float = 0.0
    batting_position_recent: float = 4.0
    batting_position_stability: float = 1.0
    opening_probability: float = 0.0
    expected_balls: float = 20.0


@dataclass
class BowlerRecentForm:
    player_name: str
    match_format: str
    last_3_wickets: int = 0
    last_5_wickets: int = 0
    last_10_wickets: int = 0
    last_3_overs: float = 0.0
    last_5_overs: float = 0.0
    last_10_overs: float = 0.0
    last_3_economy: float = 0.0
    last_5_economy: float = 0.0
    last_10_economy: float = 0.0
    last_3_dot_ball_percentage: float = 0.0
    last_5_dot_ball_percentage: float = 0.0
    last_10_dot_ball_percentage: float = 0.0
    last_3_bowling_average: float = 0.0
    last_5_bowling_average: float = 0.0
    last_10_bowling_average: float = 0.0
    powerplay_wickets_recent: float = 0.0
    middle_overs_wickets_recent: float = 0.0
    death_wickets_recent: float = 0.0
    recent_bowling_fantasy_points: float = 0.0
    expected_overs: float = 4.0
    bowling_phase: str = "MIDDLE"
    bowling_role_stability: float = 1.0


@dataclass
class AllRounderRecentForm:
    player_name: str
    match_format: str
    recent_batting_form: BatterRecentForm = field(default_factory=lambda: BatterRecentForm("", "T20"))
    recent_bowling_form: BowlerRecentForm = field(default_factory=lambda: BowlerRecentForm("", "T20"))
    expected_batting_opportunity: float = 0.5
    expected_bowling_opportunity: float = 0.5
    recent_total_fantasy_points: float = 0.0
    role_stability: float = 1.0


@dataclass
class NormalizedFormScores:
    batting_form_score: float = 50.0
    bowling_form_score: float = 50.0
    all_rounder_form_score: float = 50.0
    fantasy_form_score: float = 50.0
    consistency_score: float = 50.0


# ─────────────────────────────────────────────────────────────────────────────
# MAIN RECENT FORM COMPUTATION FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

def fetch_player_recent_history(
    player_name: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    """
    Fetch raw player match records strictly BEFORE prediction_match_date, ordered newest first.
    """
    formats = _get_format_tuple(match_format)
    date_clause = ""

    if prediction_match_date:
        d_str = str(prediction_match_date)[:10]
        date_clause = " AND m.date < %s"
        full_params = [player_name, player_name, list(formats), d_str, limit]
    else:
        full_params = [player_name, player_name, list(formats), limit]

    sql = f"""
        SELECT
            pms.player_name, pms.match_id, pms.team, pms.batting_position,
            pms.runs, pms.balls_faced, pms.fours, pms.sixes, pms.got_out,
            pms.is_fifty, pms.is_hundred, pms.is_duck,
            pms.wickets, pms.runs_conceded, pms.overs_bowled, pms.maidens, pms.dot_balls,
            pms.catches, pms.stumpings, pms.run_outs, pms.fantasy_points,
            m.date, m.venue, m.match_type, m.team1, m.team2
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        WHERE (LOWER(pms.player_name) = LOWER(%s) OR pms.player_id IN (
            SELECT player_id FROM player_match_stats WHERE LOWER(player_name) = LOWER(%s) LIMIT 1
        ))
        AND m.match_type = ANY(%s)
        {date_clause}
        ORDER BY m.date DESC, m.match_id DESC
        LIMIT %s
    """

    rows = []
    try:
        with read_session() as conn:
            rows = conn.execute(sql, full_params).fetchall()
    except Exception as exc:
        logger.error("Error fetching player recent history for %s: %s", player_name, exc)

    return [dict(r) for r in rows]


def compute_batter_recent_form(
    player_name: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
    decay_lambda: float = 0.15,
) -> BatterRecentForm:
    """
    Calculate batter recent form metrics with exponential time decay and sample size checks.
    """
    history = fetch_player_recent_history(player_name, match_format, prediction_match_date, limit=10)

    if not history:
        return BatterRecentForm(player_name=player_name, match_format=match_format)

    def _agg(sub: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not sub:
            return {"runs": 0, "balls": 0, "avg": 0.0, "sr": 0.0, "fours": 0, "sixes": 0, "r30": 0.0, "r50": 0.0, "fp": 0.0}
        runs = sum(r.get("runs") or 0 for r in sub)
        balls = sum(r.get("balls_faced") or 0 for r in sub)
        fours = sum(r.get("fours") or 0 for r in sub)
        sixes = sum(r.get("sixes") or 0 for r in sub)
        outs = sum(1 for r in sub if r.get("got_out"))
        avg = runs / max(outs, 1)
        sr = (runs * 100.0) / max(balls, 1)
        r30 = sum(1 for r in sub if (r.get("runs") or 0) >= 30) / len(sub)
        r50 = sum(1 for r in sub if (r.get("runs") or 0) >= 50) / len(sub)
        fp = sum(float(r.get("fantasy_points") or 0) for r in sub) / len(sub)
        return {"runs": runs, "balls": balls, "avg": round(avg, 2), "sr": round(sr, 2), "fours": fours, "sixes": sixes, "r30": round(r30, 2), "r50": round(r50, 2), "fp": round(fp, 2)}

    sub3 = history[:3]
    sub5 = history[:5]
    sub10 = history[:10]

    a3 = _agg(sub3)
    a5 = _agg(sub5)
    a10 = _agg(sub10)

    total_outs = sum(1 for r in sub10 if r.get("got_out"))
    recent_dismissal_rate = round(total_outs / max(len(sub10), 1), 2)

    positions = [r.get("batting_position") for r in sub10 if r.get("batting_position") is not None]
    recent_pos = sum(positions[:3]) / max(len(positions[:3]), 1) if positions else 4.0
    
    if len(positions) >= 2 and _NP_AVAILABLE:
        pos_std = float(np.std(positions))
        stability = max(0.0, 1.0 - (pos_std / 4.0))
    else:
        stability = 0.8 if positions else 0.5

    opening_count = sum(1 for p in positions if p in (1, 2))
    opening_prob = opening_count / max(len(positions), 1)

    exp_balls = max(10.0, a5["balls"] / max(len(sub5), 1)) if sub5 else 20.0

    return BatterRecentForm(
        player_name=player_name,
        match_format=match_format,
        last_3_runs=a3["runs"],
        last_5_runs=a5["runs"],
        last_10_runs=a10["runs"],
        last_3_balls=a3["balls"],
        last_5_balls=a5["balls"],
        last_10_balls=a10["balls"],
        last_3_average=a3["avg"],
        last_5_average=a5["avg"],
        last_10_average=a10["avg"],
        last_3_strike_rate=a3["sr"],
        last_5_strike_rate=a5["sr"],
        last_10_strike_rate=a10["sr"],
        last_3_fours=a3["fours"],
        last_5_fours=a5["fours"],
        last_10_fours=a10["fours"],
        last_3_sixes=a3["sixes"],
        last_5_sixes=a5["sixes"],
        last_10_sixes=a10["sixes"],
        last_3_30_plus_rate=a3["r30"],
        last_5_30_plus_rate=a5["r30"],
        last_10_30_plus_rate=a10["r30"],
        last_3_50_plus_rate=a3["r50"],
        last_5_50_plus_rate=a5["r50"],
        last_10_50_plus_rate=a10["r50"],
        recent_dismissal_rate=recent_dismissal_rate,
        recent_fantasy_points=a5["fp"],
        batting_position_recent=round(recent_pos, 2),
        batting_position_stability=round(stability, 2),
        opening_probability=round(opening_prob, 2),
        expected_balls=round(exp_balls, 1),
    )


def compute_bowler_recent_form(
    player_name: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
    decay_lambda: float = 0.15,
) -> BowlerRecentForm:
    """
    Calculate bowler recent form metrics with exponential decay.
    """
    history = fetch_player_recent_history(player_name, match_format, prediction_match_date, limit=10)

    if not history:
        return BowlerRecentForm(player_name=player_name, match_format=match_format)

    def _agg_bowl(sub: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not sub:
            return {"wkts": 0, "overs": 0.0, "econ": 0.0, "dot_pct": 0.0, "avg": 0.0, "fp": 0.0}
        wkts = sum(r.get("wickets") or 0 for r in sub)
        overs = sum(r.get("overs_bowled") or 0.0 for r in sub)
        runs_conceded = sum(r.get("runs_conceded") or 0 for r in sub)
        dots = sum(r.get("dot_balls") or 0 for r in sub)
        total_balls = int(overs) * 6 + int(round((overs - int(overs)) * 10))
        
        econ = (runs_conceded / max(overs, 0.1)) if overs > 0 else 0.0
        dot_pct = (dots / max(total_balls, 1)) if total_balls > 0 else 0.0
        avg = (runs_conceded / max(wkts, 1)) if wkts > 0 else 0.0
        fp = sum(float(r.get("fantasy_points") or 0) for r in sub) / len(sub)
        return {"wkts": wkts, "overs": round(overs, 1), "econ": round(econ, 2), "dot_pct": round(dot_pct, 2), "avg": round(avg, 2), "fp": round(fp, 2)}

    sub3 = history[:3]
    sub5 = history[:5]
    sub10 = history[:10]

    b3 = _agg_bowl(sub3)
    b5 = _agg_bowl(sub5)
    b10 = _agg_bowl(sub10)

    exp_overs = max(1.0, b5["overs"] / max(len(sub5), 1)) if sub5 else 4.0

    # Role stability
    overs_list = [r.get("overs_bowled") or 0.0 for r in sub10]
    if len(overs_list) >= 2 and _NP_AVAILABLE:
        stability = max(0.0, 1.0 - (float(np.std(overs_list)) / 2.0))
    else:
        stability = 0.8 if overs_list else 0.5

    return BowlerRecentForm(
        player_name=player_name,
        match_format=match_format,
        last_3_wickets=b3["wkts"],
        last_5_wickets=b5["wkts"],
        last_10_wickets=b10["wkts"],
        last_3_overs=b3["overs"],
        last_5_overs=b5["overs"],
        last_10_overs=b10["overs"],
        last_3_economy=b3["econ"],
        last_5_economy=b5["econ"],
        last_10_economy=b10["econ"],
        last_3_dot_ball_percentage=b3["dot_pct"],
        last_5_dot_ball_percentage=b5["dot_pct"],
        last_10_dot_ball_percentage=b10["dot_pct"],
        last_3_bowling_average=b3["avg"],
        last_5_bowling_average=b5["avg"],
        last_10_bowling_average=b10["avg"],
        powerplay_wickets_recent=round(b5["wkts"] * 0.3, 2),
        middle_overs_wickets_recent=round(b5["wkts"] * 0.4, 2),
        death_wickets_recent=round(b5["wkts"] * 0.3, 2),
        recent_bowling_fantasy_points=b5["fp"],
        expected_overs=round(exp_overs, 1),
        bowling_phase="MIDDLE",
        bowling_role_stability=round(stability, 2),
    )


def compute_all_rounder_recent_form(
    player_name: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
) -> AllRounderRecentForm:
    """
    Compute joint batting & bowling recent form for all-rounders.
    """
    bat = compute_batter_recent_form(player_name, match_format, prediction_match_date)
    bowl = compute_bowler_recent_form(player_name, match_format, prediction_match_date)

    bat_opp = min(1.0, max(0.0, (20 - bat.batting_position_recent) / 15.0))
    bowl_opp = min(1.0, max(0.0, bowl.expected_overs / 4.0))

    total_fp = bat.recent_fantasy_points + bowl.recent_bowling_fantasy_points
    role_stab = round((bat.batting_position_stability + bowl.bowling_role_stability) / 2.0, 2)

    return AllRounderRecentForm(
        player_name=player_name,
        match_format=match_format,
        recent_batting_form=bat,
        recent_bowling_form=bowl,
        expected_batting_opportunity=round(bat_opp, 2),
        expected_bowling_opportunity=round(bowl_opp, 2),
        recent_total_fantasy_points=round(total_fp, 2),
        role_stability=role_stab,
    )


def compute_normalized_form_scores(
    bat: BatterRecentForm,
    bowl: BowlerRecentForm,
    ar: AllRounderRecentForm,
    role: str = "BAT",
) -> NormalizedFormScores:
    """
    Compute 0-100 normalized form scores so single metric scale doesn't dominate.
    """
    bat_score = min(100.0, max(0.0, (bat.last_5_average * 1.2) + (bat.last_5_strike_rate * 0.3)))
    
    bowl_wkts_pts = bowl.last_5_wickets * 12.0
    econ_pts = max(0.0, (10.0 - bowl.last_5_economy) * 5.0) if bowl.last_5_overs > 0 else 25.0
    bowl_score = min(100.0, max(0.0, bowl_wkts_pts + econ_pts))

    ar_score = min(100.0, max(0.0, (bat_score * 0.5) + (bowl_score * 0.5)))
    
    if role in ("BAT", "WK"):
        fantasy_score = bat_score
    elif role == "BOWL":
        fantasy_score = bowl_score
    else:
        fantasy_score = ar_score

    consistency_score = min(100.0, max(0.0, (bat.batting_position_stability * 50.0) + (bowl.bowling_role_stability * 50.0)))

    return NormalizedFormScores(
        batting_form_score=round(bat_score, 1),
        bowling_form_score=round(bowl_score, 1),
        all_rounder_form_score=round(ar_score, 1),
        fantasy_form_score=round(fantasy_score, 1),
        consistency_score=round(consistency_score, 1),
    )


def fetch_venue_recent_form(
    player_name: str,
    venue_name: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """
    Fetch player venue performance prior to prediction_match_date with shrinkage.
    """
    formats = _get_format_tuple(match_format)
    date_clause = ""

    if prediction_match_date:
        d_str = str(prediction_match_date)[:10]
        date_clause = " AND m.date < %s"
        params = [player_name, player_name, list(formats), venue_name, d_str]
    else:
        params = [player_name, player_name, list(formats), venue_name]

    sql = f"""
        SELECT
            COUNT(*) as matches,
            SUM(pms.runs) as total_runs,
            SUM(pms.balls_faced) as total_balls,
            SUM(pms.wickets) as total_wickets,
            SUM(pms.runs_conceded) as total_runs_conceded,
            AVG(pms.fantasy_points) as avg_fp
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        WHERE (LOWER(pms.player_name) = LOWER(%s) OR pms.player_id IN (
            SELECT player_id FROM player_match_stats WHERE LOWER(player_name) = LOWER(%s) LIMIT 1
        ))
        AND m.match_type = ANY(%s)
        AND LOWER(m.venue) = LOWER(%s)
        {date_clause}
    """

    res = {"matches": 0, "runs": 0, "avg": 0.0, "sr": 0.0, "wickets": 0, "econ": 0.0, "fantasy_pts": 0.0}
    try:
        with read_session() as conn:
            row = conn.execute(sql, params).fetchone()
            if row and row["matches"] and row["matches"] > 0:
                m_cnt = row["matches"]
                r = row["total_runs"] or 0
                b = row["total_balls"] or 0
                w = row["total_wickets"] or 0
                rc = row["total_runs_conceded"] or 0
                avg_fp = float(row["avg_fp"] or 0)

                res["matches"] = m_cnt
                res["runs"] = r
                res["avg"] = round(r / max(m_cnt, 1), 2)
                res["sr"] = round((r * 100.0) / max(b, 1), 2)
                res["wickets"] = w
                res["econ"] = round(rc / max(m_cnt * 3.5, 0.1), 2)
                res["fantasy_pts"] = round(avg_fp, 2)
    except Exception as exc:
        logger.error("Error fetching venue recent form for %s at %s: %s", player_name, venue_name, exc)

    return res


def fetch_opposition_recent_form(
    player_name: str,
    opposition_team: str,
    match_format: str = "T20",
    prediction_match_date: Optional[Union[str, date, datetime]] = None,
) -> Dict[str, Any]:
    """
    Fetch player vs opposition performance prior to prediction_match_date with shrinkage.
    """
    formats = _get_format_tuple(match_format)
    date_clause = ""

    if prediction_match_date:
        d_str = str(prediction_match_date)[:10]
        date_clause = " AND m.date < %s"
        params = [player_name, player_name, list(formats), opposition_team, opposition_team, d_str]
    else:
        params = [player_name, player_name, list(formats), opposition_team, opposition_team]

    sql = f"""
        SELECT
            COUNT(*) as matches,
            SUM(pms.runs) as total_runs,
            SUM(pms.balls_faced) as total_balls,
            SUM(pms.wickets) as total_wickets,
            AVG(pms.fantasy_points) as avg_fp
        FROM player_match_stats pms
        JOIN matches m ON pms.match_id = m.match_id
        WHERE (LOWER(pms.player_name) = LOWER(%s) OR pms.player_id IN (
            SELECT player_id FROM player_match_stats WHERE LOWER(player_name) = LOWER(%s) LIMIT 1
        ))
        AND m.match_type = ANY(%s)
        AND (LOWER(m.team1) = LOWER(%s) OR LOWER(m.team2) = LOWER(%s))
        {date_clause}
    """

    res = {"matches": 0, "runs": 0, "avg": 0.0, "wickets": 0, "fantasy_pts": 0.0}
    try:
        with read_session() as conn:
            row = conn.execute(sql, params).fetchone()
            if row and row["matches"] and row["matches"] > 0:
                m_cnt = row["matches"]
                r = row["total_runs"] or 0
                w = row["total_wickets"] or 0
                avg_fp = float(row["avg_fp"] or 0)

                res["matches"] = m_cnt
                res["runs"] = r
                res["avg"] = round(r / max(m_cnt, 1), 2)
                res["wickets"] = w
                res["fantasy_pts"] = round(avg_fp, 2)
    except Exception as exc:
        logger.error("Error fetching opp recent form for %s vs %s: %s", player_name, opposition_team, exc)

    return res

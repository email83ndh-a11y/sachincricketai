"""
train_real.py — Train XGBoost models on REAL imported data (v3.1 — PostgreSQL)
Cricket AI Project

v3.1 changes (from v3.0):
  ✅ --format {ipl,t20,odi,test,all} — train dedicated per-format models
     instead of one combined model. IPL is split out from other T20 leagues
     via matches.season. Saves to ml/saved_models/{batting,bowling}_xgb_<format>.pkl

USAGE:
    PYTHONPATH=. python3 backend/train_real.py                      # legacy: one combined model (all formats, weighted)
    PYTHONPATH=. python3 backend/train_real.py --format ipl         # IPL-only model
    PYTHONPATH=. python3 backend/train_real.py --format all         # train all 4 format models in one run
    PYTHONPATH=. python3 backend/train_real.py --format odi --eval --min-innings 3
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import psycopg2.extras

from backend.config import D11_BATTING, D11_BOWLING, batting_rules_for_format, bowling_rules_for_format, SR_QUALIFY_BALLS, ECON_QUALIFY_OVERS
from backend.database import get_connection, release_connection
from backend.prediction_engine import MODEL_FORMATS, model_paths_for_format
from ml.features import (
    MatchContext,
    build_batting_vector,
    build_bowling_vector,
    extract_batting_features,
    extract_bowling_features,
)
from ml.model import CricketModel

try:
    from backend.pitch_engine import classify_pitch
except ImportError:
    try:
        from pitch_engine import classify_pitch
    except ImportError:
        classify_pitch = None

_VENUE_PITCH_CACHE: Dict[Tuple[str, str], str] = {}


def get_venue_pitch_type(venue_name: str, match_type: str = "T20") -> str:
    key = (venue_name, match_type)
    if key not in _VENUE_PITCH_CACHE:
        if classify_pitch:
            try:
                info = classify_pitch(venue_name, match_type=match_type)
                _VENUE_PITCH_CACHE[key] = info.get("pitch_type", "BALANCED")
            except Exception:
                _VENUE_PITCH_CACHE[key] = "BALANCED"
        else:
            _VENUE_PITCH_CACHE[key] = "BALANCED"
    return _VENUE_PITCH_CACHE[key]


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | [train_real] %(message)s",
)
logger = logging.getLogger("train_real")

PP_END = 6        # overs 0-5  = Powerplay
MID_END = 15      # overs 6-14 = Middle
# overs 15+ = Death


# ─────────────────────────────────────────────────────────────────────────────
# DREAM11 SCORING — split combined fantasy_points into batting / bowling
# ─────────────────────────────────────────────────────────────────────────────


def compute_batting_points(runs: int, balls: int, fours: int, sixes: int, got_out: int,
                            match_type: str = "T20") -> float:
    """Exact Dream11 batting points, using format-correct scoring rules & SR qualifier."""
    rules = batting_rules_for_format(match_type)
    qualify_balls = SR_QUALIFY_BALLS.get((match_type or "T20").upper(), 10)
    pts = runs * rules["run"] + fours * rules["four_bonus"] + sixes * rules["six_bonus"]

    if runs >= 100:
        pts += rules["century"]
    elif runs >= 50:
        pts += rules["half_century"]

    if got_out and runs == 0 and balls > 0:
        pts += rules["duck"]

    if qualify_balls and balls >= qualify_balls:
        sr = (runs * 100.0) / balls
        if sr > 170:
            pts += rules["sr_above_170"]
        elif sr > 150:
            pts += rules["sr_above_150"]
        elif sr < 50:
            pts += rules["sr_below_50"]
        elif sr < 60:
            pts += rules["sr_below_60"]
        elif sr < 70:
            pts += rules["sr_below_70"]

    return round(pts, 2)


def compute_bowling_points(wickets: int, runs_conceded: int, overs: float, maidens: int,
                            dot_balls: int, lbw_bowled_count: int,
                            match_type: str = "T20") -> float:
    """Exact Dream11 bowling points, using format-correct scoring rules & economy qualifier."""
    rules = bowling_rules_for_format(match_type)
    qualify_overs = ECON_QUALIFY_OVERS.get((match_type or "T20").upper(), 2)
    pts = (
        wickets * rules["wicket"]
        + lbw_bowled_count * rules["lbw_bowled"]
        + maidens * rules["maiden"]
        + dot_balls * rules["dot_ball"]
    )

    if wickets >= 5:
        pts += rules["five_wickets"]
    elif wickets >= 4:
        pts += rules["four_wickets"]
    elif wickets >= 3:
        pts += rules["three_wickets"]

    if qualify_overs and overs >= qualify_overs:
        econ = runs_conceded / overs
        if econ < 5:
            pts += rules["er_below_5"]
        elif econ < 6:
            pts += rules["er_below_6"]
        elif econ > 11:
            pts += rules["er_above_11"]
        elif econ > 10:
            pts += rules["er_above_10"]
        elif econ > 9:
            pts += rules["er_above_9"]

    return round(pts, 2)


# ─────────────────────────────────────────────────────────────────────────────
# PRECOMPUTE: PHASE-WISE SPLITS + LBW/BOWLED COUNTS FROM ball_by_ball
# ─────────────────────────────────────────────────────────────────────────────


def precompute_phase_data(conn):
    """
    Returns:
        bat_phase[(match_id, player)] = dict(pp_runs, pp_balls, mid_runs,
            mid_balls, death_runs, death_balls)
        bowl_phase[(match_id, player)] = dict(pp_runs, pp_balls, mid_runs,
            mid_balls, death_runs, death_balls, wkts_pp, wkts_mid, wkts_death)
        lbw_bowled[(match_id, bowler)] = count
    """
    logger.info("Precomputing phase-wise splits from ball_by_ball ...")

    bat_phase: Dict[Tuple[str, str], Dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    bowl_phase: Dict[Tuple[str, str], Dict[str, int]] = defaultdict(
        lambda: defaultdict(int)
    )
    lbw_bowled: Dict[Tuple[str, str], int] = defaultdict(int)

    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """
            SELECT match_id, over_num, batsman, bowler, runs_batsman, runs_total,
                   is_wide, is_noball, is_wicket, wicket_kind
            FROM ball_by_ball
            """
        )
        rows = cur.fetchall()

    for row in rows:
        match_id   = row["match_id"]
        over_num   = row["over_num"]
        batsman    = row["batsman"]
        bowler     = row["bowler"]
        runs_bat   = row["runs_batsman"] or 0
        runs_total = row["runs_total"] or 0
        is_wide    = row["is_wide"]
        is_noball  = row["is_noball"]
        is_wkt     = row["is_wicket"]
        wicket_kind = row["wicket_kind"]

        if over_num < PP_END:
            phase = "pp"
        elif over_num < MID_END:
            phase = "mid"
        else:
            phase = "death"

        # Batting (legal deliveries only count toward balls faced)
        if not is_wide:
            bat_key = (match_id, batsman)
            bat_phase[bat_key][f"{phase}_runs"] += runs_bat
            bat_phase[bat_key][f"{phase}_balls"] += 1

        # Bowling
        bowl_key = (match_id, bowler)
        if not is_wide and not is_noball:
            bowl_phase[bowl_key][f"{phase}_balls"] += 1
        bowl_phase[bowl_key][f"{phase}_runs"] += runs_total
        if is_wkt:
            bowl_phase[bowl_key][f"wkts_{phase}"] += 1
            if wicket_kind in ("lbw", "bowled"):
                lbw_bowled[(match_id, bowler)] += 1

    logger.info(
        "Phase precompute done — %d batting keys, %d bowling keys",
        len(bat_phase), len(bowl_phase),
    )
    return bat_phase, bowl_phase, lbw_bowled


def precompute_team_strength(conn, format_key: Optional[str] = None) -> Dict[str, float]:
    """
    Dataset-wide team batting strength, normalised 0-1.
    League-average prior — no match-specific data leakage.

    format_key given -> sirf us format ke matches se compute (Test team strength
    T20 se alag hoti hai, isliye per-format model ke liye alag baseline zaroori hai).
    """
    where_sql, params = _format_sql_filter(format_key)
    join_sql = "JOIN matches m ON m.match_id = bb.match_id" if where_sql else ""
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            f"""
            SELECT bb.batting_team,
                   SUM(bb.runs_total) AS total_runs,
                   COUNT(DISTINCT (bb.match_id, bb.innings_num)) AS innings_count
            FROM ball_by_ball bb
            {join_sql}
            {where_sql}{" AND" if where_sql else " WHERE"} bb.batting_team != ''
            GROUP BY bb.batting_team
            """,
            params,
        )
        rows = cur.fetchall()

    team_avg = {}
    for row in rows:
        team = row["batting_team"]
        total_runs = row["total_runs"] or 0
        innings_count = row["innings_count"] or 1
        team_avg[team] = total_runs / max(innings_count, 1)

    if not team_avg:
        return {}

    lo, hi = min(team_avg.values()), max(team_avg.values())
    spread = max(hi - lo, 1e-6)
    return {team: round((v - lo) / spread, 3) for team, v in team_avg.items()}


# ─────────────────────────────────────────────────────────────────────────────
# DATA LOADING
# ─────────────────────────────────────────────────────────────────────────────


def _format_sql_filter(format_key: Optional[str]) -> Tuple[str, list]:
    """
    format_key -> (SQL WHERE fragment, params) filtering matches.match_type
    (and matches.season for IPL specifically).

    format_key=None ya unrecognised -> no filter (legacy: all formats combined).
    """
    if not format_key:
        return "", []

    fk = format_key.upper()
    if fk == "IPL":
        # IPL is T20-rules but a specific competition — filter by season name
        # so other T20 leagues (BBL, PSL, ILT20, ...) don't leak in.
        return " WHERE m.match_type = %s AND m.season ILIKE %s", ["T20", "%Indian Premier League%"]
    if fk == "T20":
        # All non-IPL T20 cricket (leagues + T20Is) — IPL excluded so it
        # doesn't dominate the "generic T20" model's patterns.
        return " WHERE m.match_type IN ('T20', 'IT20') AND (m.season IS NULL OR m.season NOT ILIKE %s)", ["%Indian Premier League%"]
    if fk == "ODI":
        return " WHERE m.match_type IN ('ODI', 'ODM')", []
    if fk == "TEST":
        return " WHERE m.match_type IN ('TEST', 'MDM')", []
    return "", []


def load_chronological_rows(conn, format_key: Optional[str] = None) -> List[Dict[str, Any]]:
    """
    player_match_stats + matches join, chronological order mein.

    format_key: None -> saari formats (legacy combined-model behaviour).
                "IPL"/"T20"/"ODI"/"TEST" -> sirf us format ke matches.
    """
    where_sql, params = _format_sql_filter(format_key)
    with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            f"""
            SELECT
                pms.player_name, pms.match_id, pms.team, pms.runs, pms.balls_faced,
                pms.fours, pms.sixes, pms.got_out,
                pms.wickets, pms.runs_conceded, pms.overs_bowled, pms.maidens,
                pms.dot_balls,
                m.date, m.venue, m.is_playoff, m.team1, m.team2, m.match_type
            FROM player_match_stats pms
            JOIN matches m ON m.match_id = pms.match_id
            {where_sql}
            ORDER BY m.date ASC, pms.match_id ASC
            """,
            params,
        )
        rows = cur.fetchall()
    return [dict(r) for r in rows]


def opponent_of(row: Dict[str, Any]) -> str:
    team = row.get("team") or ""
    if team and team == row.get("team1"):
        return row.get("team2") or "Unknown"
    if team and team == row.get("team2"):
        return row.get("team1") or "Unknown"
    return "Unknown"


# ─────────────────────────────────────────────────────────────────────────────
# RUNNING HISTORY PER PLAYER (no data leakage — only past matches used)
# ─────────────────────────────────────────────────────────────────────────────


class PlayerHistory:
    """Running career snapshot for one player, updated match by match."""

    def __init__(self) -> None:
        # Batting career
        self.bat_innings = 0
        self.bat_runs = 0
        self.bat_balls = 0
        self.bat_fours = 0
        self.bat_sixes = 0
        self.bat_dismissals = 0
        self.bat_fifties = 0
        self.bat_hundreds = 0
        self.recent_scores: List[float] = []

        # Batting venue
        self.venue_runs: Dict[str, int] = defaultdict(int)
        self.venue_balls: Dict[str, int] = defaultdict(int)
        self.venue_innings: Dict[str, int] = defaultdict(int)
        self.venue_fifties: Dict[str, int] = defaultdict(int)

        # Batting phase (career totals)
        self.pp_runs = self.pp_balls = 0
        self.mid_runs = self.mid_balls = 0
        self.death_runs = self.death_balls = 0

        # Bowling career
        self.bowl_spells = 0
        self.bowl_wickets = 0
        self.bowl_runs_conceded = 0
        self.bowl_balls = 0
        self.bowl_maidens = 0
        self.bowl_dots = 0
        self.recent_wickets: List[float] = []

        # Bowling venue
        self.venue_wickets: Dict[str, int] = defaultdict(int)
        self.venue_bowl_balls: Dict[str, int] = defaultdict(int)
        self.venue_bowl_runs: Dict[str, int] = defaultdict(int)
        self.venue_bowl_innings: Dict[str, int] = defaultdict(int)

        # Bowling phase (career totals)
        self.bpp_runs = self.bpp_balls = self.bpp_wkts = 0
        self.bmid_runs = self.bmid_balls = self.bmid_wkts = 0
        self.bdeath_runs = self.bdeath_balls = self.bdeath_wkts = 0

    def batting_snapshot(self, venue: str, opp_strength: float) -> Dict[str, Any]:
        avg = self.bat_runs / max(self.bat_dismissals, 1)
        sr = (self.bat_runs * 100.0) / max(self.bat_balls, 1)
        v_runs = self.venue_runs.get(venue, 0)
        v_balls = self.venue_balls.get(venue, 0)

        pp_sr = (self.pp_runs * 100.0) / max(self.pp_balls, 1) if self.pp_balls else sr
        pp_avg = self.pp_runs / max(self.bat_innings, 1) if self.pp_balls else avg * 0.8
        mid_sr = (self.mid_runs * 100.0) / max(self.mid_balls, 1) if self.mid_balls else sr
        mid_avg = self.mid_runs / max(self.bat_innings, 1) if self.mid_balls else avg
        death_sr = (self.death_runs * 100.0) / max(self.death_balls, 1) if self.death_balls else sr
        death_avg = self.death_runs / max(self.bat_innings, 1) if self.death_balls else avg * 0.7

        r5 = self.recent_scores[:5]
        r10 = self.recent_scores[:10]

        return {
            "career_avg": round(avg, 2),
            "career_sr": round(sr, 2),
            "career_matches": self.bat_innings,
            "career_runs": self.bat_runs,
            "career_fours": self.bat_fours,
            "career_sixes": self.bat_sixes,
            "career_fifties": self.bat_fifties,
            "career_hundreds": self.bat_hundreds,
            "recent_scores": r10,
            "form_rating": min(10.0, max(0.0, (sum(r5) / max(len(r5), 1)) / 6.0)),
            "consistency_rating": min(
                10.0, max(0.0, 10.0 - (np.std(r10) / 10.0 if len(r10) >= 2 else 5.0))
            ),
            "venue_avg": round(v_runs / max(self.venue_innings.get(venue, 0), 1), 2)
            if self.venue_innings.get(venue, 0) else avg,
            "venue_sr": round((v_runs * 100.0) / max(v_balls, 1), 2) if v_balls else sr,
            "venue_matches": self.venue_innings.get(venue, 0),
            "venue_fifties": self.venue_fifties.get(venue, 0),
            "pp_sr": round(pp_sr, 2),
            "pp_avg": round(pp_avg, 2),
            "mid_sr": round(mid_sr, 2),
            "mid_avg": round(mid_avg, 2),
            "death_sr": round(death_sr, 2),
            "death_avg": round(death_avg, 2),
            "opposition_strength": opp_strength,
        }

    def bowling_snapshot(self, venue: str, opp_strength: float) -> Dict[str, Any]:
        overs = self.bowl_balls / 6.0
        eco = self.bowl_runs_conceded / max(overs, 0.1)
        wpm = self.bowl_wickets / max(self.bowl_spells, 1)
        v_balls = self.venue_bowl_balls.get(venue, 0)
        v_runs = self.venue_bowl_runs.get(venue, 0)
        v_overs = v_balls / 6.0

        pp_overs = self.bpp_balls / 6.0
        mid_overs = self.bmid_balls / 6.0
        death_overs = self.bdeath_balls / 6.0
        pp_eco = self.bpp_runs / max(pp_overs, 0.1) if self.bpp_balls else eco
        mid_eco = self.bmid_runs / max(mid_overs, 0.1) if self.bmid_balls else eco
        death_eco = self.bdeath_runs / max(death_overs, 0.1) if self.bdeath_balls else eco
        pp_wr = self.bpp_wkts / max(pp_overs, 0.1) if self.bpp_balls else wpm
        mid_wr = self.bmid_wkts / max(mid_overs, 0.1) if self.bmid_balls else wpm
        death_wr = self.bdeath_wkts / max(death_overs, 0.1) if self.bdeath_balls else wpm

        r5w = self.recent_wickets[:5]
        r10w = self.recent_wickets[:10]

        return {
            "career_wickets_per_match": round(wpm, 3),
            "career_economy": round(eco, 2),
            "career_matches": self.bowl_spells,
            "career_wickets": self.bowl_wickets,
            "career_avg": round(self.bowl_runs_conceded / max(self.bowl_wickets, 1), 2),
            "avg_maidens": round(self.bowl_maidens / max(self.bowl_spells, 1), 3),
            "recent_wickets": r10w,
            "form_rating": min(10.0, max(0.0, sum(r5w) * 2.0)),
            "consistency_rating": min(
                10.0, max(0.0, 10.0 - (np.std(r10w) * 2 if len(r10w) >= 2 else 5.0))
            ),
            "venue_wickets_per_match": round(
                self.venue_wickets.get(venue, 0) / max(self.venue_bowl_innings.get(venue, 0), 1), 3
            ) if self.venue_bowl_innings.get(venue, 0) else wpm,
            "venue_economy": round(v_runs / max(v_overs, 0.1), 2) if v_overs else eco,
            "venue_matches": self.venue_bowl_innings.get(venue, 0),
            "venue_dot_pct": round(self.bowl_dots / max(self.bowl_balls, 1), 3),
            "pp_economy": round(pp_eco, 2),
            "pp_wickets_rate": round(pp_wr, 3),
            "mid_economy": round(mid_eco, 2),
            "mid_wickets_rate": round(mid_wr, 3),
            "death_economy": round(death_eco, 2),
            "death_wickets_rate": round(death_wr, 3),
            "opposition_batting_strength": opp_strength,
        }

    def update_batting(self, runs: int, balls: int, fours: int, sixes: int, got_out: int,
                        venue: str, phase: Dict[str, int]) -> None:
        self.bat_innings += 1
        self.bat_runs += runs
        self.bat_balls += balls
        self.bat_fours += fours
        self.bat_sixes += sixes
        self.bat_dismissals += got_out
        if 50 <= runs < 100:
            self.bat_fifties += 1
            self.venue_fifties[venue] += 1
        elif runs >= 100:
            self.bat_hundreds += 1
        self.recent_scores.insert(0, float(runs))
        self.venue_runs[venue] += runs
        self.venue_balls[venue] += balls
        self.venue_innings[venue] += 1

        self.pp_runs += phase.get("pp_runs", 0)
        self.pp_balls += phase.get("pp_balls", 0)
        self.mid_runs += phase.get("mid_runs", 0)
        self.mid_balls += phase.get("mid_balls", 0)
        self.death_runs += phase.get("death_runs", 0)
        self.death_balls += phase.get("death_balls", 0)

    def update_bowling(self, wickets: int, runs_conceded: int, balls: int, maidens: int,
                        dots: int, venue: str, phase: Dict[str, int]) -> None:
        self.bowl_spells += 1
        self.bowl_wickets += wickets
        self.bowl_runs_conceded += runs_conceded
        self.bowl_balls += balls
        self.bowl_maidens += maidens
        self.bowl_dots += dots
        self.recent_wickets.insert(0, float(wickets))
        self.venue_wickets[venue] += wickets
        self.venue_bowl_balls[venue] += balls
        self.venue_bowl_runs[venue] += runs_conceded
        self.venue_bowl_innings[venue] += 1

        self.bpp_runs += phase.get("pp_runs", 0)
        self.bpp_balls += phase.get("pp_balls", 0)
        self.bpp_wkts += phase.get("wkts_pp", 0)
        self.bmid_runs += phase.get("mid_runs", 0)
        self.bmid_balls += phase.get("mid_balls", 0)
        self.bmid_wkts += phase.get("wkts_mid", 0)
        self.bdeath_runs += phase.get("death_runs", 0)
        self.bdeath_balls += phase.get("death_balls", 0)
        self.bdeath_wkts += phase.get("wkts_death", 0)


# ─────────────────────────────────────────────────────────────────────────────
# BUILD TRAINING ARRAYS
# ─────────────────────────────────────────────────────────────────────────────


def format_sample_weight(match_type: Optional[str]) -> float:
    """
    T20 fantasy app ke liye format-relevance weight.
    T20/IT20 samples ko full weight, ODI ko medium, Test/multi-day ko kam —
    taaki Test-match batting/bowling patterns T20 predictions ko dilute na karein.
    """
    mt = (match_type or "T20").upper()
    if mt in ("T20", "IT20"):
        return 1.0
    if mt in ("ODI", "ODM"):
        return 0.6
    if mt in ("TEST", "MDM"):
        return 0.35
    return 0.5


def build_training_data(min_innings: int = 5, format_key: Optional[str] = None):
    """PostgreSQL se data load karo, training arrays banao.

    format_key: None -> combined/all-formats (legacy). "IPL"/"T20"/"ODI"/"TEST"
                -> sirf us format ke matches par train hota hai.
    """
    conn = get_connection()
    try:
        # Phase precompute pura ball_by_ball se hota hai (cheap dict lookups,
        # sirf format-filtered match_ids hi baad mein use honge) — team
        # strength format-specific hona chahiye (Test XI ki strength T20 se
        # alag hoti hai).
        bat_phase, bowl_phase, lbw_bowled = precompute_phase_data(conn)
        team_strength = precompute_team_strength(conn, format_key=format_key)
        rows = load_chronological_rows(conn, format_key=format_key)
    finally:
        release_connection(conn)

    logger.info("Loaded %d player-match rows from DB (format=%s)", len(rows), format_key or "ALL")

    histories: Dict[str, PlayerHistory] = defaultdict(PlayerHistory)
    X_bat_list, y_bat_list, w_bat_list = [], [], []
    X_bowl_list, y_bowl_list, w_bowl_list = [], [], []

    for r in rows:
        player = r["player_name"]
        match_id = r["match_id"]
        venue = r["venue"] or "Unknown"
        match_type = r.get("match_type") or "T20"
        hist = histories[player]
        opp = opponent_of(r)
        opp_strength = team_strength.get(opp, 0.5)
        pitch_type = get_venue_pitch_type(venue, match_type)
        ctx = MatchContext(venue_name=venue, pitch_type=pitch_type, is_playoff=bool(r["is_playoff"]))
        # Dedicated per-format model -> every row is already the same format,
        # no need to down-weight; legacy combined model still uses format_sample_weight.
        sample_weight = 1.0 if format_key else format_sample_weight(match_type)

        bphase = bat_phase.get((match_id, player), {})
        blphase = bowl_phase.get((match_id, player), {})

        # ---- batting sample (uses history BEFORE this match) ----
        if r["balls_faced"] and r["balls_faced"] > 0 and hist.bat_innings >= min_innings:
            snap = hist.batting_snapshot(venue, opp_strength)
            feats = extract_batting_features(snap, ctx, match_type=match_type)
            X_bat_list.append(build_batting_vector(feats)[0])
            y_bat_list.append(
                compute_batting_points(
                    r["runs"] or 0, r["balls_faced"] or 0,
                    r["fours"] or 0, r["sixes"] or 0, r["got_out"] or 0,
                    match_type=match_type,
                )
            )
            w_bat_list.append(sample_weight)

        # ---- bowling sample (uses history BEFORE this match) ----
        if r["overs_bowled"] and r["overs_bowled"] > 0 and hist.bowl_spells >= min_innings:
            snap = hist.bowling_snapshot(venue, opp_strength)
            feats = extract_bowling_features(snap, ctx, match_type=match_type)
            X_bowl_list.append(build_bowling_vector(feats)[0])
            y_bowl_list.append(
                compute_bowling_points(
                    r["wickets"] or 0, r["runs_conceded"] or 0, r["overs_bowled"] or 0.0,
                    r["maidens"] or 0, r["dot_balls"] or 0,
                    lbw_bowled.get((match_id, player), 0),
                    match_type=match_type,
                )
            )
            w_bowl_list.append(sample_weight)

        # ---- now update history with this match's actual outcome ----
        if r["balls_faced"] and r["balls_faced"] > 0:
            hist.update_batting(
                r["runs"] or 0, r["balls_faced"] or 0, r["fours"] or 0,
                r["sixes"] or 0, r["got_out"] or 0, venue, bphase,
            )
        if r["overs_bowled"] and r["overs_bowled"] > 0:
            balls = int(round((r["overs_bowled"] or 0) * 6))
            hist.update_bowling(
                r["wickets"] or 0, r["runs_conceded"] or 0, balls,
                r["maidens"] or 0, r["dot_balls"] or 0, venue, blphase,
            )

    X_bat = np.array(X_bat_list, dtype=np.float32)
    y_bat = np.array(y_bat_list, dtype=np.float32)
    w_bat = np.array(w_bat_list, dtype=np.float32)
    X_bowl = np.array(X_bowl_list, dtype=np.float32)
    y_bowl = np.array(y_bowl_list, dtype=np.float32)
    w_bowl = np.array(w_bowl_list, dtype=np.float32)

    logger.info("Batting samples: %d  |  Bowling samples: %d", len(y_bat), len(y_bowl))
    return X_bat, y_bat, w_bat, X_bowl, y_bowl, w_bowl


# ─────────────────────────────────────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────────────────────────────────────


def train_one_format(format_key: Optional[str], min_innings: int, do_eval: bool, test_frac: float) -> bool:
    """
    Train (+ optionally eval) one model — either a dedicated format model
    (format_key in MODEL_FORMATS) or the legacy combined model (format_key=None).

    Returns True on success, False if too few samples to train on.
    """
    label = format_key or "ALL (combined, legacy)"
    print(f"\n  📥 [{label}] Real match data se features build ho rahe hain (phase-wise + opposition)...")
    X_bat, y_bat, w_bat, X_bowl, y_bowl, w_bowl = build_training_data(
        min_innings=min_innings, format_key=format_key
    )

    if len(y_bat) < 20 or len(y_bowl) < 20:
        print(f"  ⚠️  [{label}] Bahut kam samples mile (bat={len(y_bat)}, bowl={len(y_bowl)}).")
        print(f"     --min-innings ki value kam karke try karo (e.g. --min-innings 2), ya isse skip karo.\n")
        return False

    if do_eval:
        n_bat_test = max(int(len(y_bat) * test_frac), 1)
        n_bowl_test = max(int(len(y_bowl) * test_frac), 1)
        rng = np.random.default_rng(42)
        bat_idx = rng.permutation(len(y_bat))
        bowl_idx = rng.permutation(len(y_bowl))

        X_bat_train, X_bat_test = X_bat[bat_idx[n_bat_test:]], X_bat[bat_idx[:n_bat_test]]
        y_bat_train, y_bat_test = y_bat[bat_idx[n_bat_test:]], y_bat[bat_idx[:n_bat_test]]
        w_bat_train = w_bat[bat_idx[n_bat_test:]]
        X_bowl_train, X_bowl_test = X_bowl[bowl_idx[n_bowl_test:]], X_bowl[bowl_idx[:n_bowl_test]]
        y_bowl_train, y_bowl_test = y_bowl[bowl_idx[n_bowl_test:]], y_bowl[bowl_idx[:n_bowl_test]]
        w_bowl_train = w_bowl[bowl_idx[n_bowl_test:]]
    else:
        X_bat_train, y_bat_train, w_bat_train = X_bat, y_bat, w_bat
        X_bowl_train, y_bowl_train, w_bowl_train = X_bowl, y_bowl, w_bowl

    print(f"  🏋️  [{label}] Training ({len(y_bat_train)} batting, {len(y_bowl_train)} bowling samples)...")
    model = CricketModel()
    model.train(
        X_bat=X_bat_train, y_bat=y_bat_train, w_bat=w_bat_train,
        X_bowl=X_bowl_train, y_bowl=y_bowl_train, w_bowl=w_bowl_train,
        verbose=True,
    )

    if format_key:
        bat_path, bowl_path = model_paths_for_format(format_key)
        model.save(bat_path=bat_path, bowl_path=bowl_path)
    else:
        model.save()  # legacy default paths (batting_xgb.pkl / bowling_xgb.pkl)

    if do_eval:
        print(f"  📊 [{label}] Holdout evaluation:")
        results = model.evaluate(X_bat=X_bat_test, y_bat=y_bat_test, X_bowl=X_bowl_test, y_bowl=y_bowl_test)
        for kind, m in results.items():
            print(
                f"     {kind:<8} RMSE={m.get('rmse', float('nan')):.3f}  "
                f"R²={m.get('r2', float('nan')):.3f}  (n={m.get('samples')})"
            )
    return True


def main() -> None:
    ap = argparse.ArgumentParser(description="Train Cricket AI models on REAL imported data (v3.1 — PostgreSQL)")
    ap.add_argument("--format", type=str, default=None,
                     choices=["ipl", "t20", "odi", "test", "all"],
                     help="Train a dedicated per-format model (ipl/t20/odi/test), "
                          "'all' trains all 4, or omit for the legacy combined model.")
    ap.add_argument("--min-innings", type=int, default=5,
                     help="Min past innings/spells before a player is used (default: 5). "
                          "ODI/TEST have less data — consider --min-innings 2-3 for those.")
    ap.add_argument("--eval", action="store_true",
                     help="Hold out a test split for RMSE/R2 evaluation after training")
    ap.add_argument("--test-frac", type=float, default=0.15,
                     help="Holdout fraction for --eval (default: 0.15)")
    args = ap.parse_args()

    print("\n" + "═" * 64)
    print("  Cricket AI — REAL DATA Training v3.1 (PostgreSQL)")
    print("═" * 64)

    if args.format == "all":
        formats_to_run = list(MODEL_FORMATS)  # ("IPL", "T20", "ODI", "TEST")
    elif args.format:
        formats_to_run = [args.format.upper()]
    else:
        formats_to_run = [None]  # legacy combined model

    results = {}
    for fmt in formats_to_run:
        results[fmt or "ALL"] = train_one_format(
            format_key=fmt, min_innings=args.min_innings,
            do_eval=args.eval, test_frac=args.test_frac,
        )

    print("\n" + "═" * 64)
    if len(formats_to_run) > 1:
        print("  Summary:")
        for fmt, ok in results.items():
            print(f"    {fmt:<6} {'✅ trained' if ok else '⚠️  skipped (too few samples)'}")
    print("═" * 64 + "\n")


if __name__ == "__main__":
    main()
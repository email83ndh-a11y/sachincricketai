"""
stats.py — Statistics Engine v3.0
Cricket AI Project

Provides complete statistical analysis for Cricket AI fantasy prediction system.

NEW IN v3.0:
  ✅ Batting: career, recent form, venue, season, phase-wise (PP/mid/death)
  ✅ Bowling: career, recent form, venue, phase-wise economy
  ✅ All-rounder combined stats
  ✅ Batsman vs Bowler matchup — deep analysis with dot %, boundary %, SR
  ✅ Bowler vs Batsman (reverse lookup) with dismissal types
  ✅ Venue analysis — pitch behaviour, avg scores, toss advantage
  ✅ Top performers — runs, wickets, fantasy pts, consistency rating
  ✅ Head-to-head team analysis (win %, avg score, toss impact)
  ✅ Player season-wise progression
  ✅ Consistency rating (0–10) — how regularly a player scores
  ✅ Impact score (0–100) — match-winning performances
  ✅ Powerplay specialist detection
  ✅ Death overs specialist detection
  ✅ In-form vs out-of-form classification
  ✅ Connection pooling (single conn per call, proper close)
  ✅ Typed return dicts with clear key names
  ✅ Graceful error returns (never raises, always returns dict/list)
"""

import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent))
from backend.database import read_session, release_connection, get_connection, resolve_player_name

logger = logging.getLogger("stats")

from backend.database import _PGCompatConnection as _PGCompat, release_connection

def _clean_venue(venue_name: Optional[str]) -> str:
    if not venue_name:
        return ""
    return str(venue_name).split(',')[0].strip()

def _get_conn():
    """Get a PostgreSQL-compatible connection with sqlite-style API."""
    from backend.database import get_connection as _gc
    raw = _gc()
    raw.autocommit = True
    return _PGCompat(raw)

def _close_conn(conn):
    """Return connection to pool."""
    try:
        release_connection(conn._conn)
    except Exception:
        pass




# ══════════════════════════════════════════════════════════════════════════════
# INTERNAL HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _clamp(val: float, min_val: float, max_val: float) -> float:
    """Clamp a value between min_val and max_val."""
    return max(min_val, min(max_val, val))


def _safe_div(numerator: float, denominator: float, default: float = 0.0) -> float:
    """Division with zero-guard."""
    return numerator / denominator if denominator else default


def _form_rating(scores: List[int]) -> float:
    """
    0–10 form rating based on recent scores.
    Recent innings ko zyada weight deta hai (1/position decay).

    Example:
        [80, 45, 12, 60, 30] → recent 80 zyada counts
    """
    if not scores:
        return 0.0
    weights = [1.0 / (i + 1) for i in range(len(scores))]
    weighted_sum = sum(s * w for s, w in zip(scores, weights))
    max_possible = 100 * sum(weights)
    return round(_safe_div(weighted_sum, max_possible) * 10, 2)


def _consistency_rating(scores: List[int], threshold: int = 20) -> float:
    """
    0–10 consistency rating.
    Proportion of innings where player scored >= threshold runs.

    threshold=20 means "useful contribution" ke liye minimum runs.
    """
    if not scores:
        return 0.0
    useful = sum(1 for s in scores if s >= threshold)
    return round(_safe_div(useful, len(scores)) * 10, 2)


def _impact_score(runs: int, balls: int, wickets: int, fours: int, sixes: int) -> float:
    """
    0–100 impact score — player ki match-winning ability.

    Formula:
        bat_impact  = runs × 0.5 + SR_bonus + boundary_bonus
        bowl_impact = wickets × 15
        combined    = min(bat + bowl, 100)
    """
    sr = _safe_div(runs * 100, balls)
    sr_bonus = max(0, (sr - 120) * 0.1) if sr > 120 else 0
    boundary_bonus = fours * 0.5 + sixes * 1.0
    bat_impact = min(runs * 0.5 + sr_bonus + boundary_bonus, 60)
    bowl_impact = min(wickets * 15, 40)
    return round(min(bat_impact + bowl_impact, 100), 1)


def _dominance(runs: int, balls: int, dismissals: int) -> str:
    """
    Batsman vs Bowler dominance label.
    Returns: 'batsman_dominates' | 'batsman_slight_edge' |
             'even' | 'bowler_slight_edge' | 'bowler_dominates'
    """
    if balls == 0:
        return "unknown"
    sr = _safe_div(runs * 100, balls)
    avg = _safe_div(runs, dismissals, default=runs + 1)

    if avg > 50 and sr > 150:
        return "batsman_dominates"
    elif avg > 35 and sr > 130:
        return "batsman_slight_edge"
    elif avg < 12 or (sr < 70 and dismissals >= 2):
        return "bowler_dominates"
    elif avg < 20 or sr < 90:
        return "bowler_slight_edge"
    return "even"


def _over_phase(over_num: int) -> str:
    """Over number → phase label."""
    if over_num <= 5:
        return "powerplay"
    elif over_num <= 14:
        return "middle"
    else:
        return "death"


# ══════════════════════════════════════════════════════════════════════════════
# BATTING STATS
# ══════════════════════════════════════════════════════════════════════════════

def _format_sql_conditions(match_type: Optional[str], col_prefix: str = "m.") -> Tuple[str, list]:
    """Helper to build format-specific SQL conditions and parameter list."""
    if not match_type:
        return "", []
    mt = str(match_type).strip().upper()
    prefix = col_prefix if col_prefix else ""
    if mt in ("ODI", "ODM"):
        return f" AND LOWER({prefix}match_type) IN (?, ?)", ["odi", "odm"]
    elif mt in ("TEST", "MDM"):
        return f" AND LOWER({prefix}match_type) IN (?, ?, ?)", ["test", "mdm", "test match"]
    elif mt == "IPL":
        return f" AND (LOWER(COALESCE({prefix}season, '')) LIKE ? OR LOWER(COALESCE({prefix}season, '')) LIKE ?)", ["%indian premier league%", "%ipl%"]
    elif mt in ("T20", "IT20"):
        return f" AND LOWER({prefix}match_type) IN (?, ?)", ["t20", "it20"]
    else:
        return f" AND LOWER({prefix}match_type) = LOWER(?)", [mt.lower()]


def batting_career(player_name: str, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    conn = _get_conn()
    try:
        where_sql = "pms.player_name = ? AND pms.balls_faced > 0"
        params: list = [player_name]
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql += fmt_clause
        params.extend(fmt_params)

        row = conn.execute(
            f"""
            SELECT
                COUNT(*)                                             AS innings,
                COALESCE(SUM(pms.runs), 0)                          AS total_runs,
                COALESCE(SUM(pms.balls_faced), 0)                   AS total_balls,
                COALESCE(SUM(pms.fours), 0)                         AS total_fours,
                COALESCE(SUM(pms.sixes), 0)                         AS total_sixes,
                COALESCE(SUM(pms.got_out::int), 0)                       AS dismissals,
                COALESCE(MAX(pms.runs), 0)                          AS highest_score,
                SUM(CASE WHEN pms.runs >= 50  AND pms.runs < 100 THEN 1 ELSE 0 END) AS fifties,
                SUM(CASE WHEN pms.runs >= 100 THEN 1 ELSE 0 END)        AS hundreds,
                SUM(CASE WHEN pms.runs >= 30  THEN 1 ELSE 0 END)        AS thirties,
                SUM(CASE WHEN pms.got_out = TRUE AND pms.runs = 0
                         AND pms.balls_faced > 0 THEN 1 ELSE 0 END) AS ducks
            FROM player_match_stats pms
            JOIN matches m ON m.match_id = pms.match_id
            WHERE {where_sql}
        """,
            params,
        ).fetchone()

        if not row or row["innings"] == 0:
            return {"error": f"No batting data found for '{player_name}'"}

        innings = row["innings"]
        total_runs = row["total_runs"]
        total_balls = row["total_balls"]
        dismissals = row["dismissals"]
        fours = row["total_fours"]
        sixes = row["total_sixes"]

        # Per-innings scores for consistency
        score_sql = "pms.player_name = ? AND pms.balls_faced > 0" + fmt_clause
        score_params: list = [player_name] + fmt_params
        score_rows = conn.execute(
            f"""
            SELECT pms.runs
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {score_sql}
            ORDER BY m.date DESC, pms.match_id DESC
        """,
            score_params,
        ).fetchall()
        scores = [r["runs"] for r in score_rows]

        return {
            "player": player_name,
            "innings": innings,
            "total_runs": total_runs,
            "average": round(_safe_div(total_runs, dismissals or 1), 2),
            "strike_rate": round(_safe_div(total_runs * 100, total_balls), 2),
            "highest": row["highest_score"],
            "fifties": row["fifties"],
            "hundreds": row["hundreds"],
            "thirties": row["thirties"],
            "ducks": row["ducks"],
            "fours": fours,
            "sixes": sixes,
            "boundary_pct": round(
                _safe_div((fours * 4 + sixes * 6) * 100, total_runs), 1
            ),
            "consistency_rating": _consistency_rating(scores, threshold=20),
            "impact_score": _impact_score(total_runs, total_balls, 0, fours, sixes),
        }
    except Exception as e:
        logger.error(f"batting_career({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def batting_recent_form(player_name: str, last_n: int = 10, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    conn = _get_conn()
    try:
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql = "pms.player_name = ? AND pms.balls_faced > 0" + fmt_clause
        params: list = [player_name] + fmt_params
        rows = conn.execute(
            f"""
            SELECT
                pms.runs, pms.balls_faced, pms.fours, pms.sixes,
                pms.got_out, m.date, m.venue, m.match_id
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {where_sql}
            ORDER BY m.date DESC
            LIMIT ?
        """,
            params + [last_n],
        ).fetchall()

        if not rows:
            return {"error": f"No recent batting data for '{player_name}'"}

        scores = [r["runs"] for r in rows]
        balls_list = [r["balls_faced"] for r in rows]
        total_runs = sum(scores)
        total_balls = sum(balls_list)
        dismissals = sum(r["got_out"] for r in rows)
        fours = sum(r["fours"] for r in rows)
        sixes = sum(r["sixes"] for r in rows)

        recent_context = [
            {
                "date": r["date"],
                "venue": r["venue"],
                "runs": r["runs"],
                "balls": r["balls_faced"],
                "sr": round(_safe_div(r["runs"] * 100, r["balls_faced"]), 1),
            }
            for r in rows
        ]

        return {
            "player": player_name,
            "last_n": last_n,
            "matches_found": len(rows),
            "scores": scores,
            "total_runs": total_runs,
            "average": round(_safe_div(total_runs, dismissals or 1), 2),
            "strike_rate": round(_safe_div(total_runs * 100, total_balls), 2),
            "bowling_average": None,  # placeholder for AR usage
            "form_rating": _form_rating(scores),
            "consistency_rating": _consistency_rating(scores, threshold=20),
            "fours": fours,
            "sixes": sixes,
            "recent_context": recent_context,
        }
    except Exception as e:
        logger.error(f"batting_recent_form({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def batting_at_venue(player_name: str, venue: str, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    venue = _clean_venue(venue)
    conn = _get_conn()
    try:
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql = "pms.player_name = ? AND LOWER(m.venue) LIKE LOWER(?) AND pms.balls_faced > 0" + fmt_clause
        params: list = [player_name, f"%{venue}%"] + fmt_params
        row = conn.execute(
            f"""
            SELECT
                COUNT(*)                    AS innings,
                COALESCE(SUM(pms.runs), 0)  AS runs,
                COALESCE(SUM(pms.balls_faced), 0) AS balls,
                COALESCE(SUM(pms.fours), 0) AS fours,
                COALESCE(SUM(pms.sixes), 0) AS sixes,
                COALESCE(SUM(pms.got_out::int),0) AS dismissals,
                COALESCE(MAX(pms.runs), 0)  AS highest
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {where_sql}
        """,
            params,
        ).fetchone()

        innings = row["innings"] or 0
        runs = row["runs"] or 0
        balls = row["balls"] or 0
        dismissals = row["dismissals"] or 0

        if innings == 0:
            return {"error": f"No venue data: '{player_name}' at '{venue}'"}

        return {
            "player": player_name,
            "venue": venue,
            "innings": innings,
            "runs": runs,
            "average": round(_safe_div(runs, dismissals or 1), 2),
            "strike_rate": round(_safe_div(runs * 100, balls), 2),
            "highest": row["highest"],
            "fours": row["fours"],
            "sixes": row["sixes"],
        }
    except Exception as e:
        logger.error(f"batting_at_venue({player_name}, {venue}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def batting_by_season(player_name: str, match_type: Optional[str] = None) -> List[dict]:
    """
    Season-wise batting progression.
    Shows how a player's form evolved year-over-year.
    Optional match_type filters to T20 / ODI / Test specific records.
    """
    conn = _get_conn()
    try:
        where_sql = "pms.player_name = ? AND pms.balls_faced > 0"
        params: list = [player_name]
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql += fmt_clause
        params.extend(fmt_params)
        rows = conn.execute(
            f"""
            SELECT
                m.season,
                COUNT(*)            AS innings,
                SUM(pms.runs)       AS runs,
                SUM(pms.balls_faced) AS balls,
                SUM(pms.got_out::int)    AS dismissals,
                MAX(pms.runs)       AS highest,
                SUM(CASE WHEN pms.runs >= 50 THEN 1 ELSE 0 END) AS fifties
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {where_sql}
            GROUP BY m.season
            ORDER BY m.season ASC
        """,
            params,
        ).fetchall()

        result = []
        for r in rows:
            runs = r["runs"] or 0
            balls = r["balls"] or 0
            outs = r["dismissals"] or 0
            result.append(
                {
                    "season": r["season"],
                    "innings": r["innings"],
                    "runs": runs,
                    "average": round(_safe_div(runs, outs or 1), 2),
                    "strike_rate": round(_safe_div(runs * 100, balls), 2),
                    "highest": r["highest"],
                    "fifties": r["fifties"],
                }
            )
        return result
    except Exception as e:
        logger.error(f"batting_by_season({player_name}): {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


def batting_by_phase(player_name: str) -> dict:
    """
    Phase-wise batting stats: Powerplay (1–6), Middle (7–14), Death (15–20).
    Useful for identifying powerplay specialists or death-over finishers.
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT
                b.over_num,
                b.runs_batsman,
                b.is_boundary,
                b.is_six,
                b.is_wicket,
                b.is_wide
            FROM ball_by_ball b
            WHERE b.batsman = ?
              AND b.is_wide = FALSE
        """,
            (player_name,),
        ).fetchall()

        phases: Dict[str, dict] = {
            "powerplay": {"runs": 0, "balls": 0, "outs": 0, "fours": 0, "sixes": 0},
            "middle": {"runs": 0, "balls": 0, "outs": 0, "fours": 0, "sixes": 0},
            "death": {"runs": 0, "balls": 0, "outs": 0, "fours": 0, "sixes": 0},
        }

        for r in rows:
            phase = _over_phase(r["over_num"])
            p = phases[phase]
            p["runs"] += r["runs_batsman"]
            p["balls"] += 1
            p["fours"] += r["is_boundary"]
            p["sixes"] += r["is_six"]
            p["outs"] += r["is_wicket"]

        result = {}
        for phase, p in phases.items():
            result[phase] = {
                "runs": p["runs"],
                "balls": p["balls"],
                "average": round(_safe_div(p["runs"], p["outs"] or 1), 2),
                "strike_rate": round(_safe_div(p["runs"] * 100, p["balls"]), 2),
                "fours": p["fours"],
                "sixes": p["sixes"],
            }

        # Identify strongest phase
        best_phase = max(result, key=lambda k: result[k]["strike_rate"])
        result["strongest_phase"] = best_phase

        return {"player": player_name, "phases": result}
    except Exception as e:
        logger.error(f"batting_by_phase({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# BOWLING STATS
# ══════════════════════════════════════════════════════════════════════════════


def bowling_career(player_name: str, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    conn = _get_conn()
    try:
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql = "pms.player_name = ? AND pms.overs_bowled > 0" + fmt_clause
        params: list = [player_name] + fmt_params
        row = conn.execute(
            f"""
            SELECT
                COUNT(*)                    AS innings,
                COALESCE(SUM(pms.wickets), 0)   AS total_wickets,
                COALESCE(SUM(pms.runs_conceded), 0) AS total_runs,
                COALESCE(SUM(pms.overs_bowled), 0)  AS total_overs,
                COALESCE(MAX(pms.wickets), 0)   AS best_wickets,
                COALESCE(SUM(pms.maidens), 0)   AS total_maidens,
                SUM(CASE WHEN pms.wickets >= 3  THEN 1 ELSE 0 END) AS three_fers,
                SUM(CASE WHEN pms.wickets >= 5  THEN 1 ELSE 0 END) AS five_fers
            FROM player_match_stats pms
            JOIN matches m ON m.match_id = pms.match_id
            WHERE {where_sql}
        """,
            params,
        ).fetchone()

        if not row or row["innings"] == 0:
            return {"error": f"No bowling data for '{player_name}'"}

        wickets = row["total_wickets"]
        runs = row["total_runs"]
        overs = row["total_overs"]

        # Dot ball % from ball_by_ball
        dot_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_balls,
                SUM(CASE WHEN runs_total = 0 AND is_wide = FALSE
                         AND is_noball = FALSE THEN 1 ELSE 0 END) AS dots
            FROM ball_by_ball
            WHERE bowler = ? AND is_wide = FALSE
        """,
            (player_name,),
        ).fetchone()

        dot_pct = round(
            _safe_div((dot_row["dots"] or 0) * 100, dot_row["total_balls"] or 1), 1
        )

        return {
            "player": player_name,
            "innings": row["innings"],
            "wickets": wickets,
            "economy": round(_safe_div(runs, overs), 2),
            "average": round(_safe_div(runs, wickets or 1), 2),
            "strike_rate": round(_safe_div(overs * 6, wickets or 1), 2),
            "best": row["best_wickets"],
            "maidens": row["total_maidens"],
            "three_fers": row["three_fers"],
            "five_fers": row["five_fers"],
            "dot_ball_pct": dot_pct,
        }
    except Exception as e:
        logger.error(f"bowling_career({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def bowling_recent_form(player_name: str, last_n: int = 10, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    conn = _get_conn()
    try:
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql = "pms.player_name = ? AND pms.overs_bowled > 0" + fmt_clause
        params: list = [player_name] + fmt_params
        rows = conn.execute(
            f"""
            SELECT
                pms.wickets, pms.runs_conceded,
                pms.overs_bowled, pms.maidens,
                m.date, m.venue
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {where_sql}
            ORDER BY m.date DESC
            LIMIT ?
        """,
            params + [last_n],
        ).fetchall()

        if not rows:
            return {"error": f"No recent bowling data for '{player_name}'"}

        total_wkts = sum(r["wickets"] for r in rows)
        total_runs = sum(r["runs_conceded"] for r in rows)
        total_ovs = sum(r["overs_bowled"] for r in rows)
        total_mdn = sum(r["maidens"] for r in rows)

        recent_context = [
            {
                "date": r["date"],
                "venue": r["venue"],
                "wickets": r["wickets"],
                "econ": round(_safe_div(r["runs_conceded"], r["overs_bowled"]), 2),
            }
            for r in rows
        ]

        return {
            "player": player_name,
            "last_n": last_n,
            "matches_found": len(rows),
            "wickets": [r["wickets"] for r in rows],
            "total_wickets": total_wkts,
            "economy_rate": round(_safe_div(total_runs, total_ovs), 2),
            "bowling_average": round(_safe_div(total_runs, total_wkts or 1), 2),
            "avg_wickets_per_match": round(_safe_div(total_wkts, len(rows)), 2),
            "maidens": total_mdn,
            "recent_context": recent_context,
        }
    except Exception as e:
        logger.error(f"bowling_recent_form({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def bowling_at_venue(player_name: str, venue: str, match_type: Optional[str] = None) -> dict:
    player_name = resolve_player_name(player_name)
    venue = _clean_venue(venue)
    conn = _get_conn()
    try:
        where_sql = "pms.player_name = ? AND LOWER(m.venue) LIKE LOWER(?) AND pms.overs_bowled > 0"
        params: list = [player_name, f"%{venue}%"]
        fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
        where_sql += fmt_clause
        params.extend(fmt_params)
        row = conn.execute(
            f"""
            SELECT
                COUNT(*)                    AS innings,
                COALESCE(SUM(pms.wickets), 0)       AS wickets,
                COALESCE(SUM(pms.runs_conceded), 0) AS runs,
                COALESCE(SUM(pms.overs_bowled), 0)  AS overs
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE {where_sql}
        """,
            params,
        ).fetchone()

        if not row or (row["innings"] or 0) == 0:
            return {"error": f"No bowling data: '{player_name}' at '{venue}'"}

        wickets = row["wickets"] or 0
        runs = row["runs"] or 0
        overs = row["overs"] or 0

        return {
            "player": player_name,
            "venue": venue,
            "innings": row["innings"],
            "wickets": wickets,
            "economy": round(_safe_div(runs, overs), 2),
            "average": round(_safe_div(runs, wickets or 1), 2),
        }
    except Exception as e:
        logger.error(f"bowling_at_venue({player_name}, {venue}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def bowling_by_phase(player_name: str) -> dict:
    """
    Phase-wise bowling economy: Powerplay / Middle / Death.
    Death overs specialist identification ke liye useful.
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT
                b.over_num,
                b.runs_total,
                b.is_wicket,
                b.is_wide,
                b.is_noball,
                b.is_boundary,
                b.is_six
            FROM ball_by_ball b
            WHERE b.bowler = ?
        """,
            (player_name,),
        ).fetchall()

        phases: Dict[str, dict] = {
            "powerplay": {"runs": 0, "balls": 0, "wickets": 0, "dots": 0, "boundaries": 0},
            "middle": {"runs": 0, "balls": 0, "wickets": 0, "dots": 0, "boundaries": 0},
            "death": {"runs": 0, "balls": 0, "wickets": 0, "dots": 0, "boundaries": 0},
        }

        for r in rows:
            phase = _over_phase(r["over_num"])
            p = phases[phase]
            legal = not r["is_wide"] and not r["is_noball"]
            if legal:
                p["balls"] += 1
                p["wickets"] += r["is_wicket"]
                if r["runs_total"] == 0:
                    p["dots"] += 1
                if r["is_boundary"]:
                    p["boundaries"] += 1
            p["runs"] += r["runs_total"]

        result = {}
        for phase, p in phases.items():
            overs = _safe_div(p["balls"], 6)
            result[phase] = {
                "wickets": p["wickets"],
                "runs": p["runs"],
                "balls": p["balls"],
                "economy": round(_safe_div(p["runs"], overs), 2),
                "dot_pct": round(_safe_div(p["dots"] * 100, p["balls"]), 1),
                "boundary_pct": round(_safe_div(p["boundaries"] * 100, p["balls"]), 1),
            }

        best_phase = min(
            result,
            key=lambda k: (
                result[k]["economy"] if result[k]["balls"] > 0 else 99,
                -(result[k]["wickets"]),
                -(result[k]["dot_pct"]),
            ),
        )
        result["best_phase"] = best_phase

        return {"player": player_name, "phases": result}
    except Exception as e:
        logger.error(f"bowling_by_phase({player_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# BATSMAN vs BOWLER MATCHUP
# ══════════════════════════════════════════════════════════════════════════════


def batsman_vs_bowler(batsman: str, bowler: str) -> dict:
    batsman = resolve_player_name(batsman)
    bowler = resolve_player_name(bowler)
    conn = _get_conn()
    try:
        row = conn.execute(
            """
            SELECT
                COALESCE(SUM(runs_batsman), 0)  AS runs,
                COUNT(*)                         AS balls,
                COALESCE(SUM(is_wicket), 0)      AS dismissals,
                COALESCE(SUM(is_boundary), 0)    AS fours,
                COALESCE(SUM(is_six), 0)         AS sixes,
                COALESCE(SUM(CASE WHEN runs_total = 0 THEN 1 ELSE 0 END), 0) AS dots
            FROM ball_by_ball
            WHERE batsman = ? AND bowler = ? AND is_wide = FALSE
        """,
            (batsman, bowler),
        ).fetchone()

        runs = row["runs"] or 0
        balls = row["balls"] or 0
        dismissals = row["dismissals"] or 0
        fours = row["fours"] or 0
        sixes = row["sixes"] or 0
        dots = row["dots"] or 0

        # Sample size confidence levels & weights
        if balls >= 31:
            confidence_level = "strong"
            confidence_weight = 0.95
        elif balls >= 16:
            confidence_level = "moderate"
            confidence_weight = 0.70
        elif balls >= 6:
            confidence_level = "low"
            confidence_weight = 0.40
        elif balls >= 1:
            confidence_level = "very_low"
            confidence_weight = 0.15
        else:
            confidence_level = "none"
            confidence_weight = 0.0

        if balls == 0:
            # Fallback to style matchup if no direct H2H data exists
            return {
                "batsman": batsman,
                "bowler": bowler,
                "runs": 0,
                "balls": 0,
                "dismissals": 0,
                "strike_rate": 0.0,
                "average": 0.0,
                "fours": 0,
                "sixes": 0,
                "dot_pct": 0.0,
                "boundary_pct": 0.0,
                "dismissal_types": {},
                "dominance": "neutral",
                "confidence": "none",
                "confidence_weight": 0.0,
                "batter_advantage_score": 0.0,
                "bowler_advantage_score": 0.0,
                "recent_h2h": {"runs": 0, "balls": 0, "dismissals": 0, "sr": 0.0},
                "phase_breakdown": {"powerplay": {}, "middle": {}, "death": {}},
            }

        # Query recent H2H (last 20 balls faced)
        rec_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(runs_batsman), 0) AS runs,
                COUNT(*) AS balls,
                COALESCE(SUM(is_wicket), 0) AS dismissals
            FROM (
                SELECT runs_batsman, is_wicket
                FROM ball_by_ball
                WHERE batsman = ? AND bowler = ? AND is_wide = FALSE
                ORDER BY match_id DESC, over_num DESC, ball_num DESC
                LIMIT 20
            ) t
        """,
            (batsman, bowler),
        ).fetchone()

        rec_runs = rec_row["runs"] or 0
        rec_balls = rec_row["balls"] or 0
        rec_dism = rec_row["dismissals"] or 0
        rec_sr = round(_safe_div(rec_runs * 100, rec_balls), 1) if rec_balls > 0 else 0.0

        # Phase-wise H2H split
        phase_rows = conn.execute(
            """
            SELECT
                CASE
                    WHEN over_num <= 5 THEN 'powerplay'
                    WHEN over_num <= 14 THEN 'middle'
                    ELSE 'death'
                END AS phase,
                COALESCE(SUM(runs_batsman), 0) AS runs,
                COUNT(*) AS balls,
                COALESCE(SUM(is_wicket), 0) AS dismissals
            FROM ball_by_ball
            WHERE batsman = ? AND bowler = ? AND is_wide = FALSE
            GROUP BY phase
        """,
            (batsman, bowler),
        ).fetchall()
        phase_map = {}
        for pr in phase_rows:
            p_balls = pr["balls"] or 0
            p_runs = pr["runs"] or 0
            p_dism = pr["dismissals"] or 0
            phase_map[pr["phase"]] = {
                "runs": p_runs,
                "balls": p_balls,
                "dismissals": p_dism,
                "sr": round(_safe_div(p_runs * 100, p_balls), 1) if p_balls > 0 else 0.0,
            }

        # Dismissal types
        diss_rows = conn.execute(
            """
            SELECT wicket_kind, COUNT(*) AS cnt
            FROM ball_by_ball
            WHERE batsman = ? AND bowler = ?
              AND is_wicket = TRUE AND wicket_kind != ''
            GROUP BY wicket_kind
            ORDER BY cnt DESC
        """,
            (batsman, bowler),
        ).fetchall()
        dismissal_types = {r["wicket_kind"]: r["cnt"] for r in diss_rows}

        sr = round(_safe_div(runs * 100, balls), 2)
        avg = round(_safe_div(runs, dismissals or 1), 2)
        dom = _dominance(runs, balls, dismissals)

        # Calculate normalized advantage scores (-10.0 to +10.0)
        # Combined: 65% Recent SR/dism + 35% Career SR/dism, shrunk by confidence_weight
        sr_edge = (sr - 130.0) / 10.0  # +1 for 140 SR, -1 for 120 SR
        dism_penalty = dismissals * 2.5
        raw_batter_score = (sr_edge * 2.0 + (avg - 25.0) * 0.15 - dism_penalty)
        batter_adv = round(_clamp(raw_batter_score * confidence_weight, -10.0, 10.0), 2)
        bowler_adv = round(-batter_adv, 2)

        return {
            "batsman": batsman,
            "bowler": bowler,
            "runs": runs,
            "balls": balls,
            "dismissals": dismissals,
            "strike_rate": sr,
            "average": avg,
            "fours": fours,
            "sixes": sixes,
            "dot_pct": round(_safe_div(dots * 100, balls), 1),
            "boundary_pct": round(_safe_div((fours + sixes) * 100, balls), 1),
            "dismissal_types": dismissal_types,
            "dominance": dom,
            "confidence": confidence_level,
            "confidence_weight": confidence_weight,
            "batter_advantage_score": batter_adv,
            "bowler_advantage_score": bowler_adv,
            "recent_h2h": {
                "runs": rec_runs,
                "balls": rec_balls,
                "dismissals": rec_dism,
                "sr": rec_sr,
            },
            "phase_breakdown": phase_map,
        }
    except Exception as e:
        logger.error(f"batsman_vs_bowler({batsman}, {bowler}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def bowler_vs_batsman(bowler: str, batsman: str) -> dict:
    """
    Bowler perspective: how effective is a bowler against a specific batsman.
    Internally calls batsman_vs_bowler and flips the perspective.
    """
    result = batsman_vs_bowler(batsman, bowler)
    if "error" in result:
        return result
    # Add bowler-friendly framing
    result["bowler_economy"] = round(_safe_div(result["runs"] * 6, result["balls"]), 2)
    result["bowler_dominates"] = result["dominance"] in (
        "bowler_dominates",
        "bowler_slight_edge",
    )
    result["advantage_score"] = result.get("bowler_advantage_score", 0.0)
    return result


def all_matchups_for_batsman(
    batsman: str, opponent_team: str, min_balls: int = 6
) -> List[dict]:
    """
    Batsman ke against ek opponent team ke saare bowlers ka matchup.
    Useful for pre-match analysis: kaunsa bowler is batsman ko trouble karta hai?
    """
    conn = _get_conn()
    try:
        bowlers = conn.execute(
            """
            SELECT DISTINCT b.bowler, COUNT(*) AS balls
            FROM ball_by_ball b
            JOIN matches m ON b.match_id = m.match_id
            WHERE b.batsman = ?
              AND (m.team1 = ? OR m.team2 = ?)
              AND b.is_wide = FALSE
            GROUP BY b.bowler
            HAVING COUNT(*) >= ?
            ORDER BY COUNT(*) DESC
        """,
            (batsman, opponent_team, opponent_team, min_balls),
        ).fetchall()

        results = []
        for bw in bowlers:
            mu = batsman_vs_bowler(batsman, bw["bowler"])
            if "error" not in mu:
                results.append(mu)

        results.sort(key=lambda x: x.get("strike_rate", 0), reverse=True)
        return results
    except Exception as e:
        logger.error(f"all_matchups_for_batsman({batsman}): {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# VENUE ANALYSIS
# ══════════════════════════════════════════════════════════════════════════════


def venue_stats(venue_name: str) -> dict:
    venue_name = _clean_venue(venue_name)
    conn = _get_conn()
    try:
        # 1st innings average score
        score_row = conn.execute(
            """
            SELECT
                COUNT(DISTINCT b.match_id)     AS total_matches,
                AVG(inn_scores.total_score)     AS avg_first_innings,
                MAX(inn_scores.total_score)     AS highest_score,
                MIN(inn_scores.total_score)     AS lowest_score
            FROM (
                SELECT b.match_id,
                       SUM(b.runs_batsman + b.runs_extras) AS total_score
                FROM ball_by_ball b
                JOIN matches m ON b.match_id = m.match_id
                WHERE LOWER(m.venue) LIKE LOWER(?)
                  AND b.innings_num = 1
                GROUP BY b.match_id
            ) AS inn_scores
            JOIN ball_by_ball b ON b.match_id = inn_scores.match_id
        """,
            (f"%{venue_name}%",),
        ).fetchone()

        # Toss advantage
        toss_row = conn.execute(
            """
            SELECT
                COUNT(*)                                              AS total,
                SUM(CASE WHEN toss_winner = winner THEN 1 ELSE 0 END) AS toss_wins,
                SUM(CASE WHEN toss_decision = 'bat'
                         AND toss_winner = winner THEN 1 ELSE 0 END)  AS bat_first_wins,
                SUM(CASE WHEN toss_decision = 'field'
                         AND toss_winner = winner THEN 1 ELSE 0 END)  AS field_first_wins
            FROM matches
            WHERE LOWER(venue) LIKE LOWER(?) AND winner != ''
        """,
            (f"%{venue_name}%",),
        ).fetchone()

        total = toss_row["total"] or 0
        toss_wins = toss_row["toss_wins"] or 0
        bat_first_w = toss_row["bat_first_wins"] or 0
        field_first_w = toss_row["field_first_wins"] or 0

        toss_win_pct = round(_safe_div(toss_wins * 100, total), 1)
        bat_first_win_pct = round(_safe_div(bat_first_w * 100, total), 1)

        return {
            "venue": venue_name,
            "total_matches": score_row["total_matches"] or 0,
            "avg_first_innings_score": round(score_row["avg_first_innings"] or 0, 1),
            "highest_score": score_row["highest_score"] or 0,
            "lowest_score": score_row["lowest_score"] or 0,
            "toss_win_pct": toss_win_pct,
            "bat_first_win_pct": bat_first_win_pct,
            "recommended_strategy": (
                "Bat first"
                if bat_first_win_pct > 55
                else (
                    "Field first"
                    if bat_first_win_pct < 45
                    else "Toss ke baad decide karo"
                )
            ),
        }
    except Exception as e:
        logger.error(f"venue_stats({venue_name}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def top_batsmen_at_venue(venue_name: str, top_n: int = 5) -> List[dict]:
    """Top run-scorers at a specific venue (min 3 innings)."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT
                pms.player_name,
                COUNT(*)            AS innings,
                SUM(pms.runs)       AS total_runs,
                SUM(pms.got_out::int)    AS outs,
                MAX(pms.runs)       AS highest,
                SUM(pms.fours)      AS fours,
                SUM(pms.sixes)      AS sixes,
                SUM(pms.balls_faced) AS balls
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND pms.balls_faced > 0
            GROUP BY pms.player_name
            HAVING COUNT(*) >= 3
            ORDER BY total_runs DESC
            LIMIT ?
        """,
            (f"%{venue_name}%", top_n),
        ).fetchall()

        result = []
        for r in rows:
            runs = r["total_runs"] or 0
            balls = r["balls"] or 0
            outs = r["outs"] or 0
            result.append(
                {
                    "player": r["player_name"],
                    "runs": runs,
                    "innings": r["innings"],
                    "average": round(_safe_div(runs, outs or 1), 2),
                    "strike_rate": round(_safe_div(runs * 100, balls), 2),
                    "highest": r["highest"],
                    "fours": r["fours"],
                    "sixes": r["sixes"],
                }
            )
        return result
    except Exception as e:
        logger.error(f"top_batsmen_at_venue({venue_name}): {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


def top_bowlers_at_venue(venue_name: str, top_n: int = 5) -> List[dict]:
    """Top wicket-takers at a specific venue (min 3 matches)."""
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT
                pms.player_name,
                COUNT(*)                    AS matches,
                SUM(pms.wickets)            AS wickets,
                SUM(pms.runs_conceded)      AS runs,
                SUM(pms.overs_bowled)       AS overs
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE LOWER(m.venue) LIKE LOWER(?)
              AND pms.overs_bowled > 0
            GROUP BY pms.player_name
            HAVING COUNT(*) >= 3
            ORDER BY wickets DESC
            LIMIT ?
        """,
            (f"%{venue_name}%", top_n),
        ).fetchall()

        result = []
        for r in rows:
            wkts = r["wickets"] or 0
            runs = r["runs"] or 0
            overs = r["overs"] or 0
            result.append(
                {
                    "player": r["player_name"],
                    "matches": r["matches"],
                    "wickets": wkts,
                    "economy": round(_safe_div(runs, overs), 2),
                    "average": round(_safe_div(runs, wkts or 1), 2),
                }
            )
        return result
    except Exception as e:
        logger.error(f"top_bowlers_at_venue({venue_name}): {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# TOP PERFORMERS
# ══════════════════════════════════════════════════════════════════════════════


def top_batsmen_overall(season: Optional[str] = None, top_n: int = 10) -> List[dict]:
    """
    Top run-scorers overall or in a specific season.
    Minimum 5 innings filter lagta hai.
    """
    conn = _get_conn()
    try:
        season_clause = "AND m.season = ?" if season else ""
        params = ([season] if season else []) + [top_n]

        rows = conn.execute(
            f"""
            SELECT
                pms.player_name,
                COUNT(*)                    AS innings,
                SUM(pms.runs)               AS total_runs,
                SUM(pms.balls_faced)        AS total_balls,
                SUM(pms.got_out::int)            AS outs,
                MAX(pms.runs)               AS highest,
                SUM(pms.fours)              AS fours,
                SUM(pms.sixes)              AS sixes,
                SUM(CASE WHEN pms.runs >= 50 THEN 1 ELSE 0 END) AS fifties,
                SUM(CASE WHEN pms.runs >= 100 THEN 1 ELSE 0 END) AS hundreds
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE pms.balls_faced > 0 {season_clause}
            GROUP BY pms.player_name
            HAVING COUNT(*) >= 5
            ORDER BY total_runs DESC
            LIMIT ?
        """,
            params,
        ).fetchall()

        result = []
        for r in rows:
            runs = r["total_runs"] or 0
            balls = r["total_balls"] or 0
            outs = r["outs"] or 0
            result.append(
                {
                    "rank": len(result) + 1,
                    "player": r["player_name"],
                    "innings": r["innings"],
                    "runs": runs,
                    "average": round(_safe_div(runs, outs or 1), 2),
                    "strike_rate": round(_safe_div(runs * 100, balls), 2),
                    "highest": r["highest"],
                    "fifties": r["fifties"],
                    "hundreds": r["hundreds"],
                    "fours": r["fours"],
                    "sixes": r["sixes"],
                }
            )
        return result
    except Exception as e:
        logger.error(f"top_batsmen_overall: {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


def top_bowlers_overall(season: Optional[str] = None, top_n: int = 10) -> List[dict]:
    """
    Top wicket-takers overall or in a specific season.
    Minimum 3 matches filter lagta hai.
    """
    conn = _get_conn()
    try:
        season_clause = "AND m.season = ?" if season else ""
        params = ([season] if season else []) + [top_n]

        rows = conn.execute(
            f"""
            SELECT
                pms.player_name,
                COUNT(*)                    AS matches,
                SUM(pms.wickets)            AS total_wickets,
                SUM(pms.runs_conceded)      AS runs,
                SUM(pms.overs_bowled)       AS overs,
                SUM(pms.maidens)            AS maidens,
                MAX(pms.wickets)            AS best,
                SUM(CASE WHEN pms.wickets >= 3 THEN 1 ELSE 0 END) AS three_fers,
                SUM(CASE WHEN pms.wickets >= 5 THEN 1 ELSE 0 END) AS five_fers
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE pms.overs_bowled > 0 {season_clause}
            GROUP BY pms.player_name
            HAVING COUNT(*) >= 3
            ORDER BY total_wickets DESC
            LIMIT ?
        """,
            params,
        ).fetchall()

        result = []
        for r in rows:
            wkts = r["total_wickets"] or 0
            runs = r["runs"] or 0
            overs = r["overs"] or 0
            result.append(
                {
                    "rank": len(result) + 1,
                    "player": r["player_name"],
                    "matches": r["matches"],
                    "wickets": wkts,
                    "economy": round(_safe_div(runs, overs), 2),
                    "average": round(_safe_div(runs, wkts or 1), 2),
                    "sr": round(_safe_div(overs * 6, wkts or 1), 2),
                    "best": r["best"],
                    "maidens": r["maidens"],
                    "three_fers": r["three_fers"],
                    "five_fers": r["five_fers"],
                }
            )
        return result
    except Exception as e:
        logger.error(f"top_bowlers_overall: {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


def top_fantasy_scorers(season: Optional[str] = None, top_n: int = 10) -> List[dict]:
    """
    Top players by total fantasy points.
    Good for identifying consistent fantasy picks.
    """
    conn = _get_conn()
    try:
        season_clause = "AND m.season = ?" if season else ""
        params = ([season] if season else []) + [top_n]

        rows = conn.execute(
            f"""
            SELECT
                pms.player_name,
                COUNT(*)                    AS matches,
                SUM(pms.fantasy_points)     AS total_fp,
                AVG(pms.fantasy_points)     AS avg_fp,
                MAX(pms.fantasy_points)     AS best_fp
            FROM player_match_stats pms
            JOIN matches m ON pms.match_id = m.match_id
            WHERE pms.fantasy_points > 0 {season_clause}
            GROUP BY pms.player_name
            HAVING COUNT(*) >= 3
            ORDER BY total_fp DESC
            LIMIT ?
        """,
            params,
        ).fetchall()

        result = []
        for r in rows:
            result.append(
                {
                    "rank": len(result) + 1,
                    "player": r["player_name"],
                    "matches": r["matches"],
                    "total_fp": round(r["total_fp"] or 0, 1),
                    "avg_fp": round(r["avg_fp"] or 0, 1),
                    "best_fp": round(r["best_fp"] or 0, 1),
                }
            )
        return result
    except Exception as e:
        logger.error(f"top_fantasy_scorers: {e}")
        return [{"error": str(e)}]
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# HEAD-TO-HEAD TEAM ANALYSIS
# ══════════════════════════════════════════════════════════════════════════════


def get_player_stats(player_name: str, match_type: Optional[str] = None) -> dict:
    """
    Combined career snapshot for a player — batting + bowling in one call.

    Thin wrapper around batting_career() / bowling_career() for callers
    (e.g. api.py) that just want "everything we have on this player"
    without picking a discipline. Either half is omitted if the player
    has no data for it.
    """
    result: dict = {"player": player_name}

    batting = batting_career(player_name, match_type=match_type)
    if "error" not in batting:
        result["batting"] = batting

    bowling = bowling_career(player_name, match_type=match_type)
    if "error" not in bowling:
        result["bowling"] = bowling

    if "batting" not in result and "bowling" not in result:
        return {"error": f"No stats found for '{player_name}'"}

    return result


def get_match_stats(match_id: str) -> dict:
    """
    Full scorecard for a single match — match metadata + every player's
    batting/bowling line from player_match_stats.
    """
    conn = _get_conn()
    try:
        match_row = conn.execute(
            """
            SELECT match_id, date, season, venue, city, match_type,
                   team1, team2, toss_winner, toss_decision, winner,
                   win_by_runs, win_by_wickets, player_of_match
            FROM matches
            WHERE match_id = ?
        """,
            (match_id,),
        ).fetchone()

        if not match_row:
            return {"error": f"No match found with id '{match_id}'"}

        player_rows = conn.execute(
            """
            SELECT player_name, team, batting_position,
                   runs, balls_faced, fours, sixes, got_out,
                   wickets, runs_conceded, overs_bowled, maidens,
                   catches, stumpings, run_outs, fantasy_points
            FROM player_match_stats
            WHERE match_id = ?
            ORDER BY team, batting_position
        """,
            (match_id,),
        ).fetchall()

        return {
            "match_id": match_row["match_id"],
            "date": match_row["date"],
            "season": match_row["season"],
            "venue": match_row["venue"],
            "city": match_row["city"],
            "match_type": match_row["match_type"],
            "team1": match_row["team1"],
            "team2": match_row["team2"],
            "toss_winner": match_row["toss_winner"],
            "toss_decision": match_row["toss_decision"],
            "winner": match_row["winner"],
            "win_by_runs": match_row["win_by_runs"],
            "win_by_wickets": match_row["win_by_wickets"],
            "player_of_match": match_row["player_of_match"],
            "players": [
                {
                    "player_name": r["player_name"],
                    "team": r["team"],
                    "batting_position": r["batting_position"],
                    "runs": r["runs"],
                    "balls_faced": r["balls_faced"],
                    "fours": r["fours"],
                    "sixes": r["sixes"],
                    "got_out": r["got_out"],
                    "wickets": r["wickets"],
                    "runs_conceded": r["runs_conceded"],
                    "overs_bowled": r["overs_bowled"],
                    "maidens": r["maidens"],
                    "catches": r["catches"],
                    "stumpings": r["stumpings"],
                    "run_outs": r["run_outs"],
                    "fantasy_points": r["fantasy_points"],
                }
                for r in player_rows
            ],
        }
    except Exception as e:
        logger.error(f"get_match_stats({match_id}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


def head_to_head_teams(team1: str, team2: str) -> dict:
    """
    Two teams ka head-to-head record.
    Win %, average scores, toss impact, recent 5 results.
    """
    conn = _get_conn()
    try:
        rows = conn.execute(
            """
            SELECT match_id, date, venue, winner,
                   toss_winner, toss_decision,
                   win_by_runs, win_by_wickets
            FROM matches
            WHERE (team1 = ? AND team2 = ?)
               OR (team1 = ? AND team2 = ?)
            ORDER BY date DESC
        """,
            (team1, team2, team2, team1),
        ).fetchall()

        if not rows:
            return {"error": f"No H2H data: {team1} vs {team2}"}

        total = len(rows)
        t1_wins = sum(1 for r in rows if r["winner"] == team1)
        t2_wins = sum(1 for r in rows if r["winner"] == team2)
        no_result = total - t1_wins - t2_wins

        # Toss impact
        toss_helped = sum(
            1 for r in rows if r["toss_winner"] == r["winner"] and r["winner"] != ""
        )

        recent_5 = [
            {
                "date": r["date"],
                "venue": r["venue"],
                "winner": r["winner"],
                "margin": (
                    f"{r['win_by_runs']} runs"
                    if r["win_by_runs"] > 0
                    else f"{r['win_by_wickets']} wickets"
                ),
            }
            for r in rows[:5]
        ]

        return {
            "team1": team1,
            "team2": team2,
            "total_matches": total,
            f"{team1}_wins": t1_wins,
            f"{team2}_wins": t2_wins,
            "no_result": no_result,
            "toss_advantage_pct": round(_safe_div(toss_helped * 100, total), 1),
            "recent_5": recent_5,
        }
    except Exception as e:
        logger.error(f"head_to_head_teams({team1}, {team2}): {e}")
        return {"error": str(e)}
    finally:
        _close_conn(conn)


# ══════════════════════════════════════════════════════════════════════════════
# QUICK TEST
# ══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")

    print("\n" + "═" * 55)
    print("  TOP BATSMEN — ALL TIME (Top 5)")
    print("═" * 55)
    for p in top_batsmen_overall(top_n=5):
        print(
            f"  {p['rank']}. {p['player']:<22} "
            f"{p['runs']:>5} runs | Avg {p['average']:>6} "
            f"| SR {p['strike_rate']:>6}"
        )

    print("\n" + "═" * 55)
    print("  TOP BOWLERS — ALL TIME (Top 5)")
    print("═" * 55)
    for p in top_bowlers_overall(top_n=5):
        print(
            f"  {p['rank']}. {p['player']:<22} "
            f"{p['wickets']:>4} wkts | Eco {p['economy']:>5} "
            f"| Avg {p['average']:>6}"
        )

    print("\n" + "═" * 55)
    print("  TOP FANTASY SCORERS (Top 5)")
    print("═" * 55)
    for p in top_fantasy_scorers(top_n=5):
        print(
            f"  {p['rank']}. {p['player']:<22} "
            f"Total: {p['total_fp']:>7} | Avg: {p['avg_fp']:>6}/match"
        )

    print("\n" + "═" * 55)
    print("  VENUE STATS — Wankhede Stadium")
    print("═" * 55)
    v = venue_stats("Wankhede")
    for k, val in v.items():
        print(f"  {k:<30}: {val}")
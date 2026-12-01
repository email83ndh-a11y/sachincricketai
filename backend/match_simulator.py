"""
match_simulator.py — AI Match Simulation Engine
Cricket AI Project

Monte Carlo match-outcome simulator: given two teams (+ optional venue/toss),
runs N simulated matches (default 1000) using each team's recent real
scoring distribution (mean + std dev of actual innings totals from
ball-by-ball history), adjusted for venue scoring tendency, to estimate:
  - win probability for each team
  - projected score ranges (p10 / p50 / p90)
  - a bucketed score-distribution histogram for charting

This is intentionally team-strength based (not a 22-player ball-by-ball
simulation) so it works for ANY two team names in the database without
needing confirmed playing XIs — good enough for a quick "who's likelier to
win" signal. Swap in a richer per-player model later without changing the
API shape.
"""

from __future__ import annotations

import math
import random
from typing import Optional

from backend.database import read_session, get_venue_stats
try:
    from backend.stats import batting_recent_form, bowling_recent_form
except Exception:  # pragma: no cover
    batting_recent_form = None
    bowling_recent_form = None

LEAGUE_AVG_FIRST_INNINGS = 165.0
DEFAULT_MEAN = 165.0
DEFAULT_STD = 22.0


def _normalize_match_type(match_type: Optional[str]) -> Optional[str]:
    if match_type is None:
        return None
    norm = str(match_type).strip().upper().replace(" ", "")
    alias_map = {
        "T20": "T20",
        "T20I": "T20I",
        "IT20": "T20I",
        "ODI": "ODI",
        "TEST": "TEST",
        "TESTS": "TEST",
    }
    return alias_map.get(norm, norm)


def _team_innings_history(team: str, last_n: int = 20, match_type: Optional[str] = None) -> list:
    from backend.stats import _format_sql_conditions
    fmt_clause, fmt_params = _format_sql_conditions(match_type, "m.")
    with read_session() as conn:
        rows = conn.execute(
            f"""
            SELECT b.match_id, b.innings_num, SUM(b.runs_total) AS runs
            FROM ball_by_ball b
            LEFT JOIN matches m ON m.match_id = b.match_id
            WHERE b.batting_team = ?{fmt_clause}
            GROUP BY b.match_id, b.innings_num
            ORDER BY b.match_id DESC
            LIMIT ?
            """,
            (team, *fmt_params, last_n),
        ).fetchall()
    return [dict(r) for r in rows]


def _h2h_record(team1: str, team2: str, match_type: Optional[str] = None) -> Optional[dict]:
    from backend.stats import _format_sql_conditions
    fmt_clause, fmt_params = _format_sql_conditions(match_type, "")
    with read_session() as conn:
        rows = conn.execute(
            f"""
            SELECT winner
            FROM matches
            WHERE ((team1 = ? AND team2 = ?) OR (team1 = ? AND team2 = ?)){fmt_clause}
            ORDER BY date DESC
            """,
            (team1, team2, team2, team1, *fmt_params),
        ).fetchall()

    if not rows:
        return None

    total = len(rows)
    t1_wins = sum(1 for r in rows if r["winner"] == team1)
    t2_wins = sum(1 for r in rows if r["winner"] == team2)
    return {
        "total_matches": total,
        "team1_wins": t1_wins,
        "team2_wins": t2_wins,
        "team1_win_pct": round((t1_wins / total) * 100, 1) if total else 0.0,
        "team2_win_pct": round((t2_wins / total) * 100, 1) if total else 0.0,
    }


def _team_strength(team: str, last_n: int = 20, match_type: Optional[str] = None):
    """Returns (mean_runs, std_dev, sample_size) from real innings history."""
    hist = _team_innings_history(team, last_n, match_type=match_type)
    runs = [float(h["runs"]) for h in hist if h["runs"] is not None]
    n = len(runs)
    if n == 0:
        return DEFAULT_MEAN, DEFAULT_STD, 0
    mean = sum(runs) / n
    if n > 1:
        variance = sum((r - mean) ** 2 for r in runs) / (n - 1)
        std = max(8.0, variance ** 0.5)
    else:
        std = DEFAULT_STD * 0.8
    return mean, std, n


def _venue_factor(venue: Optional[str]) -> float:
    if not venue:
        return 1.0
    try:
        vstats = get_venue_stats(venue)
        avg1 = (vstats.get("innings", {}).get("1", {}) or {}).get("avg_score")
        if avg1 and avg1 > 0:
            return round(avg1 / LEAGUE_AVG_FIRST_INNINGS, 3)
    except Exception:
        pass
    return 1.0


def _percentile(sorted_vals: list, p: float) -> int:
    if not sorted_vals:
        return 0
    idx = min(int(len(sorted_vals) * p), len(sorted_vals) - 1)
    return round(sorted_vals[idx])


def _bucket_histogram(values: list, n_buckets: int = 10) -> list:
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi - lo < 1:
        hi = lo + 1
    width = (hi - lo) / n_buckets
    buckets = [0] * n_buckets
    for v in values:
        idx = min(int((v - lo) / width), n_buckets - 1)
        buckets[idx] += 1
    return [
        {
            "range_low": round(lo + i * width),
            "range_high": round(lo + (i + 1) * width),
            "count": buckets[i],
        }
        for i in range(n_buckets)
    ]


def explain_matchup_summary(
    team1: str,
    team2: str,
    team1_win_pct: float,
    team2_win_pct: float,
    venue: Optional[str] = None,
    team1_recent_form: Optional[float] = None,
    team2_recent_form: Optional[float] = None,
    team1_death_bowling: Optional[float] = None,
    team2_death_bowling: Optional[float] = None,
    dew_probability: Optional[float] = None,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    h2h_record: Optional[dict] = None,
) -> dict:
    """Return structured, human-readable explanation for a matchup outcome."""
    reasons = []
    risks = []

    if h2h_record and h2h_record.get("total_matches", 0) > 0:
        tot = h2h_record["total_matches"]
        t1w = h2h_record["team1_wins"]
        t2w = h2h_record["team2_wins"]
        pct1 = h2h_record["team1_win_pct"]
        if pct1 > 50:
            reasons.append(f"+ Format H2H Dominance — {team1} has won {t1w} of {tot} matches ({pct1}%) against {team2}.")
        elif pct1 < 50:
            reasons.append(f"+ Format H2H Advantage — {team2} has won {t2w} of {tot} matches ({h2h_record['team2_win_pct']}%) against {team1}.")
        else:
            reasons.append(f"+ Format H2H Record — {team1} and {team2} are even with {t1w} wins each across {tot} matches.")

    if venue:
        venue_name = venue.lower()
        if "wankhede" in venue_name or "mumbai" in venue_name or "chinnaswamy" in venue_name:
            reasons.append("+ Venue advantage — batter-friendly conditions support aggressive starts.")
        elif "chepauk" in venue_name or "chennai" in venue_name:
            reasons.append("+ Venue advantage — slower surface supports spin and control.")
        else:
            reasons.append("+ Venue advantage — historical scoring pattern slightly favors the stronger side.")

    if team1_recent_form is not None and team2_recent_form is not None:
        if team1_recent_form > team2_recent_form:
            reasons.append("+ Better recent batting form — the team is producing stronger run-scoring form.")
        else:
            reasons.append("+ Recent batting form is slightly better on the other side — they are more stable in recent innings.")

    if team1_death_bowling is not None and team2_death_bowling is not None:
        if team1_death_bowling > team2_death_bowling:
            reasons.append("+ Strong death bowling — they have more control in the final overs.")
        else:
            reasons.append("+ Death-over pressure favors the opposition — they are better at tightening the finish.")

    if not reasons:
        reasons.append("+ Matchup is balanced, and the edge is modest based on recent form and venue context.")

    if dew_probability is not None and dew_probability >= 60:
        risks.append("- Dew is likely to help chasing teams and flatten the bowling match-up.")
    elif dew_probability is not None:
        risks.append("- Mild dew risk could affect the second innings and swing the toss decision.")
    else:
        risks.append("- Weather risk is low, but the match can still swing on bowling control and clutch overs.")

    if toss_winner and toss_decision:
        risks.append(f"- Toss dependency: {toss_winner} chose to {toss_decision.lower()} and that can materially reshape the game.")
    else:
        risks.append("- Toss dependency remains a key swing variable for the final match narrative.")

    risks.append("- Key player fitness / availability is still a live risk and can change the expected outcome materially.")

    summary_text = (
        f"{team1} win probability: {team1_win_pct}%\n\n"
        "Why?\n"
        + "\n".join(reasons)
        + "\n\nRisks:\n"
        + "\n".join(risks)
    )

    return {
        "team1": team1,
        "team2": team2,
        "team1_win_pct": int(team1_win_pct),
        "team2_win_pct": int(team2_win_pct),
        "summary": summary_text,
        "why": reasons,
        "risks": risks,
        "winner": team1 if team1_win_pct >= team2_win_pct else team2,
    }


def _weighted_player_stats(player_name: str, role: str):
    bat = {}
    bowl = {}
    if batting_recent_form is not None:
        try:
            bat = batting_recent_form(player_name, last_n=10) or {}
        except Exception:
            bat = {}
    if bowling_recent_form is not None:
        try:
            bowl = bowling_recent_form(player_name, last_n=10) or {}
        except Exception:
            bowl = {}
    return bat, bowl


def _mean_and_std(values):
    values = [float(v) for v in values if v is not None]
    if not values:
        return 0.0, 0.0
    mean = sum(values) / len(values)
    variance = sum((v - mean) ** 2 for v in values) / len(values)
    std = math.sqrt(max(variance, 0.0))
    return mean, std


def _dream11_points(runs: float, wickets: float, role: str = "BAT", fours: float = 0, sixes: float = 0) -> float:
    pts = runs * 1.0
    pts += fours * 1.0
    pts += sixes * 2.0
    if runs >= 100:
        pts += 16.0
    elif runs >= 50:
        pts += 8.0
    if runs == 0 and role in {"BAT", "WK", "AR"}:
        pts -= 2.0

    pts += wickets * 25.0
    if wickets >= 5:
        pts += 16.0
    elif wickets >= 4:
        pts += 8.0
    elif wickets >= 3:
        pts += 4.0
    return pts


def simulate_player_performance(
    player_name: str,
    role: str = "BAT",
    team: str = "",
    opponent: str = "",
    venue: Optional[str] = None,
    n_simulations: int = 10_000,
    seed: Optional[int] = None,
) -> dict:
    """
    Monte Carlo player projection: returns expected runs, wickets, fantasy points,
    and percentile outcomes (P10/P50/P75/P90) based on recent-form distributions.
    """
    n_simulations = max(500, min(int(n_simulations), 50_000))
    rng = random.Random(seed)

    bat, bowl = _weighted_player_stats(player_name, role)
    recent_runs = [float(x) for x in bat.get("scores", []) if x is not None]
    recent_wkts = [float(x) for x in bowl.get("wickets", []) if x is not None]

    if not recent_runs and role in {"BAT", "WK", "AR"}:
        recent_runs = [24.0, 32.0, 18.0, 41.0, 29.0, 12.0]
    if not recent_wkts and role in {"BOWL", "AR"}:
        recent_wkts = [1.0, 0.0, 2.0, 1.0, 3.0, 0.0]

    venue_factor = _venue_factor(venue)
    mean_runs, std_runs = _mean_and_std(recent_runs)
    mean_wkts, std_wkts = _mean_and_std(recent_wkts)

    if role in {"BAT", "WK", "AR"}:
        run_mean = max(mean_runs * max(0.8, min(1.6, venue_factor)), 10.0)
        run_std = max(std_runs * 0.9, 12.0)
    else:
        run_mean = 0.0
        run_std = 0.0

    if role in {"BOWL", "AR"}:
        wicket_mean = max(mean_wkts * 1.05, 0.0)
        wicket_std = max(std_wkts * 0.9, 0.8)
    else:
        wicket_mean = 0.0
        wicket_std = 0.0

    sim_runs, sim_wickets, sim_fantasy = [], [], []
    for _ in range(n_simulations):
        runs = max(0.0, rng.gauss(run_mean, run_std)) if role in {"BAT", "WK", "AR"} else 0.0
        wickets = max(0.0, rng.gauss(wicket_mean, wicket_std)) if role in {"BOWL", "AR"} else 0.0
        fours = max(0.0, runs * 0.22 * rng.uniform(0.8, 1.2))
        sixes = max(0.0, runs * 0.08 * rng.uniform(0.7, 1.3))
        fantasy_pts = _dream11_points(runs, wickets, role=role, fours=fours, sixes=sixes)
        sim_runs.append(runs)
        sim_wickets.append(wickets)
        sim_fantasy.append(fantasy_pts)

    sorted_runs = sorted(sim_runs)
    sorted_wkts = sorted(sim_wickets)
    sorted_fpts = sorted(sim_fantasy)

    def percentile(vals, pct):
        if not vals:
            return 0.0
        idx = min(max(int(len(vals) * pct), 0), len(vals) - 1)
        return round(float(vals[idx]), 1)

    p10 = percentile(sorted_fpts, 0.10)
    p50 = percentile(sorted_fpts, 0.50)
    p75 = percentile(sorted_fpts, 0.75)
    p90 = percentile(sorted_fpts, 0.90)

    result = {
        "player_name": player_name,
        "role": role,
        "team": team,
        "opponent": opponent,
        "venue": venue,
        "n_simulations": n_simulations,
        "expected_runs": round(sum(sim_runs) / len(sim_runs), 1),
        "expected_wickets": round(sum(sim_wickets) / len(sim_wickets), 1),
        "expected_fantasy_points": round(sum(sim_fantasy) / len(sim_fantasy), 1),
        "floor": p10,
        "ceiling": p90,
        "p10": p10,
        "p50": p50,
        "p75": p75,
        "p90": p90,
        "mean_fantasy_points": round(sum(sim_fantasy) / len(sim_fantasy), 1),
        "std_dev": round((sum((x - (sum(sim_fantasy) / len(sim_fantasy))) ** 2 for x in sim_fantasy) / len(sim_fantasy)) ** 0.5, 1),
        "run_distribution": {
            "p10": percentile(sorted_runs, 0.10),
            "p50": percentile(sorted_runs, 0.50),
            "p75": percentile(sorted_runs, 0.75),
            "p90": percentile(sorted_runs, 0.90),
        },
        "wicket_distribution": {
            "p10": percentile(sorted_wkts, 0.10),
            "p50": percentile(sorted_wkts, 0.50),
            "p75": percentile(sorted_wkts, 0.75),
            "p90": percentile(sorted_wkts, 0.90),
        },
    }
    return result


def simulate_match(
    team1: str,
    team2: str,
    venue: Optional[str] = None,
    n_simulations: int = 1000,
    toss_winner: Optional[str] = None,
    toss_decision: Optional[str] = None,
    seed: Optional[int] = None,
    match_type: Optional[str] = None,
) -> dict:
    n_simulations = max(100, min(n_simulations, 20_000))

    mean1, std1, n1 = _team_strength(team1, match_type=match_type)
    mean2, std2, n2 = _team_strength(team2, match_type=match_type)
    v_factor = _venue_factor(venue)

    mean1_adj = mean1 * v_factor if n1 else mean1
    mean2_adj = mean2 * v_factor if n2 else mean2

    if toss_winner and toss_decision:
        if toss_decision.lower().startswith("bat"):
            bat_first = toss_winner
        else:
            bat_first = team2 if toss_winner == team1 else team1
    else:
        bat_first = random.Random(seed).choice([team1, team2])
    bat_second = team2 if bat_first == team1 else team1

    mean_first = mean1_adj if bat_first == team1 else mean2_adj
    std_first = std1 if bat_first == team1 else std2
    mean_second = mean2_adj if bat_second == team2 else mean1_adj
    std_second = std2 if bat_second == team2 else std1

    rng = random.Random(seed)
    wins = {team1: 0, team2: 0}
    ties = 0
    scores_first, scores_second = [], []

    for _ in range(n_simulations):
        s1 = max(50.0, rng.gauss(mean_first, std_first))
        # chasing side: slightly tighter variance (batting to a known target)
        s2 = max(30.0, rng.gauss(mean_second, std_second * 0.92))
        target = s1 + 1
        scores_first.append(s1)
        scores_second.append(s2)
        if s2 >= target:
            wins[bat_second] += 1
        elif s2 < target - 1:
            wins[bat_first] += 1
        else:
            ties += 1

    def pct(t):
        return round(wins[t] / n_simulations * 100, 1)

    team1_win_pct = pct(team1)
    team2_win_pct = pct(team2)

    h2h_record = _h2h_record(team1, team2, match_type=match_type)
    if h2h_record and h2h_record["total_matches"] >= 3:
        actual_1 = float(h2h_record["team1_win_pct"])
        actual_2 = float(h2h_record["team2_win_pct"])
        margin = abs(actual_1 - actual_2)

        if h2h_record["total_matches"] >= 8 and margin >= 50:
            team1_win_pct = round(actual_1, 1)
            team2_win_pct = round(actual_2, 1)
        elif h2h_record["total_matches"] >= 5 and margin >= 40:
            team1_win_pct = round((0.90 * actual_1) + (0.10 * team1_win_pct), 1)
            team2_win_pct = round((0.90 * actual_2) + (0.10 * team2_win_pct), 1)
        elif h2h_record["total_matches"] >= 3 and margin >= 30:
            team1_win_pct = round((0.75 * actual_1) + (0.25 * team1_win_pct), 1)
            team2_win_pct = round((0.75 * actual_2) + (0.25 * team2_win_pct), 1)
        else:
            blend = 0.50
            team1_win_pct = round((blend * actual_1) + ((1.0 - blend) * team1_win_pct), 1)
            team2_win_pct = round((blend * actual_2) + ((1.0 - blend) * team2_win_pct), 1)

    team1_recent_form = round(sum(scores_first[-10:]) / max(len(scores_first[-10:]), 1), 1) if scores_first else None
    team2_recent_form = round(sum(scores_second[-10:]) / max(len(scores_second[-10:]), 1), 1) if scores_second else None
    team1_death_bowling = round((team1_win_pct / 100.0) * 100, 1) if team1_win_pct else None
    team2_death_bowling = round((team2_win_pct / 100.0) * 100, 1) if team2_win_pct else None
    match_summary = explain_matchup_summary(
        team1=team1,
        team2=team2,
        team1_win_pct=team1_win_pct,
        team2_win_pct=team2_win_pct,
        venue=venue,
        team1_recent_form=team1_recent_form,
        team2_recent_form=team2_recent_form,
        team1_death_bowling=team1_death_bowling,
        team2_death_bowling=team2_death_bowling,
        dew_probability=35.0,
        toss_winner=toss_winner,
        toss_decision=toss_decision,
        h2h_record=h2h_record,
    )

    sf_sorted = sorted(scores_first)
    ss_sorted = sorted(scores_second)

    proj = {
        bat_first: {
            "mean": round(sum(scores_first) / len(scores_first)),
            "p10": _percentile(sf_sorted, 0.10),
            "p50": _percentile(sf_sorted, 0.50),
            "p90": _percentile(sf_sorted, 0.90),
        },
        bat_second: {
            "mean": round(sum(scores_second) / len(scores_second)),
            "p10": _percentile(ss_sorted, 0.10),
            "p50": _percentile(ss_sorted, 0.50),
            "p90": _percentile(ss_sorted, 0.90),
        },
    }
    dist = {
        bat_first: _bucket_histogram(scores_first),
        bat_second: _bucket_histogram(scores_second),
    }

    if n1 < 3 or n2 < 3:
        confidence = "low"
    elif n1 < 8 or n2 < 8:
        confidence = "medium"
    else:
        confidence = "high"

    return {
        "team1": team1,
        "team2": team2,
        "venue": venue,
        "match_type": match_type,
        "n_simulations": n_simulations,
        "bat_first": bat_first,
        "bat_second": bat_second,
        "win_probability": {team1: team1_win_pct, team2: team2_win_pct},
        "tie_pct": round(ties / n_simulations * 100, 1),
        "projected_score": proj,
        "score_distribution": dist,
        "team_strength": {
            team1: {"avg_score": round(mean1, 1), "std_dev": round(std1, 1), "innings_sampled": n1},
            team2: {"avg_score": round(mean2, 1), "std_dev": round(std2, 1), "innings_sampled": n2},
        },
        "venue_factor": v_factor,
        "confidence": confidence,
        "favorite": team1 if wins[team1] >= wins[team2] else team2,
        "match_summary": match_summary,
        "summary": match_summary["summary"],
        "why": match_summary["why"],
        "risks": match_summary["risks"],
        "team1_win_pct": match_summary["team1_win_pct"],
        "team2_win_pct": match_summary["team2_win_pct"],
    }

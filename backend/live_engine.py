"""
live_engine.py — Live Match Center + Live Fantasy Tracker engine
Cricket AI Project

Historical replay only: this engine reveals stored `ball_by_ball` deliveries
one-by-one. Real provider updates are handled separately by `backend.live_feed`
and the `/live/provider/*` endpoints; they are never presented as replay data.
"""

from __future__ import annotations

from typing import Optional

from backend.database import read_session, calculate_fantasy_points


# ─── helpers ──────────────────────────────────────────────────────────────

def _overs_str(legal_balls: int) -> str:
    return f"{legal_balls // 6}.{legal_balls % 6}"


def _is_legal_delivery(row: dict) -> bool:
    return not (row.get("is_wide") or row.get("is_noball"))


# ─── candidates ───────────────────────────────────────────────────────────

def list_live_candidates(limit: int = 20) -> list:
    """
    Matches jinke paas ball-by-ball data available hai — Live Match Center
    mein "go live" karne ke liye eligible.
    """
    with read_session() as conn:
        rows = conn.execute(
            """
            SELECT m.match_id, m.date, m.season, m.venue, m.city, m.match_type,
                   m.team1, m.team2, m.winner,
                   COUNT(b.id) AS ball_count
            FROM matches m
            JOIN ball_by_ball b ON b.match_id = m.match_id
            GROUP BY m.match_id, m.date, m.season, m.venue, m.city, m.match_type,
                     m.team1, m.team2, m.winner
            HAVING COUNT(b.id) > 0
            ORDER BY m.date DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def _all_deliveries(match_id: str) -> list:
    with read_session() as conn:
        rows = conn.execute(
            """
            SELECT * FROM ball_by_ball
            WHERE match_id = ?
            ORDER BY innings_num, over_num, ball_num
            """,
            (match_id,),
        ).fetchall()
    return [dict(r) for r in rows]


# ─── live scorecard state ──────────────────────────────────────────────────

def build_live_state(match_id: str, ball_index: Optional[int] = None) -> dict:
    """
    Match ki "live" state ek ball-pointer tak — jitne deliveries reveal
    karni hain (ball_index). None/very large => poora match (i.e. completed).
    """
    deliveries = _all_deliveries(match_id)
    total_balls = len(deliveries)
    if ball_index is None or ball_index > total_balls:
        ball_index = total_balls
    ball_index = max(0, ball_index)
    revealed = deliveries[:ball_index]

    with read_session() as conn:
        match_row = conn.execute(
            "SELECT * FROM matches WHERE match_id = ?", (match_id,)
        ).fetchone()
    match = dict(match_row) if match_row else {}

    innings_state: dict = {}
    for d in revealed:
        inn = d["innings_num"]
        s = innings_state.setdefault(inn, {
            "innings_num": inn,
            "batting_team": d["batting_team"],
            "bowling_team": d["bowling_team"],
            "runs": 0, "wickets": 0, "legal_balls": 0,
            "batsmen": {}, "bowlers": {}, "fall_of_wickets": [],
            "last_balls": [],
        })
        s["runs"] += d["runs_total"]
        legal = _is_legal_delivery(d)
        if legal:
            s["legal_balls"] += 1

        bat = s["batsmen"].setdefault(d["batsman"], {
            "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "out": False,
        })
        if not d.get("is_wide"):
            bat["balls"] += 1
        bat["runs"] += d["runs_batsman"]
        if d.get("is_boundary"):
            bat["fours"] += 1
        if d.get("is_six"):
            bat["sixes"] += 1

        bowl = s["bowlers"].setdefault(d["bowler"], {
            "runs_conceded": 0, "legal_balls": 0, "wickets": 0, "maidens": 0,
        })
        bowl["runs_conceded"] += d["runs_total"]
        if legal:
            bowl["legal_balls"] += 1

        if d.get("is_wicket"):
            s["wickets"] += 1
            wp = d.get("wicket_player") or d["batsman"]
            s["batsmen"].setdefault(wp, {"runs": 0, "balls": 0, "fours": 0, "sixes": 0, "out": False})
            s["batsmen"][wp]["out"] = True
            bowl["wickets"] += 1
            s["fall_of_wickets"].append({
                "wicket_num": s["wickets"], "player": wp, "score": f"{s['runs']}/{s['wickets']}",
                "over": f"{d['over_num']}.{d['ball_num']}", "kind": d.get("wicket_kind", ""),
            })

        # ball-ticker chip
        if d.get("is_wicket"):
            chip = "W"
        elif d.get("is_wide"):
            chip = "wd"
        elif d.get("is_noball"):
            chip = "nb"
        else:
            chip = str(d["runs_total"])
        s["last_balls"].append(chip)
        s["last_balls"] = s["last_balls"][-6:]

    innings_list = []
    for inn in sorted(innings_state.keys()):
        s = innings_state[inn]
        overs = _overs_str(s["legal_balls"])
        crr = round(s["runs"] / (s["legal_balls"] / 6), 2) if s["legal_balls"] else 0.0
        batsmen_list = sorted(
            ({"name": k, **v} for k, v in s["batsmen"].items()),
            key=lambda x: -x["runs"],
        )
        bowlers_list = sorted(
            ({"name": k, **v, "economy": round(v["runs_conceded"] / (v["legal_balls"] / 6), 2) if v["legal_balls"] else 0.0}
             for k, v in s["bowlers"].items()),
            key=lambda x: -x["wickets"],
        )
        innings_list.append({
            "innings_num": inn,
            "batting_team": s["batting_team"],
            "bowling_team": s["bowling_team"],
            "score": f"{s['runs']}/{s['wickets']}",
            "runs": s["runs"], "wickets": s["wickets"],
            "overs": overs, "run_rate": crr,
            "last_6_balls": s["last_balls"],
            "fall_of_wickets": s["fall_of_wickets"][-5:],
            "batsmen": batsmen_list,
            "bowlers": bowlers_list,
        })

    target = None
    required_run_rate = None
    if len(innings_list) == 2:
        target = innings_list[0]["runs"] + 1
        chasing = innings_list[1]
        balls_left = 120 - sum(
            6 if d["innings_num"] == 2 and _is_legal_delivery(d) else 0 for d in revealed
        )
        remaining_runs = max(target - chasing["runs"], 0)
        if balls_left > 0:
            required_run_rate = round(remaining_runs / (balls_left / 6), 2)

    is_complete = ball_index >= total_balls
    status = "completed" if is_complete else ("upcoming" if ball_index == 0 else "live")

    return {
        "match_id": match_id,
        "team1": match.get("team1"), "team2": match.get("team2"),
        "venue": match.get("venue"), "season": match.get("season"),
        "actual_winner": match.get("winner"),
        "status": status,
        "ball_index": ball_index,
        "total_balls": total_balls,
        "innings": innings_list,
        "target": target,
        "required_run_rate": required_run_rate,
        "is_replay": True,
    }


# ─── live fantasy tracker ───────────────────────────────────────────────────

def build_live_fantasy(match_id: str, ball_index: Optional[int] = None,
                        players: Optional[list] = None,
                        captain: Optional[str] = None,
                        vice_captain: Optional[str] = None) -> dict:
    """
    Ball-pointer tak revealed deliveries se selected players ke cumulative
    Dream11-style fantasy points compute karta hai — "live" leaderboard.
    """
    deliveries = _all_deliveries(match_id)
    total_balls = len(deliveries)
    if ball_index is None or ball_index > total_balls:
        ball_index = total_balls
    ball_index = max(0, ball_index)
    revealed = deliveries[:ball_index]

    agg: dict = {}

    def slot(name: str) -> dict:
        return agg.setdefault(name, {
            "runs": 0, "balls_faced": 0, "fours": 0, "sixes": 0, "got_out": False,
            "wickets": 0, "legal_balls_bowled": 0, "runs_conceded": 0,
            "wicket_kinds": [], "catches": 0, "stumpings": 0, "run_outs": 0,
        })

    for d in revealed:
        b = slot(d["batsman"])
        if not d.get("is_wide"):
            b["balls_faced"] += 1
        b["runs"] += d["runs_batsman"]
        if d.get("is_boundary"):
            b["fours"] += 1
        if d.get("is_six"):
            b["sixes"] += 1

        bw = slot(d["bowler"])
        if _is_legal_delivery(d):
            bw["legal_balls_bowled"] += 1
        bw["runs_conceded"] += d["runs_total"]

        if d.get("is_wicket"):
            wp = d.get("wicket_player") or d["batsman"]
            slot(wp)["got_out"] = True
            kind = (d.get("wicket_kind") or "").lower()
            if kind not in ("run out", "retired hurt"):
                bw["wickets"] += 1
                bw["wicket_kinds"].append(kind)
            if kind == "caught" and d.get("fielder"):
                slot(d["fielder"])["catches"] += 1
            elif kind == "stumped" and d.get("fielder"):
                slot(d["fielder"])["stumpings"] += 1
            elif kind == "run out" and d.get("fielder"):
                slot(d["fielder"])["run_outs"] += 1

    names = players if players else list(agg.keys())
    leaderboard = []
    for name in names:
        s = agg.get(name)
        if s is None:
            leaderboard.append({"name": name, "points": 0.0, "stats": {}})
            continue
        overs_bowled = s["legal_balls_bowled"] / 6
        pts = calculate_fantasy_points(
            runs=s["runs"], balls_faced=s["balls_faced"], fours=s["fours"],
            sixes=s["sixes"], got_out=s["got_out"], wickets=s["wickets"],
            overs_bowled=overs_bowled, runs_conceded=s["runs_conceded"],
            catches=s["catches"], stumpings=s["stumpings"], run_outs=s["run_outs"],
            wicket_kinds=s["wicket_kinds"], is_playing_xi=True,
        )
        multiplier = 1.0
        if captain and name == captain:
            multiplier = 2.0
        elif vice_captain and name == vice_captain:
            multiplier = 1.5
        leaderboard.append({
            "name": name,
            "base_points": pts,
            "points": round(pts * multiplier, 2),
            "is_captain": name == captain,
            "is_vice_captain": name == vice_captain,
            "stats": {
                "runs": s["runs"], "balls_faced": s["balls_faced"],
                "fours": s["fours"], "sixes": s["sixes"],
                "wickets": s["wickets"], "overs_bowled": round(overs_bowled, 1),
                "runs_conceded": s["runs_conceded"],
                "catches": s["catches"], "stumpings": s["stumpings"], "run_outs": s["run_outs"],
            },
        })

    leaderboard.sort(key=lambda x: -x["points"])
    team_total = round(sum(p["points"] for p in leaderboard), 2)

    return {
        "match_id": match_id,
        "ball_index": ball_index,
        "total_balls": total_balls,
        "is_complete": ball_index >= total_balls,
        "team_total": team_total,
        "leaderboard": leaderboard,
    }

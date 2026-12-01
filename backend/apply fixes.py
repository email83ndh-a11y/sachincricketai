#!/usr/bin/env python3
"""
Cricket AI - Bug Fix Apply Script (v2.0 — PostgreSQL)
Run this from your project folder:
  cd "/Users/sunilverma/Downloads/cricket-updated 2/"
  PYTHONPATH=. python3 apply_fixes.py
"""
import os
import sys
from pathlib import Path


# Ye script backend/ folder ke andar rehta hai, project root mein nahi —
# isliye PROJECT_ROOT ek level upar (backend ka parent) hona chahiye, warna
# saare paths "backend/backend/..." ban jaate hain aur FileNotFoundError aata hai.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)


def fix_stats():
    path = os.path.join(PROJECT_ROOT, "backend", "stats.py")
    content = open(path).read()
    if "AND b.innings = 1" in content:
        content = content.replace("AND b.innings = 1", "AND b.innings_num = 1")
        open(path, 'w').write(content)
        print("  [FIXED] stats.py: b.innings -> b.innings_num")
    else:
        print("  [OK]    stats.py: already correct")


def fix_pitch_engine():
    path = os.path.join(PROJECT_ROOT, "backend", "pitch_engine.py")
    content = open(path).read()
    changed = 0

    for old, new in [
        ("p.bowl_style", "p.bowling_style"),
        ('r["bowl_style"]', 'r["bowling_style"]'),
        ("                b.runs_batsman, b.balls,", "                b.runs_batsman,"),
    ]:
        if old in content:
            content = content.replace(old, new)
            changed += 1

    A = '            SELECT\n                m.match_id, m.season, m.toss_winner, m.toss_decision,\n                m.winner, m.batting_first_team,\n                m.win_by_runs, m.win_by_wickets'
    B = "            SELECT\n                m.match_id, m.season, m.toss_winner, m.toss_decision,\n                m.winner,\n                CASE WHEN m.toss_decision = 'bat' THEN m.toss_winner\n                     WHEN m.toss_decision = 'field' THEN\n                          CASE WHEN m.team1 = m.toss_winner THEN m.team2 ELSE m.team1 END\n                     ELSE '' END AS batting_first_team,\n                m.win_by_runs, m.win_by_wickets"
    if A in content:
        content = content.replace(A, B, 1)
        changed += 1

    C = '            SELECT\n                m.match_id, m.winner, m.batting_first_team,\n                m.win_by_runs, m.win_by_wickets'
    D = "            SELECT\n                m.match_id, m.winner,\n                CASE WHEN m.toss_decision = 'bat' THEN m.toss_winner\n                     WHEN m.toss_decision = 'field' THEN\n                          CASE WHEN m.team1 = m.toss_winner THEN m.team2 ELSE m.team1 END\n                     ELSE '' END AS batting_first_team,\n                m.win_by_runs, m.win_by_wickets"
    if C in content:
        content = content.replace(C, D, 1)
        changed += 1

    open(path, 'w').write(content)
    if changed:
        print(f"  [FIXED] pitch_engine.py: {changed} fixes applied")
    else:
        print("  [OK]    pitch_engine.py: already correct")


def fix_prediction_engine():
    path = os.path.join(PROJECT_ROOT, "backend", "prediction_engine.py")
    content = open(path).read()

    if "_predict_player_core" in content:
        print("  [OK]    prediction_engine.py: wrappers already present")
        return

    content = content.replace(
        "def predict_player(\n    player_name: str,\n    role: str,",
        "def _predict_player_core(\n    player_name: str,\n    role: str,",
        1
    )
    content = content.replace(
        "        ps = predict_player(",
        "        ps = _predict_player_core("
    )

    wrappers = (
        "\n\n# === API-COMPATIBLE WRAPPERS ===\n\n"
        "def predict_player(\n"
        "    player_name: str,\n"
        "    venue: Optional[str] = None,\n"
        "    match_type: str = 'T20',\n"
        "    opposition: Optional[str] = None,\n"
        "    tier: str = TIER_BASIC,\n"
        ") -> dict:\n"
        '    """Single player prediction for api.py /predict/player"""\n'
        "    bat = _fetch_batting_stats(player_name, venue or 'Unknown')\n"
        "    bowl = _fetch_bowling_stats(player_name, venue or 'Unknown')\n"
        "    if bat.get('matches', 0) >= bowl.get('matches', 0) and bowl.get('avg_wkts_per_match', 0) < 0.3:\n"
        "        role = 'BAT'\n"
        "    elif bowl.get('avg_wkts_per_match', 0) >= 0.3 and bat.get('avg_runs', 0) >= 10:\n"
        "        role = 'AR'\n"
        "    else:\n"
        "        role = 'BOWL'\n"
        "    conditions = MatchConditions(venue_name=venue or 'Unknown', team1=bat.get('team', ''), team2=opposition or '')\n"
        "    pitch_weights = {'pace': 0.5, 'spin': 0.5, 'batting': 0.5}\n"
        "    try:\n"
        "        from backend.pitch_engine import classify_pitch\n"
        "        pc = classify_pitch(venue or 'Unknown')\n"
        "        pitch_weights = _PITCH_WEIGHTS.get(pc.get('pitch_type', 'BALANCED'), pitch_weights)\n"
        "    except Exception:\n"
        "        pass\n"
        "    score = _predict_player_core(\n"
        "        player_name=player_name, role=role, team=bat.get('team', ''),\n"
        "        credits=bat.get('credits', 8.5), conditions=conditions,\n"
        "        pitch_weights=pitch_weights, opposition_bowlers=[], opposition_batters=[], tier=tier)\n"
        "    return {\n"
        "        'player_name': score.player_name, 'role': score.role, 'team': score.team,\n"
        "        'predicted_pts': round(score.final_score, 2), 'confidence_pct': score.confidence_pct,\n"
        "        'risk_label': score.risk_label, 'ownership_estimate': score.ownership_estimate,\n"
        "        'is_captain_pick': score.is_captain_pick, 'is_vc_pick': score.is_vc_pick,\n"
        "        'is_differential': score.is_differential, 'form_score': score.form_score,\n"
        "        'venue': venue, 'match_type': match_type,\n"
        "    }\n\n\n"
        "def predict_team(\n"
        "    team1: str,\n"
        "    team2: str,\n"
        "    venue: Optional[str] = None,\n"
        "    match_type: str = 'T20',\n"
        "    toss_decision: str = 'bat',\n"
        "    tier: str = TIER_BASIC,\n"
        ") -> dict:\n"
        '    """Full team prediction for api.py /predict/team"""\n'
        "    result = predict_match_players(\n"
        "        venue_name=venue or 'Unknown', team1=team1, team2=team2,\n"
        "        toss_decision=toss_decision, tier=tier)\n"
        "    return result.to_dict()\n\n\n"
    )

    content = content.replace('if __name__ == "__main__":', wrappers + 'if __name__ == "__main__":')
    open(path, 'w').write(content)
    print("  [FIXED] prediction_engine.py: predict_team & predict_player wrappers added")


def fix_fantasy_team():
    path = os.path.join(PROJECT_ROOT, "backend", "fantasy_team.py")
    content = open(path).read()

    if "DB historical avg_fantasy_pts" in content:
        print("  [OK]    fantasy_team.py: already fixed")
        return

    start_marker = "def _score_players_for_match("
    end_marker = "\n\n\ndef select_best_xi("

    start_idx = content.find(start_marker)
    end_idx = content.find(end_marker, start_idx)

    if start_idx == -1 or end_idx == -1:
        print("  [WARN]  fantasy_team.py: function boundary not found")
        return

    new_func = (
        "def _score_players_for_match(\n"
        "    team1_name: str,\n"
        "    team1_players: List[str],\n"
        "    team2_name: str,\n"
        "    team2_players: List[str],\n"
        "    venue: str,\n"
        "    pitch_type: str,\n"
        "    player_roles: Dict[str, str],\n"
        "    player_credits: Dict[str, float],\n"
        ") -> List[dict]:\n"
        '    """DB historical avg_fantasy_pts based scorer with ML fallback."""\n'
        "    from backend.database import read_session\n"
        "    name_to_team = {n: 'team1' for n in team1_players}\n"
        "    name_to_team.update({n: 'team2' for n in team2_players})\n"
        "    all_player_names = list(name_to_team.keys())\n\n"
        "    ml_scores: Dict[str, float] = {}\n"
        "    try:\n"
        "        scores = score_all_players(venue_name=venue, pitch_type=pitch_type,\n"
        "            team1=team1_name, team2=team2_name, tier='BASIC')\n"
        "        for ps in scores:\n"
        "            pname = getattr(ps, 'player_name', None)\n"
        "            if pname and pname in name_to_team:\n"
        "                ml_scores[pname] = float(ps.final_score)\n"
        "    except Exception as e:\n"
        "        logger.warning(f'score_all_players failed: {e}')\n\n"
        "    db_scores: Dict[str, float] = {}\n"
        "    unscored = [p for p in all_player_names if p not in ml_scores]\n"
        "    if unscored:\n"
        "        try:\n"
        "            ph = ','.join('%s' * len(unscored))\n"
        "            with read_session() as conn:\n"
        "                rows = conn.execute(\n"
        "                    f'SELECT player_name, AVG(fantasy_points) as avg_fp FROM player_match_stats WHERE player_name IN ({ph}) GROUP BY player_name',\n"
        "                    unscored).fetchall()\n"
        "            for r in rows:\n"
        "                db_scores[r['player_name']] = float(r['avg_fp'] or 30.0)\n"
        "        except Exception as e:\n"
        "            logger.warning(f'DB score fetch failed: {e}')\n\n"
        "    out = []\n"
        "    for pname in all_player_names:\n"
        "        if pname in ml_scores:\n"
        "            pts, conf = ml_scores[pname], 'high' if ml_scores[pname] >= 60 else ('low' if ml_scores[pname] < 35 else 'medium')\n"
        "        elif pname in db_scores:\n"
        "            pts, conf = db_scores[pname], 'medium' if db_scores[pname] >= 40 else 'low'\n"
        "        else:\n"
        "            pts, conf = 30.0, 'low'\n"
        "        out.append({'player': pname, 'team': name_to_team[pname], 'predicted_pts': pts, 'confidence': conf})\n"
        "    return out"
    )

    content = content[:start_idx] + new_func + content[end_idx:]
    open(path, 'w').write(content)
    print("  [FIXED] fantasy_team.py: _score_players_for_match rewritten")


def fix_database_roles():
    """
    PostgreSQL version — sqlite3 ki jagah psycopg2 use karta hai.
    WK / BOWL / AR roles update karta hai aur current_team fill karta hai.
    """
    try:
        from backend.database import db_session, _execute, _fetchall
    except ImportError as e:
        print(f"  [SKIP]  DB import failed: {e}")
        return

    try:
        with db_session() as conn:
            # WK roles
            wks_rows = _fetchall(conn,
                "SELECT DISTINCT player_name FROM player_match_stats WHERE stumpings > 0")
            wks = [r['player_name'] for r in wks_rows]
            for n in wks:
                _execute(conn, "UPDATE players SET role='WK' WHERE name=%s", (n,))

            # BOWL / AR roles — PER-MATCH RATE se decide karte hain, career
            # ke raw totals se nahi. Purani logic "SUM(overs_bowled) > 20"
            # jaisi thi — ye sirf ek CAREER-WIDE total tha, matches ke saath
            # apne aap badhta jaata hai. Isse ek pure batsman jo kabhi-kabhi
            # occasional part-time over daal deta tha (career mein 20-30
            # overs jama ho jaana easily possible hai), wrongly AR/BOWL ban
            # jaata tha. Ab hum dekhte hain ki player kitne % MATCHES mein
            # bowling kar raha hai (bowl_frac) — genuine bowler/AR har match
            # mein bowl karta hai, occasional part-timer sirf kabhi-kabhi.
            agg_rows = _fetchall(conn, """
                SELECT player_name,
                       COUNT(DISTINCT match_id) AS matches,
                       COUNT(DISTINCT CASE WHEN overs_bowled > 0 THEN match_id END) AS bowl_matches,
                       COALESCE(SUM(overs_bowled), 0) AS overs,
                       COALESCE(SUM(balls_faced), 0)  AS balls,
                       COALESCE(SUM(runs), 0)         AS runs
                FROM player_match_stats
                GROUP BY player_name
                HAVING COUNT(DISTINCT match_id) >= 3
            """)

            bowls, ars = [], []
            for r in agg_rows:
                name = r['player_name']
                if name in wks:
                    continue
                matches = max(int(r['matches'] or 1), 1)
                bowl_frac = float(r['bowl_matches'] or 0) / matches
                overs_pm = float(r['overs'] or 0) / matches
                balls_pm = float(r['balls'] or 0) / matches
                runs_pm = float(r['runs'] or 0) / matches

                # Regular bowler = kam se kam aadhe matches mein bowl kiya
                # AND meaningful overs rate (avg >= 1.5 overs/match) — occasional
                # part-timer isko clear nahi karega.
                bowls_regularly = bowl_frac >= 0.5 and overs_pm >= 1.5
                bats_meaningfully = balls_pm >= 8 or runs_pm >= 10

                if bowls_regularly and bats_meaningfully:
                    ars.append(name)
                elif bowls_regularly:
                    bowls.append(name)

            for n in bowls:
                _execute(conn, "UPDATE players SET role='BOWL' WHERE name=%s", (n,))
            for n in ars:
                _execute(conn, "UPDATE players SET role='AR' WHERE name=%s", (n,))

            # IMPORTANT: pichhli buggy run (loose career-total threshold) ne
            # bahut saare pure batsmen ko already AR/BOWL bana diya tha. Un
            # players ko wapas BAT par reset karo jo naye stricter rule mein
            # ab bowls/ars list mein qualify nahi karte (aur WK bhi nahi hain).
            reset_names = [r['player_name'] for r in agg_rows
                           if r['player_name'] not in wks
                           and r['player_name'] not in bowls
                           and r['player_name'] not in ars]
            for n in reset_names:
                _execute(conn,
                    "UPDATE players SET role='BAT' WHERE name=%s AND role IN ('AR','BOWL')",
                    (n,))

            # current_team update
            _execute(conn, """
                UPDATE players SET current_team = sub.team
                FROM (
                    SELECT DISTINCT ON (pms.player_name) pms.player_name, pms.team
                    FROM player_match_stats pms
                    JOIN matches m ON m.match_id = pms.match_id
                    WHERE pms.team != ''
                    ORDER BY pms.player_name, m.date DESC
                ) sub
                WHERE players.name = sub.player_name
                  AND (players.current_team = '' OR players.current_team IS NULL)
            """)

            counts = _fetchall(conn,
                "SELECT role, COUNT(*) as c FROM players GROUP BY role ORDER BY role")
            role_str = " | ".join(f"{r['role']}:{r['c']}" for r in counts)
            print(f"  [FIXED] DB roles (PostgreSQL): {role_str}")

    except Exception as e:
        print(f"  [WARN]  DB roles update failed: {e}")
        print("         (DB mein data nahi hai ya connection issue — skip kar sakte hain)")


print("Cricket AI - Applying Bug Fixes (PostgreSQL Edition)")
print("=" * 55)
fix_stats()
fix_pitch_engine()
fix_prediction_engine()
fix_fantasy_team()
print("\nDatabase fixes (PostgreSQL)...")
fix_database_roles()
print("\n" + "=" * 55)
print("All fixes applied!")
print("\nDependencies install karo (agar nahi ki):")
print('  pip install bcrypt "pydantic[email]" psycopg2-binary python-dotenv')
print("\nServer start karo:")
print("  PYTHONPATH=. uvicorn backend.api:app --reload --port 8000")
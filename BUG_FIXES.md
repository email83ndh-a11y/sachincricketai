
# Cricket AI - Bug Fix Report
Generated: 2026-06-20

## Bugs Fixed

### Bug 1: predict_team & predict_player Missing (CRITICAL)
File: backend/prediction_engine.py
Problem: api.py `from backend.prediction_engine import predict_player, predict_team` fail kar raha tha
  - predict_team bilkul nahi tha
  - predict_player ka signature API ke compatible nahi tha
Fix: Dono API-compatible wrappers add kiye:
  - predict_player(player_name, venue, match_type, opposition) → dict
  - predict_team(team1, team2, venue, match_type) → dict
  - Original function renamed to _predict_player_core()

### Bug 2: p.bowl_style Column Missing (CRITICAL)
File: backend/pitch_engine.py
Problem: SQL queries mein `p.bowl_style` use ho raha tha, lekin DB column `bowling_style` hai
  - pace_vs_spin_analysis() har call pe ERROR de raha tha
  - season_drift() fail ho raha tha
Fix: All 5 occurrences: p.bowl_style → p.bowling_style
     Python dict key: r["bowl_style"] → r["bowling_style"]

### Bug 3: b.innings Column Missing (CRITICAL)
File: backend/stats.py
Problem: `b.innings = 1` use ho raha tha, DB column `innings_num` hai
  - venue_stats() silently fail kar raha tha
Fix: b.innings → b.innings_num

### Bug 4: m.batting_first_team Column Missing (HIGH)
File: backend/pitch_engine.py (2 locations)
Problem: `m.batting_first_team` column matches table mein exist nahi karta
  - toss_impact_full() crash kar raha tha
  - chasing_vs_defending() crash kar raha tha
Fix: Computed CASE expression se derive kiya:
  CASE WHEN m.toss_decision = 'bat' THEN m.toss_winner
       WHEN m.toss_decision = 'field' THEN (other team)
  END AS batting_first_team

### Bug 5: b.balls Column Missing (HIGH)
File: backend/pitch_engine.py
Problem: batting_position_advantage() mein b.balls use ho raha tha
Fix: Remove b.balls from SELECT (balls counted via COUNT(*) separately)

### Bug 6: All Players Showing Role='BAT' in DB (HIGH)
Database: cricket_ai.db → players table
Problem: Import script ne roles update nahi kiye, sabhi 815 players ka role='BAT'
  - WK constraint (min 1) fill nahi ho pa raha tha
  - BOWL constraint (min 3) fill nahi ho pa raha tha
  - Fantasy team selection fail ho raha tha with "Sirf N players select ho sake"
Fix: DB se automatically roles detect karke update kiye:
  - WK: stumpings > 0 wale (49 players)
  - BOWL: overs_bowled > 15 AND avg_runs_per_match < 12 (308 players)
  - AR: overs_bowled > 20 AND avg_runs_per_match >= 12 (56 players)
  - BAT: baaki sab (402 players)

### Bug 7: current_team Blank in Players Table (MEDIUM)
Database: cricket_ai.db → players table
Problem: current_team field mostly blank tha, get_team_composition() empty return karta tha
Fix: player_match_stats se most recent team auto-update kiya (37 players updated)

### Bug 8: Fantasy Team Score Using Wrong Player Names (MEDIUM)
File: backend/fantasy_team.py → _score_players_for_match()
Problem: score_all_players() fallback squad use karta tha (V Kohli, RG Sharma etc)
  lekin team mein actual DB names hote the (RD Rickelton, LMP Simmons etc)
  Name mismatch → saare 50 players ko flat 30.0 pts milte the → proper selection fail
Fix: _score_players_for_match() rewrite:
  1. ML scorer try karo (player name match pe)
  2. DB historical avg_fantasy_pts se score karo (accurate)
  3. Final fallback: 30.0 baseline

### Bug 9: Missing Python Dependencies
Problem: bcrypt, email-validator not installed → auth.py import fail
Fix: requirements list mein add karo:
  pip install bcrypt "pydantic[email]"

## System Status After Fixes
✅ DB Health: OK (1243 matches, 815 players, 404951 deliveries)
✅ Player Search: Working
✅ Player Form: Working
✅ Pitch Engine: Working (18-section report)
✅ Prediction Engine: Working (predict_team & predict_player both available)
✅ Fantasy Team: Working (11/11 XI generated with proper roles)
✅ Auth System: Working (register, login, JWT)
✅ Subscription: Working
✅ All API Modules: Loaded (prediction=True, fantasy=True, pitch=True, subscription=True, payment=True)

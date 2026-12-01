"""
backend/saved_teams.py
═══════════════════════════════════════════════════════════════════════════
"My Teams" ko DB mein persist karta hai (pehle sirf browser localStorage
mein tha — device change ya cache clear hone par data gayab ho jata tha).
Har team ek logged-in user ke account (user_id) se linked hoti hai.
"""

import json
import logging
from typing import Optional

from backend.database import db_session, read_session

logger = logging.getLogger("cricket_ai.saved_teams")


def save_team(user_id: int, team: dict) -> dict:
    """Naya team save karo user ke account mein."""
    try:
        with db_session() as conn:
            row = conn.execute(
                """
                INSERT INTO saved_teams
                    (user_id, name, match_label, venue, contest_type,
                     captain, vice_captain, players, total_points, team1, team2)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?::jsonb, ?, ?, ?)
                RETURNING id, user_id, name, match_label, venue, contest_type,
                          captain, vice_captain, players, total_points, team1, team2, created_at
                """,
                (
                    user_id,
                    team.get("name") or "Untitled Team",
                    team.get("match", ""),
                    team.get("venue", ""),
                    team.get("contestType", ""),
                    team.get("captain", ""),
                    team.get("viceCaptain", ""),
                    json.dumps(team.get("players") or []),
                    team.get("totalPoints", 0) or 0,
                    team.get("team1", ""),
                    team.get("team2", ""),
                ),
            ).fetchone()
        return dict(row)
    except Exception as e:
        logger.error(f"[saved_teams] save_team failed for user={user_id}: {e}")
        raise


def list_teams(user_id: int) -> list:
    """User ki saari saved teams, newest first."""
    try:
        with read_session() as conn:
            rows = conn.execute(
                "SELECT * FROM saved_teams WHERE user_id=? ORDER BY created_at DESC",
                (user_id,),
            ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[saved_teams] list_teams failed for user={user_id}: {e}")
        return []


def delete_team(user_id: int, team_id: int) -> bool:
    """Sirf apni team delete kar sakte ho (user_id match hona chahiye)."""
    try:
        with db_session() as conn:
            cur = conn.execute(
                "DELETE FROM saved_teams WHERE id=? AND user_id=?",
                (team_id, user_id),
            )
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"[saved_teams] delete_team failed id={team_id} user={user_id}: {e}")
        return False


def rename_team(user_id: int, team_id: int, new_name: str) -> bool:
    try:
        with db_session() as conn:
            cur = conn.execute(
                "UPDATE saved_teams SET name=? WHERE id=? AND user_id=?",
                (new_name.strip(), team_id, user_id),
            )
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"[saved_teams] rename_team failed id={team_id} user={user_id}: {e}")
        return False
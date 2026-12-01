"""
scripts/clean_player_roles.py — Standalone Offline Data Cleanup Tool

Audits the database for players with missing or invalid roles.
Optionally infers roles using historical career statistics from player_match_stats:
  - Stumpings > 0 -> WK
  - Avg overs >= 1.5 and avg runs >= 12.0 -> AR
  - Avg overs >= 1.5 or avg wickets >= 0.6 -> BOWL
  - Avg runs >= 15.0 -> BAT
Stores all verified/inferred roles directly into players.role in the database.
"""

import sys
import logging
from typing import Dict, Any, List

from backend.database import get_connection, _fetchall, _fetchone, _execute
from backend.role_config import ALLOWED_ROLES, normalize_role

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("clean_player_roles")


def audit_player_roles() -> Dict[str, Any]:
    """Audit the database for player role status."""
    with get_connection() as conn:
        total = _fetchone(conn, "SELECT COUNT(*) FROM players")["count"]
        null_count = _fetchone(
            conn, "SELECT COUNT(*) FROM players WHERE role IS NULL OR TRIM(role) = ''"
        )["count"]
        
        valid_rows = _fetchall(
            conn,
            "SELECT role, COUNT(*) as cnt FROM players WHERE role IN ('WK', 'BAT', 'AR', 'BOWL') GROUP BY role"
        )
        valid_counts = {r["role"]: r["cnt"] for r in valid_rows}
        valid_total = sum(valid_counts.values())

        invalid_rows = _fetchall(
            conn,
            "SELECT id, name, role FROM players WHERE role IS NOT NULL AND TRIM(role) != '' AND role NOT IN ('WK', 'BAT', 'AR', 'BOWL')"
        )
        invalid_count = len(invalid_rows)

    return {
        "total_players": total,
        "null_roles": null_count,
        "valid_roles": valid_counts,
        "valid_total": valid_total,
        "invalid_roles": invalid_count,
        "invalid_players": invalid_rows,
    }


def clean_and_repair_roles(auto_infer_stats: bool = True) -> Dict[str, Any]:
    """
    Clean and repair missing/invalid player roles.
    Updates players.role in DB directly.
    """
    repaired_count = 0
    inferred_count = 0

    with get_connection() as conn:
        # 1. Normalize aliases or valid role strings
        all_players = _fetchall(conn, "SELECT id, name, role FROM players")
        for p in all_players:
            pid = p["id"]
            pname = p["name"]
            raw_role = p["role"]
            norm = normalize_role(raw_role)
            
            if norm and norm != raw_role:
                _execute(conn, "UPDATE players SET role = %s, updated_at = NOW() WHERE id = %s", (norm, pid))
                repaired_count += 1
            elif not norm and auto_infer_stats:
                # Infer role from player_match_stats
                stats_row = _fetchone(
                    conn,
                    """
                    SELECT
                        COUNT(*) as matches,
                        COALESCE(AVG(overs_bowled), 0) as avg_overs,
                        COALESCE(AVG(wickets), 0) as avg_wkts,
                        COALESCE(AVG(runs), 0) as avg_runs,
                        COALESCE(SUM(stumpings), 0) as total_stumpings
                    FROM player_match_stats
                    WHERE player_id = %s OR LOWER(player_name) = LOWER(%s)
                    """,
                    (pid, pname),
                )
                inferred_role = None
                if stats_row and stats_row.get("matches") and stats_row.get("matches") > 0:
                    avg_overs = float(stats_row["avg_overs"] or 0)
                    avg_runs = float(stats_row["avg_runs"] or 0)
                    avg_wkts = float(stats_row["avg_wkts"] or 0)
                    stumpings = int(stats_row["total_stumpings"] or 0)
                    if stumpings > 0:
                        inferred_role = "WK"
                    elif avg_overs >= 1.5 and avg_runs >= 12.0:
                        inferred_role = "AR"
                    elif avg_overs >= 1.5 or avg_wkts >= 0.6:
                        inferred_role = "BOWL"
                    elif avg_runs >= 15.0:
                        inferred_role = "BAT"

                if inferred_role:
                    _execute(conn, "UPDATE players SET role = %s, updated_at = NOW() WHERE id = %s", (inferred_role, pid))
                    inferred_count += 1

    audit = audit_player_roles()
    audit["repaired_alias_count"] = repaired_count
    audit["inferred_stats_count"] = inferred_count
    return audit


if __name__ == "__main__":
    logger.info("Running Player Role Data Cleanup Audit...")
    initial_audit = audit_player_roles()
    logger.info("Initial Audit: %s", initial_audit)
    
    result = clean_and_repair_roles(auto_infer_stats=True)
    logger.info("Final Data Cleanup Result: %s", result)

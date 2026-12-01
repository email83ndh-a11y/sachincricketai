"""
tests/test_player_role_system.py — Comprehensive Test Suite for Player Role System

Verifies:
1. Correct role comes from database.
2. Changing players.role changes team-generation behavior.
3. A player with NULL role is rejected/flagged.
4. Invalid role is rejected.
5. Player name changes do not change role.
6. No name-based role detection remains anywhere in runtime code.
7. player_match_stats correctly references player_id.
8. Generated teams satisfy role constraints (WK: 1-4, BAT: 3-6, AR: 1-4, BOWL: 3-6, Total: 11).
9. Frontend API displays the backend/database role.
10. Existing team-generation functionality continues working.
"""

import pytest
from tests.conftest import requires_db
from backend.database import get_connection, _fetchone, _fetchall, _execute, get_player_by_id, update_player_role
from backend.role_config import validate_player_role, validate_team_roles, normalize_role, ROLE_LIMITS, ALLOWED_ROLES
from backend.fantasy_team import select_best_xi, generate_unique_teams, _get_player_role


@requires_db
def test_correct_role_comes_from_database():
    """Verify player role comes directly from database players table."""
    with get_connection() as conn:
        player = _fetchone(conn, "SELECT id, name, role FROM players WHERE role IN ('WK', 'BAT', 'AR', 'BOWL') LIMIT 1")
        assert player is not None
        
    db_player = get_player_by_id(player["id"])
    assert db_player is not None
    assert db_player["id"] == player["id"]
    assert db_player["role"] == player["role"]


@requires_db
def test_changing_player_role_changes_team_generation():
    """Verify updating players.role in DB changes role in lookup and team generation."""
    with get_connection() as conn:
        player = _fetchone(conn, "SELECT id, name, role FROM players WHERE role = 'BAT' LIMIT 1")
        assert player is not None
        original_role = player["role"]
        pid = player["id"]
        pname = player["name"]

    try:
        # Update role to AR
        success, updated, err = update_player_role(pid, "AR")
        assert success is True
        assert updated["role"] == "AR"

        fetched_role = _get_player_role({"player_id": pid, "name": pname})
        assert fetched_role == "AR"

    finally:
        # Restore original role
        update_player_role(pid, original_role)


def test_player_with_null_role_is_rejected_or_flagged():
    """Verify player with NULL or empty role is rejected by role validator."""
    is_valid, norm, err = validate_player_role(player_id=99999, role=None, player_name="Test Null Player")
    assert is_valid is False
    assert norm is None
    assert "Data Quality Error" in err
    assert "NULL" in err


def test_invalid_role_is_rejected():
    """Verify invalid role string is rejected by role validator."""
    is_valid, norm, err = validate_player_role(player_id=99999, role="GOALKEEPER", player_name="Test Invalid Player")
    assert is_valid is False
    assert norm is None
    assert "missing/invalid role" in err or "Allowed roles" in err


@requires_db
def test_player_name_change_does_not_change_role():
    """Verify changing player's display name does not alter their role when looked up by player_id."""
    with get_connection() as conn:
        player = _fetchone(conn, "SELECT id, name, role FROM players WHERE role IS NOT NULL LIMIT 1")
        assert player is not None
        pid = player["id"]
        original_name = player["name"]
        role = player["role"]

    new_temp_name = f"{original_name} Temporary_Suffix"
    try:
        with get_connection() as conn:
            _execute(conn, "UPDATE players SET name = %s WHERE id = %s", (new_temp_name, pid))
        
        fetched = get_player_by_id(pid)
        assert fetched is not None
        assert fetched["id"] == pid
        assert fetched["role"] == normalize_role(role)

    finally:
        with get_connection() as conn:
            _execute(conn, "UPDATE players SET name = %s WHERE id = %s", (original_name, pid))


def test_no_name_based_role_detection_in_runtime():
    """Verify no runtime auto_detect_role or _infer_role_from_name functions exist."""
    import backend.fantasy_team as ft
    import backend.correlation_engine as ce

    assert not hasattr(ft, "auto_detect_role"), "auto_detect_role should be removed from fantasy_team.py"
    assert not hasattr(ft, "CANONICAL_ROLE_OVERDEX"), "CANONICAL_ROLE_OVERDEX should be removed from fantasy_team.py"
    assert not hasattr(ce, "_infer_role_from_name"), "_infer_role_from_name should be removed from correlation_engine.py"


@requires_db
def test_player_match_stats_references_player_id():
    """Verify player_match_stats database table has player_id column and foreign key."""
    with get_connection() as conn:
        col = _fetchone(
            conn,
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'player_match_stats' AND column_name = 'player_id'"
        )
        assert col is not None, "player_id column must exist in player_match_stats"

        pms_sample = _fetchone(conn, "SELECT id, player_id, player_name FROM player_match_stats WHERE player_id IS NOT NULL LIMIT 1")
        assert pms_sample is not None, "player_match_stats should have populated player_id links"


def test_generated_teams_satisfy_role_constraints():
    """Verify generated teams comply with WK: 1-4, BAT: 3-6, AR: 1-4, BOWL: 3-6, Total: 11."""
    team1 = ["Virat Kohli", "Rohit Sharma", "Rishabh Pant", "Hardik Pandya", "Jasprit Bumrah", "Mohammed Siraj"]
    team2 = ["David Warner", "Travis Head", "Alex Carey", "Marcus Stoinis", "Pat Cummins", "Mitchell Starc"]
    
    roles = {
        "Virat Kohli": "BAT", "Rohit Sharma": "BAT", "Rishabh Pant": "WK",
        "Hardik Pandya": "AR", "Jasprit Bumrah": "BOWL", "Mohammed Siraj": "BOWL",
        "David Warner": "BAT", "Travis Head": "BAT", "Alex Carey": "WK",
        "Marcus Stoinis": "AR", "Pat Cummins": "BOWL", "Mitchell Starc": "BOWL",
    }
    credits = {name: 8.5 for name in team1 + team2}

    teams = generate_unique_teams(
        team1_name="India",
        team1_players=team1,
        team2_name="Australia",
        team2_players=team2,
        venue="Wankhede Stadium",
        player_roles=roles,
        player_credits=credits,
        num_teams=1,
        fast_mode=True,
    )

    assert len(teams) >= 1
    assert "detailed" in teams[0]
    assert len(teams[0]["detailed"]) == 11

    is_valid, errors = validate_team_roles(teams[0]["detailed"])
    assert is_valid is True, f"Role constraint violations: {errors}"


@requires_db
def test_frontend_displays_backend_role():
    """Verify GET /players/{player_id} endpoint returns DB role structure."""
    with get_connection() as conn:
        player = _fetchone(conn, "SELECT id, name, role FROM players WHERE role IN ('WK', 'BAT', 'AR', 'BOWL') LIMIT 1")
        assert player is not None
        pid = player["id"]

    res = get_player_by_id(pid)
    assert res is not None
    assert "id" in res
    assert "name" in res
    assert "role" in res
    assert "batting_style" in res
    assert "bowling_style" in res
    assert "current_team" in res
    assert res["role"] in ALLOWED_ROLES


def test_existing_team_generation_continues_working():
    """Verify team generation functions run smoothly with new role architecture."""
    team1 = ["V Kohli", "R Sharma", "KL Rahul", "H Pandya", "J Bumrah", "M Siraj"]
    team2 = ["D Warner", "T Head", "J Inglis", "M Stoinis", "P Cummins", "M Starc"]

    roles = {
        "V Kohli": "BAT", "R Sharma": "BAT", "KL Rahul": "WK",
        "H Pandya": "AR", "J Bumrah": "BOWL", "M Siraj": "BOWL",
        "D Warner": "BAT", "T Head": "BAT", "J Inglis": "WK",
        "M Stoinis": "AR", "P Cummins": "BOWL", "M Starc": "BOWL",
    }
    credits = {name: 8.5 for name in team1 + team2}

    teams = generate_unique_teams(
        team1_name="IND",
        team1_players=team1,
        team2_name="AUS",
        team2_players=team2,
        venue="Narendra Modi Stadium",
        player_roles=roles,
        player_credits=credits,
        num_teams=3,
        fast_mode=True,
    )

    assert len(teams) >= 1
    assert "best_xi" in teams[0]
    assert len(teams[0]["best_xi"]) == 11
    assert teams[0]["captain"] is not None
    assert teams[0]["vice_captain"] is not None

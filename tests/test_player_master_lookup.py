import sys
import os
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from tests.conftest import requires_db
from backend.database import upsert_player, lookup_player_master, search_players, get_player_roles


def _seed_player_batch():
    players = [
        ("Rohit Sharma", "MI", "BAT", 9.0),
        ("Virat Kohli", "RCB", "BAT", 9.5),
        ("KL Rahul", "LSG", "WK", 8.8),
        ("Jasprit Bumrah", "MI", "BOWL", 9.6),
        ("Hardik Pandya", "MI", "AR", 9.2),
        ("Shubman Gill", "GT", "BAT", 9.1),
        ("Ravindra Jadeja", "CSK", "AR", 9.4),
        ("MS Dhoni", "CSK", "WK", 8.7),
        ("Pat Cummins", "SRH", "BOWL", 9.3),
        ("David Warner", "DC", "BAT", 8.9),
        ("Andre Russell", "KKR", "AR", 9.7),
        ("Sam Curran", "PBKS", "AR", 8.9),
        ("Yashasvi Jaiswal", "RR", "BAT", 8.6),
        ("Travis Head", "SRH", "BAT", 9.1),
        ("Rishabh Pant", "DC", "WK", 9.4),
        ("Kuldeep Yadav", "DC", "BOWL", 8.8),
        ("Mohammed Siraj", "RCB", "BOWL", 8.7),
        ("Tilak Varma", "MI", "BAT", 8.5),
        ("Glenn Maxwell", "RCB", "AR", 8.9),
        ("Shreyas Iyer", "KKR", "BAT", 9.2),
    ]
    for name, team, role, credit in players:
        upsert_player({
            "name": name,
            "team": team,
            "role": role,
            "dream11_credit": credit,
            "is_active": True,
        })
    return players


@requires_db
def test_player_master_lookup_uses_database_values():
    players = _seed_player_batch()
    for name, team, role, credit in players:
        found = lookup_player_master(name)
        assert found["status"] == "FOUND", found
        assert found["player"]["name"] == name
        assert found["player"]["role"] == role
        assert float(found["player"]["credits"]) == credit

        search_results = search_players(name, limit=5)
        assert search_results
        assert search_results[0]["name"] == name
        assert search_results[0]["role"] == role
        assert float(search_results[0]["dream11_credit"]) == credit

        roles = get_player_roles([name])
        assert roles.get(name) == role


def test_player_master_lookup_missing_player_returns_not_found():
    missing = lookup_player_master("Definitely Not A Real Player ZZZ 1234")
    assert missing["status"] == "PLAYER_NOT_FOUND", missing

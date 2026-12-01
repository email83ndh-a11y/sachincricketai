import sys, os, inspect
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from backend.database import calculate_fantasy_points, search_players, db_stats

def test_calculate_fantasy_points_has_return_hint():
    hints = calculate_fantasy_points.__annotations__
    assert "return" in hints, "return type hint missing!"

def test_calculate_fantasy_points_return_is_float():
    assert calculate_fantasy_points.__annotations__["return"] == float

def test_search_players_has_hints():
    hints = search_players.__annotations__
    assert len(hints) > 0, "search_players mein koi type hint nahi!"

def test_db_stats_has_return_hint():
    hints = db_stats.__annotations__
    assert "return" in hints, "db_stats return hint missing!"

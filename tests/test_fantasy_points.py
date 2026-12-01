import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from backend.database import calculate_fantasy_points

def test_playing_xi_bonus():
    assert calculate_fantasy_points(is_playing_xi=True) == 4.0

def test_bench_zero():
    assert calculate_fantasy_points(is_playing_xi=False) == 0.0

def test_runs():
    assert calculate_fantasy_points(runs=30, is_playing_xi=False) == 30.0

def test_fifty_bonus():
    assert calculate_fantasy_points(runs=50, is_playing_xi=False) == 58.0

def test_century_bonus():
    assert calculate_fantasy_points(runs=100, is_playing_xi=False) == 116.0

def test_duck_penalty():
    assert calculate_fantasy_points(runs=0, got_out=True, balls_faced=5, is_playing_xi=False) == -2.0

def test_wicket_points():
    assert calculate_fantasy_points(wickets=2, is_playing_xi=False) == 50.0

def test_three_wicket_bonus():
    assert calculate_fantasy_points(wickets=3, is_playing_xi=False) == 83.0

def test_catch_points():
    assert calculate_fantasy_points(catches=1, is_playing_xi=False) == 8.0

def test_stumping_points():
    assert calculate_fantasy_points(stumpings=1, is_playing_xi=False) == 12.0

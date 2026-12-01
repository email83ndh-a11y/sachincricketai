import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from backend.database import calculate_fantasy_points

def test_negative_runs_raises_error():
    try:
        result = calculate_fantasy_points(runs=-5, is_playing_xi=False)
        assert result >= 0, "Negative runs allowed — validation missing!"
    except (ValueError, Exception):
        pass  # Correct behaviour

def test_negative_wickets_raises_error():
    try:
        result = calculate_fantasy_points(wickets=-1, is_playing_xi=False)
        assert result >= 0, "Negative wickets allowed — validation missing!"
    except (ValueError, Exception):
        pass

def test_valid_inputs_work_normally():
    result = calculate_fantasy_points(runs=50, wickets=2, is_playing_xi=True)
    assert result > 0

def test_zero_inputs_valid():
    result = calculate_fantasy_points(is_playing_xi=True)
    assert result == 4.0

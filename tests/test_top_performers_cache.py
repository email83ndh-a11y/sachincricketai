from unittest.mock import patch

from backend import database


def test_get_top_performers_uses_cache_for_repeated_dashboard_fetches():
    cached = [{
        "player_name": "Virat Kohli",
        "team": "RCB",
        "role": "BAT",
        "credit": 9.0,
        "metric": "fantasy_points",
        "value": 20.0,
        "matches_played": 1,
        "total_runs": 20,
        "batting_avg": 20.0,
        "strike_rate": 150.0,
    }]

    with patch("backend.database.cache_get", return_value=cached) as mock_cache_get, \
         patch("backend.database.read_session") as mock_read_session:
        result = database.get_top_performers(
            metric="fantasy_points",
            top_n=5,
            venue="Eden Gardens",
            match_type="T20",
        )

    assert result == cached
    mock_cache_get.assert_called_once()
    mock_read_session.assert_not_called()

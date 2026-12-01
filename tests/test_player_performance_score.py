from backend.database import calculate_player_performance_score


def test_calculate_player_performance_score_returns_composite_metrics():
    recent_matches = [
        {"fantasy_points": 52, "runs": 36, "wickets": 0, "catches": 1, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 58, "runs": 41, "wickets": 1, "catches": 0, "stumpings": 0, "run_outs": 1, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 33, "runs": 22, "wickets": 2, "catches": 0, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Delhi Capitals"},
        {"fantasy_points": 61, "runs": 44, "wickets": 0, "catches": 2, "stumpings": 0, "run_outs": 0, "venue": "Eden Gardens", "opposition": "Mumbai Indians"},
        {"fantasy_points": 48, "runs": 31, "wickets": 0, "catches": 1, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 70, "runs": 52, "wickets": 1, "catches": 1, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 40, "runs": 27, "wickets": 0, "catches": 1, "stumpings": 0, "run_outs": 0, "venue": "Eden Gardens", "opposition": "Delhi Capitals"},
        {"fantasy_points": 66, "runs": 48, "wickets": 2, "catches": 0, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 54, "runs": 39, "wickets": 0, "catches": 2, "stumpings": 0, "run_outs": 0, "venue": "Wankhede", "opposition": "Mumbai Indians"},
        {"fantasy_points": 72, "runs": 57, "wickets": 1, "catches": 1, "stumpings": 0, "run_outs": 1, "venue": "Wankhede", "opposition": "Mumbai Indians"},
    ]

    profile = calculate_player_performance_score(
        "Test Player",
        recent_matches=recent_matches,
        venue="Wankhede",
        opposition="Mumbai Indians",
    )

    assert "last_5_matches" in profile
    assert "last_10_matches" in profile
    assert "recent_form" in profile
    assert "batting_score" in profile
    assert "bowling_score" in profile
    assert "fielding_score" in profile
    assert "opposition_performance" in profile
    assert "venue_performance" in profile
    assert "player_performance_score" in profile
    assert "role_analysis" in profile

    assert profile["last_5_matches"]["average_fantasy_points"] > 0
    assert profile["last_10_matches"]["average_fantasy_points"] > 0
    assert 0 <= profile["player_performance_score"] <= 100
    assert profile["recent_form"]["trend"] in {"improving", "stable", "declining"}
    for role_name in [
        "opener",
        "middle_order",
        "finisher",
        "all_rounder",
        "powerplay_bowler",
        "death_bowler",
        "spinner",
    ]:
        assert role_name in profile["role_analysis"]

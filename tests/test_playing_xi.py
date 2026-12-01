from backend.playing_xi_engine import penalize_low_xi_confidence, predict_player_playing_xi


def test_predict_player_playing_xi_returns_probability_and_role():
    result = predict_player_playing_xi("Virat Kohli", team="India", opponent="Pakistan")

    assert 0 <= result.playing_probability_pct <= 100
    assert result.role in {"WK", "BAT", "AR", "BOWL"}
    assert result.confidence in {"high", "medium", "low"}
    assert result.expected_position >= 1


def test_penalize_low_xi_confidence_reduces_projection_for_unreliable_players():
    players = [{"player": "Test XI Risk", "adjusted_pts": 80.0, "predicted_pts": 80.0}]
    adjusted = penalize_low_xi_confidence(players, team="India", opponent="Pakistan")

    assert adjusted[0]["playing_xi_certainty"] >= 0
    assert adjusted[0]["expected_xi_probability"] >= 0
    assert adjusted[0]["adjusted_pts"] <= 80.0

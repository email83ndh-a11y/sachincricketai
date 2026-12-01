import pytest
from tests.conftest import requires_db
from backend.correlation_engine import compute_pair_correlation, evaluate_team_synergy


@requires_db
def test_opener_vs_opposition_opening_bowler_is_negative():
    result = compute_pair_correlation(
        "Rohit Sharma",
        "Mohammed Shami",
        batter_team="India",
        bowler_team="India",
        opposition_team="India",
        venue="Wankhede Stadium",
    )
    assert result["correlation_score"] < 0
    assert "negative" in result["direction"].lower()


def test_same_team_wk_and_top_order_batter_is_positive():
    team = ["KL Rahul", "Rohit Sharma", "Virat Kohli"]
    result = evaluate_team_synergy(team, team_name="India")
    assert result["synergy_score"] > 0
    assert result["positive_pairs"]

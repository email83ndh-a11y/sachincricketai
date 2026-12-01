from backend.match_scenario_engine import assign_team_scenario, evaluate_match_scenario


def test_high_scoring_match_scenario_is_ranked_high():
    scenario = evaluate_match_scenario(
        venue="Wankhede Stadium",
        pitch_type="BATTING",
        weather="CLEAR",
        toss_decision="field",
        dew_probability=75,
        match_type="T20",
    )
    assert scenario["scenario_name"] == "High-scoring match"


def test_spin_match_scenario_is_ranked_for_chepauk():
    scenario = evaluate_match_scenario(
        venue="Chepauk",
        pitch_type="SPIN",
        weather="CLEAR",
        toss_decision="bat",
        match_type="T20",
    )
    assert scenario["scenario_name"] == "Spin-dominant match"


def test_team_scenario_assignment_returns_bias():
    result = assign_team_scenario(
        ["Rohit Sharma", "KL Rahul", "Jasprit Bumrah", "Ravindra Jadeja"],
        venue="Chepauk",
        pitch_type="SPIN",
        toss_decision="field",
        match_type="T20",
    )
    assert result["team_scenario_code"] in {"E", "D", "B"}
    assert "team_scenario_bias" in result

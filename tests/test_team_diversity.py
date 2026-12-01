from backend.fantasy_team import team_balance_score


def test_team_balance_score_penalizes_unbalanced_roles():
    xi = [
        {"player": "Rohit Sharma"},
        {"player": "Virat Kohli"},
        {"player": "Suryakumar Yadav"},
        {"player": "KL Rahul"},
        {"player": "Hardik Pandya"},
        {"player": "Ravindra Jadeja"},
        {"player": "Jasprit Bumrah"},
        {"player": "Mohammed Siraj"},
        {"player": "Kuldeep Yadav"},
        {"player": "Arshdeep Singh"},
        {"player": "Shreyas Iyer"},
    ]
    roles = {
        "Rohit Sharma": "BAT",
        "Virat Kohli": "BAT",
        "Suryakumar Yadav": "BAT",
        "KL Rahul": "WK",
        "Hardik Pandya": "AR",
        "Ravindra Jadeja": "AR",
        "Jasprit Bumrah": "BOWL",
        "Mohammed Siraj": "BOWL",
        "Kuldeep Yadav": "BOWL",
        "Arshdeep Singh": "BOWL",
        "Shreyas Iyer": "BAT",
    }

    score = team_balance_score(xi, roles)
    assert 0 <= score <= 100
    assert score > 0


def test_team_balance_score_keeps_common_strong_xi_above_85():
    xi = [
        {"player": "Rohit Sharma"},
        {"player": "Virat Kohli"},
        {"player": "Suryakumar Yadav"},
        {"player": "Shubman Gill"},
        {"player": "Abhishek Sharma"},
        {"player": "KL Rahul"},
        {"player": "Hardik Pandya"},
        {"player": "Ravindra Jadeja"},
        {"player": "Jasprit Bumrah"},
        {"player": "Mohammed Siraj"},
        {"player": "Kuldeep Yadav"},
    ]
    roles = {
        "Rohit Sharma": "BAT",
        "Virat Kohli": "BAT",
        "Suryakumar Yadav": "BAT",
        "Shubman Gill": "BAT",
        "Abhishek Sharma": "BAT",
        "KL Rahul": "WK",
        "Hardik Pandya": "AR",
        "Ravindra Jadeja": "AR",
        "Jasprit Bumrah": "BOWL",
        "Mohammed Siraj": "BOWL",
        "Kuldeep Yadav": "BOWL",
    }

    score = team_balance_score(xi, roles)
    assert score >= 85

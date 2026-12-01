from backend.advanced_fantasy import get_advanced_team


def _team_comp(team_name):
    if team_name == "CSK":
        return {
            "team": team_name,
            "total_players": 2,
            "by_role": {
                "WK": [{"name": "Ruturaj Gaikwad", "dream11_credit": 9.5}],
                "BAT": [{"name": "Shivam Dube", "dream11_credit": 8.5}],
                "AR": [{"name": "Ravindra Jadeja", "dream11_credit": 9.0}],
                "BOWL": [{"name": "Deepak Chahar", "dream11_credit": 8.5}],
            },
        }
    return {
        "team": team_name,
        "total_players": 2,
        "by_role": {
            "WK": [{"name": "Ishan Kishan", "dream11_credit": 8.5}],
            "BAT": [{"name": "Suryakumar Yadav", "dream11_credit": 9.0}],
            "AR": [{"name": "Hardik Pandya", "dream11_credit": 9.5}],
            "BOWL": [{"name": "Jasprit Bumrah", "dream11_credit": 9.5}],
        },
    }


def test_get_advanced_team_returns_analysis_summary(monkeypatch):
    import backend.database as database_module
    import backend.fantasy_team as fantasy_team_module

    monkeypatch.setattr(database_module, "get_team_composition", _team_comp)
    monkeypatch.setattr(fantasy_team_module, "_score_players_for_match", lambda *args, **kwargs: [])

    def fake_select_best_xi(**kwargs):
        return {
            "best_xi": [
                "Ruturaj Gaikwad",
                "Shivam Dube",
                "Ravindra Jadeja",
                "Deepak Chahar",
                "Ishan Kishan",
                "Suryakumar Yadav",
                "Hardik Pandya",
                "Jasprit Bumrah",
                "Ruturaj Gaikwad",
                "Shivam Dube",
                "Ravindra Jadeja",
            ],
            "captain": "Ravindra Jadeja",
            "vice_captain": "Jasprit Bumrah",
            "candidate_pool": [],
            "detailed": [
                {"player": "Ruturaj Gaikwad", "role": "BAT", "team": "CSK", "credit": 9.5,
                 "form": 75, "adjusted_pts": 72, "predicted_pts": 72, "ownership_pct": 38,
                 "risk_score": 42, "confidence": "high"},
                {"player": "Shivam Dube", "role": "BAT", "team": "CSK", "credit": 8.5,
                 "form": 68, "adjusted_pts": 68, "predicted_pts": 68, "ownership_pct": 29,
                 "risk_score": 46, "confidence": "medium"},
                {"player": "Ravindra Jadeja", "role": "AR", "team": "CSK", "credit": 9.0,
                 "form": 72, "adjusted_pts": 79, "predicted_pts": 79, "ownership_pct": 52,
                 "risk_score": 38, "confidence": "high"},
                {"player": "Deepak Chahar", "role": "BOWL", "team": "CSK", "credit": 8.5,
                 "form": 58, "adjusted_pts": 56, "predicted_pts": 56, "ownership_pct": 27,
                 "risk_score": 49, "confidence": "medium"},
                {"player": "Ishan Kishan", "role": "WK", "team": "MI", "credit": 8.5,
                 "form": 70, "adjusted_pts": 66, "predicted_pts": 66, "ownership_pct": 41,
                 "risk_score": 51, "confidence": "medium"},
                {"player": "Suryakumar Yadav", "role": "BAT", "team": "MI", "credit": 9.0,
                 "form": 82, "adjusted_pts": 84, "predicted_pts": 84, "ownership_pct": 62,
                 "risk_score": 35, "confidence": "high"},
                {"player": "Hardik Pandya", "role": "AR", "team": "MI", "credit": 9.5,
                 "form": 76, "adjusted_pts": 78, "predicted_pts": 78, "ownership_pct": 58,
                 "risk_score": 50, "confidence": "medium"},
                {"player": "Jasprit Bumrah", "role": "BOWL", "team": "MI", "credit": 9.5,
                 "form": 81, "adjusted_pts": 86, "predicted_pts": 86, "ownership_pct": 64,
                 "risk_score": 31, "confidence": "high"},
            ],
        }

    monkeypatch.setattr(fantasy_team_module, "select_best_xi", fake_select_best_xi)

    result = get_advanced_team("CSK", "MI", venue="Wankhede")

    assert "analysis" in result
    assert isinstance(result["analysis"], dict)
    assert "summary" in result["analysis"]
    assert "recommendations" in result["analysis"]
    assert isinstance(result["analysis"]["recommendations"], list)
    assert result["analysis"]["recommendations"]
    assert "differential_picks" in result["analysis"]
    assert isinstance(result["analysis"]["differential_picks"], list)
    for key in (
        "best_playing_xi", "player_selection_ranking", "opponent_analysis",
        "failure_players", "recent_form_analysis", "workload_analysis",
        "safe_picks", "differential_picks_ranked", "high_risk_picks",
        "alternative_teams", "captain_candidates", "vice_captain_candidates",
    ):
        assert key in result["analysis"]
    assert result["analysis"]["summary"]["weights"]["recent_form"] == 0.30

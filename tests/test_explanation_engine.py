from backend.explanation_engine import (
    explain_player,
    explain_team,
    explain_captain,
    explain_vice_captain,
    explain_prediction,
    build_explainability_report,
)


def test_explanation_engine_has_product_level_sections():
    player = {
        "name": "Virat Kohli",
        "role": "BAT",
        "team": "RCB",
        "projected_points": 86,
        "recent_form": 8.6,
        "venue_advantage": 0.82,
        "matchup_advantage": 0.74,
        "xi_confidence": 0.9,
    }

    report = build_explainability_report(
        player=player,
        team_name="RCB",
        team1="RCB",
        team2="CSK",
        venue="Chinnaswamy",
        captain="Virat Kohli",
        vice_captain="Faf du Plessis",
        prediction={
            "team1_win_pct": 58,
            "team2_win_pct": 42,
            "winner": "RCB",
            "confidence": 74,
        },
    )

    assert "why_this_player" in report
    assert "why_this_team" in report
    assert "why_captain" in report
    assert "why_vice_captain" in report
    assert "why_this_prediction" in report
    assert "headline" in report
    assert "Virat Kohli" in report["why_this_player"][0]

    player_reason = explain_player(player)
    team_reason = explain_team("RCB", "RCB", "CSK", "Chinnaswamy")
    captain_reason = explain_captain("Virat Kohli", "RCB", 86, 8.6)
    vc_reason = explain_vice_captain("Faf du Plessis", "RCB", 71, 7.8)
    prediction_reason = explain_prediction("RCB", "CSK", 58, 42, venue="Chinnaswamy")

    assert isinstance(player_reason, list)
    assert isinstance(team_reason, list)
    assert isinstance(captain_reason, list)
    assert isinstance(vc_reason, list)
    assert isinstance(prediction_reason, list)
    assert any("Why this player" in item for item in player_reason)
    assert any("Why this team" in item for item in team_reason)
    assert any("Why Captain" in item for item in captain_reason)
    assert any("Why Vice Captain" in item for item in vc_reason)
    assert any("Why this prediction" in item for item in prediction_reason)

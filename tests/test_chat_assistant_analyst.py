from backend import chat_assistant


def test_handle_message_explains_player_selection_like_analyst(monkeypatch):
    monkeypatch.setattr(chat_assistant, "_find_player_in_text", lambda text: "Virat Kohli")
    monkeypatch.setattr(
        chat_assistant,
        "get_player_recent_form",
        lambda player, last_n=10: {
            "matches": 5,
            "avg_fantasy_pts": 91.0,
            "batting": {"average": 52.0, "strike_rate": 152.0},
            "bowling": {"wickets": 0, "economy": 0},
            "form": [
                {"fantasy_points": 91},
                {"fantasy_points": 86},
                {"fantasy_points": 83},
                {"fantasy_points": 89},
                {"fantasy_points": 94},
            ],
        },
    )
    monkeypatch.setattr(
        chat_assistant,
        "get_player_vs_venue",
        lambda player, venue: {"matches": 4, "avg_fp": 87.0},
    )
    monkeypatch.setattr(
        chat_assistant,
        "get_venue_stats",
        lambda venue: {"matches": 12, "pitch_type": "BALANCED", "batting_factor": 5.2},
    )
    monkeypatch.setattr(
        chat_assistant,
        "feature_playing_xi_prediction",
        lambda team, opponent=None, last_n=5: {
            "team": team,
            "predicted_xi": [{"player": "Virat Kohli", "playing_probability_pct": 94}],
        },
    )
    monkeypatch.setattr(
        chat_assistant,
        "feature_ai_explanation",
        lambda player, team1=None, team2=None, venue=None: {
            "player": player,
            "reasons": ["form is excellent", "venue is good", "probable XI entry"],
            "predicted_pts": 91,
            "message": "AI explanation fallback",
        },
    )

    result = chat_assistant.handle_message("Why did you select Virat Kohli?", {"last_teams": ["RCB", "CSK"], "last_venue": "Chinnaswamy"})

    assert "Selected because:" in result["reply"]
    assert "5-match form score 88" in result["reply"] or "5-match form score 91" in result["reply"]
    assert "Venue score 87" in result["reply"]
    assert "Expected batting position" in result["reply"]
    assert "XI probability 94%" in result["reply"]

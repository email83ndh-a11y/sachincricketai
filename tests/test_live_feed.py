import pytest
from pydantic import ValidationError

from backend.live_feed import LiveFeedUpdate, apply_live_availability, normalize_feed_update


def _update(**overrides):
    payload = {
        "match_id": "match-123",
        "team1": "Team A",
        "team2": "Team B",
        "status": "live",
        "playing_xi": [{"name": "Batter", "team": "Team A", "is_confirmed": True}],
        "player_stats": [
            {"name": "Batter", "team": "Team A", "runs": 10, "balls_faced": 5, "fours": 1},
            {"name": "Substitute", "team": "Team B", "runs": 10, "balls_faced": 5, "fours": 1},
        ],
    }
    payload.update(overrides)
    return LiveFeedUpdate.model_validate(payload)


def test_normalized_feed_scores_players_using_confirmed_xi():
    snapshot = normalize_feed_update(_update())

    scores = {player["name"]: player["points"] for player in snapshot["player_points"]}
    assert scores == {"Batter": 18.0, "Substitute": 14.0}
    assert snapshot["match_id"] == "match-123"
    assert snapshot["updated_at"]


def test_feed_rejects_negative_stats_and_unknown_status():
    with pytest.raises(ValidationError):
        _update(player_stats=[{"name": "Batter", "runs": -1}])
    with pytest.raises(ValidationError):
        _update(status="delayed")


def test_provider_xi_and_injury_incidents_update_fantasy_availability(monkeypatch):
    from backend import fantasy_team

    updates = []
    monkeypatch.setattr(
        fantasy_team,
        "update_player_status",
        lambda player, **status: updates.append((player, status)),
    )
    update = _update(
        injuries=[{
            "player": "Injured Player",
            "team": "Team A",
            "details": "Hamstring injury",
            "replacement": "Substitute",
        }]
    )

    apply_live_availability(update)

    assert updates[0][0] == "Batter"
    assert updates[0][1]["is_playing"] is True
    assert ("Injured Player", {
        "is_playing": False,
        "is_injured": True,
        "news": "Hamstring injury",
    }) in updates
    assert updates[-1][0] == "Substitute"
    assert updates[-1][1]["is_playing"] is True

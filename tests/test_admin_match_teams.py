from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from backend import admin_match_teams as match_teams


def test_duplicate_team_key_ignores_player_order_and_case():
    first = {
        "match_label": "Mumbai Indians vs Chennai Super Kings",
        "players": [{"name": "Player One"}, {"name": "Player Two"}],
        "captain": "Player One",
        "vice_captain": "Player Two",
    }
    duplicate = {
        "match_label": "  MUMBAI Indians vs Chennai Super Kings ",
        "players": [{"name": " player two "}, {"name": "PLAYER ONE"}],
        "captain": " player one ",
        "vice_captain": "PLAYER TWO",
    }
    assert match_teams._team_duplicate_key(first) == match_teams._team_duplicate_key(duplicate)


def test_admin_team_visibility_windows_and_seven_day_expiry():
    match_start = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    rows = [
        {"id": 1, "match_date": match_start},
        {"id": 2, "match_date": match_start + timedelta(hours=1)},
        {"id": 3, "match_date": match_start - timedelta(hours=2)},
        {"id": 4, "match_date": match_start - timedelta(days=7)},
    ]

    before_unlock = match_teams._classify_visible_teams(
        rows[:1], match_start - timedelta(minutes=31)
    )
    assert before_unlock["unlocked"] == []
    assert before_unlock["locked"][0]["unlocks_at"] == (
        match_start - timedelta(minutes=30)
    ).isoformat()

    at_unlock = match_teams._classify_visible_teams(
        rows[:1], match_start - timedelta(minutes=30)
    )
    assert [team["id"] for team in at_unlock["unlocked"]] == [1]
    assert at_unlock["locked"] == []

    at_start = match_teams._classify_visible_teams(rows[:1], match_start)
    assert [team["id"] for team in at_start["past"]] == [1]
    assert at_start["unlocked"] == []

    before_expiry = match_teams._classify_visible_teams(
        rows[:1], match_start + timedelta(days=7) - timedelta(seconds=1)
    )
    assert [team["id"] for team in before_expiry["past"]] == [1]

    at_expiry = match_teams._classify_visible_teams(
        rows[:1], match_start + timedelta(days=7)
    )
    assert at_expiry["past"] == []
    assert at_expiry["unlocked"] == []
    assert at_expiry["locked"] == []


def test_match_team_naive_datetime_is_interpreted_as_ist():
    actual = match_teams.match_datetime_utc(datetime(2026, 11, 30, 18, 0))
    assert actual == datetime(2026, 11, 30, 12, 30, tzinfo=timezone.utc)


def test_publish_team_persists_fixed_30_minute_unlock(monkeypatch):
    captured = {}

    @contextmanager
    def fake_db_session():
        yield type("FakeConnection", (), {"execute": lambda *_args: None})()

    def fake_fetchone(_conn, _query, params):
        captured["params"] = params
        return {"id": 1}

    monkeypatch.setattr(match_teams, "db_session", fake_db_session)
    monkeypatch.setattr(match_teams, "_fetchone", fake_fetchone)
    monkeypatch.setattr(match_teams, "_normalize_players_payload", lambda players: players)

    match_teams.publish_team({
        "match_label": "India vs Australia",
        "match_date": datetime(2026, 11, 30, 18, 0),
        "players": [],
    })

    assert captured["params"][5] == datetime(2026, 11, 30, 12, 30, tzinfo=timezone.utc)
    assert captured["params"][6] == 30


def test_update_team_persists_edited_fields_and_fixed_unlock(monkeypatch):
    captured = {}

    @contextmanager
    def fake_db_session():
        yield type("FakeConnection", (), {"execute": lambda *_args: None})()

    def fake_fetchone(_conn, query, params):
        if query.lstrip().startswith("SELECT"):
            return {"id": 42, "match_label": "Original match", "match_id": ""}
        captured["params"] = params
        return {"id": params[-1], "match_label": params[0]}

    monkeypatch.setattr(match_teams, "db_session", fake_db_session)
    monkeypatch.setattr(match_teams, "_fetchone", fake_fetchone)
    monkeypatch.setattr(match_teams, "_normalize_players_payload", lambda players: players)

    result = match_teams.update_team(42, {
        "match_label": "Updated match",
        "match_date": datetime(2026, 11, 30, 18, 0),
        "captain": "Player One",
        "players": [{"name": "Player One"}],
    })

    assert result == {"id": 42, "match_label": "Updated match"}
    assert captured["params"][4] == datetime(2026, 11, 30, 12, 30, tzinfo=timezone.utc)
    assert captured["params"][5] == 30
    assert captured["params"][-1] == 42


def test_visible_teams_are_subscription_gated_and_split_by_status(monkeypatch):
    now = datetime.now(timezone.utc)
    rows = [
        {"id": 1, "match_date": now + timedelta(hours=2)},
        {"id": 2, "match_date": now + timedelta(minutes=20)},
        {"id": 3, "match_date": now - timedelta(hours=1)},
        {"id": 4, "match_date": now - timedelta(days=8)},
    ]

    class FakeResult:
        def fetchall(self):
            return rows

    class FakeConnection:
        def execute(self, _query):
            return FakeResult()

    @contextmanager
    def fake_read_session():
        yield FakeConnection()

    monkeypatch.setattr(match_teams, "user_has_active_subscription", lambda _user_id: True)
    monkeypatch.setattr(match_teams, "read_session", fake_read_session)
    result = match_teams.get_visible_teams_for_user("paid-user")

    assert result["has_active_subscription"] is True
    assert [team["id"] for team in result["locked"]] == [1]
    assert [team["id"] for team in result["unlocked"]] == [2]
    assert [team["id"] for team in result["past"]] == [3]
    assert "unlocks_at" in result["locked"][0]

    monkeypatch.setattr(match_teams, "user_has_active_subscription", lambda _user_id: False)
    assert match_teams.get_visible_teams_for_user("free-user") == {
        "has_active_subscription": False,
        "unlocked": [],
        "locked": [],
        "past": [],
    }

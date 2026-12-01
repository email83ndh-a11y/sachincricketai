from backend import notifications


def test_published_notification_is_queued_without_exposing_player_data(monkeypatch):
    calls = []
    monkeypatch.setattr(
        notifications,
        "_queue_for_active_subscribers",
        lambda *args: calls.append(args) or 3,
    )
    monkeypatch.setattr(notifications, "PUBLIC_APP_URL", "https://cricket.example")

    queued = notifications.queue_match_team_notification(
        {
            "id": 17,
            "match_label": "Mumbai vs Chennai",
            "players": [{"name": "Private player"}],
        },
        "published",
    )

    assert queued == 3
    event_key, subject, body = calls[0]
    assert event_key == "match-team-published:17"
    assert "Mumbai vs Chennai" in body
    assert "30 minutes" in body
    assert "https://cricket.example/index.html" in body
    assert "Private player" not in body


def test_updated_notification_key_changes_for_each_edit(monkeypatch):
    calls = []
    monkeypatch.setattr(
        notifications,
        "_queue_for_active_subscribers",
        lambda *args: calls.append(args) or 1,
    )
    for updated_at in ("2026-11-30T10:00:00+00:00", "2026-11-30T10:01:00+00:00"):
        notifications.queue_match_team_notification(
            {"id": 5, "match_label": "India vs Australia", "updated_at": updated_at},
            "updated",
        )

    assert calls[0][0] != calls[1][0]
    assert all("updated" in call[1].lower() for call in calls)


def test_outbox_failure_retries_then_marks_failed(monkeypatch):
    updates = []

    class FakeResult:
        def fetchall(self):
            return [item]

    class FakeConnection:
        def execute(self, query, params):
            if "WITH candidates AS" in query:
                return FakeResult()
            updates.append((query, params))
            return self

    class FakeContext:
        def __enter__(self):
            return FakeConnection()

        def __exit__(self, *_args):
            return False

    class FakeSession:
        def __call__(self):
            return FakeContext()

    item = {
        "id": 12,
        "user_id": 8,
        "recipient": "user@example.com",
        "subject": "Test",
        "body": "Body",
        "attempts": notifications.MAX_ATTEMPTS,
    }

    monkeypatch.setattr(
        notifications,
        "db_session",
        FakeSession(),
    )
    monkeypatch.setattr(
        notifications,
        "_send_email",
        lambda *_args: (_ for _ in ()).throw(RuntimeError("SMTP unavailable")),
    )
    assert notifications.dispatch_pending_notifications(limit=1) == 0
    assert updates
    assert updates[-1][1][0] == "failed"

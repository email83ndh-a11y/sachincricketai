from contextlib import contextmanager
from types import SimpleNamespace

from backend import api


def test_self_account_deletion_cancels_and_anonymizes_retained_records(monkeypatch):
    executed = []

    class FakeCursor:
        rowcount = 1

        def fetchone(self):
            return {
                "id": 23,
                "username": "cricket_user",
                "email": "user@example.com",
                "phone": "+911234567890",
                "role": "user",
            }

    class FakeConnection:
        def execute(self, query, params=()):
            executed.append((query, params))
            return FakeCursor()

    @contextmanager
    def fake_db_session():
        yield FakeConnection()

    monkeypatch.setattr(api, "db_session", fake_db_session)
    request = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))

    result = api.auth_delete_self(
        request,
        api.DeleteMyAccountRequest(confirmation="cricket_user"),
        {
            "id": 23,
            "username": "cricket_user",
            "role": "user",
        },
    )

    assert result["data"]["deleted"] is True
    assert result["data"]["anonymized_payment_id"] == "deleted_user_23"
    assert any(
        "UPDATE subscriptions SET status='cancelled', user_id=%s" in query
        and params == ("deleted_user_23", "23")
        for query, params in executed
    )
    assert any(
        "UPDATE payments SET user_id=%s" in query
        and params == ("deleted_user_23", "23")
        for query, params in executed
    )
    assert any("DELETE FROM otp_codes" in query for query, _params in executed)
    assert any("DELETE FROM users" in query for query, _params in executed)


def test_self_account_deletion_requires_exact_username_confirmation():
    try:
        api.auth_delete_self(
            SimpleNamespace(client=None),
            api.DeleteMyAccountRequest(confirmation="wrong-user"),
            {"id": 23, "username": "cricket_user", "role": "user"},
        )
    except api.HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("Mismatched confirmation should not delete the account.")

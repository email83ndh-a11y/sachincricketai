from contextlib import contextmanager
from datetime import datetime

import backend.subscription as subscription


class _UsageConnection:
    def __init__(self, calls_today):
        self.calls_today = calls_today

    def execute(self, query, params=()):
        return self

    def fetchone(self):
        return {
            "api_calls_today": self.calls_today,
            "last_reset_date": datetime.now(subscription.USAGE_TIMEZONE).date().isoformat(),
        }


def _stub_subscription(monkeypatch, plan):
    subscription_info = {
        "success": True,
        "plan": plan,
        "is_active": True,
        "is_unlimited": False,
        "limits": subscription.PLAN_LIMITS[plan],
    }
    monkeypatch.setattr(subscription, "get_subscription", lambda user_id: subscription_info)


def _stub_usage_db(monkeypatch, calls_today):
    @contextmanager
    def fake_db_session():
        yield _UsageConnection(calls_today)

    monkeypatch.setattr(subscription, "db_session", fake_db_session)


def test_free_plan_allows_one_team_per_india_day(monkeypatch):
    _stub_subscription(monkeypatch, "free")
    _stub_usage_db(monkeypatch, calls_today=0)

    result = subscription.check_limit("user-1", action="team")

    assert result["allowed"] is True
    assert result["limit"] == 1
    assert result["used"] == 0


def test_free_plan_blocks_a_second_team_same_day(monkeypatch):
    _stub_subscription(monkeypatch, "free")
    _stub_usage_db(monkeypatch, calls_today=10)

    result = subscription.check_limit("user-1", action="team")

    assert result["allowed"] is False
    assert result["limit"] == 1
    assert result["used"] == 1


def test_premium_plan_uses_daily_team_cap(monkeypatch):
    _stub_subscription(monkeypatch, "premium")
    _stub_usage_db(monkeypatch, calls_today=998 * 10)

    result = subscription.check_limit("user-1", action="team")

    assert result["allowed"] is True
    assert result["limit"] == 999
    assert result["used"] == 998


def test_limit_check_fails_closed_when_usage_db_fails(monkeypatch):
    _stub_subscription(monkeypatch, "free")

    @contextmanager
    def failing_db_session():
        raise RuntimeError("database unavailable")
        yield

    monkeypatch.setattr(subscription, "db_session", failing_db_session)

    result = subscription.check_limit("user-1", action="team")

    assert result["allowed"] is False
    assert "could not be verified" in result["reason"].lower()

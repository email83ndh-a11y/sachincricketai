from contextlib import nullcontext
from datetime import datetime, timezone

from backend import database
from backend import api
from fastapi.testclient import TestClient


def test_audit_log_query_is_paginated_and_filters_by_action(monkeypatch):
    queries = []
    rows = [{
        "id": 8,
        "action": "admin_account_deleted",
        "performed_by": "admin",
        "detail": "{}",
        "ip_address": "127.0.0.1",
        "created_at": datetime.now(timezone.utc),
    }]
    monkeypatch.setattr(database, "read_session", lambda: nullcontext(object()))

    def fake_fetchone(_conn, sql, params=()):
        queries.append((sql, params))
        return {"n": 4}

    def fake_fetchall(_conn, sql, params=()):
        queries.append((sql, params))
        return rows

    monkeypatch.setattr(database, "_fetchone", fake_fetchone)
    monkeypatch.setattr(database, "_fetchall", fake_fetchall)

    report = database.get_audit_logs(limit=20, offset=10, action="admin_account_deleted")

    assert report == {"total": 4, "logs": rows}
    assert queries[0][1] == ("admin_account_deleted",)
    assert queries[1][1] == ("admin_account_deleted", 20, 10)
    assert "ORDER BY created_at DESC, id DESC" in queries[1][0]


def test_admin_audit_endpoint_returns_schema_validated_report(monkeypatch):
    monkeypatch.setattr(
        api,
        "get_audit_logs",
        lambda **_kwargs: {
            "total": 1,
            "logs": [{
                "id": 8,
                "action": "admin_account_deleted",
                "performed_by": "admin",
                "detail": "{}",
                "ip_address": "127.0.0.1",
                "created_at": datetime.now(timezone.utc),
            }],
        },
    )
    headers = {"x-admin-token": api.ADMIN_TOKEN} if api.ADMIN_TOKEN else {}

    with TestClient(api.app) as client:
        response = client.get("/admin/audit-logs", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"]["total"] == 1
    assert response.json()["data"]["logs"][0]["action"] == "admin_account_deleted"


def test_admin_data_validation_endpoint_validates_report_shape(monkeypatch):
    report = {
        "total_matches": 0,
        "total_deliveries": 0,
        "total_players": 0,
        "completed_matches_missing_deliveries": 0,
        "missing_delivery_samples": [],
        "duplicate_delivery_groups": 0,
        "duplicate_delivery_excess_rows": 0,
        "duplicate_delivery_samples": [],
        "possible_duplicate_match_groups": 0,
        "possible_duplicate_match_samples": [],
        "player_names_missing_from_master": 0,
        "missing_player_samples": [],
        "ipl_season_coverage": [],
    }
    monkeypatch.setattr(api, "get_data_validation_report", lambda **_kwargs: report)
    headers = {"x-admin-token": api.ADMIN_TOKEN} if api.ADMIN_TOKEN else {}

    with TestClient(api.app) as client:
        response = client.get("/admin/data-validation", headers=headers)

    assert response.status_code == 200
    assert response.json()["data"] == report

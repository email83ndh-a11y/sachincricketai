import asyncio
import json
from types import SimpleNamespace

import psycopg2
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import auth
from backend.api import app, global_exception_handler
from backend.auth import LoginRequest, RegisterRequest
from backend.database import normalize_player_role_for_db


def test_register_accepts_common_aliases_and_common_username_chars():
    req = RegisterRequest.model_validate({
        "userName": "john.doe",
        "emailAddress": "JOHN.DOE@EXAMPLE.COM",
        "phoneNumber": "+91-98765-43210",
        "pass": "Password123",
        "fullName": "  John Doe  ",
        "terms_accepted": True,
    })

    assert req.username == "john.doe"
    assert req.email == "john.doe@example.com"
    assert req.phone == "+919876543210"
    assert req.password == "Password123"
    assert req.full_name == "John Doe"


def test_login_accepts_email_and_device_aliases():
    req = LoginRequest.model_validate({
        "email": "demo@example.com",
        "password": "Password123",
        "deviceName": "Chrome on Windows",
    })

    assert req.identifier == "demo@example.com"
    assert req.device_name == "Chrome on Windows"


def test_public_registration_rejects_admin_role():
    with pytest.raises(ValidationError, match="Public registration cannot assign the admin role"):
        RegisterRequest.model_validate({
            "username": "adminsignup",
            "email": "adminsignup@example.com",
            "password": "Password123",
            "role": "admin",
            "terms_accepted": True,
        })


def test_public_registration_endpoint_rejects_admin_role():
    response = TestClient(app).post(
        "/auth/register",
        json={
            "username": "adminsignup",
            "email": "adminsignup@example.com",
            "password": "Password123",
            "role": "admin",
            "terms_accepted": True,
        },
    )

    assert response.status_code == 422


def test_register_rejects_invalid_username_spacing():
    with pytest.raises(ValidationError):
        RegisterRequest.model_validate({
            "username": "john doe",
            "email": "john@example.com",
            "password": "Password123",
            "terms_accepted": True,
        })


def test_public_registration_requires_terms_acceptance():
    with pytest.raises(ValidationError, match="terms_accepted"):
        RegisterRequest.model_validate({
            "username": "termsuser",
            "email": "terms@example.com",
            "password": "Password123",
            "terms_accepted": False,
        })


def test_team_generation_requires_login():
    response = TestClient(app).post(
        "/fantasy/team/multiple",
        json={"team1": "India", "team2": "Australia", "num_teams": 1},
    )

    assert response.status_code == 401


def test_google_signup_requires_terms_acceptance(monkeypatch):
    monkeypatch.setattr(auth, "_verify_google_id_token", lambda token: {
        "email": "new-google-user@example.com",
        "email_verified": True,
        "name": "New User",
    })
    monkeypatch.setattr(auth, "get_user_by_username_or_email", lambda email: None)

    with pytest.raises(HTTPException) as exc_info:
        auth.login_or_register_via_google("test-id-token")

    assert exc_info.value.status_code == 400


def test_optional_user_rejects_deactivated_account(monkeypatch):
    monkeypatch.setattr(auth, "decode_access_token", lambda token: {"sub": "7"})
    monkeypatch.setattr(auth, "get_user_by_id", lambda user_id: {"id": user_id, "is_active": 0})

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="token")
    with pytest.raises(HTTPException) as exc_info:
        auth.get_optional_user(credentials)

    assert exc_info.value.status_code == 403


def test_login_identifier_normalization_accepts_email_and_phone_variants():
    from backend.auth import normalize_login_identifier

    assert normalize_login_identifier(" Admin@Example.COM ") == "admin@example.com"
    assert normalize_login_identifier("+91-98765-43210") == "+919876543210"
    assert normalize_login_identifier("  AdminUser ") == "adminuser"


def test_database_player_role_normalizer_maps_aliases_to_canonical_values():
    assert normalize_player_role_for_db("batter") == "BAT"
    assert normalize_player_role_for_db("keeper") == "WK"
    assert normalize_player_role_for_db("all rounder") == "AR"
    assert normalize_player_role_for_db("bowler") == "BOWL"
    assert normalize_player_role_for_db("banana") == "BAT"


def test_database_connection_errors_return_503():
    request = SimpleNamespace(url=SimpleNamespace(path="/auth/refresh"), method="POST")
    exc = psycopg2.OperationalError(
        'connection to server at "localhost", port 5432 failed: Connection refused'
    )

    response = asyncio.run(global_exception_handler(request, exc))

    assert response.status_code == 503
    payload = json.loads(response.body.decode())
    assert payload["status"] == "error"
    assert "Database temporarily unavailable" in payload["message"]
    assert payload["request_id"]
    assert "detail" not in payload


def test_health_endpoint_is_liveness_200_even_when_database_is_unavailable(monkeypatch):
    monkeypatch.setattr("backend.database.init_db", lambda: None)
    monkeypatch.setattr("backend.api.HAS_PAYMENT", False)
    monkeypatch.setattr("backend.api.HAS_PITCH", False)
    monkeypatch.setattr("backend.api.db_health_check", lambda: {"status": "error", "error": "Connection refused"})

    with TestClient(app) as client:
        response = client.get("/health")
        readiness_response = client.get("/ready")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["data"]["status"] == "error"
    assert payload["data"]["error"] == "Connection refused"
    assert readiness_response.status_code == 503


def test_readiness_fails_when_database_schema_initialization_fails(monkeypatch):
    def fail_init():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("backend.database.init_db", fail_init)
    monkeypatch.setattr("backend.api.HAS_PAYMENT", False)
    monkeypatch.setattr("backend.api.HAS_PITCH", False)

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json()["components"] == ["database schema initialization"]


def test_readiness_succeeds_when_database_is_healthy(monkeypatch):
    monkeypatch.setattr("backend.database.init_db", lambda: None)
    monkeypatch.setattr("backend.api.HAS_PAYMENT", False)
    monkeypatch.setattr("backend.api.HAS_PITCH", False)
    monkeypatch.setattr("backend.api.db_health_check", lambda: {"status": "ok"})

    with TestClient(app) as client:
        response = client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"

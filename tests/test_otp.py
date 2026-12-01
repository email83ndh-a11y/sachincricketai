from datetime import datetime, timezone

import pytest
from fastapi import HTTPException

from backend import otp


def test_otp_request_does_not_claim_email_was_sent_without_smtp(monkeypatch):
    created = []
    monkeypatch.setattr(otp, "SMTP_USER", "")
    monkeypatch.setattr(otp, "SMTP_PASS", "")
    monkeypatch.setattr(otp, "get_latest_otp", lambda email, purpose: None)
    monkeypatch.setattr(otp, "create_otp", lambda *args: created.append(args))

    with pytest.raises(HTTPException) as exc_info:
        otp.request_otp("person@example.com")

    assert exc_info.value.status_code == 503
    assert "SMTP is not configured" in exc_info.value.detail
    assert created == []


def test_otp_request_stores_code_only_after_successful_email(monkeypatch):
    created = []
    monkeypatch.setattr(otp, "SMTP_USER", "sender@example.com")
    monkeypatch.setattr(otp, "SMTP_PASS", "test-app-password")
    monkeypatch.setattr(otp, "get_latest_otp", lambda email, purpose: None)
    monkeypatch.setattr(otp, "_generate_code", lambda: "012345")
    monkeypatch.setattr(otp, "_send_email", lambda *args: None)
    monkeypatch.setattr(otp, "create_otp", lambda *args: created.append(args))

    response = otp.request_otp(" Person@Example.com ")

    assert response["message"] == "OTP sent to person@example.com."
    assert len(created) == 1
    email, code_hash, purpose, expires_at = created[0]
    assert email == "person@example.com"
    assert code_hash == otp._hash_code("012345", email)
    assert purpose == "login"
    assert expires_at > datetime.now(timezone.utc)


def test_otp_hash_is_bound_to_email_and_secret():
    original_secret = otp.JWT_SECRET
    first = otp._hash_code("012345", "Person@example.com")

    assert first == otp._hash_code("012345", "person@example.com")
    assert first != otp._hash_code("012345", "other@example.com")
    assert first != otp._hash_code("012346", "person@example.com")

    otp.JWT_SECRET = "different-test-secret"
    try:
        assert first != otp._hash_code("012345", "person@example.com")
    finally:
        otp.JWT_SECRET = original_secret

"""
otp.py — Email OTP Login (Dream11-style)
Cricket AI Project

Yeh module deta hai:
  - 6-digit OTP generate karna
  - OTP ko hash karke DB mein store karna (plaintext kabhi store nahi hota)
  - SMTP ke through OTP email bhejna
  - OTP verify karna (expiry, attempts, used-check ke saath)

Flow:
  1. POST /auth/otp/request {email}  -> OTP generate, hash DB mein save, email bhejo
  2. POST /auth/otp/verify  {email, otp} -> verify karo, user already exists to login,
     warna naya account auto-create karke login kar do (Dream11 jaisa — OTP hi entry hai)
"""

import hashlib
import hmac
import logging
import secrets
import smtplib
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText

from fastapi import HTTPException

from backend.config import (
    OTP_EXPIRE_MINUTES,
    OTP_LENGTH,
    OTP_MAX_ATTEMPTS,
    OTP_RESEND_COOLDOWN_SECONDS,
    JWT_SECRET,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
)
from backend.database import (
    create_otp,
    get_latest_otp,
    increment_otp_attempts,
    mark_otp_used,
)

logger = logging.getLogger("otp")


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _hash_code(code: str, email: str) -> str:
    message = f"{email.lower()}:{code}".encode("utf-8")
    return hmac.new(JWT_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _generate_code() -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(OTP_LENGTH))


_PURPOSE_COPY = {
    "login":  ("Your Login OTP", "login"),
    "reset":  ("Your Password Reset OTP", "password reset"),
    "verify": ("Verify Your Email", "email verification"),
}


def _send_email(to_email: str, code: str, purpose: str = "login") -> None:
    if not SMTP_USER or not SMTP_PASS:
        logger.error("[otp] SMTP is not configured; OTP email cannot be sent.")
        raise HTTPException(
            status_code=503,
            detail="Email OTP is unavailable because SMTP is not configured. Set SMTP_USER and SMTP_PASS, then restart the backend.",
        )

    subject_suffix, purpose_label = _PURPOSE_COPY.get(purpose, _PURPOSE_COPY["login"])
    subject = f"Cricket AI — {subject_suffix}"
    body = (
        f"Aapka Cricket AI {purpose_label} OTP hai: {code}\n\n"
        f"Yeh OTP {OTP_EXPIRE_MINUTES} minute ke liye valid hai. Kisi ke saath share na karo.\n\n"
        f"Agar aapne yeh request nahi ki, toh ignore kar sakte hain."
    )
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = SMTP_FROM
    msg["To"] = to_email

    try:
        if SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=15)
        else:
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15)
            server.ehlo()
            server.starttls()
            server.ehlo()

        with server:
            server.login(SMTP_USER, SMTP_PASS)
            server.sendmail(SMTP_FROM, [to_email], msg.as_string())
    except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused) as e:
        logger.error("[otp] Email authentication/recipient failure: %s", e)
        raise HTTPException(
            status_code=502,
            detail="OTP email could not be delivered. Check the SMTP account and sender configuration.",
        )
    except Exception as e:
        logger.error("[otp] Email send failed: %s", e)
        raise HTTPException(status_code=502, detail="There was a problem sending the OTP email. Please try again in a moment.")


# ══════════════════════════════════════════════════════════════════════════════
# PUBLIC API
# ══════════════════════════════════════════════════════════════════════════════

def request_otp(email: str, purpose: str = "login") -> dict:
    email = email.strip().lower()

    existing = get_latest_otp(email, purpose)
    if existing and not existing["is_used"]:
        created_at = existing["created_at"]
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        elapsed = (datetime.now(timezone.utc) - created_at).total_seconds()
        if elapsed < OTP_RESEND_COOLDOWN_SECONDS:
            wait = int(OTP_RESEND_COOLDOWN_SECONDS - elapsed)
            raise HTTPException(
                status_code=429,
                detail=f"Please wait {wait} seconds before requesting a new OTP.",
            )

    code = _generate_code()
    code_hash = _hash_code(code, email)
    expires_at = datetime.now(timezone.utc) + timedelta(minutes=OTP_EXPIRE_MINUTES)

    # Pehle email bhejo, DB row sirf tabhi banao jab send safal ho — warna ek
    # failed send bhi cooldown lock kar deta tha (user ko OTP kabhi milta hi
    # nahi tha, lekin agla request turant "Thoda ruko" 429 de deta tha).
    _send_email(email, code, purpose)
    create_otp(email, code_hash, purpose, expires_at)

    return {"message": f"OTP sent to {email}.", "expires_in_minutes": OTP_EXPIRE_MINUTES}


def verify_otp(email: str, code: str, purpose: str = "login") -> bool:
    email = email.strip().lower()
    record = get_latest_otp(email, purpose)

    if not record:
        raise HTTPException(status_code=400, detail="OTP not found. Please request a new one first.")

    if record["is_used"]:
        raise HTTPException(status_code=400, detail="This OTP has already been used. Please request a new one.")

    expires_at = record["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) > expires_at:
        raise HTTPException(status_code=400, detail="This OTP has expired. Please request a new one.")

    if record["attempts"] >= OTP_MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="Too many incorrect attempts. Please request a new OTP.")

    if not hmac.compare_digest(record["code_hash"], _hash_code(code, email)):
        increment_otp_attempts(record["id"])
        raise HTTPException(status_code=400, detail="Invalid OTP. Please try again.")

    mark_otp_used(record["id"])
    return True
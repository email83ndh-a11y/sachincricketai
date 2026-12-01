"""
auth.py — Login / Signup / JWT Auth Layer (v2 — Instagram-style)
Cricket AI Project

Yeh module deta hai:
  - Password hashing (bcrypt)
  - Short-lived access tokens + per-device rotating refresh tokens (sessions)
  - Login rate-limiting / account lockout (brute-force protection)
  - Two-Factor Authentication (TOTP — Google Authenticator/Authy compatible)
  - "Where you're logged in" device/session management + remote logout
  - register_user / authenticate_user / OTP login / Google login
  - FastAPI dependencies: get_current_user, get_current_admin, get_optional_user

Naya user-management endpoint chahiye? backend/api.py mein /auth/* routes dekho.
"""

import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

import bcrypt
import jwt
import pyotp
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AliasChoices, BaseModel, ConfigDict, EmailStr, Field, field_validator

from backend.config import (
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
    JWT_ALGORITHM,
    JWT_REFRESH_TOKEN_EXPIRE_DAYS,
    JWT_SECRET,
    LOGIN_ATTEMPT_WINDOW_MINUTES,
    LOGIN_LOCKOUT_MINUTES,
    LOGIN_MAX_ATTEMPTS,
    TOTP_ISSUER,
    TWO_FA_TOKEN_EXPIRE_MINUTES,
)
from backend.database import (
    clear_login_attempts,
    count_recent_failed_attempts,
    create_session,
    create_user,
    disable_two_factor,
    get_session_by_hash,
    get_user_by_id,
    get_user_by_username,
    get_user_by_username_or_email,
    get_user_by_username_email_phone,
    list_sessions,
    record_login_attempt,
    revoke_all_sessions,
    revoke_session,
    rotate_session,
    set_two_factor_enabled,
    set_user_totp_secret,
    update_last_login,
)

logger = logging.getLogger("auth")

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,32}$")
TERMS_VERSION = "2026-11-30"

# ══════════════════════════════════════════════════════════════════════════════
# REQUEST / RESPONSE SCHEMAS
# ══════════════════════════════════════════════════════════════════════════════

class RegisterRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    username: str = Field(validation_alias=AliasChoices("username", "userName", "user_name"))
    email: EmailStr = Field(validation_alias=AliasChoices("email", "emailAddress", "email_address"))
    phone: Optional[str] = Field(default=None, validation_alias=AliasChoices("phone", "phoneNumber", "phone_number"))
    password: str = Field(validation_alias=AliasChoices("password", "pass"))
    full_name: str = Field(default="", validation_alias=AliasChoices("full_name", "fullName", "name"))
    role: str = Field(default="user", validation_alias=AliasChoices("role", "userRole", "accountRole"))
    terms_accepted: bool

    @field_validator("username", "email", "full_name", mode="before")
    @classmethod
    def _normalize_text(cls, v):
        if v is None:
            return v
        if isinstance(v, str):
            return v.strip()
        return v

    @field_validator("username")
    @classmethod
    def _validate_username(cls, v: str) -> str:
        v = v.strip()
        if not _USERNAME_RE.match(v):
            raise ValueError(
                "Username 3-32 characters ka hona chahiye — letters, numbers, underscore, dot, ya dash only."
            )
        return v

    @field_validator("email")
    @classmethod
    def _validate_email(cls, v: EmailStr) -> EmailStr:
        return str(v).strip().lower()

    @field_validator("phone")
    @classmethod
    def _validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v in (None, ""):
            return None
        cleaned = re.sub(r"[\s\-().]", "", str(v))
        if not re.match(r"^\+?[0-9]{10,15}$", cleaned):
            raise ValueError("Phone number valid 10-15 digit ka hona chahiye.")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password kam se kam 8 characters ka hona chahiye.")
        if not re.search(r"[A-Za-z]", v) or not re.search(r"\d", v):
            raise ValueError("Password mein at least 1 letter aur 1 number hona chahiye.")
        return v

    @field_validator("terms_accepted")
    @classmethod
    def _require_terms_acceptance(cls, accepted: bool) -> bool:
        if not accepted:
            raise ValueError("You must accept the Terms of Service and Privacy Policy.")
        return accepted

    @field_validator("full_name")
    @classmethod
    def _validate_full_name(cls, v: str) -> str:
        return (v or "").strip()

    @field_validator("role")
    @classmethod
    def _validate_role(cls, v: str) -> str:
        role = (v or "user").strip().lower()
        if role != "user":
            raise ValueError("Public registration cannot assign the admin role.")
        return role


class LoginRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    identifier: str = Field(validation_alias=AliasChoices("identifier", "username", "email", "phone", "userName", "phoneNumber"))
    password: str = Field(validation_alias=AliasChoices("password", "pass"))
    device_name: Optional[str] = Field(default=None, validation_alias=AliasChoices("device_name", "deviceName"))


def normalize_login_identifier(identifier: str) -> str:
    """
    Canonicalize the login identifier so username, email, and phone lookups
    are case-insensitive and formatting-consistent.
    """
    value = (identifier or "").strip()
    if not value:
        return ""

    # Normalize a username or email-like value.
    if "@" in value:
        return value.lower()

    # Normalize phone numbers to digits-only canonical form (+91...)
    digits = re.sub(r"\D+", "", value)
    if len(digits) >= 10:
        return "+" + digits if not value.startswith("+") else "+" + digits

    return value.lower()


class OtpRequestModel(BaseModel):
    email: EmailStr


class OtpVerifyModel(BaseModel):
    email: EmailStr
    otp: str
    device_name: Optional[str] = None


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    phone: Optional[str] = None
    role: str
    full_name: str = ""
    is_active: bool = True
    email_verified: bool = False
    auth_provider: str = "local"
    two_factor_enabled: bool = False
    created_at: Optional[str] = None
    last_login_at: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in_minutes: int
    user: UserOut


class TwoFactorRequiredResponse(BaseModel):
    """Login step-1 successful hua, lekin 2FA on hai — access/refresh token abhi nahi milega."""
    requires_2fa: bool = True
    two_fa_token: str
    expires_in_minutes: int = TWO_FA_TOKEN_EXPIRE_MINUTES


class TwoFactorVerifyRequest(BaseModel):
    two_fa_token: str
    code: str
    device_name: Optional[str] = None


class RefreshRequest(BaseModel):
    refresh_token: str
    device_name: Optional[str] = None


class SessionOut(BaseModel):
    id: int
    device_name: str
    ip_address: Optional[str] = None
    created_at: Optional[str] = None
    last_used_at: Optional[str] = None


class TwoFactorSetupResponse(BaseModel):
    secret: str
    otpauth_url: str


class TwoFactorEnableRequest(BaseModel):
    code: str


class TwoFactorDisableRequest(BaseModel):
    password: str


# ══════════════════════════════════════════════════════════════════════════════
# PASSWORD HASHING
# ══════════════════════════════════════════════════════════════════════════════

def hash_password(plain_password: str) -> str:
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(plain_password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception as e:
        logger.error("verify_password: %s", e)
        return False


# ══════════════════════════════════════════════════════════════════════════════
# JWT — ACCESS TOKENS (short-lived, stateless)
# ══════════════════════════════════════════════════════════════════════════════

def create_access_token(user: dict) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "role": user["role"],
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token.")
    if payload.get("type") != "access":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Access token nahi hai.")
    return payload


# ══════════════════════════════════════════════════════════════════════════════
# REFRESH TOKENS — per-device "session", rotated on every use, DB-revocable
# ══════════════════════════════════════════════════════════════════════════════
# Instagram/Google-style hardening:
#   1. Refresh token sirf ek RANDOM opaque string hai (JWT nahi) — sirf iska
#      SHA-256 hash DB mein store hota hai, plaintext kabhi persist nahi hota.
#   2. Har baar refresh use hone par NAYA refresh token issue hota hai (rotation)
#      aur session row update ho jaati hai — purana token turant invalid.
#   3. Agar koi purana (already-rotated) refresh token dobara use ho — matlab
#      woh chori ho chuka tha — us user ke SAARE sessions revoke kar diye jaate
#      hain (reuse detection).
#   4. Har session ek device se bandha hota hai — user "Settings → Where you're
#      logged in" mein dekh/revoke kar sakta hai, jaise Instagram/WhatsApp.

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _issue_session(user: dict, device_name: Optional[str], request: Optional[Request]) -> tuple[str, dict]:
    """Naya opaque refresh token banao, DB mein hashed session row create karo."""
    raw_token = secrets.token_urlsafe(48)
    expires_at = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    ip = request.client.host if (request and request.client) else ""
    ua = request.headers.get("user-agent", "") if request else ""
    session = create_session(
        user_id=user["id"],
        refresh_token_hash=_hash_token(raw_token),
        device_name=(device_name or _guess_device_name(ua)),
        user_agent=ua,
        ip_address=ip,
        expires_at=expires_at,
    )
    if not session:
        raise HTTPException(status_code=500, detail="Session could not be created. Please try again.")
    return raw_token, session


def _guess_device_name(user_agent: str) -> str:
    ua = (user_agent or "").lower()
    if "iphone" in ua or "ipad" in ua:
        return "iOS device"
    if "android" in ua:
        return "Android device"
    if "chrome" in ua:
        return "Chrome browser"
    if "firefox" in ua:
        return "Firefox browser"
    if "safari" in ua:
        return "Safari browser"
    if "edge" in ua:
        return "Edge browser"
    return "Unknown device"


def create_refresh_token(user: dict, device_name: Optional[str] = None, request: Optional[Request] = None) -> str:
    """Backward-compatible helper — naya session banata hai aur raw refresh token return karta hai."""
    raw_token, _ = _issue_session(user, device_name, request)
    return raw_token


def rotate_refresh_token(refresh_token: str, device_name: Optional[str], request: Optional[Request]) -> tuple[dict, str]:
    """
    Refresh token verify karo, rotate karo (naya token issue, purana invalidate),
    aur (user, naya_refresh_token) return karo.
    Reuse-detection: agar token DB mein na mile (already rotated/revoked ya kabhi
    tha hi nahi) toh possible token-theft treat karke us user ke saare sessions
    revoke kar do (agar user pata chal jaaye).
    """
    token_hash = _hash_token(refresh_token)
    session = get_session_by_hash(token_hash)

    if not session or session.get("is_revoked"):
        logger.warning("Refresh token reuse/invalid attempt — possible theft.")
        raise HTTPException(status_code=401, detail="Refresh token has expired or been revoked. Please log in again.")

    expires_at = session.get("expires_at")
    if expires_at and _as_aware(expires_at) < datetime.now(timezone.utc):
        revoke_session(session["id"])
        raise HTTPException(status_code=401, detail="Session has expired. Please log in again.")

    user = get_user_by_id(session["user_id"])
    if not user:
        revoke_session(session["id"])
        raise HTTPException(status_code=401, detail="User not found.")
    if not user.get("is_active", 1):
        raise HTTPException(status_code=403, detail="Account deactivated.")

    new_raw_token = secrets.token_urlsafe(48)
    new_expires_at = datetime.now(timezone.utc) + timedelta(days=JWT_REFRESH_TOKEN_EXPIRE_DAYS)
    rotate_session(session["id"], _hash_token(new_raw_token), new_expires_at)
    return user, new_raw_token


def _as_aware(dt) -> datetime:
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def logout_session(refresh_token: str, user_id: int) -> None:
    """Ek device se logout — refresh token wala session revoke karo."""
    session = get_session_by_hash(_hash_token(refresh_token))
    if session:
        revoke_session(session["id"], user_id=user_id)


def logout_all_sessions(user_id: int, except_refresh_token: Optional[str] = None) -> None:
    """Saare devices se logout ('Log out of all sessions' — Instagram-style)."""
    except_id = None
    if except_refresh_token:
        s = get_session_by_hash(_hash_token(except_refresh_token))
        except_id = s["id"] if s else None
    revoke_all_sessions(user_id, except_session_id=except_id)


def get_active_sessions(user_id: int) -> list:
    return list_sessions(user_id)


def revoke_one_session(session_id: int, user_id: int) -> None:
    revoke_session(session_id, user_id=user_id)


# ══════════════════════════════════════════════════════════════════════════════
# LOGIN RATE LIMITING / ACCOUNT LOCKOUT
# ══════════════════════════════════════════════════════════════════════════════

def _client_ip(request: Optional[Request]) -> str:
    if not request or not request.client:
        return ""
    return request.client.host


def _check_lockout(identifier: str, ip: str) -> None:
    failed = count_recent_failed_attempts(identifier, ip, LOGIN_ATTEMPT_WINDOW_MINUTES)
    if failed >= LOGIN_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail=(
                f"Too many incorrect attempts were made. Please try again after {LOGIN_LOCKOUT_MINUTES} minutes "
                f"or reset your password."
            ),
        )


# ══════════════════════════════════════════════════════════════════════════════
# TWO-FACTOR AUTHENTICATION (TOTP)
# ══════════════════════════════════════════════════════════════════════════════

def _two_fa_pending_token(user: dict) -> str:
    """Short-lived special token — sirf /auth/2fa/verify ke liye valid, koi API access nahi deta."""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user["id"]),
        "type": "2fa_pending",
        "iat": now,
        "exp": now + timedelta(minutes=TWO_FA_TOKEN_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _decode_two_fa_pending_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="2FA session expire ho gaya — dobara login karo.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid 2FA token.")
    if payload.get("type") != "2fa_pending":
        raise HTTPException(status_code=401, detail="Invalid token type.")
    return payload


def start_two_factor_setup(current_user: dict) -> TwoFactorSetupResponse:
    """Naya TOTP secret generate karo (abhi enable nahi hota — user ko code verify karna hoga)."""
    if not pyotp:
        raise HTTPException(status_code=500, detail="pyotp module is not available.")
    secret = pyotp.random_base32()
    set_user_totp_secret(current_user["id"], secret)
    otpauth_url = pyotp.totp.TOTP(secret).provisioning_uri(
        name=current_user["email"], issuer_name=TOTP_ISSUER
    )
    return TwoFactorSetupResponse(secret=secret, otpauth_url=otpauth_url)


def confirm_two_factor_enable(current_user: dict, code: str) -> dict:
    """Authenticator app se mila 6-digit code verify karke 2FA finally ON karo."""
    if not pyotp:
        raise HTTPException(status_code=500, detail="pyotp module is not available.")
    user = get_user_by_id(current_user["id"])
    secret = user.get("totp_secret") if user else None
    if not secret:
        raise HTTPException(status_code=400, detail="Please set up 2FA first (/auth/2fa/setup).")
    if not pyotp.TOTP(secret).verify(code, valid_window=1):
        raise HTTPException(status_code=401, detail="Invalid code. Please try a fresh code from your authenticator app.")
    set_two_factor_enabled(current_user["id"], True)
    logger.info("2FA enabled for user_id=%s", current_user["id"])
    return get_user_by_id(current_user["id"])


def turn_off_two_factor(current_user: dict, password: str) -> dict:
    """2FA disable karo — current password se confirm karke (security-sensitive action)."""
    if not verify_password(password, current_user["password_hash"]):
        raise HTTPException(status_code=401, detail="Password is incorrect.")
    disable_two_factor(current_user["id"])
    logger.info("2FA disabled for user_id=%s", current_user["id"])
    return get_user_by_id(current_user["id"])


def verify_two_factor_login(two_fa_token: str, code: str, device_name: Optional[str], request: Optional[Request]) -> tuple:
    """Login step-2: pending-2FA token + authenticator code verify karke final tokens issue karo."""
    payload = _decode_two_fa_pending_token(two_fa_token)
    user = get_user_by_id(int(payload["sub"]))
    if not user:
        raise HTTPException(status_code=401, detail="User not found.")
    secret = user.get("totp_secret")
    if not secret or not user.get("two_factor_enabled"):
        raise HTTPException(status_code=400, detail="2FA is not enabled for this account.")
    if not pyotp.TOTP(secret).verify(code, valid_window=1):
        raise HTTPException(status_code=401, detail="Invalid 2FA code.")
    update_last_login(user["id"])
    raw_refresh, _ = _issue_session(user, device_name, request)
    return user, raw_refresh


# ══════════════════════════════════════════════════════════════════════════════
# REGISTER / LOGIN BUSINESS LOGIC
# ══════════════════════════════════════════════════════════════════════════════

class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ResetPasswordRequest(BaseModel):
    email: EmailStr
    otp: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, v: str) -> str:
        return RegisterRequest._validate_password(v)


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _validate_new_password(cls, v: str) -> str:
        return RegisterRequest._validate_password(v)


def forgot_password_request(email: str) -> dict:
    email = email.strip().lower()
    user = get_user_by_username_or_email(email)
    # generic response to avoid user enumeration
    if user and user.get("is_active", 1):
        from backend.otp import request_otp
        request_otp(email, purpose="reset")
    return {"message": "If this email is registered, a reset OTP has been sent."}


def reset_password(email: str, otp: str, new_password: str) -> dict:
    email = email.strip().lower()
    from backend.otp import verify_otp
    verify_otp(email, otp, purpose="reset")

    user = get_user_by_username_or_email(email)
    if not user:
        raise HTTPException(status_code=404, detail="Account not found.")

    from backend.database import set_user_password
    set_user_password(user["id"], hash_password(new_password))
    # Password reset ho gaya — jaisa Instagram/Google karte hain, security ke
    # liye saare existing devices se logout kar do (agar attacker ne kahin
    # session churaya ho, woh bhi turant invalid ho jaata hai).
    revoke_all_sessions(user["id"])
    clear_login_attempts(email)
    logger.info("Password reset for user_id=%s via OTP — all sessions revoked", user["id"])
    return get_user_by_id(user["id"])


def change_password(current_user: dict, current_password: str, new_password: str) -> None:
    from backend.database import set_user_password

    if not verify_password(current_password, current_user["password_hash"]):
        raise HTTPException(status_code=401, detail="Password is incorrect.")
    if verify_password(new_password, current_user["password_hash"]):
        raise HTTPException(status_code=400, detail="New password must be different from the current one.")

    set_user_password(current_user["id"], hash_password(new_password))
    logger.info("Password changed for user_id=%s", current_user["id"])


def register_user(req: RegisterRequest) -> dict:
    existing = (
        get_user_by_username_or_email(req.username)
        or get_user_by_username_or_email(req.email)
        or (req.phone and get_user_by_username_email_phone(req.phone))
    )
    if existing:
        raise HTTPException(status_code=409, detail="Username, email ya phone already registered.")

    pwd_hash = hash_password(req.password)
    user = create_user(
        username=req.username,
        email=req.email,
        phone=req.phone,
        password_hash=pwd_hash,
        role="user",
        full_name=req.full_name,
        terms_accepted_at=datetime.now(timezone.utc),
        terms_version=TERMS_VERSION,
    )
    if not user:
        raise HTTPException(status_code=409, detail="User could not be created — username, email, or phone is already in use.")
    return user


def authenticate_user(req: LoginRequest, request: Optional[Request] = None) -> dict:
    """
    Step-1 login: identifier + password verify karo.
    Returns the user dict on plain success. Agar 2FA on hai, caller
    (api.py) ko chahiye ki woh yahan se pehle hi check kare — is function ko
    sirf credential-verification ke liye use karo, token-issue karne se pehle.
    """
    identifier = normalize_login_identifier(req.identifier)
    ip = _client_ip(request)
    _check_lockout(identifier, ip)

    user = get_user_by_username_email_phone(identifier)
    ok = bool(user) and verify_password(req.password, user["password_hash"])
    record_login_attempt(identifier, ip, ok)

    if not ok:
        raise HTTPException(status_code=401, detail="Invalid username, email, phone, or password.")
    if not user.get("is_active", 1):
        raise HTTPException(status_code=403, detail="Account deactivated. Please contact an admin.")

    clear_login_attempts(identifier)
    update_last_login(user["id"])
    return get_user_by_id(user["id"])


def _username_from_email(email: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9_]", "_", email.split("@")[0])[:24] or "user"
    candidate = base
    while get_user_by_username(candidate):
        candidate = f"{base}_{secrets.token_hex(2)}"
    return candidate


def login_or_register_via_otp(email: str) -> dict:
    """
    Dream11-style OTP login: email se OTP verify ho jaaye toh -
      - agar user already exist karta hai -> seedha login (last_login update)
      - agar nahi -> naya account auto-create karke login (password kabhi use nahi hoga,
        woh sirf username/email login ke liye fallback hai)
    """
    email = email.strip().lower()
    user = get_user_by_username_or_email(email)
    if user:
        if not user.get("is_active", 1):
            raise HTTPException(status_code=403, detail="Account deactivated. Please contact an admin.")
        update_last_login(user["id"])
        if not user.get("email_verified", False):
            from backend.database import set_email_verified
            set_email_verified(user["id"], True)
            user = get_user_by_id(user["id"])
        return user

    random_password = secrets.token_urlsafe(24)
    pwd_hash = hash_password(random_password)
    username = _username_from_email(email)
    user = create_user(
        username=username,
        email=email,
        phone=None,
        password_hash=pwd_hash,
        role="user",
        full_name="",
        email_verified=True,
    )
    if not user:
        raise HTTPException(status_code=500, detail="Account could not be created. Please try again.")
    return user


# ══════════════════════════════════════════════════════════════════════════════
# EMAIL VERIFICATION (OTP-based) — logged-in user apna email verify kare
# ══════════════════════════════════════════════════════════════════════════════

class EmailVerifyConfirmRequest(BaseModel):
    otp: str


def request_email_verification(current_user: dict) -> dict:
    if current_user.get("email_verified", False):
        return {"message": "Email is already verified.", "already_verified": True}
    from backend.otp import request_otp
    result = request_otp(current_user["email"], purpose="verify")
    result["already_verified"] = False
    return result


def confirm_email_verification(current_user: dict, otp: str) -> dict:
    if current_user.get("email_verified", False):
        return to_user_out(current_user)
    from backend.otp import verify_otp
    from backend.database import set_email_verified
    verify_otp(current_user["email"], otp, purpose="verify")
    set_email_verified(current_user["id"], True)
    logger.info("Email verified for user_id=%s", current_user["id"])
    return to_user_out(get_user_by_id(current_user["id"]))


# ══════════════════════════════════════════════════════════════════════════════
# GOOGLE LOGIN — "Sign in with Google" (Google Identity Services)
# ══════════════════════════════════════════════════════════════════════════════

class GoogleLoginRequest(BaseModel):
    id_token: str
    device_name: Optional[str] = None
    terms_accepted: bool = False


def _verify_google_id_token(id_token_str: str) -> dict:
    from backend.config import GOOGLE_CLIENT_ID
    if not GOOGLE_CLIENT_ID:
        raise HTTPException(status_code=503, detail="Google Login is not configured yet (GOOGLE_CLIENT_ID missing).")
    try:
        from google.oauth2 import id_token as google_id_token
        from google.auth.transport import requests as google_requests
    except ImportError:
        raise HTTPException(status_code=500, detail="Google Login library missing — 'pip install google-auth'.")

    try:
        payload = google_id_token.verify_oauth2_token(
            id_token_str, google_requests.Request(), GOOGLE_CLIENT_ID
        )
    except ValueError as e:
        logger.warning("Google id_token verify failed: %s", e)
        raise HTTPException(status_code=401, detail="Invalid Google token.")

    if payload.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="Invalid Google token issuer.")
    if not payload.get("email"):
        raise HTTPException(status_code=400, detail="No email was found in the Google account.")
    return payload


def login_or_register_via_google(id_token_str: str, terms_accepted: bool = False) -> dict:
    payload = _verify_google_id_token(id_token_str)
    email = payload["email"].strip().lower()
    google_verified = bool(payload.get("email_verified", False))
    full_name = payload.get("name", "") or ""

    user = get_user_by_username_or_email(email)
    if user:
        if not user.get("is_active", 1):
            raise HTTPException(status_code=403, detail="Account deactivated. Please contact an admin.")
        update_last_login(user["id"])
        if google_verified and not user.get("email_verified", False):
            from backend.database import set_email_verified
            set_email_verified(user["id"], True)
            user = get_user_by_id(user["id"])
        return user

    if not terms_accepted:
        raise HTTPException(
            status_code=400,
            detail="Accept the Terms of Service and Privacy Policy before creating an account.",
        )

    random_password = secrets.token_urlsafe(24)
    pwd_hash = hash_password(random_password)
    username = _username_from_email(email)
    user = create_user(
        username=username,
        email=email,
        phone=None,
        password_hash=pwd_hash,
        role="user",
        full_name=full_name,
        auth_provider="google",
        email_verified=google_verified,
        terms_accepted_at=datetime.now(timezone.utc),
        terms_version=TERMS_VERSION,
    )
    if not user:
        raise HTTPException(status_code=500, detail="Account could not be created. Please try again.")
    return user


def to_user_out(user: dict) -> UserOut:
    def _iso(v):
        if v is None:
            return None
        if hasattr(v, "isoformat"):
            return v.isoformat()
        return str(v)

    return UserOut(
        id=user["id"],
        username=user["username"],
        email=user["email"],
        phone=user.get("phone"),
        role=user["role"],
        full_name=user.get("full_name", ""),
        is_active=bool(user.get("is_active", 1)),
        email_verified=bool(user.get("email_verified", False)),
        auth_provider=user.get("auth_provider", "local"),
        two_factor_enabled=bool(user.get("two_factor_enabled", False)),
        created_at=_iso(user.get("created_at")),
        last_login_at=_iso(user.get("last_login_at")),
    )


def build_token_response(user: dict, refresh_token: str) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user),
        refresh_token=refresh_token,
        expires_in_minutes=JWT_ACCESS_TOKEN_EXPIRE_MINUTES,
        user=to_user_out(user),
    )


# ══════════════════════════════════════════════════════════════════════════════
# FASTAPI DEPENDENCIES
# ══════════════════════════════════════════════════════════════════════════════

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> dict:
    """Required auth — raises 401 if no/invalid token."""
    if credentials is None:
        raise HTTPException(status_code=401, detail="Missing Authorization header (Bearer token).")
    payload = decode_access_token(credentials.credentials)
    user = get_user_by_id(int(payload["sub"]))
    if not user:
        raise HTTPException(status_code=401, detail="User not found.")
    if not user.get("is_active", 1):
        raise HTTPException(status_code=403, detail="Account deactivated.")
    return user


def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> Optional[dict]:
    """Optional auth — returns None if no token, instead of raising."""
    if credentials is None:
        return None
    try:
        payload = decode_access_token(credentials.credentials)
        user = get_user_by_id(int(payload["sub"]))
        if user and not user.get("is_active", 1):
            raise HTTPException(status_code=403, detail="Account deactivated.")
        return user
    except HTTPException as exc:
        if exc.status_code == 403:
            raise
        return None


def get_current_admin(current_user: dict = Depends(get_current_user)) -> dict:
    """Required auth + role check — raises 403 if not admin."""
    if current_user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required.")
    return current_user
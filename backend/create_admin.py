"""Create an admin account or reset an existing admin password locally."""
from __future__ import annotations

import getpass
import re

from backend.auth import hash_password
from backend.database import (
    clear_login_attempts,
    create_user,
    get_user_by_username_email_phone,
    revoke_all_sessions,
    set_email_verified,
    set_user_email,
    set_user_password,
    set_user_role,
)
from backend.otp import request_otp, verify_otp


def _password() -> str:
    while True:
        value = getpass.getpass("New admin password (min 8 chars, letter + number): ")
        confirm = getpass.getpass("Confirm password: ")
        if value != confirm:
            print("Passwords do not match.")
            continue
        if len(value) < 8 or not re.search(r"[A-Za-z]", value) or not re.search(r"\d", value):
            print("Password must contain at least 8 characters, one letter, and one number.")
            continue
        return value


def _verify_email_otp(email: str, purpose: str) -> None:
    request_otp(email, purpose=purpose)
    code = input(f"OTP sent to {email}. Enter OTP: ").strip()
    verify_otp(email, code, purpose=purpose)


def main() -> None:
    identifier = input("Existing username/email/phone (leave blank to create): ").strip()
    password = _password()
    password_hash = hash_password(password)

    if identifier:
        user = get_user_by_username_email_phone(identifier)
        if not user:
            raise SystemExit("No account found for that username/email/phone.")

        # Ask for new email before the password update. Leave blank to keep existing email.
        new_email = input("New admin email (leave blank to keep existing): ").strip().lower()
        if new_email and "@" not in new_email:
            raise SystemExit("Enter a valid email address.")

        # Confirm owner on the existing registered email for safety.
        _verify_email_otp(user["email"], "reset")

        # If a new email is supplied, verify the newly supplied address and update it.
        if new_email:
            _verify_email_otp(new_email, "verify")
            if not set_user_email(user["id"], new_email):
                raise SystemExit("Could not update the admin email.")
            if not set_email_verified(user["id"], True):
                raise SystemExit("Could not mark the new admin email as verified.")

        if not set_user_password(user["id"], password_hash) or not set_user_role(user["id"], "admin"):
            raise SystemExit("Could not update the account.")

        revoke_all_sessions(user["id"])
        for value in (user.get("username"), user.get("email"), user.get("phone")):
            if value:
                clear_login_attempts(value)
        print(f"Admin password and admin role updated for {user['username']}.")
        if new_email:
            print(f"Admin email updated from {user['email']} to {new_email}.")
        return

    username = input("New admin username: ").strip()
    email = input("New admin email: ").strip().lower()
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
        raise SystemExit("Username must be 3-32 letters, numbers, dot, dash, or underscore.")
    if "@" not in email:
        raise SystemExit("Enter a valid email address.")
    _verify_email_otp(email, "verify")
    user = create_user(
        username=username,
        email=email,
        password_hash=password_hash,
        role="admin",
        email_verified=True,
    )
    if not user:
        raise SystemExit("Could not create admin. Username or email may already exist.")
    print(f"Admin account created for {username}.")


if __name__ == "__main__":
    main()

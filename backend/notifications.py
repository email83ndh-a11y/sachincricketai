"""Durable email notifications for match-team and subscription events."""

import asyncio
import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage

from backend.config import (
    COMPANY_NAME,
    PUBLIC_APP_URL,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASS,
    SMTP_PORT,
    SMTP_USER,
)
from backend.database import db_session, read_session

logger = logging.getLogger("cricket_ai.notifications")
MAX_ATTEMPTS = 8
OUTBOX_BATCH_SIZE = 20


def _app_link(path: str) -> str:
    return f"{PUBLIC_APP_URL.rstrip('/')}/{path.lstrip('/')}"


def _queue_for_active_subscribers(event_key: str, subject: str, body: str) -> int:
    with db_session() as conn:
        result = conn.execute(
            """
            INSERT INTO notification_outbox
                (user_id, event_key, recipient, subject, body)
            SELECT u.id, %s, u.email, %s, %s
            FROM users u
            JOIN subscriptions s ON s.user_id = u.id::text
            WHERE u.is_active = TRUE
              AND u.email_verified = TRUE
              AND u.email <> ''
              AND s.plan <> 'free'
              AND s.status = 'active'
              AND (s.expires_at IS NULL OR s.expires_at > NOW())
            ON CONFLICT (user_id, event_key) DO NOTHING
            """,
            (event_key, subject, body),
        )
        return result.rowcount


def queue_match_team_notification(team: dict, event: str) -> int:
    team_id = team.get("id")
    if not team_id:
        raise ValueError("A persisted match team ID is required for notifications.")
    if event not in {"published", "updated"}:
        raise ValueError(f"Unsupported match-team notification event: {event}")

    match_label = team.get("match_label") or f"{team.get('team1', '')} vs {team.get('team2', '')}"
    if event == "updated":
        updated_at = team.get("updated_at") or datetime.now().isoformat()
        event_key = f"match-team-updated:{team_id}:{updated_at}"
        subject = f"{COMPANY_NAME} — Match team updated"
        intro = "An admin-published team has been updated."
    else:
        event_key = f"match-team-published:{team_id}"
        subject = f"{COMPANY_NAME} — New match team published"
        intro = "A new admin match team has been published for you."

    body = (
        f"Hello,\n\n{intro}\n\n"
        f"Match: {match_label}\n"
        "The full XI will be available 30 minutes before the scheduled start.\n\n"
        f"Open Match Teams: {_app_link('index.html')}\n"
    )
    return _queue_for_active_subscribers(event_key, subject, body)


def queue_due_match_unlock_notifications() -> int:
    with read_session() as conn:
        rows = conn.execute(
            """
            SELECT t.id, t.match_label, t.team1, t.team2, u.id AS user_id, u.email
            FROM admin_match_teams t
            JOIN subscriptions s
              ON s.status = 'active' AND s.plan <> 'free'
             AND s.user_id ~ '^[0-9]+$'
            JOIN users u
              ON u.id = s.user_id::integer
             AND u.is_active = TRUE AND u.email_verified = TRUE AND u.email <> ''
            WHERE t.status = 'active'
              AND t.match_date > NOW()
              AND t.match_date <= NOW() + INTERVAL '30 minutes'
            """
        ).fetchall()

    if not rows:
        return 0

    with db_session() as conn:
        queued = 0
        for row in rows:
            data = dict(row)
            label = data.get("match_label") or f"{data.get('team1', '')} vs {data.get('team2', '')}"
            cursor = conn.execute(
                """
                INSERT INTO notification_outbox
                    (user_id, event_key, recipient, subject, body)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (user_id, event_key) DO NOTHING
                """,
                (
                    data["user_id"],
                    f"match-team-unlock:{data['id']}",
                    data["email"],
                    f"{COMPANY_NAME} — Match team unlocked",
                    (
                        f"Hello,\n\nThe published team for {label} is now unlocked.\n\n"
                        f"Open Match Teams: {_app_link('index.html')}\n"
                    ),
                ),
            )
            queued += cursor.rowcount
        return queued


def queue_due_subscription_expiry_notifications() -> int:
    with db_session() as conn:
        result = conn.execute(
            """
            INSERT INTO notification_outbox
                (user_id, event_key, recipient, subject, body)
            SELECT u.id,
                   'subscription-expiry:' || s.user_id || ':' || s.expires_at::text,
                   u.email,
                   %s,
                   'Hello,' || E'\\n\\n' ||
                   'Your Premium access expires in 3 days or less. Renew to keep your benefits active.' ||
                   E'\\n\\n' || 'Renew here: ' || %s || E'\\n'
            FROM subscriptions s
            JOIN users u ON u.id::text = s.user_id
            WHERE s.status = 'active'
              AND s.plan <> 'free'
              AND s.expires_at > NOW()
              AND s.expires_at <= NOW() + INTERVAL '3 days'
              AND u.is_active = TRUE
              AND u.email_verified = TRUE
              AND u.email <> ''
            ON CONFLICT (user_id, event_key) DO NOTHING
            """,
            (f"{COMPANY_NAME} — Premium access expires soon", _app_link("index.html")),
        )
        return result.rowcount


def _send_email(recipient: str, subject: str, body: str) -> None:
    if not SMTP_USER or not SMTP_PASS:
        raise RuntimeError("SMTP_USER and SMTP_PASS must be configured to send notifications.")

    message = EmailMessage()
    message["From"] = SMTP_FROM
    message["To"] = recipient
    message["Subject"] = " ".join(subject.replace("\r", " ").replace("\n", " ").split())[:180]
    message.set_content(body)

    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(message)


def dispatch_pending_notifications(limit: int = OUTBOX_BATCH_SIZE) -> int:
    with db_session() as conn:
        claimed = conn.execute(
            """
            WITH candidates AS (
                SELECT id
                FROM notification_outbox
                WHERE (status = 'pending' AND next_attempt_at <= NOW())
                   OR (status = 'sending' AND claimed_at < NOW() - INTERVAL '5 minutes')
                ORDER BY created_at
                FOR UPDATE SKIP LOCKED
                LIMIT %s
            )
            UPDATE notification_outbox AS outbox
            SET status = 'sending', attempts = attempts + 1, claimed_at = NOW()
            FROM candidates
            WHERE outbox.id = candidates.id
            RETURNING outbox.id, outbox.user_id, outbox.recipient,
                      outbox.subject, outbox.body, outbox.attempts
            """,
            (limit,),
        ).fetchall()

    sent = 0
    for row in claimed:
        item = dict(row)
        try:
            _send_email(item["recipient"], item["subject"], item["body"])
        except Exception as exc:
            attempts = item["attempts"]
            status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
            retry_minutes = min(360, 2 ** min(attempts, 8))
            logger.error(
                "Email notification delivery failed (outbox_id=%s, attempt=%s): %s",
                item["id"],
                attempts,
                exc,
            )
            with db_session() as conn:
                conn.execute(
                    """
                    UPDATE notification_outbox
                    SET status=%s, last_error=%s,
                        next_attempt_at=NOW() + (%s || ' minutes')::interval,
                        claimed_at=NULL
                    WHERE id=%s
                    """,
                    (status, str(exc)[:1000], retry_minutes, item["id"]),
                )
            continue

        with db_session() as conn:
            conn.execute(
                """
                UPDATE notification_outbox
                SET status='sent', sent_at=NOW(), last_error='', claimed_at=NULL
                WHERE id=%s
                """,
                (item["id"],),
            )
        sent += 1
    return sent


async def run_notification_worker(interval_seconds: int = 30) -> None:
    while True:
        try:
            await asyncio.to_thread(queue_due_match_unlock_notifications)
            await asyncio.to_thread(queue_due_subscription_expiry_notifications)
            await asyncio.to_thread(dispatch_pending_notifications)
        except Exception:
            logger.exception("Notification worker iteration failed.")
        await asyncio.sleep(interval_seconds)

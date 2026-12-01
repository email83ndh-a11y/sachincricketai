"""
payment.py — Razorpay Payment Integration
Cricket AI Project

Flow:
  1. POST /payment/create-order   → Razorpay order create karo, DB mein save karo
  2. Frontend → Razorpay checkout widget open karo (razorpay_order_id use karo)
  3. POST /payment/verify         → HMAC-SHA256 signature verify karo
  4. POST /payment/webhook        → Razorpay server-side events handle karo (backup)

Plan → Razorpay Plan ID mapping:
  Premium: ₹17 for 30 days (single one-time checkout; no automatic renewal)

Environment variables required:
  RAZORPAY_KEY_ID     → rzp_live_xxxx  (ya rzp_test_xxxx for testing)
  RAZORPAY_KEY_SECRET → your_secret_here
  RAZORPAY_WEBHOOK_SECRET → webhook signing secret (Razorpay dashboard se)

PostgreSQL Notes (actual production `payments` table schema):
  id                  SERIAL/BIGSERIAL PRIMARY KEY
  user_id             TEXT      User ID, or `deleted_user_<id>` after account deletion
  subscription_id     INTEGER   FK -> subscriptions(id), nullable
  razorpay_order_id   TEXT      UNIQUE  (primary lookup key — no separate internal order_id)
  razorpay_payment_id TEXT
  razorpay_signature  TEXT
  amount              NUMERIC(10,2)  — RUPEES, not paise
  currency            VARCHAR(10) DEFAULT 'INR'
  payment_status      VARCHAR(30) DEFAULT 'PENDING'  (PENDING / PAID / FAILED / SIGNATURE_FAILED)
  payment_method      VARCHAR(30)  — card / upi / netbanking etc (from Razorpay webhook entity)
  created_at / updated_at  TIMESTAMPTZ DEFAULT NOW()

  NOTE: There is no `plan` column on this table. Plan is derived from the
  order amount via AMOUNT_TO_PLAN (reverse of PLAN_AMOUNT_PAISE) since every
  plan has a unique price point. If pricing ever collides across plans,
  this lookup needs a real column added instead.
"""

import hashlib
import hmac
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

import razorpay

from backend.database import db_session, read_session
from backend.subscription import activate_subscription, PLAN_DISPLAY, YEARLY_PLANS

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# PLAN → AMOUNT MAPPING  (paise mein — Razorpay INR = paise)
# ─────────────────────────────────────────────────────────────────────────────

PLAN_AMOUNT_PAISE = {
    # Single plan — keys subscription.py / frontend ke plan names se match karte hain
    "premium": 1700,     # ₹17 for 30 days
}

# Reverse lookup: amount in RUPEES -> plan name. Used since `payments.amount`
# is the only signal we have for which plan an order was for (no plan column).
AMOUNT_TO_PLAN = {paise // 100: plan for plan, paise in PLAN_AMOUNT_PAISE.items()}

# Razorpay Plan IDs (Razorpay Dashboard → Subscriptions → Plans se copy karo)
# Ye IDs tabhi use hote hain agar aap Razorpay Subscriptions feature use karo
# Normal one-time orders ke liye in IDs ki zaroorat nahi
RAZORPAY_PLAN_IDS = {
    "premium": os.getenv("RAZORPAY_PLAN_ID_PREMIUM", ""),
}

# ─────────────────────────────────────────────────────────────────────────────
# RAZORPAY CLIENT
# ─────────────────────────────────────────────────────────────────────────────

def _get_client() -> razorpay.Client:
    """Razorpay client instance return karo."""
    key_id = os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "")

    if not key_id or not key_secret:
        raise ValueError(
            "RAZORPAY_KEY_ID aur RAZORPAY_KEY_SECRET environment variables set nahi hain. "
            ".env file mein add karo."
        )

    return razorpay.Client(auth=(key_id, key_secret))


def _plan_for_amount(amount) -> Optional[str]:
    """Amount (rupees, numeric/Decimal/float) se plan name reverse-lookup karo."""
    try:
        return AMOUNT_TO_PLAN.get(int(round(float(amount))))
    except (TypeError, ValueError):
        return None


# ─────────────────────────────────────────────────────────────────────────────
# DB HELPERS — payments table
# ─────────────────────────────────────────────────────────────────────────────

def _save_order(
    user_id,
    amount: int,          # rupees
    razorpay_order_id: str,
    currency: str = "INR",
    payment_status: str = "PENDING",
) -> None:
    """Payment order DB mein save karo (INSERT — koi ON CONFLICT nahi, order_id unique hi hoga)."""
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO payments (
                user_id, razorpay_order_id, amount, currency,
                payment_status, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, NOW(), NOW())
            """,
            (str(user_id), razorpay_order_id, amount, currency, payment_status),
        )


def _update_payment_status(
    razorpay_order_id: str,
    payment_status: str,
    razorpay_payment_id: Optional[str] = None,
    razorpay_signature: Optional[str] = None,
    payment_method: Optional[str] = None,
    subscription_id: Optional[int] = None,
) -> Optional[dict]:
    """Payment status update karo, order info return karo."""
    with db_session() as conn:
        conn.execute(
            """
            UPDATE payments SET
                payment_status      = %s,
                razorpay_payment_id = COALESCE(%s, razorpay_payment_id),
                razorpay_signature  = COALESCE(%s, razorpay_signature),
                payment_method      = COALESCE(%s, payment_method),
                subscription_id     = COALESCE(%s, subscription_id),
                updated_at          = NOW()
            WHERE razorpay_order_id = %s
            """,
            (payment_status, razorpay_payment_id, razorpay_signature,
             payment_method, subscription_id, razorpay_order_id),
        )
        row = conn.execute(
            "SELECT id, user_id, amount, payment_status FROM payments WHERE razorpay_order_id = %s",
            (razorpay_order_id,)
        ).fetchone()
        return dict(row) if row else None


def get_payment(order_id: str) -> Optional[dict]:
    """razorpay_order_id (ya internal numeric id) se payment info fetch karo."""
    try:
        with read_session() as conn:
            row = conn.execute(
                "SELECT * FROM payments WHERE razorpay_order_id = %s OR id::text = %s",
                (order_id, order_id),
            ).fetchone()
            return dict(row) if row else None
    except Exception as e:
        logger.error(f"[payment] get_payment failed: {e}")
        return None


def get_user_payments(user_id: str, limit: int = 10) -> list:
    """User ke saare payments list karo."""
    try:
        with read_session() as conn:
            rows = conn.execute(
                "SELECT * FROM payments WHERE user_id = %s "
                "ORDER BY created_at DESC LIMIT %s",
                (str(user_id), limit),
            ).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[payment] get_user_payments failed: {e}")
        return []


# ─────────────────────────────────────────────────────────────────────────────
# CORE PAYMENT FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────

def create_order(user_id: str, plan: str) -> dict:
    """
    Step 1: Razorpay order create karo.

    Frontend ko ye data chahiye Razorpay checkout ke liye:
      - razorpay_key_id
      - razorpay_order_id
      - amount (paise mein)
      - currency
      - plan_display info

    Returns:
        dict with order details + Razorpay key for frontend checkout
    """
    plan = plan.lower().strip()
    amount_paise = PLAN_AMOUNT_PAISE.get(plan)

    if not amount_paise:
        return _error(f"Invalid plan '{plan}'. Valid: {list(PLAN_AMOUNT_PAISE.keys())}")

    if not user_id or not str(user_id).strip():
        return _error("user_id required hai")

    display = PLAN_DISPLAY.get(plan, {})
    billing = "year" if plan in YEARLY_PLANS else "month"
    amount_rupees = amount_paise // 100

    # Internal receipt reference for Razorpay dashboard (not stored as DB PK anymore)
    receipt_ref = f"CAI_{uuid.uuid4().hex[:12].upper()}"

    try:
        client = _get_client()

        # Razorpay order create karo
        rz_order = client.order.create({
            "amount": amount_paise,
            "currency": "INR",
            "receipt": receipt_ref,
            "notes": {
                "user_id": str(user_id),
                "plan": plan,
                "product": "Cricket AI Subscription",
            },
        })

        razorpay_order_id = rz_order["id"]

        # DB mein save karo
        _save_order(
            user_id=user_id,
            amount=amount_rupees,
            razorpay_order_id=razorpay_order_id,
            currency="INR",
            payment_status="PENDING",
        )

        logger.info(
            f"[payment] order created: user={user_id}, plan={plan}, "
            f"amount=₹{amount_rupees}, rz_order={razorpay_order_id}"
        )

        return {
            "success": True,
            "razorpay_order_id": razorpay_order_id,
            "razorpay_key_id": os.getenv("RAZORPAY_KEY_ID", ""),
            "amount": amount_paise,
            "amount_inr": amount_rupees,
            "currency": "INR",
            "plan": plan,
            "plan_display": display,
            "billing": billing,
            "description": f"Cricket AI {display.get('name', plan)} Plan — {display.get('price', '')}/{billing}",
            "prefill": {
                "name": str(user_id),      # Frontend mein actual name se replace karo
                "email": "",               # Frontend se pass karo
                "contact": "",             # Frontend se pass karo
            },
            "theme": {"color": "#1a472a"},  # Cricket green
        }

    except ValueError as e:
        return _error(str(e))
    except Exception as e:
        logger.error(f"[payment] create_order failed: {e}")
        return _error(f"Order create karne mein error: {str(e)}")


def verify_payment(
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
) -> dict:
    """
    Step 2: Payment verify karo aur subscription activate karo.

    Razorpay checkout success ke baad frontend ye 3 values bhejta hai.
    Hum HMAC-SHA256 se signature verify karte hain, phir subscription activate karte hain.

    Returns:
        dict with success status + activated subscription info
    """
    if not all([razorpay_order_id, razorpay_payment_id, razorpay_signature]):
        return _error("razorpay_order_id, razorpay_payment_id, razorpay_signature — teeno required hain")

    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "")
    if not key_secret:
        return _error("RAZORPAY_KEY_SECRET environment variable set nahi hai")

    # ── HMAC-SHA256 Signature Verify ──────────────────────────────────────────
    body = f"{razorpay_order_id}|{razorpay_payment_id}"
    expected_signature = hmac.new(
        key_secret.encode("utf-8"),
        body.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected_signature, razorpay_signature):
        logger.warning(
            f"[payment] SIGNATURE MISMATCH! order={razorpay_order_id}, "
            f"payment={razorpay_payment_id}"
        )
        _update_payment_status(
            razorpay_order_id=razorpay_order_id,
            payment_status="SIGNATURE_FAILED",
            razorpay_payment_id=razorpay_payment_id,
        )
        return _error("Payment verification failed. Signature match nahi hua.")

    # ── DB se order info fetch karo ───────────────────────────────────────────
    try:
        with read_session() as conn:
            row = conn.execute(
                "SELECT user_id, amount, payment_status "
                "FROM payments WHERE razorpay_order_id = %s",
                (razorpay_order_id,),
            ).fetchone()
    except Exception as e:
        logger.error(f"[payment] DB fetch failed during verify: {e}")
        return _error(f"DB error: {str(e)}")

    if not row:
        return _error(f"Order '{razorpay_order_id}' DB mein nahi mila")

    row = dict(row)
    user_id = row["user_id"]
    amount = row["amount"]
    plan = _plan_for_amount(amount)

    if not plan:
        logger.error(f"[payment] Could not resolve plan for amount={amount}, order={razorpay_order_id}")
        return _error("Plan resolve nahi ho paya order amount se — pricing config check karo")

    # Already verified? Duplicate webhook/request ho sakta hai
    if str(row["payment_status"]).upper() == "PAID":
        return {
            "success": True,
            "message": "Payment already verified aur subscription active hai.",
            "user_id": user_id,
            "plan": plan,
            "subscription": {"plan": plan, "already_activated": True},
        }

    # ── Subscription activate karo ────────────────────────────────────────────
    activation = activate_subscription(user_id=user_id, plan=plan)
    subscription_id = activation.get("subscription_id") if isinstance(activation, dict) else None

    # ── Payment status update karo (+ link subscription_id agar mila) ─────────
    _update_payment_status(
        razorpay_order_id=razorpay_order_id,
        payment_status="PAID",
        razorpay_payment_id=razorpay_payment_id,
        razorpay_signature=razorpay_signature,
        subscription_id=subscription_id,
    )

    logger.info(
        f"[payment] ✅ PAYMENT SUCCESS: user={user_id}, plan={plan}, "
        f"amount=₹{amount}, payment_id={razorpay_payment_id}"
    )

    display = PLAN_DISPLAY.get(plan, {})

    return {
        "success": True,
        "message": (
            f"🎉 Payment successful! {display.get('emoji', '')} "
            f"{display.get('name', plan)} plan activate ho gaya — "
            f"{display.get('price', '')}/{display.get('billing', 'month')}."
        ),
        "user_id": user_id,
        "plan": plan,
        "amount_paid_inr": amount,
        "razorpay_payment_id": razorpay_payment_id,
        "subscription": activation,
    }


def handle_webhook(payload: bytes, razorpay_signature: str) -> dict:
    """
    Step 3 (optional backup): Razorpay server-side webhooks handle karo.

    Razorpay dashboard mein webhook URL set karo:
      https://your-api-domain.com/payment/webhook

    Events handled:
      - payment.captured   → subscription activate karo
      - payment.failed     → DB mein failed mark karo
      - order.paid         → backup confirmation

    Note: verify_payment() pe primarily rely karo.
    Webhook is a safety net for cases jab frontend callback miss ho jaye.
    """
    webhook_secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
    if not webhook_secret:
        logger.error("[payment] RAZORPAY_WEBHOOK_SECRET not set — rejecting webhook")
        return _error("Webhook verification is not configured")

    expected = hmac.new(
        webhook_secret.encode("utf-8"),
        payload,
        hashlib.sha256,
    ).hexdigest()

    if not hmac.compare_digest(expected, razorpay_signature):
        logger.warning("[payment] Webhook signature verification failed")
        return _error("Webhook signature invalid")

    try:
        event = json.loads(payload)
    except json.JSONDecodeError:
        return _error("Invalid JSON payload")

    event_type = event.get("event", "")
    entity = event.get("payload", {}).get("payment", {}).get("entity", {})

    logger.info(f"[payment] Webhook received: {event_type}")

    if event_type == "payment.captured":
        rz_order_id = entity.get("order_id")
        rz_payment_id = entity.get("id")
        method = entity.get("method")

        if not rz_order_id or not rz_payment_id:
            return _error("Missing order_id or payment_id in webhook")

        try:
            with read_session() as conn:
                row = conn.execute(
                    "SELECT user_id, amount, payment_status FROM payments WHERE razorpay_order_id=%s",
                    (rz_order_id,),
                ).fetchone()
        except Exception as e:
            logger.error(f"[payment] Webhook DB fetch failed: {e}")
            return _error(str(e))

        if not row:
            logger.warning(f"[payment] Webhook: order {rz_order_id} not in DB")
            return {"success": False, "message": "Order not found"}

        row = dict(row)
        if str(row["payment_status"]).upper() == "PAID":
            logger.info(f"[payment] Webhook: already processed {rz_order_id}")
            return {"success": True, "message": "Already processed"}

        plan = _plan_for_amount(row["amount"])
        if not plan:
            logger.error(f"[payment] Webhook: could not resolve plan for order {rz_order_id}")
            return _error("Plan resolve nahi ho paya")

        activation = activate_subscription(user_id=row["user_id"], plan=plan)
        subscription_id = activation.get("subscription_id") if isinstance(activation, dict) else None

        _update_payment_status(
            razorpay_order_id=rz_order_id,
            payment_status="PAID",
            razorpay_payment_id=rz_payment_id,
            payment_method=method,
            subscription_id=subscription_id,
        )

        logger.info(f"[payment] Webhook activated: user={row['user_id']}, plan={plan}")
        return {"success": True, "event": event_type, "activation": activation}

    elif event_type == "payment.failed":
        rz_order_id = entity.get("order_id")
        rz_payment_id = entity.get("id")
        reason = entity.get("error_description", "Payment failed")

        if rz_order_id:
            _update_payment_status(
                razorpay_order_id=rz_order_id,
                payment_status="FAILED",
                razorpay_payment_id=rz_payment_id,
            )
            logger.warning(f"[payment] Payment failed: order={rz_order_id}, reason={reason}")

        return {"success": True, "event": event_type, "message": "Failure recorded"}

    elif event_type == "order.paid":
        logger.info("[payment] order.paid webhook received (likely already processed)")
        return {"success": True, "event": event_type}

    else:
        logger.info(f"[payment] Unhandled webhook event: {event_type}")
        return {"success": True, "event": event_type, "message": "Event acknowledged"}


def get_payment_history(user_id: str, limit: int = 20) -> dict:
    """User ki payment history return karo."""
    payments = get_user_payments(user_id, limit=limit)

    for p in payments:
        p["amount_inr"] = p.get("amount") or 0
        for field in ("created_at", "updated_at"):
            if p.get(field) and hasattr(p[field], "isoformat"):
                p[field] = p[field].isoformat()

    return {
        "user_id": user_id,
        "total": len(payments),
        "payments": payments,
    }


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN — Payment Logs + Revenue Analytics
# ─────────────────────────────────────────────────────────────────────────────

def get_all_payments(
    payment_status: Optional[str] = None,
    payment_method: Optional[str] = None,
    search: Optional[str] = None,      # user_id ya razorpay_order_id partial match
    limit: int = 25,
    offset: int = 0,
) -> dict:
    """
    Saare payments list karo — Admin Dashboard ke "Payment Logs" tab ke liye.
    NOTE: `plan` filter hata diya gaya hai kyunki payments table mein plan
    column nahi hai. Plan-wise filtering chahiye to subscriptions table join
    karke karo (get_revenue_summary's by_plan block dekho).
    """
    try:
        with read_session() as conn:
            where = "WHERE 1=1"
            params: list = []

            if payment_status:
                where += " AND payment_status=%s"
                params.append(payment_status.upper())
            if payment_method:
                where += " AND payment_method=%s"
                params.append(payment_method.lower())
            if search:
                where += " AND (user_id::text LIKE %s OR razorpay_order_id LIKE %s)"
                like = f"%{search.strip()}%"
                params.extend([like, like])

            total_row = conn.execute(
                f"SELECT COUNT(*) AS n FROM payments {where}", params
            ).fetchone()
            total = total_row["n"] if total_row else 0

            rows = conn.execute(
                f"SELECT * FROM payments {where} ORDER BY created_at DESC LIMIT %s OFFSET %s",
                params + [limit, offset],
            ).fetchall()

        payments = [dict(r) for r in rows]
        for p in payments:
            p["amount_inr"] = p.get("amount") or 0
            p["plan"] = _plan_for_amount(p.get("amount"))

        return {"payments": payments, "total": total, "limit": limit, "offset": offset}
    except Exception as e:
        logger.error(f"[payment] get_all_payments failed: {e}")
        return {"payments": [], "total": 0, "limit": limit, "offset": offset, "error": str(e)}


def get_revenue_summary() -> dict:
    """
    Admin Dashboard "Revenue" card + Analytics tab ke liye breakdown.
    Sirf payment_status='PAID' wale payments revenue mein count hote hain.

    NOTE: by_plan breakdown `subscriptions` table se JOIN karta hai
    (payments.subscription_id -> subscriptions.id -> subscriptions.plan).
    Agar subscriptions table mein `plan` column ka naam alag hai, ye query
    update karni hogi.
    """
    try:
        with read_session() as conn:
            totals = conn.execute(
                "SELECT COALESCE(SUM(amount),0) AS rupees, COUNT(*) AS n "
                "FROM payments WHERE payment_status='PAID'"
            ).fetchone()

            month = conn.execute(
                "SELECT COALESCE(SUM(amount),0) AS rupees, COUNT(*) AS n "
                "FROM payments WHERE payment_status='PAID' "
                "AND TO_CHAR(created_at, 'YYYY-MM') = TO_CHAR(NOW(), 'YYYY-MM')"
            ).fetchone()

            today = conn.execute(
                "SELECT COALESCE(SUM(amount),0) AS rupees, COUNT(*) AS n "
                "FROM payments WHERE payment_status='PAID' AND DATE(created_at) = CURRENT_DATE"
            ).fetchone()

            by_plan = conn.execute(
                "SELECT COALESCE(s.plan, 'unknown') AS plan, COUNT(*) AS n, "
                "COALESCE(SUM(p.amount),0) AS rupees "
                "FROM payments p LEFT JOIN subscriptions s ON s.id = p.subscription_id "
                "WHERE p.payment_status='PAID' GROUP BY s.plan ORDER BY rupees DESC"
            ).fetchall()

            by_status = conn.execute(
                "SELECT payment_status, COUNT(*) AS n FROM payments GROUP BY payment_status"
            ).fetchall()

            daily_trend = conn.execute(
                "SELECT DATE(created_at) AS day, COALESCE(SUM(amount),0) AS rupees, COUNT(*) AS n "
                "FROM payments WHERE payment_status='PAID' "
                "AND DATE(created_at) >= CURRENT_DATE - INTERVAL '29 days' "
                "GROUP BY day ORDER BY day"
            ).fetchall()

        return {
            "total_revenue_inr": totals["rupees"] or 0,
            "total_paid_transactions": totals["n"] or 0,
            "month_revenue_inr": month["rupees"] or 0,
            "month_transactions": month["n"] or 0,
            "today_revenue_inr": today["rupees"] or 0,
            "today_transactions": today["n"] or 0,
            "by_plan": [
                {
                    "plan": r["plan"],
                    "transactions": r["n"],
                    "revenue_inr": r["rupees"] or 0,
                }
                for r in by_plan
            ],
            "by_status": [dict(r) for r in by_status],
            "daily_trend_30d": [
                {
                    "date": r["day"].isoformat() if hasattr(r["day"], "isoformat") else r["day"],
                    "revenue_inr": r["rupees"] or 0,
                    "transactions": r["n"],
                }
                for r in daily_trend
            ],
        }
    except Exception as e:
        logger.error(f"[payment] get_revenue_summary failed: {e}")
        return {
            "error": str(e),
            "total_revenue_inr": 0,
            "month_revenue_inr": 0,
            "today_revenue_inr": 0,
        }


# ─────────────────────────────────────────────────────────────────────────────
# DB MIGRATION — payments table banana (idempotent; matches production schema)
# ─────────────────────────────────────────────────────────────────────────────

PAYMENTS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS payments (
    id                  SERIAL          PRIMARY KEY,
    user_id             TEXT            NOT NULL,
    subscription_id     INTEGER,
    razorpay_order_id   TEXT            UNIQUE,
    razorpay_payment_id TEXT,
    razorpay_signature  TEXT,
    amount              NUMERIC(10,2)   NOT NULL,
    currency            VARCHAR(10)     DEFAULT 'INR',
    payment_status      VARCHAR(30)     DEFAULT 'PENDING',
    payment_method      VARCHAR(30),
    created_at          TIMESTAMPTZ     DEFAULT NOW(),
    updated_at          TIMESTAMPTZ     DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_payments_user_id           ON payments(user_id);
CREATE INDEX IF NOT EXISTS idx_payments_razorpay_order_id ON payments(razorpay_order_id);
CREATE INDEX IF NOT EXISTS idx_payments_payment_status    ON payments(payment_status);
"""


def ensure_payments_table() -> bool:
    """payments table create karo agar exist nahi karta (Postgres — executescript nahi, plain execute)."""
    try:
        with db_session() as conn:
            conn.execute(PAYMENTS_TABLE_SQL)
            conn.execute(
                """
                DO $$
                DECLARE payment_user_fk RECORD;
                BEGIN
                    FOR payment_user_fk IN
                        SELECT conname
                        FROM pg_constraint
                        WHERE conrelid = 'payments'::regclass
                          AND confrelid = 'users'::regclass
                          AND contype = 'f'
                    LOOP
                        EXECUTE format(
                            'ALTER TABLE payments DROP CONSTRAINT %I',
                            payment_user_fk.conname
                        );
                    END LOOP;
                END $$;
                """
            )
            conn.execute(
                "ALTER TABLE payments ALTER COLUMN user_id TYPE TEXT USING user_id::text"
            )
        logger.info("[payment] payments table ready")
        return True
    except Exception as e:
        logger.error(f"[payment] ensure_payments_table failed: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _error(msg: str) -> dict:
    return {"success": False, "error": msg}


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE TEST
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("=" * 60)
    print("  Cricket AI — Payment Module Test")
    print("  ⚠️  Test mode: RAZORPAY_KEY_ID=rzp_test_xxxx use karo")
    print("=" * 60)

    print("\n1️⃣  payments table ensure karo:")
    ok = ensure_payments_table()
    print(f"   {'✅ Ready' if ok else '❌ Failed'}")

    print("\n2️⃣  Plan amounts:")
    for plan, paise in PLAN_AMOUNT_PAISE.items():
        display = PLAN_DISPLAY.get(plan, {})
        print(f"   {display.get('emoji', '•')} {plan:10s} → ₹{paise//100:4d}  ({paise} paise)")

    key_id = os.getenv("RAZORPAY_KEY_ID", "")
    if key_id and key_id.startswith("rzp_"):
        print("\n3️⃣  Order create test:")
        result = create_order("1", "pro")
        if result["success"]:
            print(f"   ✅ Order: {result['razorpay_order_id']}")
            print(f"   Amount: ₹{result['amount_inr']}")
        else:
            print(f"   ❌ {result['error']}")
    else:
        print("\n3️⃣  Order create test SKIPPED (RAZORPAY_KEY_ID not set)")
        print("   .env mein RAZORPAY_KEY_ID=rzp_test_xxxx add karo")

    print("\n" + "=" * 60)
    print("  ✅ Payment module ready!")
    print("=" * 60)
"""
subscription.py — Subscription Management Module
Cricket AI Project — SQLite Edition

Pricing Structure:
─────────────────────────────────────────────────
  SINGLE PAID PLAN:
    premium → ₹17/month — up to 999 teams/day, 1000 API calls/day

  FREE (always available):
    free → ₹0 — 1 team/day, 50 API calls/day

DB Notes (PostgreSQL, via the sqlite-style compat wrapper in database.py):
  - db_session() / read_session()  → sqlite3-style call surface, backed by PostgreSQL
  - conn.execute() directly        → no cursor() needed
  - ? placeholders                 → auto-translated to %s by the compat layer
  - Use NOW() for timestamps       → NOT strftime(...) (SQLite-only, doesn't
                                      exist in Postgres — caused increment_usage,
                                      cancel_subscription and _mark_expired to
                                      silently fail on every call. Fixed.)
  - expires_at from DB             → ISO string, parse with fromisoformat
"""

import logging
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from backend.database import db_session
from backend.database import read_session
from backend.database import activate_subscription as _db_activate
from backend.database import get_subscription as _db_get

logger = logging.getLogger(__name__)
USAGE_TIMEZONE = ZoneInfo("Asia/Kolkata")


# ─────────────────────────────────────────────────────────────────────────────
# PLAN DEFINITIONS  (single source of truth)
# ─────────────────────────────────────────────────────────────────────────────

PLAN_LIMITS = {
    # ── Free ──────────────────────────────────────────────────────────────────
    "free": {
        "teams_per_day": 1,
        "api_calls_per_day": 1000,
        "prediction_tier": "premium",
        "features": ["basic_stats", "top15_players", "form_overlay",
                     "venue_overlay", "captain_suggestions",
                     "full_ml", "differentials", "phase_specialist",
                     "h2h_matchups", "confidence_scores", "grand_league_optimizer"],
    },

    # ── Single Paid Plan (all tiers merged) ──────────────────────────────────
    "premium": {
        "teams_per_day": 999,
        "api_calls_per_day": 1000,
        "prediction_tier": "premium",
        "features": ["basic_stats", "top15_players", "form_overlay",
                     "venue_overlay", "captain_suggestions",
                     "full_ml", "differentials", "phase_specialist",
                     "h2h_matchups", "confidence_scores", "grand_league_optimizer"],
    },
}


PLAN_DISPLAY = {
    "free": {
        "name": "Free",
        "price": "₹0",
        "billing": "forever",
        "emoji": "🆓",
        "badge": "FREE",
        "description": "1 AI team generation per day",
    },

    "premium": {
        "name": "Premium",
        "price": "₹17",
        "billing": "month",
        "emoji": "👑",
        "badge": "30-day access",
        "description": "Up to 999 generated teams per day",
        "monthly_equivalent": "₹17/month",
    },
}

# Plans jisme yearly billing hoti hai (days = 365) — ab koi nahi
YEARLY_PLANS = set()

# Plans jisme monthly billing hoti hai (days = 30)
MONTHLY_PLANS = {"premium"}

# Sabhi valid plans
VALID_PLANS = set(PLAN_LIMITS.keys())

# Daily team limits are enforced for every plan.
UNLIMITED_PLANS: set[str] = set()


# ─────────────────────────────────────────────────────────────────────────────
# PUBLIC FUNCTIONS
# ─────────────────────────────────────────────────────────────────────────────


def get_subscription(user_id: str, db_path: Optional[str] = None) -> dict:
    """
    User ka subscription status return karo.

    Returns a dict with plan info, limits, display metadata, and active status.
    """
    if not user_id or not user_id.strip():
        return _error_response("user_id khali nahi hona chahiye")

    try:
        sub = _db_get(user_id.strip())
    except Exception as e:
        logger.error(f"[subscription] get failed for {user_id}: {e}")
        return _error_response(str(e))

    expires_at_raw = sub.get("expires_at")
    expires_at_str = None
    if expires_at_raw is not None:
        expires_at_str = (
            expires_at_raw.isoformat()
            if hasattr(expires_at_raw, "isoformat")
            else str(expires_at_raw)
        )

    is_active = sub.get("status") == "active"
    days_remaining = None

    if expires_at_raw and is_active:
        try:
            exp_dt = (
                expires_at_raw
                if hasattr(expires_at_raw, "tzinfo")
                else datetime.fromisoformat(str(expires_at_raw))
            )
            now = datetime.now(timezone.utc)
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)

            if exp_dt < now:
                _mark_expired(user_id)
                sub["status"] = "expired"
                is_active = False
            else:
                days_remaining = (exp_dt - now).days
        except (ValueError, TypeError):
            pass

    plan = sub.get("plan", "free")
    if plan == "free" or sub.get("status") in ("not_found", "free"):
        is_active = True

    limits = PLAN_LIMITS.get(plan, PLAN_LIMITS["free"])
    display = PLAN_DISPLAY.get(plan, PLAN_DISPLAY["free"])

    return {
        "user_id": user_id,
        "plan": plan,
        "status": sub.get("status", "not_found"),
        "started_at": sub.get("started_at"),
        "expires_at": expires_at_str,
        "days_remaining": days_remaining,
        "teams_per_day": limits["teams_per_day"],
        "api_calls_today": sub.get("api_calls_today", 0),
        "limits": limits,
        "display": display,
        "is_active": is_active,
        "is_yearly": plan in YEARLY_PLANS,
        "is_unlimited": plan in UNLIMITED_PLANS,
    }


def activate_subscription(
    user_id: str,
    plan: str = "premium",
    days: Optional[int] = None,
    db_path: Optional[str] = None,
) -> dict:
    """
    User ka subscription activate ya renew karo.

    Single paid plan: premium (₹17/month) → default 30 days
    """
    if not user_id or not user_id.strip():
        return _error_response("user_id khali nahi hona chahiye")

    plan = (plan or "premium").lower().strip()
    if plan not in VALID_PLANS:
        return _error_response(
            f"Invalid plan '{plan}'.\n"
            f"Available plan : premium (₹17/month)"
        )

    if days is None:
        days = 365 if plan in YEARLY_PLANS else 30
    elif not isinstance(days, int) or days < 1:
        days = 365 if plan in YEARLY_PLANS else 30

    try:
        result = _db_activate(user_id.strip(), plan=plan, days=days)
        logger.info(f"[subscription] activated: user={user_id}, plan={plan}, days={days}")

        display = PLAN_DISPLAY.get(plan, PLAN_DISPLAY["free"])

        return {
            "success": True,
            "user_id": user_id,
            "plan": plan,
            "status": "active",
            "expires_at": result.get("expires_at"),
            "limits": result.get("limits", PLAN_LIMITS[plan]),
            "display": display,
            "message": (
                f"{display['emoji']} {display['name']} Plan activate ho gaya! "
                f"{display['price']}/{display['billing']} — "
                f"{days} din ke liye valid hai. "
                f"{'(' + display.get('monthly_equivalent', '') + ')' if display.get('monthly_equivalent') else ''}"
            ),
        }
    except Exception as e:
        logger.error(f"[subscription] activate failed for {user_id}: {e}")
        return _error_response(str(e))


def cancel_subscription(user_id: str, db_path: Optional[str] = None) -> dict:
    """User ka subscription cancel karo (status = 'cancelled')."""
    if not user_id or not user_id.strip():
        return _error_response("user_id khali nahi hona chahiye")

    try:
        with db_session() as conn:
            cur = conn.execute(
                "UPDATE subscriptions SET status='cancelled', "
                "updated_at=NOW() "
                "WHERE user_id=?",
                (user_id.strip(),),
            )
            rows = cur.rowcount

        if rows == 0:
            return _error_response(f"User '{user_id}' ka subscription nahi mila")

        logger.info(f"[subscription] cancelled: user={user_id}")
        return {
            "success": True,
            "user_id": user_id,
            "status": "cancelled",
            "message": "Subscription cancel ho gaya. Free plan par wapas aa gaye hain.",
        }
    except Exception as e:
        logger.error(f"[subscription] cancel failed for {user_id}: {e}")
        return _error_response(str(e))


def check_limit(
    user_id: str,
    action: str = "team",
    db_path: Optional[str] = None,
) -> dict:
    """
    Check karo ki user abhi yeh action kar sakta hai ya nahi.

    Args:
        action: "team" (team generation) | "api" (generic API call)

    Returns dict with: allowed (bool), reason (str), used, limit, plan
    """
    sub = get_subscription(user_id)
    plan = sub.get("plan", "free")

    if not sub.get("success", True):
        return {
            "allowed": False,
            "reason": "Usage limits could not be verified. Please try again shortly.",
            "used": 0,
            "limit": 0,
            "plan": plan,
        }

    if not sub.get("is_active", False) and plan != "free":
        return {
            "allowed": False,
            "reason": (
                "Subscription expired ya active nahi hai. "
                "Renew your Premium plan for ₹17 per 30 days."
            ),
            "used": 0,
            "limit": 0,
            "plan": plan,
        }

    if sub.get("is_unlimited") or plan in UNLIMITED_PLANS:
        return {
            "allowed": True,
            "reason": "",
            "used": 0,
            "limit": 9999,
            "plan": plan,
        }

    limits = sub.get("limits", PLAN_LIMITS["free"])

    try:
        today = datetime.now(USAGE_TIMEZONE).date().isoformat()

        with db_session() as conn:
            row = conn.execute(
                "SELECT api_calls_today, last_reset_date "
                "FROM subscriptions WHERE user_id=?",
                (user_id,),
            ).fetchone()

            if not row:
                return {
                    "allowed": True,
                    "reason": "",
                    "used": 0,
                    "limit": limits.get("teams_per_day", 1),
                    "plan": plan,
                }

            last_reset = str(row["last_reset_date"]) if row["last_reset_date"] else today
            calls_today = row["api_calls_today"] or 0

            if last_reset != today:
                conn.execute(
                    "UPDATE subscriptions "
                    "SET api_calls_today=0, last_reset_date=? "
                    "WHERE user_id=?",
                    (today, user_id),
                )
                calls_today = 0

        if action == "team":
            limit = limits.get("teams_per_day", 1)
            used = calls_today // 10
        else:
            limit = limits.get("api_calls_per_day", 50)
            used = calls_today

        if used >= limit:
            action_label = "teams" if action == "team" else "API calls"
            return {
                "allowed": False,
                "reason": (
                    f"Daily {action_label} limit reach ho gayi ({limit}/din). "
                    f"Upgrade karo: Premium ₹17 per 30 days."
                ),
                "used": used,
                "limit": limit,
                "plan": plan,
            }

        return {
            "allowed": True,
            "reason": "",
            "used": used,
            "limit": limit,
            "plan": plan,
        }

    except Exception as e:
        logger.warning(f"[subscription] check_limit error for {user_id}: {e}")
        return {
            "allowed": False,
            "reason": "Usage limits could not be verified. Please try again shortly.",
            "used": 0,
            "limit": 0,
            "plan": plan,
        }


def increment_usage(
    user_id: str,
    calls: int = 1,
    db_path: Optional[str] = None,
) -> bool:
    """
    User ka daily API call counter badhao.

    NOTE (bug fix): pehle ye plain UPDATE...WHERE user_id=? tha. Lekin free-tier
    users ke liye `subscriptions` mein kabhi koi row banti hi nahi thi (sirf
    /subscription/activate paid plans ke liye ek row insert karta hai) — isliye
    ye UPDATE hamesha 0 rows match karta tha aur silently kuch nahi karta tha.
    Result: free users ka daily-limit (1 team/din) kabhi enforce hi nahi hota
    tha, kyunki usage kabhi persist hi nahi hota tha. Ab UPSERT use karte hain
    taaki first use par hi ek default 'free' row ban jaaye.
    """
    try:
        today = datetime.now(USAGE_TIMEZONE).date().isoformat()
        with db_session() as conn:
            conn.execute(
                """
                INSERT INTO subscriptions (user_id, plan, status, api_calls_today, last_reset_date, updated_at)
                VALUES (?, 'free', 'active', ?, ?, NOW())
                ON CONFLICT (user_id) DO UPDATE SET
                    api_calls_today = CASE
                        WHEN subscriptions.last_reset_date = EXCLUDED.last_reset_date
                        THEN subscriptions.api_calls_today + EXCLUDED.api_calls_today
                        ELSE EXCLUDED.api_calls_today
                    END,
                    last_reset_date = EXCLUDED.last_reset_date,
                    updated_at      = NOW()
                """,
                (user_id, calls, today),
            )
        return True
    except Exception as e:
        logger.warning(f"[subscription] increment_usage failed for {user_id}: {e}")
        return False


def list_subscriptions(
    plan: Optional[str] = None,
    status: Optional[str] = None,
    billing_type: Optional[str] = None,    # "monthly" | "yearly"
    search: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    db_path: Optional[str] = None,
) -> list:
    """
    Saare subscriptions list karo (admin use).

    Args:
        plan         : filter by plan name
        status       : active / expired / cancelled
        billing_type : "monthly" | "yearly"
        search       : user_id partial match
        limit        : pagination rows — None = sab
        offset       : pagination skip
    """
    try:
        with read_session() as conn:
            query = "SELECT * FROM subscriptions WHERE 1=1"
            params = []

            if plan:
                query += " AND plan=?"
                params.append(plan.lower())

            if status:
                query += " AND status=?"
                params.append(status.lower())

            if billing_type == "yearly":
                placeholders = ",".join(["?"] * len(YEARLY_PLANS))
                query += f" AND plan IN ({placeholders})"
                params.extend(list(YEARLY_PLANS))
            elif billing_type == "monthly":
                placeholders = ",".join(["?"] * len(MONTHLY_PLANS))
                query += f" AND plan IN ({placeholders})"
                params.extend(list(MONTHLY_PLANS))

            if search:
                query += " AND user_id LIKE ?"
                params.append(f"%{search.strip()}%")

            query += " ORDER BY created_at DESC"

            if limit is not None:
                query += " LIMIT ? OFFSET ?"
                params.extend([limit, offset])

            rows = conn.execute(query, params).fetchall()
            return [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[subscription] list_subscriptions failed: {e}")
        return []


def count_subscriptions(
    plan: Optional[str] = None,
    status: Optional[str] = None,
    billing_type: Optional[str] = None,
    search: Optional[str] = None,
) -> int:
    """Admin Dashboard pagination ke liye COUNT(*)."""
    try:
        with read_session() as conn:
            query = "SELECT COUNT(*) AS n FROM subscriptions WHERE 1=1"
            params = []

            if plan:
                query += " AND plan=?"
                params.append(plan.lower())

            if status:
                query += " AND status=?"
                params.append(status.lower())

            if billing_type == "yearly":
                placeholders = ",".join(["?"] * len(YEARLY_PLANS))
                query += f" AND plan IN ({placeholders})"
                params.extend(list(YEARLY_PLANS))
            elif billing_type == "monthly":
                placeholders = ",".join(["?"] * len(MONTHLY_PLANS))
                query += f" AND plan IN ({placeholders})"
                params.extend(list(MONTHLY_PLANS))

            if search:
                query += " AND user_id LIKE ?"
                params.append(f"%{search.strip()}%")

            row = conn.execute(query, params).fetchone()
            return row["n"] if row else 0
    except Exception as e:
        logger.error(f"[subscription] count_subscriptions failed: {e}")
        return 0


def get_user_management_summary() -> dict:
    """Admin Dashboard — total users + active subscriptions summary."""
    try:
        with read_session() as conn:
            total_users = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions"
            ).fetchone()["n"]
            active = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions WHERE status='active'"
            ).fetchone()["n"]
            paid_active = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions "
                "WHERE status='active' AND plan != 'free'"
            ).fetchone()["n"]
            by_plan = conn.execute(
                "SELECT plan, status, COUNT(*) AS n FROM subscriptions "
                "GROUP BY plan, status ORDER BY plan"
            ).fetchall()
        return {
            "total_users": total_users or 0,
            "active_subscriptions": active or 0,
            "paid_active_subscriptions": paid_active or 0,
            "by_plan": [dict(r) for r in by_plan],
        }
    except Exception as e:
        logger.error(f"[subscription] get_user_management_summary failed: {e}")
        return {
            "total_users": 0,
            "active_subscriptions": 0,
            "paid_active_subscriptions": 0,
            "by_plan": [],
            "error": str(e),
        }


def _monthly_equivalent_inr(plan: str) -> float:
    """PLAN_DISPLAY ke 'monthly_equivalent' string (e.g. '₹24.9/month') se float nikalta hai."""
    info = PLAN_DISPLAY.get(plan)
    if not info:
        return 0.0
    raw = info.get("monthly_equivalent", "")
    try:
        return float(raw.replace("₹", "").split("/")[0].strip())
    except Exception:
        return 0.0


def get_subscription_analytics() -> dict:
    """
    Admin Panel — Subscription Analytics ke liye: MRR (Monthly Recurring
    Revenue estimate), cancellations (last 30 days), free→paid conversion
    rate, aur plan-wise distribution.
    """
    try:
        with read_session() as conn:
            by_plan = conn.execute(
                "SELECT plan, COUNT(*) AS n FROM subscriptions "
                "WHERE status='active' GROUP BY plan ORDER BY plan"
            ).fetchall()
            total_users = conn.execute("SELECT COUNT(*) AS n FROM subscriptions").fetchone()["n"] or 0
            free_users = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions WHERE plan='free' AND status='active'"
            ).fetchone()["n"] or 0
            paid_active = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions WHERE status='active' AND plan != 'free'"
            ).fetchone()["n"] or 0
            cancellations_30d = conn.execute(
                "SELECT COUNT(*) AS n FROM subscriptions "
                "WHERE status='cancelled' AND updated_at >= NOW() - INTERVAL '30 days'"
            ).fetchone()["n"] or 0

        by_plan = [dict(r) for r in by_plan]
        mrr = round(sum(_monthly_equivalent_inr(r["plan"]) * r["n"] for r in by_plan), 2)
        conversion_rate = round((paid_active / total_users) * 100, 1) if total_users else 0.0

        return {
            "mrr_inr": mrr,
            "arr_inr": round(mrr * 12, 2),
            "paid_active_subscriptions": paid_active,
            "free_active_users": free_users,
            "conversion_rate_pct": conversion_rate,
            "cancellations_30d": cancellations_30d,
            "plan_distribution": by_plan,
        }
    except Exception as e:
        logger.error(f"[subscription] get_subscription_analytics failed: {e}")
        return {"mrr_inr": 0, "arr_inr": 0, "paid_active_subscriptions": 0,
                "free_active_users": 0, "conversion_rate_pct": 0,
                "cancellations_30d": 0, "plan_distribution": [], "error": str(e)}


def get_plan_info(plan: Optional[str] = None) -> dict:
    """
    Plan(s) ki pricing + features info return karo.

    Args:
        plan: specific plan name, ya None for all plans
    """
    if plan:
        plan = plan.lower().strip()
        if plan not in VALID_PLANS:
            return {"error": f"Plan '{plan}' nahi mila"}
        return {
            "plan": plan,
            "display": PLAN_DISPLAY.get(plan, {}),
            "limits": PLAN_LIMITS.get(plan, {}),
        }

    return {
        "monthly_plans": {
            "premium": {"display": PLAN_DISPLAY["premium"], "limits": PLAN_LIMITS["premium"]},
        },
        "yearly_plans": {},
        "free_plan": {
            "display": PLAN_DISPLAY["free"],
            "limits": PLAN_LIMITS["free"],
        },
        "note": "Premium access is ₹17 for 30 days.",
    }


# ─────────────────────────────────────────────────────────────────────────────
# INTERNAL HELPERS
# ─────────────────────────────────────────────────────────────────────────────


def _error_response(msg: str) -> dict:
    return {
        "success": False,
        "error": msg,
        "is_active": False,
        "plan": "free",
        "status": "error",
    }


def _mark_expired(user_id: str, db_path: Optional[str] = None) -> None:
    """Expired subscription ko DB mein mark karo."""
    try:
        with db_session() as conn:
            conn.execute(
                "UPDATE subscriptions "
                "SET status='expired', updated_at=NOW() "
                "WHERE user_id=? AND status='active'",
                (user_id,),
            )
    except Exception as e:
        logger.warning(f"[subscription] _mark_expired failed: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# STANDALONE TEST
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    SEP = "─" * 60

    print(SEP)
    print("  Cricket AI — Subscription Module Test")
    print("  Pricing: Premium ₹17 per 30 days")
    print(SEP)

    TEST_USER = "test_user_001"

    print("\n📋 Available Plans:")
    info = get_plan_info()
    for p, d in info["monthly_plans"].items():
        disp = d["display"]
        lim = d["limits"]
        print(
            f"    {disp['emoji']} {disp['name']:8s} {disp['price']:6s}/{disp['billing']:5s}"
            f"  → {lim['teams_per_day']} teams/day | {lim['api_calls_per_day']} calls/day"
            f"  [{disp['badge']}]"
        )

    print(f"\n{'─'*60}")
    print("1️⃣  New user status:")
    sub = get_subscription(TEST_USER)
    print(f"   Plan: {sub['plan']} | Status: {sub['status']} | Active: {sub['is_active']}")

    print("\n2️⃣  Premium activate (₹17 — 30 din):")
    result = activate_subscription(TEST_USER, plan="premium")
    print(f"   {result.get('message', result.get('error'))}")

    print("\n3️⃣  Status check:")
    sub = get_subscription(TEST_USER)
    exp = sub["expires_at"][:10] if sub["expires_at"] else "N/A"
    disp = sub["display"]
    print(
        f"   {disp['emoji']} {sub['plan'].upper()} | {disp['price']}/{disp['billing']} | "
        f"Expires: {exp} | Days left: {sub['days_remaining']}"
    )

    print("\n4️⃣  Limit check (team) — unlimited plan:")
    lim = check_limit(TEST_USER, action="team")
    print(f"   Allowed: {'✅' if lim['allowed'] else '❌'} | Used: {lim['used']}/{lim['limit']}")

    print("\n5️⃣  Usage +10 calls:")
    ok = increment_usage(TEST_USER, calls=10)
    print(f"   {'✅ Done' if ok else '❌ Failed'}")

    print("\n6️⃣  Invalid plan test:")
    bad = activate_subscription(TEST_USER, plan="gold")
    print(f"   Error: {bad.get('error')}")

    print("\n7️⃣  Cancel subscription:")
    c = cancel_subscription(TEST_USER)
    print(f"   {c.get('message', c.get('error'))}")

    print("\n8️⃣  List active subscribers:")
    all_subs = list_subscriptions()
    print(f"   Total: {len(all_subs)} record(s)")

    print(f"\n{SEP}")
    print("  ✅ All tests complete!")
    print(SEP)
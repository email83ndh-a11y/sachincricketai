"""
backend/admin_match_teams.py
═══════════════════════════════════════════════════════════════════════════
"User Section" feature: Admin kisi match ke liye ek team publish karta hai.
Sirf ACTIVE PAID SUBSCRIPTION wale logged-in users ko team match se 30 minute
pehle unlock hoti hai; match start ke baad woh Past tab mein read-only rahegi.

Existing team-generation / admin workflows (fantasy_team.py, saved_teams.py,
admin dashboard etc.) is module se bilkul untouched hain — ye ek independent
add-on hai jo apni khud ki table (admin_match_teams) use karta hai.
"""

import hashlib
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from backend.database import db_session, read_session, _execute, _fetchall, _fetchone
from backend.subscription import get_subscription

logger = logging.getLogger("cricket_ai.admin_match_teams")
MATCH_UNLOCK_MINUTES = 30
MATCH_PAST_VISIBLE_DAYS = 7
IST = ZoneInfo("Asia/Kolkata")


class DuplicateTeamError(ValueError):
    """Raised when an equivalent XI has already been published for the match."""


def _normalized_key_part(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().casefold())


def _team_duplicate_key(payload: dict) -> str:
    match_id = _normalized_key_part(payload.get("match_id"))
    if match_id:
        match_key = f"id:{match_id}"
    else:
        match_label = _normalized_key_part(payload.get("match_label"))
        team_names = sorted(
            part for part in (
                _normalized_key_part(payload.get("team1")),
                _normalized_key_part(payload.get("team2")),
            ) if part
        )
        match_key = f"label:{match_label}" if match_label else f"teams:{'|'.join(team_names)}"

    players = payload.get("players") or []
    if isinstance(players, str):
        try:
            players = json.loads(players)
        except json.JSONDecodeError:
            players = players.split(",")
    player_names = []
    for player in players:
        if isinstance(player, str):
            name = player
        elif isinstance(player, dict):
            name = player.get("name") or player.get("player") or player.get("player_name")
        else:
            continue
        normalized = _normalized_key_part(name)
        if normalized:
            player_names.append(normalized)

    identity = {
        "match": match_key,
        "players": sorted(player_names),
        "captain": _normalized_key_part(payload.get("captain")),
        "vice_captain": _normalized_key_part(payload.get("vice_captain")),
    }
    return hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _record_team_audit(
    conn,
    action: str,
    team: dict,
    performed_by: str,
    ip_address: str,
    detail: Optional[dict] = None,
) -> None:
    audit_detail = {
        "team_id": team.get("id"),
        "match_id": team.get("match_id"),
        "match_label": team.get("match_label"),
        "team_name": team.get("name"),
    }
    if detail:
        audit_detail.update(detail)
    conn.execute(
        """
        INSERT INTO audit_log (action, performed_by, detail, ip_address)
        VALUES (%s, %s, %s, %s)
        """,
        (
            f"admin_match_team_{action}",
            performed_by,
            json.dumps(audit_detail, default=str),
            ip_address or "",
        ),
    )


def _duplicate_error(error: Exception) -> bool:
    return getattr(getattr(error, "diag", None), "constraint_name", "") == "idx_amt_duplicate_key"


# ─────────────────────────────────────────────────────────────────────────────
# ELIGIBILITY
# ─────────────────────────────────────────────────────────────────────────────

def user_has_active_subscription(user_id) -> bool:
    """
    "Active subscription" yahan matlab: ek PAID plan (free nahi) jo currently
    active hai. Free-tier users ko admin ki published teams nahi dikhtin —
    ye ek premium-only perk hai.
    """
    try:
        sub = get_subscription(str(user_id))
        return bool(sub.get("is_active")) and sub.get("plan", "free") != "free"
    except Exception as e:
        logger.warning(f"[admin_match_teams] subscription check failed for {user_id}: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# ADMIN — publish / manage
# ─────────────────────────────────────────────────────────────────────────────

def _normalize_players_payload(players: list) -> list:
    """
    Ensure every player in the published payload has an explicit, valid role:
    'WK', 'BAT', 'AR', or 'BOWL'. Auto-detect from fantasy_team module if missing.
    """
    if not players:
        return []

    from backend.role_config import normalize_role
    from backend.database import get_player_by_id

    normalized = []
    for item in players:
        if isinstance(item, str):
            name = item.strip()
            pl = get_player_by_id(name)
            role = normalize_role(pl.get("role")) if pl else "BAT"
            credit = 8.5
        elif isinstance(item, dict):
            name = (item.get("name") or item.get("player") or item.get("player_name") or "").strip()
            role_raw = str(item.get("role") or "").strip()
            role = normalize_role(role_raw)
            if not role:
                pl = get_player_by_id(name)
                role = normalize_role(pl.get("role")) if pl else "BAT"
            credit = float(item.get("credit") or item.get("credits") or item.get("dream11_credit") or 8.5)
        else:
            continue

        if name:
            normalized.append({"name": name, "role": role, "credit": credit})
    return normalized


def match_datetime_utc(value) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime):
        raise ValueError("match_date must be a datetime value")
    if value.tzinfo is None:
        value = value.replace(tzinfo=IST)
    return value.astimezone(timezone.utc)


def _team_with_serialized_dates(row: dict) -> dict:
    team = dict(row)
    for field in ("match_date", "created_at", "updated_at"):
        value = team.get(field)
        if isinstance(value, datetime):
            team[field] = match_datetime_utc(value).isoformat()
    return team


def _classify_visible_teams(rows: list, now: datetime) -> dict:
    now_utc = match_datetime_utc(now)
    unlocked, locked, past = [], [], []

    for source_row in rows:
        row = dict(source_row)
        match_start = match_datetime_utc(row["match_date"])
        unlock_at = match_start - timedelta(minutes=MATCH_UNLOCK_MINUTES)

        if now_utc >= match_start:
            if now_utc < match_start + timedelta(days=MATCH_PAST_VISIBLE_DAYS):
                past.append(_team_with_serialized_dates(row))
            continue

        if now_utc >= unlock_at:
            unlocked.append(_team_with_serialized_dates(row))
            continue

        locked_row = {
            key: row.get(key)
            for key in ("id", "match_label", "team1", "team2", "venue", "match_date")
        }
        locked_row["match_date"] = match_start.isoformat()
        locked_row["unlocks_at"] = unlock_at.isoformat()
        locked.append(locked_row)

    return {"unlocked": unlocked, "locked": locked, "past": past}


def publish_team(
    payload: dict,
    performed_by: str = "admin",
    ip_address: str = "",
) -> dict:
    """Admin ek naya match-team publish karta hai."""
    try:
        players_norm = _normalize_players_payload(payload.get("players") or [])
        with db_session() as conn:
            row = _fetchone(
                conn,
                """
                INSERT INTO admin_match_teams
                    (match_id, match_label, team1, team2, venue, match_date,
                     visible_before_minutes, name, platform, captain,
                     vice_captain, players, notes, status, created_by, duplicate_key)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                RETURNING id, match_id, match_label, team1, team2, venue, match_date,
                          visible_before_minutes, name, platform, captain,
                          vice_captain, players, notes, status, created_by, created_at
                """,
                (
                    payload.get("match_id", "") or "",
                    payload.get("match_label", "") or "",
                    payload.get("team1", "") or "",
                    payload.get("team2", "") or "",
                    payload.get("venue", "") or "",
                    match_datetime_utc(payload["match_date"]),
                    MATCH_UNLOCK_MINUTES,
                    payload.get("name") or "Admin Pick",
                    payload.get("platform", "DREAM11") or "DREAM11",
                    payload.get("captain", "") or "",
                    payload.get("vice_captain", "") or "",
                    json.dumps(players_norm),
                    payload.get("notes", "") or "",
                    "active",
                    performed_by,
                    _team_duplicate_key(payload),
                ),
            )
            if row:
                _record_team_audit(conn, "published", dict(row), performed_by, ip_address)
        return row or {}
    except Exception as e:
        if _duplicate_error(e):
            raise DuplicateTeamError("Same match XI is already published.") from e
        logger.error(f"[admin_match_teams] publish_team failed: {e}")
        raise


def update_team(
    team_id: int,
    payload: dict,
    performed_by: str = "admin",
    ip_address: str = "",
) -> Optional[dict]:
    """Update an admin-published team without changing its publication status."""
    try:
        players_norm = _normalize_players_payload(payload.get("players") or [])
        with db_session() as conn:
            row = _fetchone(
                conn,
                """
                SELECT * FROM admin_match_teams WHERE id=%s FOR UPDATE
                """,
                (team_id,),
            )
            if not row:
                return None
            before = dict(row)
            duplicate_payload = dict(payload)
            duplicate_payload["match_id"] = (
                payload.get("match_id") or before.get("match_id") or ""
            )
            row = _fetchone(
                conn,
                """
                UPDATE admin_match_teams
                SET match_label=%s, team1=%s, team2=%s, venue=%s,
                    match_date=%s, visible_before_minutes=%s, name=%s,
                    captain=%s, vice_captain=%s, players=%s::jsonb, notes=%s,
                    duplicate_key=%s,
                    updated_at=NOW()
                WHERE id=%s
                RETURNING *
                """,
                (
                    payload.get("match_label", "") or "",
                    payload.get("team1", "") or "",
                    payload.get("team2", "") or "",
                    payload.get("venue", "") or "",
                    match_datetime_utc(payload["match_date"]),
                    MATCH_UNLOCK_MINUTES,
                    payload.get("name") or "Admin Pick",
                    payload.get("captain", "") or "",
                    payload.get("vice_captain", "") or "",
                    json.dumps(players_norm),
                    payload.get("notes", "") or "",
                    _team_duplicate_key(duplicate_payload),
                    team_id,
                ),
            )
            if row:
                after = dict(row)
                _record_team_audit(
                    conn,
                    "updated",
                    after,
                    performed_by,
                    ip_address,
                    {"before": before, "after": after},
                )
        return dict(row) if row else None
    except Exception as e:
        if _duplicate_error(e):
            raise DuplicateTeamError("Same match XI is already published.") from e
        logger.error(f"[admin_match_teams] update_team failed id={team_id}: {e}")
        raise


def publish_teams_batch(
    payload_list: list,
    performed_by: str = "admin",
    ip_address: str = "",
) -> list:
    """Admin saari generated match-teams ek baar mein (batch mode) publish karta hai."""
    if not payload_list:
        return []
    inserted_teams = []
    try:
        with db_session() as conn:
            for payload in payload_list:
                players_norm = _normalize_players_payload(payload.get("players") or [])
                row = _fetchone(
                    conn,
                    """
                    INSERT INTO admin_match_teams
                        (match_id, match_label, team1, team2, venue, match_date,
                         visible_before_minutes, name, platform, captain,
                         vice_captain, players, notes, status, created_by, duplicate_key)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                    RETURNING id, match_id, match_label, team1, team2, venue, match_date,
                              visible_before_minutes, name, platform, captain,
                              vice_captain, players, notes, status, created_by, created_at
                    """,
                    (
                        payload.get("match_id", "") or "",
                        payload.get("match_label", "") or "",
                        payload.get("team1", "") or "",
                        payload.get("team2", "") or "",
                        payload.get("venue", "") or "",
                        match_datetime_utc(payload.get("match_date") or datetime.now(timezone.utc)),
                        MATCH_UNLOCK_MINUTES,
                        payload.get("name") or "Admin Pick",
                        payload.get("platform", "DREAM11") or "DREAM11",
                        payload.get("captain", "") or "",
                        payload.get("vice_captain", "") or "",
                        json.dumps(players_norm),
                        payload.get("notes", "") or "",
                        "active",
                        performed_by,
                        _team_duplicate_key(payload),
                    ),
                )
                if row:
                    team = dict(row)
                    _record_team_audit(conn, "published", team, performed_by, ip_address)
                    inserted_teams.append(_team_with_serialized_dates(team))
        return inserted_teams
    except Exception as e:
        if _duplicate_error(e):
            raise DuplicateTeamError("One or more match XIs are already published.") from e
        logger.error(f"[admin_match_teams] publish_teams_batch failed: {e}")
        raise


def list_all_teams(status: Optional[str] = None) -> list:
    """Admin view — sabhi published teams (koi bhi status), newest match pehle."""
    try:
        with read_session() as conn:
            if status:
                rows = _fetchall(
                    conn,
                    "SELECT * FROM admin_match_teams WHERE status=%s ORDER BY match_date DESC",
                    (status,),
                )
            else:
                rows = _fetchall(
                    conn,
                    "SELECT * FROM admin_match_teams ORDER BY match_date DESC"
                )
        result = []
        for r in rows:
            result.append(_team_with_serialized_dates(dict(r)))
        return result
    except Exception as e:
        logger.error(f"[admin_match_teams] list_all_teams failed: {e}")
        return []


def list_team_audit_logs(limit: int = 100) -> list:
    try:
        with read_session() as conn:
            rows = _fetchall(
                conn,
                """
                SELECT id, action, performed_by, detail, ip_address, created_at
                FROM audit_log
                WHERE action LIKE 'admin_match_team_%'
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (limit,),
            )
        result = []
        for row in rows:
            item = dict(row)
            if isinstance(item.get("created_at"), datetime):
                item["created_at"] = item["created_at"].isoformat()
            result.append(item)
        return result
    except Exception as e:
        logger.error("[admin_match_teams] list_team_audit_logs failed: %s", e)
        raise


def delete_team(team_id: int, performed_by: str = "admin", ip_address: str = "") -> bool:
    try:
        with db_session() as conn:
            row = _fetchone(conn, "SELECT * FROM admin_match_teams WHERE id=%s FOR UPDATE", (team_id,))
            if not row:
                return False
            team = dict(row)
            cur = _execute(conn, "DELETE FROM admin_match_teams WHERE id=%s", (team_id,))
            deleted = bool(cur and cur.rowcount > 0)
            if deleted:
                _record_team_audit(conn, "deleted", team, performed_by, ip_address)
            return deleted
    except Exception as e:
        logger.error(f"[admin_match_teams] delete_team failed id={team_id}: {e}")
        return False


def delete_all_teams(performed_by: str = "admin", ip_address: str = "") -> int:
    """Delete all published teams in admin_match_teams table."""
    try:
        with db_session() as conn:
            rows = _fetchall(conn, "SELECT * FROM admin_match_teams FOR UPDATE")
            cur = _execute(conn, "DELETE FROM admin_match_teams")
            for row in rows:
                _record_team_audit(conn, "deleted", dict(row), performed_by, ip_address)
            return cur.rowcount if cur else 0
    except Exception as e:
        logger.error(f"[admin_match_teams] delete_all_teams failed: {e}")
        return 0


def delete_teams_by_match(
    match_label: str,
    performed_by: str = "admin",
    ip_address: str = "",
) -> int:
    """Delete all published teams matching a specific match_label."""
    try:
        with db_session() as conn:
            rows = _fetchall(
                conn,
                "SELECT * FROM admin_match_teams WHERE match_label=%s FOR UPDATE",
                (match_label,),
            )
            cur = _execute(conn, "DELETE FROM admin_match_teams WHERE match_label=%s", (match_label,))
            for row in rows:
                _record_team_audit(conn, "deleted", dict(row), performed_by, ip_address)
            return cur.rowcount if cur else 0
    except Exception as e:
        logger.error(f"[admin_match_teams] delete_teams_by_match failed label={match_label}: {e}")
        return 0



def archive_team(team_id: int, performed_by: str = "admin", ip_address: str = "") -> bool:
    """Team ko turant hide karo bina delete kiye (status -> archived)."""
    try:
        with db_session() as conn:
            row = _fetchone(conn, "SELECT * FROM admin_match_teams WHERE id=%s FOR UPDATE", (team_id,))
            if not row:
                return False
            cur = _execute(
                conn,
                "UPDATE admin_match_teams SET status='archived', updated_at=NOW() WHERE id=%s",
                (team_id,),
            )
            archived = bool(cur and cur.rowcount > 0)
            if archived:
                _record_team_audit(conn, "archived", dict(row), performed_by, ip_address)
            return archived
    except Exception as e:
        logger.error(f"[admin_match_teams] archive_team failed id={team_id}: {e}")
        return False


# ─────────────────────────────────────────────────────────────────────────────
# USER — eligible / visible teams (subscription-gated)
# ─────────────────────────────────────────────────────────────────────────────

def get_visible_teams_for_user(user_id) -> dict:
    """
    Logged-in user ke User Section mein dikhne wali admin teams.

    Returns:
        {
          "has_active_subscription": bool,
          "unlocked": [ ...full team payload... ],   # subscription active + window reached
          "locked": [ {match_label, team1, team2, venue, match_date, unlocks_at}, ... ],
          "past": [ ...read-only teams from match start until 7 days after... ],
        }

    - Agar subscription active nahi hai -> "unlocked" hamesha khali; "locked"
      mein bhi kuch nahi dikhaya jata (taaki free users ko pata na chale ki
      kya published hua hai — pure premium perk).
    - Teams unlock exactly 30 minutes before the match and move to Past at
      match start. Past teams are omitted 7 days after their scheduled start.
    """
    has_sub = user_has_active_subscription(user_id)
    if not has_sub:
        return {"has_active_subscription": False, "unlocked": [], "locked": [], "past": []}

    try:
        with read_session() as conn:
            rows = conn.execute(
                """
                  SELECT *
                FROM admin_match_teams
                WHERE status = 'active'
                ORDER BY match_date ASC
                """
            ).fetchall()
        rows = [dict(r) for r in rows]
    except Exception as e:
        logger.error(f"[admin_match_teams] get_visible_teams_for_user failed: {e}")
        raise

    return {
        "has_active_subscription": True,
        **_classify_visible_teams(rows, datetime.now(timezone.utc)),
    }

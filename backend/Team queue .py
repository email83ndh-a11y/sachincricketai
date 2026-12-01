"""
team_queue.py
─────────────
Queue-based UNIQUE fantasy team generation & tracking.

Problem this solves
--------------------
"Generate Team" was calling the scorer fresh every time with no memory of
what had already been shown/saved, so the same (or near-same) XI kept
coming back. This module gives every (user, match, contest) combination a
persistent, server-side FIFO queue of up to TEAM_QUEUE_SIZE mutually-unique
teams (<=MAX_COMMON_PLAYERS players in common between any two):

    Generate Team  -> returns the CURRENT (un-saved) team, pointer unchanged.
                       Clicking Generate again without saving is idempotent
                       (same team) — that's correct, not a bug.
    Save Team      -> marks the current team USED, advances the pointer,
                       and hands back the NEXT unused team so the frontend
                       can render it immediately with no page refresh and
                       no extra "Generate" click.

Teams are never repeated: once a team is served it stays pinned at its
queue position; if the queue runs out, more teams are generated on demand
(new random seed) and de-duplicated against the ENTIRE history of teams
already shown in this session — not just the last batch — before being
appended.

Storage is in-process memory (fine for a single-uvicorn-worker dev/prod
deployment). Swap `_store` for a Redis hash keyed the same way if you ever
run multiple workers.
"""

from __future__ import annotations

import hashlib
import logging
import random
import threading
import time
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)

TEAM_QUEUE_SIZE = 40          # "Continue until at least 40 unique teams exist." — the CAP,
                               # reached gradually, never built in one blocking request.
INITIAL_BATCH_SIZE = 8        # first Generate click only needs to build this many up front
EXTEND_BATCH_SIZE = 8         # subsequent top-ups are this size, capped at TEAM_QUEUE_SIZE total
MAX_COMMON_PLAYERS = 7        # "Maximum common players between teams = 7."
MAX_EXTEND_BATCHES = 3        # how many fresh-seed batches to try when the queue runs dry
QUEUE_TTL_SECONDS = 6 * 60 * 60  # stale queues (abandoned tabs) expire after 6h

_lock = threading.RLock()
_store: dict = {}   # session_key -> queue dict


# ─────────────────────────────────────────────────────────
# Session key
# ─────────────────────────────────────────────────────────

def make_session_key(
    user_id,
    team1: str,
    team2: str,
    venue: str,
    contest_type: str,
) -> str:
    """
    Identifies ONE "Generate Team" flow (one match, one contest type, one
    user). Deliberately does NOT fold in must_include/must_exclude/venue
    casing so the same key can be reconstructed later from the smaller
    field set available on the Save Team request.
    """
    raw = "|".join([
        str(user_id or "anon"),
        (team1 or "").strip().lower(),
        (team2 or "").strip().lower(),
        (venue or "").strip().lower(),
        (contest_type or "").strip().lower(),
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


# ─────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────

def _team_player_set(team: dict) -> frozenset:
    return frozenset(team.get("players") or team.get("best_xi") or [])


def _purge_expired() -> None:
    now = time.time()
    dead = [k for k, q in _store.items() if now - q["created_at"] > QUEUE_TTL_SECONDS]
    for k in dead:
        _store.pop(k, None)


def _dedupe_and_append(existing_teams: List[dict], new_teams: List[dict]) -> List[dict]:
    """Append new_teams to existing_teams, dropping anything that shares
    more than MAX_COMMON_PLAYERS players with ANY team already stored
    (exact duplicates included, since that's the >MAX_COMMON_PLAYERS
    limit case too)."""
    seen = [_team_player_set(t) for t in existing_teams]
    out = list(existing_teams)
    for t in new_teams:
        pset = _team_player_set(t)
        if not pset:
            continue
        if any(len(pset & s) > MAX_COMMON_PLAYERS for s in seen):
            continue
        out.append(t)
        seen.append(pset)
    return out


def _renumber(teams: List[dict]) -> None:
    for i, t in enumerate(teams):
        t["queue_no"] = i + 1


def _advance_pointer(q: dict) -> None:
    """Skip over any already-used slots (defensive — normally pointer
    already sits just past the last used slot)."""
    n = len(q["teams"])
    while q["pointer"] < n and q["teams"][q["pointer"]]["queue_no"] in q["used"]:
        q["pointer"] += 1


def _extend_queue(q: dict) -> None:
    gen = q.get("generator")
    if not gen:
        return
    if len(q["teams"]) >= TEAM_QUEUE_SIZE:
        return  # already at the "at least 40 unique teams" cap
    before = len(q["teams"])
    for _ in range(MAX_EXTEND_BATCHES):
        seed = random.randint(1, 1_000_000)
        remaining = TEAM_QUEUE_SIZE - len(q["teams"])
        batch_size = min(EXTEND_BATCH_SIZE, remaining) if remaining > 0 else EXTEND_BATCH_SIZE
        try:
            more = gen(batch_size, seed)
        except Exception as e:
            logger.warning(f"team_queue: extend generation failed: {e}")
            continue
        more = [t for t in (more or []) if isinstance(t, dict) and "error" not in t and t.get("players")]
        merged = _dedupe_and_append(q["teams"], more)
        if len(merged) > len(q["teams"]):
            q["teams"] = merged
            _renumber(q["teams"])
            if len(q["teams"]) > before:
                return


# ─────────────────────────────────────────────────────────
# Public API
# ─────────────────────────────────────────────────────────

def get_or_build_queue(session_key: str, generator: Callable[[int, Optional[int]], List[dict]]) -> dict:
    """generator(num_teams, seed) -> list of team dicts, each with a
    'players' (or 'best_xi') list of 11 names. Builds the initial <=40-team
    queue the first time this session_key is seen; reuses it afterwards."""
    with _lock:
        _purge_expired()
        q = _store.get(session_key)
        if q is not None:
            q["generator"] = generator  # keep latest closure (fresh scored pool) for future extends
            return q

        teams = generator(INITIAL_BATCH_SIZE, None) or []
        teams = [t for t in teams if isinstance(t, dict) and "error" not in t and t.get("players")]
        # Belt-and-braces: enforce the >MAX_COMMON_PLAYERS rule even if the
        # underlying generator already does it.
        teams = _dedupe_and_append([], teams)
        _renumber(teams)

        q = {
            "teams": teams,
            "pointer": 0,
            "used": set(),        # queue_no's already saved
            "created_at": time.time(),
            "generator": generator,
        }
        _store[session_key] = q
        return q


def peek_current_team(session_key: str, generator: Callable[[int, Optional[int]], List[dict]]) -> dict:
    """Backs the "Generate Team" button. Returns the CURRENT un-saved team
    without advancing anything — repeated clicks before a Save are
    idempotent by design."""
    with _lock:
        q = get_or_build_queue(session_key, generator)
        _advance_pointer(q)
        if q["pointer"] >= len(q["teams"]):
            _extend_queue(q)
            _advance_pointer(q)

        if not q["teams"]:
            return {"team": None, "queue_position": 0, "total_generated": 0, "exhausted": True}

        if q["pointer"] >= len(q["teams"]):
            # Every valid, sufficiently-distinct combination under the
            # current constraints has already been used — keep the flow
            # alive by re-serving the last (lowest-ranked) team instead of
            # erroring out.
            last = q["teams"][-1]
            return {"team": last, "queue_position": len(q["teams"]), "total_generated": len(q["teams"]), "exhausted": True}

        team = q["teams"][q["pointer"]]
        return {"team": team, "queue_position": q["pointer"] + 1, "total_generated": len(q["teams"]), "exhausted": False}


def peek_upcoming(session_key: str, start_after_position: int, limit: int = 3) -> List[dict]:
    """A few teams after the current one, purely for a "recommended teams"
    preview strip — does NOT mark anything used."""
    with _lock:
        q = _store.get(session_key)
        if not q:
            return []
        return q["teams"][start_after_position: start_after_position + limit]


def mark_saved_and_advance(
    session_key: str,
    players: Optional[List[str]] = None,
) -> Optional[dict]:
    """Backs the "Save Team" button.

    1. Finds the team matching `players` (falls back to whatever is
       currently at the pointer if no exact XI match is found — e.g. the
       frontend saved a manually-tweaked lineup).
    2. Marks it used so it can never be re-served.
    3. Advances the pointer past it, extending the queue on demand.
    4. Returns the NEXT unused team, or None if this session has no queue
       yet (Save called before any Generate — nothing to advance).
    """
    with _lock:
        q = _store.get(session_key)
        if q is None or not q["teams"]:
            return None

        matched_idx = None
        if players:
            target = frozenset(players)
            for i, t in enumerate(q["teams"]):
                if _team_player_set(t) == target:
                    matched_idx = i
                    break
        if matched_idx is None and q["pointer"] < len(q["teams"]):
            matched_idx = q["pointer"]

        if matched_idx is not None:
            q["used"].add(q["teams"][matched_idx]["queue_no"])
            if matched_idx >= q["pointer"]:
                q["pointer"] = matched_idx + 1

        _advance_pointer(q)
        if q["pointer"] >= len(q["teams"]):
            _extend_queue(q)
            _advance_pointer(q)

        if q["pointer"] >= len(q["teams"]):
            return None

        nxt = q["teams"][q["pointer"]]
        return {"team": nxt, "queue_position": q["pointer"] + 1, "total_generated": len(q["teams"])}


def reset_queue(session_key: str) -> None:
    """Force a brand-new queue next time (e.g. if you add a "Regenerate
    From Scratch" button later)."""
    with _lock:
        _store.pop(session_key, None)
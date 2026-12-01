"""Persistent per-match fantasy team queue with late playing-XI refresh."""
from __future__ import annotations

import hashlib
import logging
import threading
import time
from typing import Callable, List, Optional

logger = logging.getLogger(__name__)
TEAM_QUEUE_SIZE = 60
INITIAL_BATCH_SIZE = 50
EXTEND_BATCH_SIZE = 20
MAX_COMMON_PLAYERS = 10
QUEUE_TTL_SECONDS = 6 * 60 * 60
_lock = threading.RLock()
_store: dict = {}


def make_session_key(
    user_id,
    team1: str,
    team2: str,
    venue: str,
    contest_type: str,
    context: str = "",
) -> str:
    raw = "|".join([
        str(user_id or "anon"), (team1 or "").strip().lower(),
        (team2 or "").strip().lower(), (venue or "").strip().lower(),
        (contest_type or "").strip().lower(), context or "",
    ])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _players(team: dict) -> frozenset:
    return frozenset(team.get("players") or team.get("best_xi") or [])


def _team_sig(team: dict):
    return _players(team)


def _dedupe(existing: List[dict], incoming: List[dict]) -> List[dict]:
    result = list(existing)
    seen_sigs = {_team_sig(t) for t in result if "error" not in t}
    for team in incoming:
        if not isinstance(team, dict):
            continue
        if "error" in team:
            if not result:
                result.append(team)
            continue
        sig = _team_sig(team)
        if sig and sig not in seen_sigs:
            result.append(team)
            seen_sigs.add(sig)
    return result


def _renumber(teams: List[dict]) -> None:
    for index, team in enumerate(teams):
        team["queue_no"] = index + 1


def _purge() -> None:
    now = time.time()
    for key in [key for key, value in _store.items()
                if now - value["created_at"] > QUEUE_TTL_SECONDS]:
        _store.pop(key, None)


def _extend(queue: dict) -> None:
    generator = queue.get("generator")
    if not generator or len(queue["teams"]) >= TEAM_QUEUE_SIZE:
        return
    remaining = max(1, min(EXTEND_BATCH_SIZE, TEAM_QUEUE_SIZE - len(queue["teams"])))
    try:
        more = generator(remaining, None)
    except Exception as exc:
        logger.warning("team_queue extension failed: %s", exc)
        return
    merged = _dedupe(queue["teams"], [team for team in (more or [])
                                       if isinstance(team, dict) and team.get("players")])
    if len(merged) > len(queue["teams"]):
        queue["teams"] = merged
        _renumber(queue["teams"])


def get_or_build_queue(
    session_key: str,
    generator: Callable[[int, Optional[int]], List[dict]],
    initial_batch_size: int = INITIAL_BATCH_SIZE,
) -> dict:
    with _lock:
        _purge()
        queue = _store.get(session_key)
        if queue:
            queue["generator"] = generator
            return queue
        batch_size = max(1, min(int(initial_batch_size or INITIAL_BATCH_SIZE), TEAM_QUEUE_SIZE))
        raw_generated = generator(batch_size, None) or []
        if raw_generated and isinstance(raw_generated[0], dict) and "error" in raw_generated[0]:
            return {"teams": [raw_generated[0]], "pointer": 0, "used": set(),
                    "created_at": time.time(), "generator": generator,
                    "xi_signature": None, "error": raw_generated[0]["error"]}
        teams = _dedupe([], raw_generated)
        _renumber(teams)
        queue = {"teams": teams, "pointer": 0, "used": set(),
                 "created_at": time.time(), "generator": generator,
                 "xi_signature": None}
        _store[session_key] = queue
        return queue


def refresh_for_playing_xi(session_key: str, generator: Callable, playing_players: List[str]) -> bool:
    """Rebuild the unserved queue once confirmed XI changes the eligible pool."""
    if not playing_players:
        return False
    with _lock:
        queue = _store.get(session_key)
        if not queue:
            return False
        signature = tuple(sorted(name.strip().lower() for name in playing_players if name))
        if queue.get("xi_signature") == signature:
            return False
        queue["xi_signature"] = signature
        queue["generator"] = generator
        fresh = _dedupe([], generator(TEAM_QUEUE_SIZE, None) or [])
        used = queue.get("used", set())
        used_teams = [team for team in queue["teams"] if team.get("queue_no") in used]
        queue["teams"] = used_teams + fresh
        _renumber(queue["teams"])
        queue["pointer"] = len(used_teams)
        return True


def _advance(queue: dict) -> None:
    while queue["pointer"] < len(queue["teams"]):
        if queue["teams"][queue["pointer"]].get("queue_no") not in queue["used"]:
            break
        queue["pointer"] += 1


def peek_current_team(
    session_key: str,
    generator: Callable,
    initial_batch_size: int = INITIAL_BATCH_SIZE,
) -> dict:
    with _lock:
        queue = get_or_build_queue(session_key, generator, initial_batch_size)
        if queue.get("error"):
            return {"team": queue["teams"][0] if queue["teams"] else None,
                    "error": queue["error"],
                    "queue_position": 0, "total_generated": 0, "exhausted": True}
        _advance(queue)
        if queue["pointer"] >= len(queue["teams"]):
            _extend(queue)
            _advance(queue)
        if not queue["teams"]:
            return {"team": None, "queue_position": 0, "total_generated": 0, "exhausted": True}
        index = min(queue["pointer"], len(queue["teams"]) - 1)
        return {"team": queue["teams"][index], "queue_position": index + 1,
                "total_generated": len(queue["teams"]),
                "exhausted": index != queue["pointer"]}


def peek_upcoming(session_key: str, start_after_position: int, limit: int = 3) -> List[dict]:
    with _lock:
        queue = _store.get(session_key)
        return queue["teams"][start_after_position:start_after_position + limit] if queue else []


def mark_saved_and_advance(session_key: str, players: Optional[List[str]] = None) -> Optional[dict]:
    with _lock:
        queue = _store.get(session_key)
        if not queue or not queue["teams"]:
            return None
        target = frozenset(players or [])
        index = next((i for i, team in enumerate(queue["teams"])
                      if target and _players(team) == target), queue["pointer"])
        if index < len(queue["teams"]):
            queue["used"].add(queue["teams"][index]["queue_no"])
            queue["pointer"] = max(queue["pointer"], index + 1)
        _advance(queue)
        if queue["pointer"] >= len(queue["teams"]):
            _extend(queue)
            _advance(queue)
        if queue["pointer"] >= len(queue["teams"]):
            return None
        return {"team": queue["teams"][queue["pointer"]],
                "queue_position": queue["pointer"] + 1,
                "total_generated": len(queue["teams"])}


def reset_queue(session_key: str) -> None:
    with _lock:
        _store.pop(session_key, None)

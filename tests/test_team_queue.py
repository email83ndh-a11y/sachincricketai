import backend.team_queue as team_queue


def _team(players, captain="Captain", vice_captain="Vice"):
    return {
        "players": players,
        "captain": captain,
        "vice_captain": vice_captain,
    }


def setup_function():
    team_queue._store.clear()


def teardown_function():
    team_queue._store.clear()


def test_queue_deduplicates_same_xi_even_with_different_captains():
    xi = [f"Player {number}" for number in range(11)]
    generated = [
        _team(xi, "Captain A", "Vice A"),
        _team(list(reversed(xi)), "Captain B", "Vice B"),
        _team([f"Other {number}" for number in range(11)]),
    ]

    queue = team_queue.get_or_build_queue("session", lambda _n, _seed: generated)

    assert len(queue["teams"]) == 2
    assert queue["teams"][0]["captain"] == "Captain A"


def test_session_key_includes_generation_context():
    base = ("user", "Team 1", "Team 2", "Venue", "GRAND_LEAGUE")

    assert team_queue.make_session_key(*base, context="T20") != \
        team_queue.make_session_key(*base, context="ODI")


def test_saving_queue_team_advances_to_next_distinct_xi():
    first = _team([f"First {number}" for number in range(11)])
    second = _team([f"Second {number}" for number in range(11)])
    generator = lambda _count, _seed: [first, second]
    current = team_queue.peek_current_team("session", generator)

    next_team = team_queue.mark_saved_and_advance("session", current["team"]["players"])
    repeated = team_queue.peek_current_team("session", generator)

    assert next_team["team"]["players"] == second["players"]
    assert repeated["team"]["players"] == second["players"]


def test_expired_queue_is_rebuilt(monkeypatch):
    now = [1000]
    monkeypatch.setattr(team_queue.time, "time", lambda: now[0])
    generations = []

    def generate(_count, _seed):
        generations.append(len(generations) + 1)
        return [_team([f"Player {generations[-1]}-{i}" for i in range(11)])]

    first = team_queue.peek_current_team("session", generate)
    now[0] += team_queue.QUEUE_TTL_SECONDS + 1
    refreshed = team_queue.peek_current_team("session", generate)

    assert first["team"]["players"] != refreshed["team"]["players"]
    assert len(generations) == 2

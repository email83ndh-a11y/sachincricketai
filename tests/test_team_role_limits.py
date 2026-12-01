import backend.fantasy_team as fantasy_team
from backend.fantasy_team import PLATFORM_RULES, _confirmed_xi_filter, _greedy_select, _style_for_team, _valid_generated_xi


def test_captain_and_vice_captain_multipliers():
    for platform in ("DREAM11", "MYTEAM11"):
        rules = PLATFORM_RULES[platform]
        assert rules["captain_multiplier"] == 2.0
        assert rules["vc_multiplier"] == 1.5


def test_generated_xi_uses_combined_role_limits():
    players = []
    roles = []
    role_order = ["WK", "BAT", "AR", "BOWL"]
    for role in role_order:
        for index in range(8):
            name = f"{role}{index}"
            roles.append((name, role))
            players.append({
                "player": name,
                "team": "team1" if len(players) % 2 == 0 else "team2",
                "adjusted_pts": 100 - len(players),
            })

    role_map = dict(roles)
    credits = {player["player"]: 8.0 for player in players}
    selected = _greedy_select(
        players,
        role_map,
        credits,
        platform="DREAM11",
        budget=100.0,
        ignore_live_status=True,
    )

    assert len(selected) == 11
    counts = {role: sum(role_map[p["player"]] == role for p in selected) for role in role_order}
    assert 1 <= counts["WK"] <= 2
    assert 1 <= counts["BAT"] <= 5
    assert 1 <= counts["AR"] <= 5
    assert 3 <= counts["BOWL"] <= 5


def test_team_batch_styles_are_controlled():
    assert _style_for_team(0)["style"] == "SAFE"
    assert _style_for_team(4)["style"] == "SAFE"
    assert _style_for_team(5)["style"] == "BALANCED"
    assert _style_for_team(9)["style"] == "BALANCED"
    assert _style_for_team(10)["style"] == "PITCH_BASED"
    assert _style_for_team(14)["style"] == "PITCH_BASED"
    assert _style_for_team(15)["style"] == "OPPOSITION_MATCHUP"
    assert _style_for_team(19)["style"] == "OPPOSITION_MATCHUP"
    assert _style_for_team(20)["style"] == "HIGH_UPSIDE"
    assert _style_for_team(24)["style"] == "HIGH_UPSIDE"
    assert _style_for_team(25)["style"] == "DIFFERENTIAL"
    assert _style_for_team(29)["style"] == "DIFFERENTIAL"


def test_first_generated_team_uses_highest_projected_top_11(monkeypatch):
    role_sequence = ["WK", "BAT", "BAT", "BAT", "AR", "AR", "BOWL", "BOWL", "BOWL", "BOWL", "BOWL"]
    role_sequence += ["BAT", "BAT", "AR", "BOWL", "WK"]
    names = [f"Player {index}" for index in range(len(role_sequence))]
    roles = dict(zip(names, role_sequence))
    credits = {name: 8.0 for name in names}
    scores = [
        {
            "player": name,
            "team": "team1" if index % 2 == 0 else "team2",
            "predicted_pts": float(100 - index),
            "adjusted_pts": float(100 - index),
            "confidence": "high",
            "is_playing": True,
            "is_injured": False,
            "matchup_bonus": 0.0,
        }
        for index, name in enumerate(names)
    ]

    monkeypatch.setattr(fantasy_team, "preload_roles", lambda players: None)
    monkeypatch.setattr(fantasy_team, "_confirmed_xi_filter", lambda *args: (args[0], args[1], None, None))
    monkeypatch.setattr(fantasy_team, "_score_players_for_match", lambda *args, **kwargs: scores)
    monkeypatch.setattr(fantasy_team, "_get_venue_and_form_bonus_safe", lambda players, venue: {})

    generated = fantasy_team.generate_unique_teams(
        team1_name="A",
        team1_players=names[::2],
        team2_name="B",
        team2_players=names[1::2],
        venue="Test Ground",
        player_roles=roles,
        player_credits=credits,
        num_teams=1,
        fast_mode=True,
        seed=7,
    )

    assert generated[0]["is_top_11"] is True
    assert generated[0]["selection_basis"] == "Highest projected Top 11"
    assert set(generated[0]["players"]) == set(names[:11])


def test_final_xi_validator_rejects_duplicates_and_bad_roles():
    rules = PLATFORM_RULES["DREAM11"]
    players = []
    roles = {}
    credits = {}
    for role, count in (("WK", 1), ("BAT", 3), ("AR", 2), ("BOWL", 5)):
        for index in range(count):
            name = f"{role}-{index}"
            players.append({"player": name, "team": "team1" if len(players) < 6 else "team2", "is_playing": True})
            roles[name] = role
            credits[name] = 8.0

    assert _valid_generated_xi(players, roles, credits, rules, 100.0)
    assert not _valid_generated_xi(players[:-1] + [players[0]], roles, credits, rules, 100.0)


def test_confirmed_xi_filter_removes_bench_players(monkeypatch):
    import backend.database as database_module

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params):
            class Result:
                def fetchall(self):
                    return [{"player_name": "Playing A", "team": "A"}]

                def fetchone(self):
                    return None

            return Result()

    monkeypatch.setattr(database_module, "read_session", lambda: FakeSession())
    team1, team2, resolved, error = _confirmed_xi_filter(
        ["Playing A", "Bench A"], ["Team B Player"], "match-1", "A", "B"
    )

    assert team1 == ["Playing A"]
    assert team2 == []
    assert resolved == "match-1"
    assert error is None
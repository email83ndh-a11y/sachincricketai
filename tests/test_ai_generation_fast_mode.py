import types

from starlette.requests import Request

from backend import api


def test_standard_multiple_team_generation_uses_fast_mode(monkeypatch):
    captured = {}

    def fake_get_team_composition(team_name):
        players = [
            {"name": f"P{i}", "avg_fantasy_pts": 40 + i, "dream11_credit": 8.5}
            for i in range(1, 31)
        ]
        return {
            "by_role": {
                "WK": players[:8],
                "BAT": players[8:18],
                "AR": players[18:24],
                "BOWL": players[24:31],
            }
        }

    def fake_generate_multiple_teams(**kwargs):
        captured["fast_mode"] = kwargs.get("fast_mode")
        return [{"team_no": 1, "players": ["P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9", "P10", "P11"], "captain": "P1", "vice_captain": "P2"}]

    monkeypatch.setattr(api, "get_team_composition", fake_get_team_composition)
    monkeypatch.setattr(api, "generate_multiple_teams", fake_generate_multiple_teams)
    monkeypatch.setattr(api, "HAS_FANTASY", True)
    monkeypatch.setattr(api, "HAS_TEAM_QUEUE", False)
    monkeypatch.setattr(api, "HAS_PITCH", False)
    monkeypatch.setattr(api, "HAS_SUBSCRIPTION", False)

    req = api.FantasyMultiTeamRequest(
        team1="India",
        team2="Australia",
        venue="Wankhede Stadium",
        match_type="T20",
        contest_type="grand_league",
        num_teams=3,
        fresh_batch=False,
    )

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/fantasy/team/multiple",
        "headers": [],
        "client": ("127.0.0.1", 12345),
    }
    request = Request(scope)

    response = api.build_multiple_teams(request, req, {"id": 1, "role": "admin"})

    assert response["data"]["teams"][0]["team_no"] == 1
    assert captured["fast_mode"] is True


def test_multiple_team_generation_allows_valid_11v11_squads_under_30_unique_players(monkeypatch):
    def fake_get_team_composition(team_name):
        players = [
            {"name": f"{team_name[0]}{idx}", "avg_fantasy_pts": 35 + idx, "dream11_credit": 8.5}
            for idx in range(1, 12)
        ]
        return {"by_role": {"WK": players[:2], "BAT": players[2:7], "AR": players[7:9], "BOWL": players[9:11]}}

    def fake_generate_multiple_teams(**kwargs):
        return [{
            "team_no": 1,
            "players": ["I1", "I2", "I3", "I4", "I5", "I6", "I7", "I8", "I9", "I10", "I11"],
            "captain": "I1",
            "vice_captain": "I2",
        }]

    monkeypatch.setattr(api, "get_team_composition", fake_get_team_composition)
    monkeypatch.setattr(api, "generate_multiple_teams", fake_generate_multiple_teams)
    monkeypatch.setattr(api, "HAS_FANTASY", True)
    monkeypatch.setattr(api, "HAS_TEAM_QUEUE", False)
    monkeypatch.setattr(api, "HAS_PITCH", False)
    monkeypatch.setattr(api, "HAS_SUBSCRIPTION", False)

    req = api.FantasyMultiTeamRequest(
        team1="India",
        team2="Australia",
        venue="Wankhede Stadium",
        match_type="T20",
        contest_type="grand_league",
        num_teams=2,
        fresh_batch=False,
    )

    request = Request({"type": "http", "method": "POST", "path": "/fantasy/team/multiple", "headers": [], "client": ("127.0.0.1", 12345)})

    response = api.build_multiple_teams(request, req, {"id": 1, "role": "admin"})

    assert response["status"] == "ok"
    assert response["data"]["count"] == 1


def test_top_projected_team_is_first_in_generated_team_list(monkeypatch):
    def fake_confirmed_xi_filter(team1_players, team2_players, match_id, team1_name, team2_name):
        return list(team1_players), list(team2_players), None, None

    def fake_score_players_for_match(*args, **kwargs):
        players = []
        for idx in range(1, 21):
            name = f"P{idx}"
            players.append({
                "player": name,
                "team": "team1" if idx <= 10 else "team2",
                "predicted_pts": 30 + idx,
                "confidence": "high",
                "is_playing": True,
                "is_injured": False,
            })
        return players

    call_count = {"n": 0}

    def fake_build_variant_team(pool, player_roles, player_credits, rules, budget, must_include, must_exclude, variant_scores, platform):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return [
                {"player": "P1", "team": "team1", "predicted_pts": 90, "adjusted_pts": 90, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P2", "team": "team1", "predicted_pts": 88, "adjusted_pts": 88, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P3", "team": "team1", "predicted_pts": 86, "adjusted_pts": 86, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P4", "team": "team1", "predicted_pts": 84, "adjusted_pts": 84, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P5", "team": "team1", "predicted_pts": 82, "adjusted_pts": 82, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P6", "team": "team1", "predicted_pts": 80, "adjusted_pts": 80, "confidence": "high", "is_playing": True, "is_injured": False},
                {"player": "P7", "team": "team2", "predicted_pts": 78, "adjusted_pts": 78, "confidence": "medium", "is_playing": True, "is_injured": False},
                {"player": "P8", "team": "team2", "predicted_pts": 76, "adjusted_pts": 76, "confidence": "medium", "is_playing": True, "is_injured": False},
                {"player": "P9", "team": "team2", "predicted_pts": 74, "adjusted_pts": 74, "confidence": "medium", "is_playing": True, "is_injured": False},
                {"player": "P10", "team": "team2", "predicted_pts": 72, "adjusted_pts": 72, "confidence": "medium", "is_playing": True, "is_injured": False},
                {"player": "P11", "team": "team2", "predicted_pts": 70, "adjusted_pts": 70, "confidence": "medium", "is_playing": True, "is_injured": False},
            ]
        return [
            {"player": "P11", "team": "team2", "predicted_pts": 100, "adjusted_pts": 100, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P12", "team": "team2", "predicted_pts": 99, "adjusted_pts": 99, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P13", "team": "team2", "predicted_pts": 98, "adjusted_pts": 98, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P14", "team": "team2", "predicted_pts": 97, "adjusted_pts": 97, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P15", "team": "team2", "predicted_pts": 96, "adjusted_pts": 96, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P16", "team": "team2", "predicted_pts": 95, "adjusted_pts": 95, "confidence": "high", "is_playing": True, "is_injured": False},
            {"player": "P17", "team": "team2", "predicted_pts": 94, "adjusted_pts": 94, "confidence": "medium", "is_playing": True, "is_injured": False},
            {"player": "P18", "team": "team2", "predicted_pts": 93, "adjusted_pts": 93, "confidence": "medium", "is_playing": True, "is_injured": False},
            {"player": "P19", "team": "team2", "predicted_pts": 92, "adjusted_pts": 92, "confidence": "medium", "is_playing": True, "is_injured": False},
            {"player": "P20", "team": "team2", "predicted_pts": 91, "adjusted_pts": 91, "confidence": "medium", "is_playing": True, "is_injured": False},
            {"player": "P10", "team": "team2", "predicted_pts": 90, "adjusted_pts": 90, "confidence": "medium", "is_playing": True, "is_injured": False},
        ]

    def fake_valid_generated_xi(xi, player_roles, player_credits, rules, budget, must_include=None, must_exclude=None):
        return len(xi) == 11 and len({p["player"] for p in xi}) == 11

    monkeypatch.setattr("backend.fantasy_team._confirmed_xi_filter", fake_confirmed_xi_filter)
    monkeypatch.setattr("backend.fantasy_team._score_players_for_match", fake_score_players_for_match)
    monkeypatch.setattr("backend.fantasy_team._build_variant_team", fake_build_variant_team)
    monkeypatch.setattr("backend.fantasy_team._valid_generated_xi", fake_valid_generated_xi)
    monkeypatch.setattr("backend.fantasy_team._get_venue_and_form_bonus_safe", lambda *args, **kwargs: {})
    monkeypatch.setattr("backend.fantasy_team.estimate_ownership", lambda *args, **kwargs: 25)
    monkeypatch.setattr("backend.fantasy_team.compute_risk_score", lambda *args, **kwargs: 20)
    monkeypatch.setattr("backend.fantasy_team._pick_captain_vc", lambda xi_sorted, team_index, style='BALANCED': (xi_sorted[0]["player"], xi_sorted[1]["player"]))
    monkeypatch.setattr("backend.fantasy_team._team_confidence", lambda xi_sorted, bal_score: 85)

    result = __import__("backend.fantasy_team", fromlist=["generate_unique_teams"]).generate_unique_teams(
        "India",
        [f"P{i}" for i in range(1, 11)],
        "Australia",
        [f"P{i}" for i in range(11, 21)],
        "Wankhede",
        num_teams=2,
        platform="DREAM11",
        contest_type="GRAND_LEAGUE",
        fast_mode=True,
    )

    assert len(result) == 2
    assert result[0]["projected_points"] >= result[1]["projected_points"]
    assert result[0]["players"][0] == "P11"


def test_generator_keeps_explicit_roles_when_fallback_auto_detect_would_overwrite(monkeypatch):
    team1 = [f"A{i}" for i in range(1, 12)]
    team2 = [f"B{i}" for i in range(1, 12)]

    player_roles = {}
    player_credits = {}
    for i, name in enumerate(team1, 1):
        player_roles[name] = "WK" if i <= 2 else "BAT" if i <= 7 else "AR" if i <= 9 else "BOWL"
        player_credits[name] = 8.5
    for i, name in enumerate(team2, 1):
        player_roles[name] = "WK" if i <= 2 else "BAT" if i <= 7 else "AR" if i <= 9 else "BOWL"
        player_credits[name] = 8.5

    monkeypatch.setattr("backend.fantasy_team._confirmed_xi_filter", lambda *args, **kwargs: (list(team1), list(team2), None, None))
    monkeypatch.setattr("backend.fantasy_team._score_players_for_match", lambda *args, **kwargs: [
        {"player": name, "team": "team1" if name.startswith("A") else "team2", "predicted_pts": 50 + idx, "adjusted_pts": 50 + idx, "is_playing": True, "is_injured": False, "confidence": "high"}
        for idx, name in enumerate(team1 + team2)
    ])
    monkeypatch.setattr("backend.fantasy_team._get_venue_and_form_bonus_safe", lambda *args, **kwargs: {})
    monkeypatch.setattr("backend.fantasy_team.estimate_ownership", lambda *args, **kwargs: 25)
    monkeypatch.setattr("backend.fantasy_team.compute_risk_score", lambda *args, **kwargs: 20)
    monkeypatch.setattr("backend.fantasy_team._pick_captain_vc", lambda xi_sorted, team_index, style='BALANCED': (xi_sorted[0]["player"], xi_sorted[1]["player"]))
    monkeypatch.setattr("backend.fantasy_team._team_confidence", lambda xi_sorted, bal_score: 85)

    result = __import__("backend.fantasy_team", fromlist=["generate_unique_teams"]).generate_unique_teams(
        "India",
        team1,
        "Australia",
        team2,
        "Wankhede",
        player_roles=player_roles,
        player_credits=player_credits,
        num_teams=3,
        platform="DREAM11",
        contest_type="GRAND_LEAGUE",
        fast_mode=True,
    )

    assert len(result) >= 2


def test_generator_returns_best_effort_xi_when_manual_squad_has_no_role_balance(monkeypatch):
    team1 = [f"A{i}" for i in range(1, 12)]
    team2 = [f"B{i}" for i in range(1, 12)]

    player_roles = {name: "BAT" for name in team1 + team2}
    player_credits = {name: 8.5 for name in team1 + team2}

    monkeypatch.setattr("backend.fantasy_team._confirmed_xi_filter", lambda *args, **kwargs: (list(team1), list(team2), None, None))
    monkeypatch.setattr("backend.fantasy_team._score_players_for_match", lambda *args, **kwargs: [
        {"player": name, "team": "team1" if name.startswith("A") else "team2", "predicted_pts": 50 + idx, "adjusted_pts": 50 + idx, "is_playing": True, "is_injured": False, "confidence": "high"}
        for idx, name in enumerate(team1 + team2)
    ])
    monkeypatch.setattr("backend.fantasy_team._get_venue_and_form_bonus_safe", lambda *args, **kwargs: {})
    monkeypatch.setattr("backend.fantasy_team.estimate_ownership", lambda *args, **kwargs: 25)
    monkeypatch.setattr("backend.fantasy_team.compute_risk_score", lambda *args, **kwargs: 20)
    monkeypatch.setattr("backend.fantasy_team._pick_captain_vc", lambda xi_sorted, team_index, style='BALANCED': (xi_sorted[0]["player"], xi_sorted[1]["player"]))
    monkeypatch.setattr("backend.fantasy_team._team_confidence", lambda xi_sorted, bal_score: 85)

    result = __import__("backend.fantasy_team", fromlist=["generate_unique_teams"]).generate_unique_teams(
        "India",
        team1,
        "Australia",
        team2,
        "Wankhede",
        player_roles=player_roles,
        player_credits=player_credits,
        num_teams=3,
        platform="DREAM11",
        contest_type="GRAND_LEAGUE",
        fast_mode=True,
    )

    assert result
    assert len(result[0]["players"]) == 11

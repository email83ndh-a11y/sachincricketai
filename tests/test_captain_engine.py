from backend.captain_engine import (
    pick_captain,
    pick_vice_captain,
    choose_captain_vc,
    score_captain_candidate,
)


def _player(name, expected_points, ceiling, consistency, opportunity, matchup, pitch, role="BAT"):
    return {
        "name": name,
        "role": role,
        "expected_points": expected_points,
        "ceiling": ceiling,
        "consistency": consistency,
        "opportunity": opportunity,
        "matchup": matchup,
        "pitch": pitch,
    }


def test_safe_captain_and_vc_strategy():
    players = [
        _player("A", 98, 118, 0.86, 0.9, 0.8, 0.8, "BAT"),
        _player("B", 92, 110, 0.84, 0.88, 0.81, 0.78, "BAT"),
        _player("C", 88, 125, 0.60, 0.7, 0.7, 0.9, "BOWL"),
        _player("D", 84, 100, 0.75, 0.82, 0.7, 0.7, "AR"),
    ]

    cap = pick_captain(players, style="safe")
    vc = pick_vice_captain(players, captain=cap, style="safe")

    assert cap["strategy"] == "safe_c"
    assert vc["strategy"] == "safe_vc"
    assert cap["name"] == "A"
    assert vc["name"] == "B"


def test_high_upside_captain_and_balanced_vc_strategy():
    players = [
        _player("X", 90, 160, 0.62, 0.68, 0.75, 0.92, "BAT"),
        _player("Y", 88, 140, 0.80, 0.82, 0.76, 0.82, "AR"),
        _player("Z", 84, 130, 0.79, 0.84, 0.80, 0.75, "BOWL"),
        _player("P", 82, 110, 0.85, 0.90, 0.70, 0.72, "WK"),
    ]

    plan = choose_captain_vc(players, style="high_upside")
    assert plan["captain"]["strategy"] == "high_upside_c"
    assert plan["vice_captain"]["strategy"] == "balanced_vc"
    assert "score_breakdown" in plan["captain"]
    assert "score_breakdown" in plan["vice_captain"]


def test_score_captain_candidate_weights_all_factors():
    player = _player("M", 93, 135, 0.88, 0.9, 0.82, 0.81, "BAT")
    score = score_captain_candidate(player, style="safe")
    assert score["total"] > 80
    assert set(score["breakdown"]).issuperset({
        "expected_points",
        "ceiling",
        "consistency",
        "opportunity",
        "matchup",
        "pitch",
    })

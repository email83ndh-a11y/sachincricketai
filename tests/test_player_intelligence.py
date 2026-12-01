from backend.player_intelligence_engine import PlayerIntelligenceEngine


def test_player_intelligence_report_is_complete_for_realistic_match():
    engine = PlayerIntelligenceEngine(use_cache=False)
    report = engine.analyze_player(
        player_name="Virat Kohli",
        team="India",
        opponent_team="Pakistan",
        venue="Wankhede Stadium",
        city="Mumbai",
        match_type="T20",
        role="BAT",
    )

    assert report.player_name == "Virat Kohli"
    assert report.role in {"BAT", "WK", "AR", "BOWL"}
    assert report.final_score > 0
    assert report.expected_opportunity_pct >= 0
    assert report.confidence
    assert report.summary
    assert report.narrative


def test_rank_players_sorts_by_final_score_descending():
    engine = PlayerIntelligenceEngine(use_cache=False)
    ranked = engine.rank_players(
        team="India",
        opponent_team="Pakistan",
        venue="Wankhede Stadium",
        city="Mumbai",
        match_type="T20",
        players=["Virat Kohli", "Hardik Pandya", "Jasprit Bumrah"],
    )

    assert ranked
    assert ranked[0].final_score >= ranked[-1].final_score
    assert all(r.final_score >= 0 for r in ranked)

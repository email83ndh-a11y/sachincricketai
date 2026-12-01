from backend import player_intelligence_engine as pie
from backend.player_intelligence_engine import PlayerIntelligenceEngine


def test_recent_form_prioritizes_recency_over_career_average(monkeypatch):
    def fake_recent(player_name, last_n=10):
        datasets = {
            5: {"average": 72.0, "strike_rate": 165.0, "matches_found": 5, "recent_context": [
                {"runs": 78, "balls": 44},
                {"runs": 62, "balls": 32},
                {"runs": 41, "balls": 28},
                {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11},
            ]},
            10: {"average": 48.0, "strike_rate": 140.0, "matches_found": 10, "recent_context": [
                {"runs": 78, "balls": 44},
                {"runs": 62, "balls": 32},
                {"runs": 41, "balls": 28},
                {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11},
                {"runs": 38, "balls": 22},
                {"runs": 36, "balls": 28},
                {"runs": 20, "balls": 16},
                {"runs": 18, "balls": 20},
                {"runs": 14, "balls": 11},
            ]},
            15: {"average": 40.0, "strike_rate": 132.0, "matches_found": 15, "recent_context": [
                {"runs": 78, "balls": 44}, {"runs": 62, "balls": 32}, {"runs": 41, "balls": 28}, {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11}, {"runs": 38, "balls": 22}, {"runs": 36, "balls": 28}, {"runs": 20, "balls": 16},
                {"runs": 18, "balls": 20}, {"runs": 14, "balls": 11}, {"runs": 33, "balls": 25}, {"runs": 31, "balls": 26},
                {"runs": 16, "balls": 17}, {"runs": 11, "balls": 12}, {"runs": 7, "balls": 9},
            ]},
        }
        return datasets[last_n]

    monkeypatch.setattr(pie, "batting_recent_form", fake_recent)
    monkeypatch.setattr(pie, "batting_career", lambda player: {"average": 28.0, "strike_rate": 120.0, "innings": 150})
    monkeypatch.setattr(pie, "batting_by_season", lambda player: [{"season": "2024", "average": 32.0, "innings": 16}, {"season": "2025", "average": 38.0, "innings": 18}])

    engine = PlayerIntelligenceEngine(use_cache=False)
    score, insight = engine._stage_recent_form("Test Player", "BAT")

    assert score > 70.0
    assert "Last 5" in insight or "5 matches" in insight
    assert "10" in insight or "15" in insight


def test_recent_form_dominates_older_season_and_career_records():
    engine = PlayerIntelligenceEngine(use_cache=False)

    def fake_recent(player_name, last_n=10):
        data = {
            5: {"average": 68.0, "strike_rate": 168.0, "recent_context": [
                {"runs": 78, "balls": 44},
                {"runs": 62, "balls": 32},
                {"runs": 41, "balls": 28},
                {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11},
            ]},
            10: {"average": 58.0, "strike_rate": 150.0, "recent_context": [
                {"runs": 78, "balls": 44},
                {"runs": 62, "balls": 32},
                {"runs": 41, "balls": 28},
                {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11},
                {"runs": 38, "balls": 22},
                {"runs": 36, "balls": 28},
                {"runs": 20, "balls": 16},
                {"runs": 18, "balls": 20},
                {"runs": 14, "balls": 11},
            ]},
            15: {"average": 52.0, "strike_rate": 140.0, "recent_context": [
                {"runs": 78, "balls": 44}, {"runs": 62, "balls": 32}, {"runs": 41, "balls": 28}, {"runs": 25, "balls": 22},
                {"runs": 10, "balls": 11}, {"runs": 38, "balls": 22}, {"runs": 36, "balls": 28}, {"runs": 20, "balls": 16},
                {"runs": 18, "balls": 20}, {"runs": 14, "balls": 11}, {"runs": 33, "balls": 25}, {"runs": 31, "balls": 26},
                {"runs": 16, "balls": 17}, {"runs": 11, "balls": 12}, {"runs": 7, "balls": 9},
            ]},
        }
        return data[last_n]

    engine.stats_ok = True
    from backend import player_intelligence_engine as pie
    monkeypatch = __import__("pytest").MonkeyPatch()
    monkeypatch.setattr(pie, "batting_recent_form", fake_recent)
    monkeypatch.setattr(pie, "batting_by_season", lambda player: [{"season": "2022", "average": 28.0, "strike_rate": 120.0, "innings": 20}, {"season": "2023", "average": 32.0, "strike_rate": 128.0, "innings": 22}])
    monkeypatch.setattr(pie, "batting_career", lambda player: {"average": 30.0, "strike_rate": 125.0, "innings": 200})

    score, insight = engine._stage_recent_form("Test Player", "BAT")

    assert score > 70.0
    assert "Last 5" in insight or "Last 10" in insight
    monkeypatch.undo()


def test_format_specific_analysis_uses_match_type_filter(monkeypatch):
    engine = PlayerIntelligenceEngine(use_cache=False)
    seen = {}

    def fake_batting_recent_form(player_name, last_n=10, match_type=None):
        seen["recent"] = match_type
        return {"recent_context": [{"runs": 50, "balls": 30}, {"runs": 40, "balls": 25}]}

    def fake_batting_by_season(player_name, match_type=None):
        seen["season"] = match_type
        return [{"season": "2024", "average": 35.0, "strike_rate": 130.0, "innings": 8}]

    def fake_batting_career(player_name, match_type=None):
        seen["career"] = match_type
        return {"average": 35.0, "strike_rate": 130.0, "innings": 80}

    monkeypatch.setattr(pie, "batting_recent_form", fake_batting_recent_form)
    monkeypatch.setattr(pie, "batting_by_season", fake_batting_by_season)
    monkeypatch.setattr(pie, "batting_career", fake_batting_career)
    engine.stats_ok = True

    score, _ = engine._stage_recent_form("Test Player", "BAT", match_type="T20")

    assert score > 0.0
    assert seen["recent"] == "T20"
    assert seen["season"] == "T20"
    assert seen["career"] == "T20"


def test_batting_position_engine_detects_opening_probability():
    engine = PlayerIntelligenceEngine(use_cache=False)
    result = engine.infer_batting_position_probability([1, 1, 1, 2, 1, 1, 3, 1, 1, 4])

    assert result["primary_role"] == "opening"
    assert result["opening"] > 60.0
    assert "opening" in result["summary"].lower()


def test_bowling_phase_analysis_values_phase_controls_and_opposition_matchup():
    engine = PlayerIntelligenceEngine(use_cache=False)
    phase_data = {
        "powerplay": {"wickets": 3, "economy": 7.5, "dot_pct": 42.0, "boundary_pct": 18.0},
        "middle": {"wickets": 7, "economy": 6.8, "dot_pct": 48.0, "boundary_pct": 12.0},
        "death": {"wickets": 5, "economy": 9.2, "dot_pct": 31.0, "boundary_pct": 26.0},
    }
    result = engine.infer_bowling_phase_profile(phase_data, opposition_structure={"top_order": 60, "death": 30})

    assert "powerplay" in result["best_phase"] or "middle" in result["best_phase"]
    assert "powerplay" in result["summary"].lower() or "middle" in result["summary"].lower()
    assert result["phase_scores"]["middle"]["dot_pct"] >= 40.0
    assert result["phase_scores"]["middle"]["boundary_pct"] <= 20.0


def test_weather_analysis_includes_real_conditions_and_dew_probability():
    from backend.ai_features import feature_weather_analysis

    weather = feature_weather_analysis("Wankhede Stadium", city="Mumbai")
    live = weather.get("live", {})

    assert "temperature_c" in live
    assert "humidity_pct" in live
    assert "wind_kph" in live
    assert "rain_probability" in live
    assert "dew_probability" in live
    assert "cloud_cover_pct" in live
    assert 0 <= live["dew_probability"] <= 100


def test_toss_decision_updates_weather_and_dew_after_pre_match_prediction():
    engine = PlayerIntelligenceEngine(use_cache=False)

    baseline = engine.analyze_player(
        player_name="Virat Kohli",
        team="India",
        opponent_team="Pakistan",
        venue="Wankhede Stadium",
        city="Mumbai",
        match_type="T20",
        role="BAT",
    )
    field_first = engine.analyze_player(
        player_name="Virat Kohli",
        team="India",
        opponent_team="Pakistan",
        venue="Wankhede Stadium",
        city="Mumbai",
        match_type="T20",
        role="BAT",
        toss_winner="India",
        toss_decision="field",
    )

    assert field_first.weather_suitability_mult != baseline.weather_suitability_mult
    assert field_first.toss_context_mult != 1.0
    assert field_first.final_score != baseline.final_score


def test_player_score_uses_simple_weighted_formula():
    engine = PlayerIntelligenceEngine(use_cache=False)

    scores = {
        "recent_form": 80.0,
        "venue_form": 70.0,
        "opposition_form": 60.0,
        "pitch_suitability": 90.0,
        "expected_batting_opportunity": 75.0,
        "expected_bowling_opportunity": 65.0,
        "consistency": 85.0,
        "matchup": 55.0,
        "historical_performance": 50.0,
        "team_probability": 70.0,
    }

    final = engine._stage_final_score(scores, pitch_mult=1.0, weather_mult=1.0, toss_mult=1.0)
    expected = (
        80.0 * 0.25
        + 70.0 * 0.15
        + 60.0 * 0.10
        + 90.0 * 0.10
        + 75.0 * 0.10
        + 65.0 * 0.10
        + 85.0 * 0.05
        + 55.0 * 0.05
        + 50.0 * 0.05
        + 70.0 * 0.05
    )

    assert abs(final - expected) < 1e-9

import backend.database as database_module
from backend import prediction_engine


def test_fetch_real_roster_uses_existing_columns(monkeypatch):
    class FakeRow(dict):
        pass

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return [FakeRow(r) for r in self._rows]

    class FakeConn:
        def execute(self, sql, params=()):
            if "matches_played" in sql:
                raise RuntimeError('column "matches_played" does not exist')
            if "FROM players" in sql and "ORDER BY" in sql:
                return FakeResult([
                    {"name": "Rohit Sharma", "role": "BAT", "dream11_credit": 9.0},
                    {"name": "Hardik Pandya", "role": "AR", "dream11_credit": 8.5},
                ])
            return FakeResult([])

    class FakeSession:
        def __enter__(self):
            return FakeConn()

        def __exit__(self, exc_type, exc, tb):
            return False

    monkeypatch.setattr(database_module, "read_session", lambda: FakeSession())
    monkeypatch.setattr(prediction_engine, "_DB_AVAILABLE", True)

    roster = prediction_engine._fetch_real_roster("Mumbai Indians")

    assert roster[0]["player_name"] == "Rohit Sharma"
    assert roster[0]["team"] == "Mumbai Indians"


def test_weighted_prediction_exposes_requested_components():
    conditions = prediction_engine.MatchConditions(pitch_type="BATTING")
    score = prediction_engine.hybrid_score(
        player_name="Test Player",
        role="AR",
        bat={
            "career_avg": 35.0,
            "career_sr": 140.0,
            "recent_scores": [55, 42, 18, 61, 33],
            "venue_avg": 38.0,
            "fielding_points": 4.0,
        },
        bowl={
            "career_wickets_per_match": 1.2,
            "career_economy": 7.2,
            "recent_wickets": [1, 2, 0, 1, 2],
        },
        conditions=conditions,
        pitch_weights={"AR": 1.1},
        playing_xi_certainty=1.0,
        tier=prediction_engine.TIER_BASIC,
    )

    expected = {
        "recent_form",
        "role",
        "pitch",
        "opposition",
        "venue",
        "playing_xi_certainty",
        "expected_opportunity",
    }
    assert set(score.weighted_components) == expected
    assert score.playing_xi_certainty == 1.0
    assert all(0.0 <= value <= 1.0 for value in score.weighted_components.values())
    assert score.final_score > 0


def test_captain_suggestions_prioritize_confident_multi_factor_pick():
    low_confidence = prediction_engine.PlayerScore(
        player_name="Raw Score Leader", role="BAT", team="A", credits=9.0,
        final_score=120.0, confidence_pct=42.0,
        weighted_components={"recent_form": 0.2, "opposition": 0.3, "pitch": 0.4, "venue": 0.3,
                             "playing_xi_certainty": 0.4, "expected_opportunity": 0.4},
    )
    reliable = prediction_engine.PlayerScore(
        player_name="Reliable Leader", role="AR", team="B", credits=9.0,
        final_score=105.0, confidence_pct=88.0,
        weighted_components={"recent_form": 0.9, "opposition": 0.85, "pitch": 0.9, "venue": 0.8,
                             "playing_xi_certainty": 1.0, "expected_opportunity": 0.95},
    )

    captains, vice_captains = prediction_engine.captain_suggestions(
        [low_confidence, reliable], tier=prediction_engine.TIER_BASIC
    )

    assert captains[0]["player"] == "Reliable Leader"
    assert vice_captains[0]["player"] == "Raw Score Leader"
    assert captains[0]["player"] != vice_captains[0]["player"]


def test_monte_carlo_player_distribution_returns_percentile_outputs(monkeypatch):
    import backend.match_simulator as match_simulator

    monkeypatch.setattr(
        match_simulator,
        "batting_recent_form",
        lambda *args, **kwargs: {"scores": [18, 26, 42, 31, 48, 12, 55], "average": 33.1, "strike_rate": 138.0},
    )
    monkeypatch.setattr(
        match_simulator,
        "bowling_recent_form",
        lambda *args, **kwargs: {"wickets": [1, 0, 2, 1, 3, 0, 2], "avg_wickets_per_match": 1.3, "economy_rate": 7.4},
    )

    result = match_simulator.simulate_player_performance(
        "Test Player",
        role="AR",
        team="Team A",
        opponent="Team B",
        venue="Wankhede Stadium",
        n_simulations=800,
        seed=42,
    )

    assert result["expected_runs"] > 0
    assert result["expected_wickets"] >= 0
    assert result["expected_fantasy_points"] > 0
    assert result["floor"] <= result["p50"] <= result["p75"] <= result["p90"] <= result["ceiling"]
    assert result["p50"] > 0
    assert result["p75"] >= result["p50"]
    assert result["p90"] >= result["p75"]


def test_full_team_prediction_passes_toss_and_match_context(monkeypatch):
    seen = {}

    class FakePrediction:
        def to_dict(self):
            return {"players": []}

    def fake_predict(**kwargs):
        seen["prediction"] = kwargs
        return FakePrediction()

    def fake_simulate(**kwargs):
        seen["simulation"] = kwargs
        return {"win_probability": {"Team A": 60, "Team B": 40}}

    monkeypatch.setattr(prediction_engine, "predict_match_players", fake_predict)
    monkeypatch.setattr(prediction_engine, "simulate_match", fake_simulate)

    prediction_engine.predict_team(
        team1="Team A",
        team2="Team B",
        match_id="match-1",
        match_type="ODI",
        toss_winner="Team A",
        toss_decision="field",
    )

    assert seen["prediction"]["match_id"] == "match-1"
    assert seen["prediction"]["toss_winner"] == "Team A"
    assert seen["prediction"]["toss_decision"] == "field"
    assert seen["prediction"]["match_type"] == "ODI"
    assert seen["simulation"]["toss_winner"] == "Team A"
    assert seen["simulation"]["toss_decision"] == "field"
    assert seen["simulation"]["match_type"] == "ODI"


def test_simulate_match_keeps_team_stats_scoped_to_selected_format(monkeypatch):
    import backend.match_simulator as match_simulator

    seen = {}

    def fake_team_strength(team, last_n=20, match_type=None):
        seen[team] = match_type
        return (180.0, 20.0, 10)

    # Also monkeypatch _venue_factor to avoid DB call
    def fake_venue_factor(venue, match_type=None):
        return 1.0

    monkeypatch.setattr(match_simulator, "_team_strength", fake_team_strength)
    monkeypatch.setattr(match_simulator, "_venue_factor", fake_venue_factor)
    monkeypatch.setattr(match_simulator, "_h2h_record", lambda *args, **kwargs: None)
    result = match_simulator.simulate_match(
        "India",
        "Australia",
        venue="Wankhede Stadium",
        n_simulations=200,
        match_type="ODI",
        seed=7,
    )

    assert seen["India"] == "ODI"
    assert seen["Australia"] == "ODI"
    assert result["match_type"] == "ODI"


def test_simulate_match_uses_real_h2h_record_for_t20i(monkeypatch):
    import backend.match_simulator as match_simulator

    monkeypatch.setattr(match_simulator, "_team_strength", lambda team, last_n=20, match_type=None: (170.0, 18.0, 12))
    monkeypatch.setattr(match_simulator, "_venue_factor", lambda venue, match_type=None: 1.0)
    monkeypatch.setattr(
        match_simulator,
        "_h2h_record",
        lambda team1, team2, match_type=None: {"total_matches": 17, "team1_wins": 14, "team2_wins": 3, "team1_win_pct": 82.4, "team2_win_pct": 17.6},
    )

    result = match_simulator.simulate_match(
        "India",
        "Pakistan",
        venue="Dubai",
        n_simulations=500,
        match_type="T20I",
        seed=9,
    )

    assert result["win_probability"]["India"] >= 80
    assert result["win_probability"]["Pakistan"] <= 20
    assert abs(result["win_probability"]["India"] - 82.4) < 0.6
    assert abs(result["win_probability"]["Pakistan"] - 17.6) < 0.6
    assert "T20I" in str(result.get("match_type", ""))


def test_explain_team_matchup_returns_why_and_risks():
    from backend.match_simulator import explain_matchup_summary

    summary = explain_matchup_summary(
        team1="India",
        team2="Australia",
        team1_win_pct=72,
        team2_win_pct=28,
        venue="Wankhede Stadium",
        team1_recent_form=85,
        team2_recent_form=62,
        team1_death_bowling=78,
        team2_death_bowling=58,
        dew_probability=70,
        toss_winner="India",
        toss_decision="field",
    )

    assert summary["team1_win_pct"] == 72
    assert summary["team2_win_pct"] == 28
    assert any("venue" in item.lower() or "batting" in item.lower() or "bowling" in item.lower() for item in summary["why"])
    assert any("dew" in item.lower() or "toss" in item.lower() or "fitness" in item.lower() for item in summary["risks"])
    assert "72%" in summary["summary"]

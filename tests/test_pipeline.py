from backend.pipeline import FantasyPipeline, run_fantasy_pipeline


def test_fantasy_pipeline_executes_layers_in_order(monkeypatch):
    calls = []

    class FakeHistorical:
        def __init__(self):
            calls.append("historical")

        def build_summary(self, *args, **kwargs):
            return {"summary": "ok"}

    class FakePrediction:
        def __init__(self):
            calls.append("prediction")

        def score_players(self, *args, **kwargs):
            return [{"player": "A", "predicted_pts": 80}]

    class FakeFantasyTeam:
        def __init__(self):
            calls.append("team")

        def select(self, *args, **kwargs):
            return {"best_xi": ["A"], "detailed": [{"player": "A"}]}

    class FakeAdvanced:
        def __init__(self):
            calls.append("advanced")

        def optimize(self, *args, **kwargs):
            return {"optimized": ["A"]}

    monkeypatch.setattr("backend.pipeline.HistoricalAnalysisAdapter", FakeHistorical)
    monkeypatch.setattr("backend.pipeline.PredictionAdapter", FakePrediction)
    monkeypatch.setattr("backend.pipeline.FantasyTeamAdapter", FakeFantasyTeam)
    monkeypatch.setattr("backend.pipeline.AdvancedFantasyAdapter", FakeAdvanced)

    pipeline = FantasyPipeline()
    result = pipeline.run(team1="Mumbai Indians", team2="Chennai Super Kings", venue="Wankhede")

    assert calls == ["historical", "prediction", "team", "advanced"]
    assert result["analysis"]["summary"] == "ok"
    assert result["scores"][0]["player"] == "A"
    assert result["team"]["best_xi"] == ["A"]
    assert result["advanced"]["optimized"] == ["A"]

    assert run_fantasy_pipeline(team1="A", team2="B", venue="C")["team"]["best_xi"] == ["A"]

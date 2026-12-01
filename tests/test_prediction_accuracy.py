import backend.database as database_module


def test_auto_logged_predictions_keep_model_components(monkeypatch):
    from backend import prediction_engine

    captured = {}
    monkeypatch.setattr(prediction_engine, "_DB_AVAILABLE", True)
    monkeypatch.setattr(
        prediction_engine,
        "log_prediction",
        lambda **kwargs: captured.update(kwargs) or 1,
    )

    prediction_engine._log_to_db(
        123, "All-rounder", 74.5, "PREMIUM", "AR", 91.0, 40.0, 30.0, "xgboost"
    )

    assert captured["role"] == "AR"
    assert captured["confidence"] == "91.0"
    assert captured["predicted_batting_pts"] == 40.0
    assert captured["predicted_bowling_pts"] == 30.0
    assert captured["model_version"] == "xgboost"


def test_component_model_scores_preserve_existing_role_blend(monkeypatch):
    from backend import prediction_engine

    class Model:
        def __init__(self, value):
            self.value = value

        def predict(self, features):
            return [self.value]

    monkeypatch.setattr(prediction_engine, "_load_ml_models", lambda format_key: True)
    monkeypatch.setattr(prediction_engine, "_bat_model", Model(100))
    monkeypatch.setattr(prediction_engine, "_bowl_model", Model(50))
    monkeypatch.setattr(prediction_engine, "_build_batting_features", lambda *args: [1])
    monkeypatch.setattr(prediction_engine, "_build_bowling_features", lambda *args: [1])

    conditions = prediction_engine.MatchConditions()
    components = prediction_engine._ml_component_scores(
        "Player", "AR", {}, {}, conditions
    )
    blended = prediction_engine.ml_score("Player", "AR", {}, {}, conditions)

    assert components == (100.0, 50.0)
    assert blended == 77.5


def test_accuracy_metrics_calculates_mae_rmse_and_r2():
    metrics = database_module._accuracy_metrics([
        {"predicted_pts": 12, "actual_pts": 10},
        {"predicted_pts": 33, "actual_pts": 30},
    ])

    assert metrics == {"samples": 2, "mae": 2.5, "rmse": 2.55, "r2": 0.935}


def test_accuracy_report_groups_predictions_and_calibrates_confidence(monkeypatch):
    rows = [
        {
            "log_id": 1,
            "match_id": "match-1",
            "player_name": "Player One",
            "predicted_pts": 12,
            "actual_pts": 10,
            "error_pts": -2,
            "confidence": "80",
            "role": "BAT",
            "strategy": "PREMIUM",
            "platform": "DREAM11",
            "model_version": "v1",
            "predicted_batting_pts": 8,
            "actual_batting_pts": 7,
            "predicted_bowling_pts": 4,
            "actual_bowling_pts": 3,
        },
        {
            "log_id": 2,
            "match_id": "match-1",
            "player_name": "Player Two",
            "predicted_pts": 33,
            "actual_pts": 30,
            "error_pts": -3,
            "confidence": "high",
            "role": "BOWL",
            "strategy": "PREMIUM",
            "platform": "DREAM11",
            "model_version": "v1",
            "predicted_batting_pts": None,
            "actual_batting_pts": None,
            "predicted_bowling_pts": 33,
            "actual_bowling_pts": 30,
        },
        {
            "log_id": 3,
            "match_id": "match-2",
            "player_name": "Player Three",
            "predicted_pts": 25,
            "actual_pts": None,
            "error_pts": None,
            "confidence": "70",
            "role": "AR",
            "strategy": "BASIC",
            "platform": "DREAM11",
            "model_version": "v2",
        },
    ]

    class FakeSession:
        def __enter__(self):
            return object()

        def __exit__(self, exc_type, exc_value, traceback):
            return False

    monkeypatch.setattr(database_module, "read_session", FakeSession)
    monkeypatch.setattr(database_module, "_fetchall", lambda conn, sql: rows)

    report = database_module.prediction_accuracy_report(top_n=1)

    assert report["total_predictions"] == 3
    assert report["completed"] == 2
    assert report["pending"] == 1
    assert report["mae"] == 2.5
    assert report["rmse"] == 2.55
    assert report["r2"] == 0.935
    assert report["player_accuracy"][0]["player_name"] == "Player One"
    assert report["match_accuracy"][0]["match_id"] == "match-1"
    assert report["model_comparison"][0]["model"] == "v1"
    assert report["by_platform"][0]["platform"] == "DREAM11"
    assert report["batting_model"]["samples"] == 1
    assert report["bowling_model"]["samples"] == 2
    assert report["confidence_calibration"]["samples"] == 2
    assert report["confidence_calibration"]["buckets"][0]["within_10_points_pct"] == 100


def test_accuracy_metrics_omits_r2_for_constant_actual_values():
    metrics = database_module._accuracy_metrics([
        {"predicted_pts": 12, "actual_pts": 10},
        {"predicted_pts": 14, "actual_pts": 10},
    ])

    assert metrics["samples"] == 2
    assert metrics["r2"] is None

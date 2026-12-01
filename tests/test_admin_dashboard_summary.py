from backend.api import build_admin_dashboard_summary


def test_build_admin_dashboard_summary_includes_requested_monitoring_cards():
    summary = build_admin_dashboard_summary(
        api_status={"status": "online", "version": "1.0.0", "uptime_seconds": 1234},
        db_status={"status": "ok"},
        prediction_accuracy={"mae": 12.5, "rmse": 15.2},
        model_status={"trained": True, "ready": True},
        data_status="Healthy",
        last_training="2026-08-29T12:00:00Z",
        last_data_update="2026-08-29T13:00:00Z",
        failed_matches=2,
        missing_players=7,
        backtest_score={"overall_accuracy_pct": 74.2},
    )

    assert summary["data_status"] == "Healthy"
    assert summary["model_status"] == "Ready"
    assert summary["last_training"] == "2026-08-29T12:00:00Z"
    assert summary["last_data_update"] == "2026-08-29T13:00:00Z"
    assert summary["failed_matches"] == 2
    assert summary["missing_players"] == 7
    assert summary["prediction_accuracy"]["mae"] == 12.5
    assert summary["backtest_score"]["overall_accuracy_pct"] == 74.2
    assert "api_status" in summary
    assert "database_status" in summary

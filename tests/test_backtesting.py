from backend.backtest_engine import run_historical_backtest


def test_run_historical_backtest_returns_summary_or_error():
    result = run_historical_backtest(num_matches=2)

    assert isinstance(result, dict)
    assert "error" in result or "overall_score" in result or "dataset" in result

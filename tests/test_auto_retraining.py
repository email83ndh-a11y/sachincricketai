import sys
import types

import pytest

from backend import import_data


def test_auto_retraining_is_opt_in(monkeypatch):
    monkeypatch.delenv("AUTO_RETRAIN_ON_IMPORT", raising=False)

    assert import_data._maybe_auto_retrain(20, None, None) is None


def test_auto_retraining_uses_ipl_after_threshold(monkeypatch):
    calls = []
    monkeypatch.setenv("AUTO_RETRAIN_ON_IMPORT", "true")
    monkeypatch.setenv("AUTO_RETRAIN_MIN_MATCHES", "10")
    monkeypatch.setitem(
        sys.modules,
        "backend.train_real",
        types.SimpleNamespace(
            train_one_format=lambda **kwargs: calls.append(kwargs) or kwargs["format_key"] == "IPL"
        ),
    )

    result = import_data._maybe_auto_retrain(
        12, "Indian Premier League 2026", "T20"
    )

    assert result == {
        "status": "trained",
        "trained_formats": ["IPL"],
        "skipped_formats": [],
    }
    assert calls[0]["format_key"] == "IPL"
    assert calls[0]["do_eval"] is True


def test_auto_retraining_skips_below_configured_threshold(monkeypatch):
    monkeypatch.setenv("AUTO_RETRAIN_ON_IMPORT", "true")
    monkeypatch.setenv("AUTO_RETRAIN_MIN_MATCHES", "5")

    result = import_data._maybe_auto_retrain(3, None, None)

    assert result == {
        "status": "skipped",
        "reason": "3 imported matches; 5 required",
    }


def test_auto_retraining_reports_invalid_threshold(monkeypatch):
    monkeypatch.setenv("AUTO_RETRAIN_ON_IMPORT", "true")
    monkeypatch.setenv("AUTO_RETRAIN_MIN_MATCHES", "many")

    with pytest.raises(ValueError, match="AUTO_RETRAIN_MIN_MATCHES"):
        import_data._maybe_auto_retrain(12, None, None)

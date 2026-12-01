import pytest
from tests.conftest import requires_db
from backend.pitch_engine import classify_pitch, pitch_factors


@requires_db
def test_classify_pitch_returns_valid_pitch_type_for_known_venue():
    result = classify_pitch("Wankhede Stadium", match_type="T20")

    assert "pitch_type" in result
    assert result["pitch_type"] in {"BATTING", "BALANCED", "SPIN", "PACE", "BOWLING"}
    assert result["confidence"] in {"high", "medium", "low"}
    assert "classification_reason" in result


@requires_db
def test_pitch_factors_include_dew_and_batting_signal():
    result = pitch_factors("Wankhede Stadium", match_type="T20")

    assert 1 <= result["batting_factor"] <= 10
    assert 1 <= result["dew_factor"] <= 10
    assert result["pitch_type"]
    assert result["pace_factor"] >= 1

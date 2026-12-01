"""
test_recent_form.py — Recent Form Feature Calculation Unit Tests
Cricket AI Project

Tests Last 3, Last 5, Last 10 calculations, time decay weighting,
normalized form scores, and format isolation.
"""

import pytest
from backend.recent_form_engine import (
    BatterRecentForm,
    BowlerRecentForm,
    AllRounderRecentForm,
    compute_batter_recent_form,
    compute_bowler_recent_form,
    compute_all_rounder_recent_form,
    compute_normalized_form_scores,
)


def test_batter_recent_form_structure():
    form = compute_batter_recent_form("V Kohli", match_format="T20")
    assert isinstance(form, BatterRecentForm)
    assert hasattr(form, "last_3_runs")
    assert hasattr(form, "last_5_runs")
    assert hasattr(form, "last_10_runs")
    assert hasattr(form, "last_3_average")
    assert hasattr(form, "last_5_strike_rate")
    assert hasattr(form, "recent_fantasy_points")
    assert hasattr(form, "batting_position_stability")


def test_bowler_recent_form_structure():
    form = compute_bowler_recent_form("JJ Bumrah", match_format="T20")
    assert isinstance(form, BowlerRecentForm)
    assert hasattr(form, "last_3_wickets")
    assert hasattr(form, "last_5_wickets")
    assert hasattr(form, "last_10_wickets")
    assert hasattr(form, "last_5_economy")
    assert hasattr(form, "last_5_dot_ball_percentage")
    assert hasattr(form, "expected_overs")


def test_all_rounder_recent_form_structure():
    form = compute_all_rounder_recent_form("HH Pandya", match_format="T20")
    assert isinstance(form, AllRounderRecentForm)
    assert isinstance(form.recent_batting_form, BatterRecentForm)
    assert isinstance(form.recent_bowling_form, BowlerRecentForm)
    assert 0.0 <= form.expected_batting_opportunity <= 1.0
    assert 0.0 <= form.expected_bowling_opportunity <= 1.0


def test_normalized_form_scores():
    bat = compute_batter_recent_form("V Kohli", match_format="T20")
    bowl = compute_bowler_recent_form("V Kohli", match_format="T20")
    ar = compute_all_rounder_recent_form("V Kohli", match_format="T20")

    norm = compute_normalized_form_scores(bat, bowl, ar, role="BAT")
    assert 0.0 <= norm.batting_form_score <= 100.0
    assert 0.0 <= norm.bowling_form_score <= 100.0
    assert 0.0 <= norm.fantasy_form_score <= 100.0
    assert 0.0 <= norm.consistency_score <= 100.0


def test_format_isolation():
    """Verify T20 and ODI form calculations yield format-aware outputs."""
    t20_form = compute_batter_recent_form("V Kohli", match_format="T20")
    odi_form = compute_batter_recent_form("V Kohli", match_format="ODI")

    assert t20_form.match_format == "T20"
    assert odi_form.match_format == "ODI"

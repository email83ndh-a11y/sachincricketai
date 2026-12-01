"""
test_format_awareness.py — Verification Test for Format-Aware Cricket AI Pipeline
Verifies format isolation: T20 -> T20 Model/Data, ODI -> ODI Model/Data, TEST -> Test Model/Data
"""

import unittest
import pytest
from backend.prediction_engine import score_all_players, resolve_model_format, _load_ml_models
from backend.stats import batting_career, bowling_career, batting_recent_form, bowling_recent_form
from backend.database import get_player_recent_form, get_player_vs_venue
from backend.captain_engine import choose_captain_vc


class TestFormatAwareness(unittest.TestCase):

    def test_model_format_resolution(self):
        self.assertEqual(resolve_model_format("T20"), "T20")
        self.assertEqual(resolve_model_format("IT20"), "T20")
        self.assertEqual(resolve_model_format("ODI"), "ODI")
        self.assertEqual(resolve_model_format("ODM"), "ODI")
        self.assertEqual(resolve_model_format("TEST"), "TEST")
        self.assertEqual(resolve_model_format("MDM"), "TEST")
        self.assertEqual(resolve_model_format("T20", league="Indian Premier League"), "IPL")

    def test_database_format_filtering(self):
        # Skip if DB not available
        try:
            import psycopg2
            conn = psycopg2.connect(
                dbname="luckey11", user="cricket_user", password="root157",
                host="localhost", port=5432, connect_timeout=3
            )
            conn.close()
        except Exception:
            pytest.skip("PostgreSQL not available")

        # Query recent form for Virat Kohli across different formats
        form_t20 = get_player_recent_form("Virat Kohli", last_n=10, use_cache=False, match_type="T20")
        form_odi = get_player_recent_form("Virat Kohli", last_n=10, use_cache=False, match_type="ODI")
        form_test = get_player_recent_form("Virat Kohli", last_n=10, use_cache=False, match_type="TEST")

        # Verify format matches are returned
        if form_t20.get("form"):
            for m in form_t20["form"]:
                self.assertIn(m.get("season", "").upper() if "IPL" in m.get("season", "").upper() else "T20", ["T20", "IT20", "IPL", "INDIAN PREMIER LEAGUE"])

        # Verify stats differ across formats
        if form_t20.get("matches") and form_test.get("matches"):
            self.assertNotEqual(form_t20["avg_fantasy_pts"], form_test["avg_fantasy_pts"])

    def test_stats_format_filtering(self):
        # Skip if DB not available
        try:
            import psycopg2
            conn = psycopg2.connect(
                dbname="luckey11", user="cricket_user", password="root157",
                host="localhost", port=5432, connect_timeout=3
            )
            conn.close()
        except Exception:
            pytest.skip("PostgreSQL not available")

        bat_t20 = batting_career("Virat Kohli", match_type="T20")
        bat_odi = batting_career("Virat Kohli", match_type="ODI")
        bat_test = batting_career("Virat Kohli", match_type="TEST")

        if "error" not in bat_t20 and "error" not in bat_odi and "error" not in bat_test:
            # Stats must be format-specific
            self.assertNotEqual(bat_t20["total_runs"], bat_test["total_runs"])
            self.assertNotEqual(bat_t20["strike_rate"], bat_test["strike_rate"])

    def test_prediction_engine_format_pipeline(self):
        # Skip if DB not available
        try:
            import psycopg2
            conn = psycopg2.connect(
                dbname="luckey11", user="cricket_user", password="root157",
                host="localhost", port=5432, connect_timeout=3
            )
            conn.close()
        except Exception:
            pytest.skip("PostgreSQL not available")

        team1 = "India"
        team2 = "Australia"
        venue = "Wankhede Stadium"

        scores_t20 = score_all_players(venue_name=venue, team1=team1, team2=team2, match_type="T20", tier="PREMIUM")
        scores_odi = score_all_players(venue_name=venue, team1=team1, team2=team2, match_type="ODI", tier="PREMIUM")
        scores_test = score_all_players(venue_name=venue, team1=team1, team2=team2, match_type="TEST", tier="PREMIUM")

        self.assertTrue(len(scores_t20) > 0)
        self.assertTrue(len(scores_odi) > 0)
        self.assertTrue(len(scores_test) > 0)

        # Ensure prediction scores and rankings differ across formats
        map_t20 = {p.player_name: p.final_score for p in scores_t20}
        map_odi = {p.player_name: p.final_score for p in scores_odi}
        map_test = {p.player_name: p.final_score for p in scores_test}

        common_players = set(map_t20.keys()).intersection(set(map_test.keys()))
        if common_players:
            pname = list(common_players)[0]
            self.assertNotEqual(map_t20[pname], map_test[pname])

    def test_captain_selection_format_awareness(self):
        players = [
            {"name": "Jasprit Bumrah", "role": "BOWL", "expected_points": 75.0, "ceiling": 110.0, "consistency": 0.85, "opportunity": 0.9, "matchup": 0.7, "pitch": 0.8},
            {"name": "Suryakumar Yadav", "role": "BAT", "expected_points": 70.0, "ceiling": 130.0, "consistency": 0.60, "opportunity": 0.8, "matchup": 0.7, "pitch": 0.8},
            {"name": "Hardik Pandya", "role": "AR", "expected_points": 68.0, "ceiling": 120.0, "consistency": 0.70, "opportunity": 0.85, "matchup": 0.7, "pitch": 0.8},
        ]

        pick_t20 = choose_captain_vc(players, style="safe", match_type="T20")
        pick_test = choose_captain_vc(players, style="safe", match_type="TEST")

        self.assertEqual(pick_t20["match_type"], "T20")
        self.assertEqual(pick_test["match_type"], "TEST")


if __name__ == "__main__":
    unittest.main()

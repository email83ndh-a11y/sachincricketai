# import sys, os
# sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
# from database import calculate_fantasy_points

# # --- Batting edge cases ---
# def test_four_boundary_bonus():
#     assert calculate_fantasy_points(runs=4, fours=1, is_playing_xi=False) == 8.0

# def test_six_boundary_bonus():
#     assert calculate_fantasy_points(runs=6, sixes=1, is_playing_xi=False) == 12.0

# def test_sr_above_170():
#     assert calculate_fantasy_points(runs=18, balls_faced=10, is_playing_xi=False) == 24.0

# def test_sr_150_to_170():
#     assert calculate_fantasy_points(runs=15, balls_faced=10, is_playing_xi=False) == 19.0

# def test_sr_below_60():
#     assert calculate_fantasy_points(runs=5, balls_faced=10, is_playing_xi=False) == -1.0

# def test_sr_60_to_70():
#     assert calculate_fantasy_points(runs=6, balls_faced=10, is_playing_xi=False) == 2.0

# def test_no_sr_below_10_balls():
#     assert calculate_fantasy_points(runs=20, balls_faced=9, is_playing_xi=False) == 20.0

# # --- Bowling edge cases ---
# def test_five_wicket_bonus():
#     assert calculate_fantasy_points(wickets=5, is_playing_xi=False) == 141.0

# def test_lbw_bonus():
#     assert calculate_fantasy_points(wickets=1, wicket_kinds=["lbw"], is_playing_xi=False) == 33.0

# def test_bowled_bonus():
#     assert calculate_fantasy_points(wickets=1, wicket_kinds=["bowled"], is_playing_xi=False) == 33.0

# def test_economy_below_5():
#     assert calculate_fantasy_points(overs_bowled=2, runs_conceded=8, is_playing_xi=False) == 6.0

# def test_economy_5_to_6():
#     assert calculate_fantasy_points(overs_bowled=2, runs_conceded=10, is_playing_xi=False) == 4.0

# def test_economy_9_to_10():
#     assert calculate_fantasy_points(overs_bowled=2, runs_conceded=18, is_playing_xi=False) == -4.0

# def test_economy_above_10():
#     assert calculate_fantasy_points(overs_bowled=2, runs_conceded=22, is_playing_xi=False) == -6.0

# def test_maiden_over():
#     assert calculate_fantasy_points(maidens=2, is_playing_xi=False) == 16.0

# # --- Fielding ---
# def test_run_out():
#     assert calculate_fantasy_points(run_outs=1, is_playing_xi=False) == 6.0

# def test_combined_fielding():
#     assert calculate_fantasy_points(catches=2, stumpings=1, run_outs=1, is_playing_xi=False) == 34.0

# # --- Combined allrounder ---
# def test_allrounder_full():
#     pts = calculate_fantasy_points(
#         runs=75, balls_faced=50, fours=5, sixes=2,
#         wickets=2, overs_bowled=4, runs_conceded=28,
#         catches=1, is_playing_xi=True
#     )
#     assert pts > 0
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
import pytest

from backend.database import (
    _PGCompatConnection,
    _execute,
    _fetchall,
    _fetchone,
    calculate_fantasy_points,
)


@pytest.mark.parametrize("params", [None, ()])
def test_compat_connection_does_not_bind_when_query_has_no_parameters(params):
    class Cursor:
        def __init__(self):
            self.calls = []

        def execute(self, *args):
            self.calls.append(args)

    class Connection:
        def __init__(self):
            self.cursor_instance = Cursor()

        def cursor(self, **_kwargs):
            return self.cursor_instance

    connection = Connection()
    query = "DO $$ BEGIN EXECUTE format('ALTER TABLE x DROP CONSTRAINT %I'); END $$"

    if params is None:
        _PGCompatConnection(connection).execute(query)
    else:
        _PGCompatConnection(connection).execute(query, params)

    assert connection.cursor_instance.calls == [(query,)]


def test_query_helpers_do_not_bind_empty_parameter_tuples():
    class Cursor:
        def __init__(self):
            self.calls = []

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def execute(self, *args):
            self.calls.append(args)

        def fetchall(self):
            return []

        def fetchone(self):
            return None

    class Connection:
        def __init__(self):
            self.cursor_instance = Cursor()

        def cursor(self, **_kwargs):
            return self.cursor_instance

    connection = Connection()
    query = "SELECT format('%I', 'table_name')"

    _execute(connection, query, ())
    _fetchall(connection, query, ())
    _fetchone(connection, query, ())

    assert connection.cursor_instance.calls == [(query,), (query,), (query,)]

# --- Batting edge cases ---
def test_four_boundary_bonus():
    assert calculate_fantasy_points(runs=4, fours=1, is_playing_xi=False) == 8.0

def test_six_boundary_bonus():
    assert calculate_fantasy_points(runs=6, sixes=1, is_playing_xi=False) == 12.0

def test_sr_above_170():
    assert calculate_fantasy_points(runs=18, balls_faced=10, is_playing_xi=False) == 24.0

def test_sr_150_to_170():
    assert calculate_fantasy_points(runs=15, balls_faced=10, is_playing_xi=False) == 19.0

def test_sr_below_60():
    assert calculate_fantasy_points(runs=5, balls_faced=10, is_playing_xi=False) == -1.0

def test_sr_60_to_70():
    assert calculate_fantasy_points(runs=6, balls_faced=10, is_playing_xi=False) == 2.0

def test_no_sr_below_10_balls():
    assert calculate_fantasy_points(runs=20, balls_faced=9, is_playing_xi=False) == 20.0

# --- Bowling edge cases ---
def test_five_wicket_bonus():
    assert calculate_fantasy_points(wickets=5, is_playing_xi=False) == 141.0

def test_lbw_bonus():
    assert calculate_fantasy_points(wickets=1, wicket_kinds=["lbw"], is_playing_xi=False) == 33.0

def test_bowled_bonus():
    assert calculate_fantasy_points(wickets=1, wicket_kinds=["bowled"], is_playing_xi=False) == 33.0

def test_economy_below_5():
    assert calculate_fantasy_points(overs_bowled=2, runs_conceded=8, is_playing_xi=False) == 6.0

def test_economy_5_to_6():
    assert calculate_fantasy_points(overs_bowled=2, runs_conceded=10, is_playing_xi=False) == 4.0

def test_economy_9_to_10():
    assert calculate_fantasy_points(overs_bowled=2, runs_conceded=18, is_playing_xi=False) == -4.0

def test_economy_above_10():
    assert calculate_fantasy_points(overs_bowled=2, runs_conceded=22, is_playing_xi=False) == -6.0

def test_maiden_over():
    assert calculate_fantasy_points(maidens=2, is_playing_xi=False) == 16.0

# --- Fielding ---
def test_run_out():
    assert calculate_fantasy_points(run_outs=1, is_playing_xi=False) == 6.0

def test_combined_fielding():
    assert calculate_fantasy_points(catches=2, stumpings=1, run_outs=1, is_playing_xi=False) == 34.0

# --- Combined allrounder ---
def test_allrounder_full():
    pts = calculate_fantasy_points(
        runs=75, balls_faced=50, fours=5, sixes=2,
        wickets=2, overs_bowled=4, runs_conceded=28,
        catches=1, is_playing_xi=True
    )
    assert pts > 0

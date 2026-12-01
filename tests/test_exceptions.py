# # import sys, os
# sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
# from backend.exceptions import (
#     CricketAIError, PlayerNotFoundError,
#     InsufficientDataError, ValidationError, DatabaseError
# )

# def test_base_error():
#     assert isinstance(CricketAIError("x"), Exception)

# def test_player_not_found_message():
#     e = PlayerNotFoundError("Kohli")
#     assert "Kohli" in str(e)

# def test_player_not_found_attribute():
#     e = PlayerNotFoundError("Rohit")
#     assert e.player_name == "Rohit"

# def test_insufficient_data_attributes():
#     e = InsufficientDataError("Bumrah", 3, 10)
#     assert e.matches_found == 3
#     assert e.matches_required == 10

# def test_validation_error_field():
#     e = ValidationError("runs", "must be positive")
#     assert e.field == "runs"

# def test_database_error():
#     e = DatabaseError("connection failed")
#     assert isinstance(e, CricketAIError)

# def test_prediction_error_inherits_base():
#     from exceptions import PredictionError
#     e = PredictionError("model failed", player_name="Kohli")
#     assert isinstance(e, CricketAIError)
#     assert "Kohli" in str(e)

# def test_insufficient_data_inherits_base():
#     e = InsufficientDataError("Rohit", 2, 8)
#     assert isinstance(e, CricketAIError)
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))
from backend.exceptions import (
    CricketAIError, PlayerNotFoundError,
    InsufficientDataError, ValidationError, DatabaseError
)

def test_base_error():
    assert isinstance(CricketAIError("x"), Exception)

def test_player_not_found_message():
    e = PlayerNotFoundError("Kohli")
    assert "Kohli" in str(e)

def test_player_not_found_attribute():
    e = PlayerNotFoundError("Rohit")
    assert e.player_name == "Rohit"

def test_insufficient_data_attributes():
    e = InsufficientDataError("Bumrah", 3, 10)
    assert e.matches_found == 3
    assert e.matches_required == 10

def test_validation_error_field():
    e = ValidationError("runs", "must be positive")
    assert e.field == "runs"

def test_database_error():
    e = DatabaseError("connection failed")
    assert isinstance(e, CricketAIError)

def test_prediction_error_inherits_base():
    from exceptions import PredictionError
    e = PredictionError("model failed", player_name="Kohli")
    assert isinstance(e, CricketAIError)
    assert "Kohli" in str(e)

def test_insufficient_data_inherits_base():
    e = InsufficientDataError("Rohit", 2, 8)
    assert isinstance(e, CricketAIError)

"""
exceptions.py — Custom Exception Types
Cricket AI Project

Specific errors ke liye custom exceptions — generic Exception se better debugging.
"""




class CricketAIError(Exception):
    """Base exception for all Cricket AI errors."""
    pass


# Compatibility: tests sometimes import from a top-level `exceptions` module.
# Ensure `exceptions.CricketAIError` refers to this same class instance.
import sys as _sys
_sys.modules.setdefault("exceptions", _sys.modules[__name__])



class PlayerNotFoundError(CricketAIError):
    """Player database mein nahi mila."""
    def __init__(self, player_name: str):
        self.player_name = player_name
        super().__init__(f"Player not found: '{player_name}'")


class InsufficientDataError(CricketAIError):
    """Prediction ke liye enough data nahi hai."""
    def __init__(self, player_name: str, matches_found: int, matches_required: int):
        self.player_name = player_name
        self.matches_found = matches_found
        self.matches_required = matches_required
        super().__init__(
            f"Insufficient data for '{player_name}': "
            f"found {matches_found} matches, need {matches_required}"
        )


class PredictionError(CricketAIError):
    """Prediction engine failure."""

    def __init__(self, message: str, player_name: str = ""):
        self.player_name = player_name
        super().__init__(
            f"Prediction failed for '{player_name}': {message}"
            if player_name
            else message
        )



class DatabaseError(CricketAIError):
    """Database operation failure."""
    pass


class ValidationError(CricketAIError):
    """Input validation failure."""
    def __init__(self, field: str, message: str):
        self.field = field
        super().__init__(f"Validation error on '{field}': {message}")

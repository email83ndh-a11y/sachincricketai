"""Backward-compatible wrapper for the canonical venue normalizer.

This keeps older imports working while the active implementation lives in
backend/venue_normalizer.py.
"""

from backend.venue_normalizer import (  # noqa: F401
    VENUE_ALIASES,
    all_known_variants_for,
    normalize_venue,
)

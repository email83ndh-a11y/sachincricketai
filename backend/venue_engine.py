from typing import Any, Dict, Optional

from backend.venue_normalizer import normalize_venue


def canonicalize_venue_name(raw_venue: Optional[str]) -> str:
    """Normalize a raw venue string into the canonical stadium name."""
    if not raw_venue:
        return ""
    return normalize_venue(raw_venue)


def get_venue_history(venue_name: Optional[str]) -> Dict[str, Any]:
    """Historical venue stats and pitch metadata for a canonical venue."""
    canonical = canonicalize_venue_name(venue_name)
    return {
        "venue": canonical,
        "source": "venue_engine",
        "historical_stats": {},
    }

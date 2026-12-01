from backend.venue_engine import canonicalize_venue_name
from backend.venue_normalizer import normalize_venue


def test_venue_normalizer_canonicalizes_known_aliases():
    assert normalize_venue("M Chinnaswamy Stadium, Bengaluru") == "M Chinnaswamy Stadium"
    assert normalize_venue("Wankhede Stadium, Mumbai") == "Wankhede Stadium"
    assert normalize_venue("Shere Bangla National Stadium, Mirpur") == "Sher-e-Bangla National Cricket Stadium"


def test_venue_engine_uses_canonical_names():
    assert canonicalize_venue_name("Arun Jaitley Stadium, Delhi") == "Arun Jaitley Stadium"
    assert canonicalize_venue_name("DY Patil Sports Academy, Mumbai") == "Dr DY Patil Sports Academy"

from backend.venue_engine import canonicalize_venue_name
from backend.venue_normalizer import normalize_venue


def test_canonicalize_venue_name_handles_common_aliases():
    assert canonicalize_venue_name("M Chinnaswamy Stadium, Bengaluru") == "M Chinnaswamy Stadium"
    assert canonicalize_venue_name("Wankhede Stadium, Mumbai") == "Wankhede Stadium"
    assert canonicalize_venue_name("Shere Bangla National Stadium, Mirpur") == "Sher-e-Bangla National Cricket Stadium"


def test_normalize_venue_is_stable_and_idempotent():
    canonical = normalize_venue("M Chinnaswamy Stadium, Bengaluru")
    assert canonical == normalize_venue(canonical)
    assert canonical in {"M Chinnaswamy Stadium", "Wankhede Stadium"}

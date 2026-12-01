import re
from typing import Dict, List

VENUE_ALIASES: Dict[str, str] = {
    "Wankhede Stadium, Mumbai": "Wankhede Stadium",
    "M Chinnaswamy Stadium, Bangalore": "M Chinnaswamy Stadium",
    "M Chinnaswamy Stadium, Bengaluru": "M Chinnaswamy Stadium",
    "M.Chinnaswamy Stadium": "M Chinnaswamy Stadium",
    "MA Chidambaram Stadium, Chepauk": "MA Chidambaram Stadium",
    "MA Chidambaram Stadium, Chepauk, Chennai": "MA Chidambaram Stadium",
    "Eden Gardens, Kolkata": "Eden Gardens",
    "Narendra Modi Stadium, Ahmedabad": "Narendra Modi Stadium",
    "Rajiv Gandhi International Stadium, Uppal": "Rajiv Gandhi International Stadium",
    "Rajiv Gandhi International Stadium, Uppal, Hyderabad": "Rajiv Gandhi International Stadium",
    "Punjab Cricket Association IS Bindra Stadium, Mohali": "Punjab Cricket Association IS Bindra Stadium",
    "Punjab Cricket Association IS Bindra Stadium, Mohali, Chandigarh": "Punjab Cricket Association IS Bindra Stadium",
    "Punjab Cricket Association Stadium, Mohali": "Punjab Cricket Association IS Bindra Stadium",
    "Sawai Mansingh Stadium, Jaipur": "Sawai Mansingh Stadium",
    "Arun Jaitley Stadium, Delhi": "Arun Jaitley Stadium",
    "Dr DY Patil Sports Academy, Mumbai": "Dr DY Patil Sports Academy",
    "DY Patil Sports Academy": "Dr DY Patil Sports Academy",
    "DY Patil Sports Academy, Mumbai": "Dr DY Patil Sports Academy",
    "Brabourne Stadium, Mumbai": "Brabourne Stadium",
    "Maharashtra Cricket Association Stadium, Pune": "Maharashtra Cricket Association Stadium",
    "Himachal Pradesh Cricket Association Stadium, Dharamsala": "Himachal Pradesh Cricket Association Stadium",
    "Holkar Cricket Stadium, Indore": "Holkar Cricket Stadium",
    "Holkar Stadium": "Holkar Cricket Stadium",
    "JSCA International Stadium Complex, Ranchi": "JSCA International Stadium Complex",
    "Greenfield International Stadium, Thiruvananthapuram": "Greenfield International Stadium",
    "Barsapara Cricket Stadium, Guwahati": "Barsapara Cricket Stadium",
    "ACA Stadium, Barsapara": "Barsapara Cricket Stadium",
    "Bharat Ratna Shri Atal Bihari Vajpayee Ekana Cricket Stadium, Lucknow": "Bharat Ratna Shri Atal Bihari Vajpayee Ekana Cricket Stadium",
    "Dubai International Cricket Stadium, Dubai": "Dubai International Cricket Stadium",
    "Sharjah Cricket Stadium, Sharjah": "Sharjah Cricket Stadium",
    "Shere Bangla National Stadium": "Sher-e-Bangla National Cricket Stadium",
    "Shere Bangla National Stadium, Mirpur": "Sher-e-Bangla National Cricket Stadium",
    "Sher-e-Bangla National Cricket Stadium, Mirpur": "Sher-e-Bangla National Cricket Stadium",
    "R Premadasa Stadium, Colombo": "R Premadasa Stadium",
}

_MULTISPACE_RE = re.compile(r"\s+")


def normalize_venue(raw: str) -> str:
    """Convert a raw venue string to a canonical stadium name."""
    if not raw:
        return raw
    cleaned = _MULTISPACE_RE.sub(" ", raw.strip())
    return VENUE_ALIASES.get(cleaned, cleaned)


def all_known_variants_for(canonical: str) -> List[str]:
    return [k for k, v in VENUE_ALIASES.items() if v == canonical] + [canonical]

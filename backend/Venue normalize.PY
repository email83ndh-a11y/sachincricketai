"""
venue_normalize.py
───────────────────
Cricsheet raw data mein same stadium ke kayi naam variants hote hain
(comma-suffix city/country, punctuation, old vs new naming). Isse
matches.venue column mein ek hi ground ke liye multiple distinct strings
ban jaate the — jisse:

  1. Venue stats (pitch_engine.py, stats.py) ka LIKE '%venue%' match to
     sab variants pakad leta tha, LEKIN
  2. database.py ke get_venue_stats() / get_player_vs_venue() jaise exact-
     match (LOWER(venue)=LOWER(?)) functions sirf EK variant match karte
     the — baaki match data silently drop ho jaata tha.
  3. `venues` table (pitch metadata) mein seeded short names kabhi kabhi
     matches.venue ke kisi bhi variant se bilkul match hi nahi karte the
     (e.g. "Rajiv Gandhi International Cricket Stadium" seed name vs
     actual data "Rajiv Gandhi International Stadium").

Is module ka kaam: ek single `normalize_venue()` function jo har raw venue
string ko ek canonical form mein map kare, taaki poore app mein (import,
DB migration, API queries) sab jagah same string use ho.

Sirf un venues ko merge kiya gaya hai jinke naam sirf punctuation /
city-suffix / spacing ki wajah se alag the — same physical ground, same
era. Renamed grounds jo alag era represent karte hain (e.g. purana
"Sardar Patel Stadium, Motera" vs naya rebuilt "Narendra Modi Stadium",
ya "Feroz Shah Kotla" vs renamed "Arun Jaitley Stadium") jaan-boojh kar
merge NAHI kiye gaye — pitch characteristics badal chuki hain, unhe ek
saath milana stats ko galat bana dega.
"""

import re
from typing import Dict

# ──────────────────────────────────────────────────────────────────────
# Canonical alias map: raw Cricsheet variant (exact string, case-sensitive
# as found in data) -> canonical name to store everywhere.
# ──────────────────────────────────────────────────────────────────────
VENUE_ALIASES: Dict[str, str] = {
    # Wankhede
    "Wankhede Stadium, Mumbai": "Wankhede Stadium",

    # Chinnaswamy
    "M Chinnaswamy Stadium, Bangalore": "M Chinnaswamy Stadium",
    "M Chinnaswamy Stadium, Bengaluru": "M Chinnaswamy Stadium",
    "M.Chinnaswamy Stadium": "M Chinnaswamy Stadium",

    # Chidambaram
    "MA Chidambaram Stadium, Chepauk": "MA Chidambaram Stadium",
    "MA Chidambaram Stadium, Chepauk, Chennai": "MA Chidambaram Stadium",

    # Eden Gardens
    "Eden Gardens, Kolkata": "Eden Gardens",

    # Narendra Modi Stadium (main ground only — "Ground 'A', Motera" is a
    # separate practice ground, not merged)
    "Narendra Modi Stadium, Ahmedabad": "Narendra Modi Stadium",

    # Rajiv Gandhi International Stadium — seed data had an extra
    # "Cricket" in the name which matched NOTHING in real data
    "Rajiv Gandhi International Stadium, Uppal": "Rajiv Gandhi International Stadium",
    "Rajiv Gandhi International Stadium, Uppal, Hyderabad": "Rajiv Gandhi International Stadium",

    # PCA IS Bindra Stadium, Mohali
    "Punjab Cricket Association IS Bindra Stadium, Mohali": "Punjab Cricket Association IS Bindra Stadium",
    "Punjab Cricket Association IS Bindra Stadium, Mohali, Chandigarh": "Punjab Cricket Association IS Bindra Stadium",
    "Punjab Cricket Association Stadium, Mohali": "Punjab Cricket Association IS Bindra Stadium",

    # Sawai Mansingh
    "Sawai Mansingh Stadium, Jaipur": "Sawai Mansingh Stadium",

    # Arun Jaitley (formerly Feroz Shah Kotla — kept separate from the old
    # "Feroz Shah Kotla" name deliberately; only the comma-suffix merged)
    "Arun Jaitley Stadium, Delhi": "Arun Jaitley Stadium",

    # Dr DY Patil Sports Academy — seed data was missing the "Dr" prefix
    "Dr DY Patil Sports Academy, Mumbai": "Dr DY Patil Sports Academy",
    "DY Patil Sports Academy": "Dr DY Patil Sports Academy",
    "DY Patil Sports Academy, Mumbai": "Dr DY Patil Sports Academy",

    # Brabourne
    "Brabourne Stadium, Mumbai": "Brabourne Stadium",

    # MCA Stadium, Pune
    "Maharashtra Cricket Association Stadium, Pune": "Maharashtra Cricket Association Stadium",

    # HPCA Stadium, Dharamsala
    "Himachal Pradesh Cricket Association Stadium, Dharamsala": "Himachal Pradesh Cricket Association Stadium",

    # Holkar
    "Holkar Cricket Stadium, Indore": "Holkar Cricket Stadium",
    "Holkar Stadium": "Holkar Cricket Stadium",

    # JSCA Ranchi
    "JSCA International Stadium Complex, Ranchi": "JSCA International Stadium Complex",

    # Greenfield, Thiruvananthapuram
    "Greenfield International Stadium, Thiruvananthapuram": "Greenfield International Stadium",

    # Barsapara, Guwahati
    "Barsapara Cricket Stadium, Guwahati": "Barsapara Cricket Stadium",
    "ACA Stadium, Barsapara": "Barsapara Cricket Stadium",
    "ACA Stadium,Mangalagiri": "Barsapara Cricket Stadium",  # different ACA short-code seen in raw data; verify before trusting blindly

    # Ekana, Lucknow (official long name kept as canonical)
    "Bharat Ratna Shri Atal Bihari Vajpayee Ekana Cricket Stadium, Lucknow":
        "Bharat Ratna Shri Atal Bihari Vajpayee Ekana Cricket Stadium",

    # Dubai (comma-city variants that showed up for some seasons)
    "Dubai International Cricket Stadium, Dubai": "Dubai International Cricket Stadium",

    # Sharjah
    "Sharjah Cricket Stadium, Sharjah": "Sharjah Cricket Stadium",

    # Sher-e-Bangla / Shere Bangla spelling variants (Mirpur, Dhaka)
    "Shere Bangla National Stadium": "Sher-e-Bangla National Cricket Stadium",
    "Shere Bangla National Stadium, Mirpur": "Sher-e-Bangla National Cricket Stadium",
    "Sher-e-Bangla National Cricket Stadium, Mirpur": "Sher-e-Bangla National Cricket Stadium",

    # R Premadasa spelling/punctuation variants (Colombo)
    "R Premadasa Stadium, Colombo": "R Premadasa Stadium",
    "R.Premadasa Stadium, Khettarama": "R Premadasa Stadium",
}

# Remove the one uncertain guess above from being silently wrong — instead
# of blind merge, drop entries we are not fully confident about.
VENUE_ALIASES.pop("ACA Stadium,Mangalagiri", None)


_MULTISPACE_RE = re.compile(r"\s+")


def normalize_venue(raw: str) -> str:
    """
    Raw venue string ko canonical form mein convert karo.

    1. Trim + collapse whitespace
    2. Known alias map se exact lookup (comma/city/punctuation variants)
    3. Fallback: sirf whitespace-cleaned original string return karo
       (unknown/obscure grounds ko blindly merge nahi karte — false
       merge se galat stats ban sakte hain)
    """
    if not raw:
        return raw
    cleaned = _MULTISPACE_RE.sub(" ", raw.strip())
    return VENUE_ALIASES.get(cleaned, cleaned)


def all_known_variants_for(canonical: str) -> list:
    """Debug helper: canonical name ke sab raw variants return karo."""
    return [k for k, v in VENUE_ALIASES.items() if v == canonical] + [canonical]
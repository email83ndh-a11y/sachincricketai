"""
fix_venue_data.py — ONE-TIME migration
────────────────────────────────────────
Yeh script existing Postgres DB mein jo venue-name mismatch data-error
already ho gaya hai, use fix karta hai.

Problem (short): Cricsheet raw data mein same stadium ke multiple naam
variants hote hain — e.g. "Wankhede Stadium" aur "Wankhede Stadium,
Mumbai" — dono matches table mein alag-alag strings ke roop mein pade
the. Iski wajah se:
  - database.py ke get_venue_stats() / get_player_vs_venue() (exact-match
    queries) sirf EK variant ka data dekhte the, baaki match silently
    miss ho jaate the.
  - venues table (pitch metadata) ke seeded naam kabhi to matches.venue
    ke kisi variant se match hi nahi karte the (e.g. seed "Rajiv Gandhi
    International Cricket Stadium" vs actual data "Rajiv Gandhi
    International Stadium").

Yeh script:
  1. `matches.venue` column mein har known variant ko canonical name se
     replace karta hai (backend/venue_normalize.py ka VENUE_ALIASES map
     use karke).
  2. `venues` table ke naam bhi canonical form mein migrate karta hai
     (dono old wrong-seed names aur comma-variant names).
  3. Whitespace clean-up (double spaces etc.) sab venue strings par.
  4. Har step ke baad row-count report print karta hai.

Run (from project root, backend must be on PYTHONPATH):

    PYTHONPATH=. python3 backend/fix_venue_data.py

Idempotent hai — dobara chalane se kuch nahi tootega (already-canonical
rows par UPDATE ka WHERE match nahi karega, so 0 rows affected).
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_BASE_DIR = _HERE.parent
for p in (str(_HERE), str(_BASE_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from backend.database import db_session  # noqa: E402
from backend.venue_normalize import VENUE_ALIASES  # noqa: E402

# Old wrong seed names that may already be sitting in the `venues` table
# from a previous run of venue_seed_data() (fixed in pitch_engine.py, but
# existing rows need a one-time rename too).
OLD_SEED_NAME_FIXES = {
    "Rajiv Gandhi International Cricket Stadium": "Rajiv Gandhi International Stadium",
    "DY Patil Sports Academy": "Dr DY Patil Sports Academy",
}


def _run(conn, sql, params=()):
    cur = conn.cursor()
    cur.execute(sql, params)
    n = cur.rowcount
    cur.close()
    return n


def main():
    total_matches_fixed = 0
    total_venues_fixed = 0

    with db_session() as conn:
        # 1) whitespace cleanup first (collapse double/trailing spaces)
        n = _run(conn, r"""
            UPDATE matches SET venue = regexp_replace(TRIM(venue), '\s+', ' ', 'g')
            WHERE venue != regexp_replace(TRIM(venue), '\s+', ' ', 'g')
        """)
        if n:
            print(f"[whitespace cleanup] matches.venue fixed on {n} rows")

        # 2) known variant -> canonical merges on matches.venue
        for variant, canonical in VENUE_ALIASES.items():
            n = _run(
                conn,
                "UPDATE matches SET venue = %s WHERE venue = %s",
                (canonical, variant),
            )
            if n:
                print(f"[matches] '{variant}' -> '{canonical}'  ({n} rows)")
                total_matches_fixed += n

        # 3) fix old wrong seed names that may exist in `venues` table
        for old_name, canonical in OLD_SEED_NAME_FIXES.items():
            n = _run(
                conn,
                "UPDATE venues SET name = %s WHERE name = %s "
                "AND NOT EXISTS (SELECT 1 FROM venues v2 WHERE v2.name = %s)",
                (canonical, old_name, canonical),
            )
            if n:
                print(f"[venues] '{old_name}' -> '{canonical}'  ({n} rows)")
                total_venues_fixed += n
            else:
                # if canonical already exists as its own row, just drop the stale wrong one
                n2 = _run(conn, "DELETE FROM venues WHERE name = %s", (old_name,))
                if n2:
                    print(f"[venues] removed stale duplicate row '{old_name}' ({n2} rows)")

        # 4) known variant -> canonical merges on venues.name (rare, but safe)
        for variant, canonical in VENUE_ALIASES.items():
            n = _run(
                conn,
                "UPDATE venues SET name = %s WHERE name = %s "
                "AND NOT EXISTS (SELECT 1 FROM venues v2 WHERE v2.name = %s)",
                (canonical, variant, canonical),
            )
            if n:
                print(f"[venues] '{variant}' -> '{canonical}'  ({n} rows)")
                total_venues_fixed += n
            else:
                n2 = _run(conn, "DELETE FROM venues WHERE name = %s", (variant,))
                if n2:
                    print(f"[venues] removed stale duplicate row '{variant}' ({n2} rows)")

    print("\n── Summary ──")
    print(f"matches.venue rows updated : {total_matches_fixed}")
    print(f"venues rows updated/merged : {total_venues_fixed}")
    print("\nDone. Restart the backend so cached venue lists (chat_assistant.py) refresh.")


if __name__ == "__main__":
    main()
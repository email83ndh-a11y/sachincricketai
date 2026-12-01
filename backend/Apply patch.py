"""
apply_patch.py
---------------
Cricket AI project ke 3 backend files mein zaroori fixes apply karta hai:
  1. backend/database.py       -> classify_player_roles() function add
  2. backend/import_data.py    -> classify_player_roles ko import + import ke
                                    baad automatically call
  3. backend/fantasy_team.py   -> (a) role-minimum selection order fix
                                   (b) sqlite-style DB fallback query fix

Run karo project ke ROOT folder se (jahan 'backend' folder dikhta hai):
    python3 apply_patch.py
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACKEND = ROOT / "backend"


def patch_file(path: Path, replacements: list[tuple[str, str, str]]):
    """replacements = list of (description, old_str, new_str)"""
    if not path.exists():
        print(f"❌ File not found: {path}")
        sys.exit(1)

    text = path.read_text(encoding="utf-8")
    changed = False

    for desc, old, new in replacements:
        if new in text:
            print(f"⏭️  Already applied: {desc}")
            continue
        count = text.count(old)
        if count == 0:
            print(f"⚠️  SKIPPED (pattern not found — maybe already patched differently): {desc}")
            continue
        if count > 1:
            print(f"⚠️  SKIPPED (pattern found {count} times, expected 1 — please check manually): {desc}")
            continue
        text = text.replace(old, new, 1)
        changed = True
        print(f"✅ Applied: {desc}")

    if changed:
        path.write_text(text, encoding="utf-8")
        print(f"💾 Saved: {path}\n")
    else:
        print(f"ℹ️  No changes written to: {path}\n")


# ─────────────────────────────────────────────────────────────────────────
# 1. database.py — add classify_player_roles()
# ─────────────────────────────────────────────────────────────────────────
CLASSIFY_FN = '''def classify_player_roles(min_matches: int = 1) -> dict:
    """
    Har player ka role (BAT / BOWL / AR / WK) career-wide aggregated stats se
    detect karta hai, aur `players.role` update karta hai.

    Import ke baad ye zaroor chalao — warna import_data.py ka upsert_player()
    call har player ko 'BAT' hi maar deta hai (koi bowler/AR/WK signal nahi),
    jisse fantasy team builder ko sirf batsmen milte hain aur "Sirf N players
    select ho sake" wala error aata hai.

    Heuristics (per-match averages, career-wide):
      - stumpings > 0                              -> WK
      - overs/match >= 1.2  AND  balls/match >= 8   -> AR  (bowls + bats both)
      - overs/match >= 1.2                          -> BOWL
      - else                                        -> BAT
    """
    updated = {"WK": 0, "BOWL": 0, "AR": 0, "BAT": 0}
    try:
        with db_session() as conn:
            rows = _fetchall(conn, """
                SELECT player_name,
                       COUNT(DISTINCT match_id)      AS matches,
                       COALESCE(SUM(overs_bowled),0) AS overs,
                       COALESCE(SUM(balls_faced),0)  AS balls,
                       COALESCE(SUM(stumpings),0)    AS stump,
                       COALESCE(SUM(catches),0)      AS catches
                FROM player_match_stats
                GROUP BY player_name
                HAVING COUNT(DISTINCT match_id) >= %s
            """, (min_matches,))

            for r in rows:
                matches = max(int(r["matches"] or 1), 1)
                overs_pm = float(r["overs"] or 0) / matches
                balls_pm = float(r["balls"] or 0) / matches
                stump = int(r["stump"] or 0)

                if stump > 0:
                    role = "WK"
                elif overs_pm >= 1.2 and balls_pm >= 8:
                    role = "AR"
                elif overs_pm >= 1.2:
                    role = "BOWL"
                else:
                    role = "BAT"

                updated[role] += 1
                _execute(conn, "UPDATE players SET role=%s WHERE name=%s", (role, r["player_name"]))

        logger.info("classify_player_roles: %s", updated)
        return updated
    except Exception as e:
        logger.error("classify_player_roles: %s", e)
        return updated


def recalculate_all_fantasy_points() -> int:'''

database_replacements = [
    (
        "add classify_player_roles() function",
        "def recalculate_all_fantasy_points() -> int:",
        CLASSIFY_FN,
    ),
]

# ─────────────────────────────────────────────────────────────────────────
# 2. import_data.py — import + auto-call classify_player_roles
# ─────────────────────────────────────────────────────────────────────────
import_data_replacements = [
    (
        "import classify_player_roles",
        "from backend.database import (\n    db_session,",
        "from backend.database import (\n    classify_player_roles,\n    db_session,",
    ),
    (
        "auto-run classify_player_roles after import",
        '''    if summary["errors"]:
        print("\\n   Error details:")
        for r in summary["files"]:
            if r["status"] == "error":
                print(f"     \u2022 {r.get('match_id') or '?'}: {r['message']}")

    print("\\n\u2705  Done!")''',
        '''    if summary["errors"]:
        print("\\n   Error details:")
        for r in summary["files"]:
            if r["status"] == "error":
                print(f"     \u2022 {r.get('match_id') or '?'}: {r['message']}")

    if not args.dry_run and summary["imported"]:
        print("\\n   \U0001F9E0  Player roles classify ho rahe hain (BAT/BOWL/AR/WK)...")
        role_counts = classify_player_roles()
        print(f"   \u2705 Roles updated: {role_counts}")

    print("\\n\u2705  Done!")''',
    ),
]

# ─────────────────────────────────────────────────────────────────────────
# 3. fantasy_team.py — two fixes
# ─────────────────────────────────────────────────────────────────────────
fantasy_team_replacements = [
    (
        "fix role-minimum selection order (guarantee >=1 WK etc.)",
        '''    for p in must_pool:
        if len(selected) < 11 and can_add(p):
            add_player(p)

    for p in free_pool:
        if len(selected) == 11:
            break
        if can_add(p):
            add_player(p)

    # Fill minimum role constraints
    for role, (r_min, _) in rules["role_limits"].items():
        while role_count.get(role, 0) < r_min and len(selected) < 11:
            candidates = [
                p
                for p in pool
                if p["player"] not in {s["player"] for s in selected}
                and player_roles.get(p["player"], auto_detect_role(p["player"])) == role
                and can_add(p)
            ]
            if not candidates:
                break
            add_player(candidates[0])

    return selected''',
        '''    for p in must_pool:
        if len(selected) < 11 and can_add(p):
            add_player(p)

    # \u2500\u2500 Fill minimum role constraints FIRST (e.g. Dream11 needs >=1 WK,
    # >=1 AR, >=3 BAT, >=3 BOWL). If this ran only *after* a pure
    # score-based fill, all 11 slots could already be taken by the
    # highest-scoring role (e.g. all-rounders/bowlers) with zero
    # wicketkeepers picked \u2014 an invalid Dream11 team. \u2500\u2500
    for role, (r_min, _) in rules["role_limits"].items():
        while role_count.get(role, 0) < r_min and len(selected) < 11:
            candidates = [
                p
                for p in pool
                if p["player"] not in {s["player"] for s in selected}
                and player_roles.get(p["player"], auto_detect_role(p["player"])) == role
                and can_add(p)
            ]
            if not candidates:
                break
            add_player(candidates[0])

    # \u2500\u2500 Fill remaining slots by best overall score \u2500\u2500
    for p in free_pool:
        if len(selected) == 11:
            break
        if p["player"] in {s["player"] for s in selected}:
            continue
        if can_add(p):
            add_player(p)

    return selected''',
    ),
    (
        "fix sqlite-style DB fallback query -> psycopg2 style",
        '''    unscored = [p for p in all_player_names if p not in ml_scores]
    if unscored:
        try:
            placeholders = ",".join("?" * len(unscored))
            with read_session() as conn:
                rows = conn.execute(
                    f"""
                    SELECT player_name,
                           AVG(fantasy_points) as avg_fp,
                           COUNT(*) as matches
                    FROM player_match_stats
                    WHERE player_name IN ({placeholders})
                    GROUP BY player_name
                    """,
                    unscored,
                ).fetchall()
            for r in rows:
                # Weight by recency would be ideal; avg_fp is good enough
                db_scores[r["player_name"]] = float(r["avg_fp"] or 30.0)
        except Exception as e:
            logger.warning(f"DB score fetch failed: {e}")''',
        '''    unscored = [p for p in all_player_names if p not in ml_scores]
    if unscored:
        try:
            from backend.database import _fetchall
            placeholders = ",".join(["%s"] * len(unscored))
            with read_session() as conn:
                rows = _fetchall(
                    conn,
                    f"""
                    SELECT player_name,
                           AVG(fantasy_points) as avg_fp,
                           COUNT(*) as matches
                    FROM player_match_stats
                    WHERE player_name IN ({placeholders})
                    GROUP BY player_name
                    """,
                    tuple(unscored),
                )
            for r in rows:
                # Weight by recency would be ideal; avg_fp is good enough
                db_scores[r["player_name"]] = float(r["avg_fp"] or 30.0)
        except Exception as e:
            logger.warning(f"DB score fetch failed: {e}")''',
    ),
]


def main():
    print("=" * 60)
    print("Cricket AI \u2014 Applying backend fixes")
    print("=" * 60)

    print("\n[1/3] backend/database.py")
    patch_file(BACKEND / "database.py", database_replacements)

    print("[2/3] backend/import_data.py")
    patch_file(BACKEND / "import_data.py", import_data_replacements)

    print("[3/3] backend/fantasy_team.py")
    patch_file(BACKEND / "fantasy_team.py", fantasy_team_replacements)

    print("=" * 60)
    print("Done. Ab ye chalao roles ko turant fix karne ke liye:")
    print('  python3 -c "from backend.database import classify_player_roles; print(classify_player_roles())"')
    print("=" * 60)


if __name__ == "__main__":
    main()
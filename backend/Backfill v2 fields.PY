"""
backfill_v2_fields.py — One-time backfill for existing imported matches
Cricket AI Project

Ye script un matches ke liye chalta hai jo PEHLE se import ho chuke hain
(purane import_data.py se) — unke liye ye naye fields backfill karta hai
jo pehle capture nahi ho rahe the:

  - matches.gender, matches.team_type, matches.result_type,
    matches.win_method, matches.eliminator
  - player_registry table (Cricsheet ke unique player IDs)
  - innings_powerplays table (powerplay over-ranges)
  - ball_by_ball.is_super_over, ball_by_ball.is_powerplay

NAYE imports (import_data.py se) ye sab automatically capture karte hain —
ye script SIRF ek-baar purana data theek karne ke liye hai.

Usage:
    python3 backend/backfill_v2_fields.py
    python3 backend/backfill_v2_fields.py --folder data/raw_matches
    python3 backend/backfill_v2_fields.py --dry-run
"""

import argparse
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_BASE_DIR = _HERE.parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

from backend.database import db_session, init_db, run_migrations
from backend.import_data import _parse_match_meta, _parse_innings, _resolve_teams

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logger = logging.getLogger("backfill_v2")

RAW_DIR = _BASE_DIR / "data" / "raw_matches"


def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return val[0] if val else ""
    return str(val)


def backfill_file(fp: Path, dry_run: bool = False) -> dict:
    result = {"match_id": fp.stem, "status": "skipped", "message": ""}
    try:
        with open(fp, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        result["status"] = "error"
        result["message"] = f"JSON parse error: {e}"
        return result

    try:
        meta = _parse_match_meta(data, fp)
        ball_rows, player_stats, powerplay_rows = _parse_innings(meta["match_id"], data.get("innings", []))
        _resolve_teams(ball_rows, meta, player_stats)
    except Exception as e:
        result["status"] = "error"
        result["message"] = f"Parse error: {e}"
        return result

    registry = data.get("info", {}).get("registry", {}).get("people", {}) or {}
    if not isinstance(registry, dict):
        registry = {}

    if dry_run:
        result["status"] = "would_update"
        result["message"] = (
            f"gender={meta['gender']} team_type={meta['team_type']} "
            f"result_type={meta['result_type']} pp_rows={len(powerplay_rows)} "
            f"registry={len(registry)} super_over_balls={sum(1 for b in ball_rows if b['is_super_over'])}"
        )
        return result

    try:
        with db_session() as conn:
            # match_id DB mein exist karta hai ya nahi, check karo
            existing = conn.execute(
                "SELECT match_id FROM matches WHERE match_id=%s", (meta["match_id"],)
            ).fetchone()
            if not existing:
                result["status"] = "not_in_db"
                result["message"] = "Match DB mein nahi mila — pehle normal import chalao"
                return result

            # 1) matches table ke naye columns update karo
            conn.execute(
                """UPDATE matches SET gender=%s, team_type=%s, result_type=%s,
                   win_method=%s, eliminator=%s WHERE match_id=%s""",
                (meta["gender"], meta["team_type"], meta["result_type"],
                 meta["win_method"], meta["eliminator"], meta["match_id"]),
            )

            # 2) player_registry backfill (duplicate-safe via ON CONFLICT)
            reg_rows = [(name, cid, meta["match_id"]) for name, cid in registry.items() if name and cid]
            if reg_rows:
                conn.executemany(
                    "INSERT INTO player_registry (player_name,cricsheet_id,match_id) "
                    "VALUES (%s,%s,%s) ON CONFLICT (match_id,player_name) DO NOTHING",
                    reg_rows,
                )

            # 3) innings_powerplays backfill — purane run se duplicate avoid karne
            #    ke liye pehle is match ki purani rows clear karo phir fresh insert
            conn.execute("DELETE FROM innings_powerplays WHERE match_id=%s", (meta["match_id"],))
            if powerplay_rows:
                pp_rows = [
                    (meta["match_id"], r["innings_num"], r["pp_type"], r["from_over"], r["to_over"])
                    for r in powerplay_rows
                ]
                conn.executemany(
                    "INSERT INTO innings_powerplays (match_id,innings_num,pp_type,from_over,to_over) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    pp_rows,
                )

            # 4) ball_by_ball ke is_super_over / is_powerplay flags backfill
            #    (match_id,innings_num,over_num,ball_num) unique-ish key se update
            bbb_rows = [
                (b["is_super_over"], b["is_powerplay"], meta["match_id"],
                 b["innings_num"], b["over_num"], b["ball_num"])
                for b in ball_rows
            ]
            if bbb_rows:
                conn.executemany(
                    """UPDATE ball_by_ball SET is_super_over=%s, is_powerplay=%s
                       WHERE match_id=%s AND innings_num=%s AND over_num=%s AND ball_num=%s""",
                    bbb_rows,
                )

        result["status"] = "updated"
        result["message"] = f"gender={meta['gender']} result_type={meta['result_type']} registry={len(registry)}"
    except Exception as e:
        result["status"] = "error"
        result["message"] = str(e)
        logger.error(f"Backfill DB error [{fp.name}]: {e}")

    return result


def main() -> None:
    p = argparse.ArgumentParser(description="Backfill v2 fields for already-imported matches")
    p.add_argument("--folder", type=str, default=str(RAW_DIR))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--verbose", "-v", action="store_true")
    args = p.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    folder = Path(args.folder)
    if not folder.exists():
        print(f"❌ Folder not found: {folder}")
        sys.exit(1)

    if not args.dry_run:
        print("Ensuring schema (new tables/columns) ready...")
        init_db()
        run_migrations()
        print("✅ Schema ready\n")

    files = sorted(folder.rglob("*.json"))
    print(f"📂 {len(files)} JSON files found in {folder}\n")

    counts = {}
    t0 = time.time()
    not_in_db = []
    errors = []

    for idx, fp in enumerate(files, 1):
        r = backfill_file(fp, dry_run=args.dry_run)
        counts[r["status"]] = counts.get(r["status"], 0) + 1
        if r["status"] == "not_in_db":
            not_in_db.append(r["match_id"])
        if r["status"] == "error":
            errors.append((r["match_id"], r["message"]))

        if idx % 500 == 0 or idx == len(files):
            elapsed = time.time() - t0
            rate = idx / max(elapsed, 0.001)
            print(f"  [{idx}/{len(files)}]  {counts}  ({rate:.1f} files/s)")

    print("\n" + "═" * 50)
    print("📊 BACKFILL SUMMARY")
    print("═" * 50)
    for status, n in counts.items():
        print(f"   {status}: {n}")
    print(f"   time: {round(time.time() - t0, 1)}s")

    if not_in_db:
        print(f"\n⚠️  {len(not_in_db)} matches DB mein nahi mile (pehle normal import zaroor kar liya ho — "
              f"agar ye number bada hai to --folder path check karo)")
    if errors:
        print(f"\n❌ {len(errors)} errors — pehle 5:")
        for mid, msg in errors[:5]:
            print(f"   • {mid}: {msg}")

    print("\n✅ Done!")


if __name__ == "__main__":
    main()
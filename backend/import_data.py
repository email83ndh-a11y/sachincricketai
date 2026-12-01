"""
import_data.py — Data Import Pipeline v2.0
Cricket AI Project
"""

import argparse
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# ─────────────────────────────────────────────────────────────────────────────
# PATH SETUP
# ─────────────────────────────────────────────────────────────────────────────

_HERE = Path(__file__).resolve().parent   # backend/
_BASE_DIR = _HERE.parent                  # cricket-ai/

if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_BASE_DIR) not in sys.path:
    sys.path.insert(0, str(_BASE_DIR))

from backend.database import (
    db_session,
    db_stats,
    get_data_validation_report,
    init_db,
    insert_ball,
    insert_innings_powerplays,
    insert_match,
    insert_player_registry,
    run_migrations,
    upsert_player,
    upsert_player_match_stats,
    upsert_venue,
    wipe_match_data,
)
from backend.venue_normalize import normalize_venue

# ─────────────────────────────────────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_RAW_DIR = _BASE_DIR / "data" / "raw_matches"
RAW_DIR = DEFAULT_RAW_DIR

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logger = logging.getLogger("import_data")

# ─────────────────────────────────────────────────────────────────────────────
# HELPERS
# ─────────────────────────────────────────────────────────────────────────────

def _safe_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return val[0] if val else ""
    return str(val)


def _parse_match_meta(data: dict, filepath: Path) -> dict:
    info = data.get("info", {})
    teams = info.get("teams", ["", ""])
    dates = info.get("dates", [""])

    event = info.get("event", {})
    season_raw = info.get("season", "")
    event_name = _safe_str(event.get("name", "")) if isinstance(event, dict) else ""
    season = event_name or (f"IPL {season_raw}" if season_raw else "Unknown")

    stage = ""
    if isinstance(event, dict):
        stage = _safe_str(event.get("stage", ""))
    is_playoff = 1 if any(
        kw in stage.lower()
        for kw in ["final", "qualifier", "eliminator", "playoff", "semi"]
    ) else 0

    toss = info.get("toss", {})
    outcome = info.get("outcome", {})
    winner = _safe_str(outcome.get("winner", ""))
    win_by = outcome.get("by", {}) if isinstance(outcome, dict) else {}
    win_runs = int(win_by.get("runs", 0)) if isinstance(win_by, dict) else 0
    win_wkts = int(win_by.get("wickets", 0)) if isinstance(win_by, dict) else 0

    # result_type: 'normal' | 'tie' | 'no result'  (Cricsheet outcome.result)
    result_type = _safe_str(outcome.get("result", "")) or "normal"
    # win_method: D/L, VJD etc — jab match reduced-overs se decide hua ho
    win_method = _safe_str(outcome.get("method", ""))
    # eliminator/bowl-out winner — jab league-stage tie ka super-over bhi tie ho
    eliminator = _safe_str(outcome.get("eliminator", "") or outcome.get("bowl_out", ""))

    gender = _safe_str(info.get("gender", "")) or "male"
    team_type = _safe_str(info.get("team_type", "")) or "international"

    pom_raw = info.get("player_of_match", [])
    pom = pom_raw[0] if isinstance(pom_raw, list) and pom_raw else _safe_str(pom_raw)

    officials = info.get("officials", {})
    umpires = officials.get("umpires", []) if isinstance(officials, dict) else info.get("umpires", [])
    tv_ump = officials.get("tv_umpires", []) if isinstance(officials, dict) else []
    referee = officials.get("match_referees", []) if isinstance(officials, dict) else []

    t1 = teams[0] if len(teams) > 0 else "TeamA"
    t2 = teams[1] if len(teams) > 1 else "TeamB"
    date0 = dates[0] if dates else "0000-00-00"

    return {
        "match_id":        filepath.stem,
        "date":            date0,
        "season":          season,
        "venue":           normalize_venue(_safe_str(info.get("venue", ""))),
        "city":            _safe_str(info.get("city", "")),
        "match_type":      _safe_str(info.get("match_type", "T20")),
        "stage":           stage,
        "is_playoff":      is_playoff,
        "team1":           t1,
        "team2":           t2,
        "toss_winner":     _safe_str(toss.get("winner", "")),
        "toss_decision":   _safe_str(toss.get("decision", "")),
        "winner":          winner,
        "win_by_runs":     win_runs,
        "win_by_wickets":  win_wkts,
        "player_of_match": pom,
        "umpire1":         umpires[0] if len(umpires) > 0 else "",
        "umpire2":         umpires[1] if len(umpires) > 1 else "",
        "tv_umpire":       tv_ump[0] if tv_ump else "",
        "match_referee":   referee[0] if referee else "",
        "gender":          gender,
        "team_type":       team_type,
        "result_type":     result_type,
        "win_method":      win_method,
        "eliminator":      eliminator,
    }


def _powerplay_ranges(innings: dict) -> list:
    """
    innings.powerplays se [(from_over_floor, to_over_floor, pp_type), ...] nikaalo.
    Cricsheet 'from'/'to' ball-decimal format mein deta hai (jaise 0.1 se 5.8) —
    hum sirf over-level precision use karte hain (ball-fraction ignore),
    kyunki powerplay boundaries hamesha whole-over pe hi align hote hain.
    """
    out = []
    for pp in innings.get("powerplays", []) or []:
        if not isinstance(pp, dict):
            continue
        try:
            frm = float(pp.get("from", 0))
            to = float(pp.get("to", 0))
        except (TypeError, ValueError):
            continue
        out.append((int(frm), int(to), _safe_str(pp.get("type", "mandatory")) or "mandatory"))
    return out


def _parse_innings(match_id: str, innings_list: list) -> tuple:
    ball_rows: List[dict] = []
    player_stats: Dict[str, dict] = {}
    powerplay_rows: List[dict] = []

    def _ps(name: str, team: str) -> dict:
        if name not in player_stats:
            player_stats[name] = {
                "match_id":          match_id,
                "player_name":       name,
                "team":              team,
                "runs":              0,
                "balls_faced":       0,
                "fours":             0,
                "sixes":             0,
                "got_out":           0,
                "wickets":           0,
                "runs_conceded":     0,
                "legal_balls_bowled":0,
                "maidens":           0,
                "dot_balls":         0,
                "wides_bowled":      0,
                "noballs_bowled":    0,
                "catches":           0,
                "stumpings":         0,
                "run_outs":          0,
            }
        return player_stats[name]

    for inn_idx, innings in enumerate(innings_list):
        if not isinstance(innings, dict):
            continue

        batting_team = _safe_str(innings.get("team", ""))
        is_super_over = bool(innings.get("super_over", False))

        pp_ranges = _powerplay_ranges(innings)
        for frm, to, pp_type in pp_ranges:
            powerplay_rows.append({
                "innings_num": inn_idx + 1, "pp_type": pp_type,
                "from_over": frm, "to_over": to,
            })

        def _in_powerplay(ov: int) -> bool:
            return any(frm <= ov <= to for frm, to, _ in pp_ranges)

        for over_data in innings.get("overs", []):
            if not isinstance(over_data, dict):
                continue

            over_num = int(over_data.get("over", 0))
            deliveries = over_data.get("deliveries", [])

            over_runs_bat   = 0
            over_wide_runs  = 0
            over_bowler     = ""
            over_legal_balls = 0

            for ball_idx, delivery in enumerate(deliveries):
                if not isinstance(delivery, dict):
                    continue

                batsman     = _safe_str(delivery.get("batter", ""))
                non_striker = _safe_str(delivery.get("non_striker", ""))
                bowler      = _safe_str(delivery.get("bowler", ""))
                if not over_bowler:
                    over_bowler = bowler

                runs_d      = delivery.get("runs", {})
                runs_bat    = int(runs_d.get("batter", 0))   if isinstance(runs_d, dict) else 0
                runs_extras = int(runs_d.get("extras", 0))   if isinstance(runs_d, dict) else 0
                runs_total  = int(runs_d.get("total", runs_bat + runs_extras)) if isinstance(runs_d, dict) else (runs_bat + runs_extras)

                extras     = delivery.get("extras", {}) or {}
                is_wide    = 1 if "wides"   in extras else 0
                is_noball  = 1 if "noballs" in extras else 0
                is_bye     = 1 if "byes"    in extras else 0
                is_legbye  = 1 if "legbyes" in extras else 0

                is_boundary = 1 if runs_bat == 4 else 0
                is_six      = 1 if runs_bat == 6 else 0

                wickets_list  = delivery.get("wickets", []) or []
                is_wicket     = 0
                wicket_kind   = ""
                wicket_player = ""
                fielder_name  = ""

                if wickets_list:
                    wkt = wickets_list[0] if isinstance(wickets_list, list) else wickets_list
                    if isinstance(wkt, dict):
                        is_wicket     = 1
                        wicket_kind   = _safe_str(wkt.get("kind", ""))
                        wicket_player = _safe_str(wkt.get("player_out", ""))
                        fielders = wkt.get("fielders", []) or []
                        if fielders:
                            f0 = fielders[0]
                            fielder_name = _safe_str(f0.get("name", "") if isinstance(f0, dict) else f0)

                ball_rows.append({
                    "match_id":     match_id,
                    "innings_num":  inn_idx + 1,
                    "batting_team": batting_team,
                    "bowling_team": "",
                    "over_num":     over_num,
                    "ball_num":     ball_idx,
                    "batsman":      batsman,
                    "non_striker":  non_striker,
                    "bowler":       bowler,
                    "runs_batsman": runs_bat,
                    "runs_extras":  runs_extras,
                    "runs_total":   runs_total,
                    "is_wide":      is_wide,
                    "is_noball":    is_noball,
                    "is_bye":       is_bye,
                    "is_legbye":    is_legbye,
                    "is_boundary":  is_boundary,
                    "is_six":       is_six,
                    "is_wicket":    is_wicket,
                    "wicket_kind":  wicket_kind,
                    "wicket_player":wicket_player,
                    "fielder":      fielder_name,
                    "is_super_over": is_super_over,
                    "is_powerplay": _in_powerplay(over_num),
                })

                # Super-over deliveries match ke asli batting/bowling/fielding
                # stats mein count nahi hone chahiye — warna player_match_stats
                # (runs/wickets/fantasy points) super-over runs se inflate ho
                # jaata hai. Ball_by_ball mein row phir bhi save hoti hai
                # (is_super_over=True ke saath) taaki data lost na ho.
                if is_super_over:
                    continue

                # Batting stats
                if batsman:
                    bs = _ps(batsman, batting_team)
                    if not is_wide:
                        bs["balls_faced"] += 1
                    bs["runs"] += runs_bat
                    if is_boundary and not is_six:
                        bs["fours"] += 1
                    if is_six:
                        bs["sixes"] += 1
                    if is_wicket and wicket_player == batsman:
                        bs["got_out"] = 1

                # Bowling stats
                if bowler:
                    bwl = _ps(bowler, "")
                    if not is_wide and not is_noball:
                        bwl["legal_balls_bowled"] += 1
                        over_legal_balls += 1
                        if runs_bat == 0 and extras.get("wides", 0) == 0 and extras.get("noballs", 0) == 0:
                            bwl["dot_balls"] += 1
                    if is_wide:
                        bwl["wides_bowled"] += 1
                        over_wide_runs += extras.get("wides", 0)
                    if is_noball:
                        bwl["noballs_bowled"] += 1
                    bwl["runs_conceded"] += runs_bat + extras.get("wides", 0) + extras.get("noballs", 0)
                    if is_wicket and wicket_kind not in ("run out", "retired hurt", "obstructing the field"):
                        bwl["wickets"] += 1
                    over_runs_bat += runs_bat

                # Fielding stats
                if is_wicket and fielder_name:
                    fs = _ps(fielder_name, "")
                    if wicket_kind == "caught":
                        fs["catches"] += 1
                    elif wicket_kind == "stumped":
                        fs["stumpings"] += 1
                    elif wicket_kind == "run out":
                        fs["run_outs"] += 1

            # Maiden: no runs off bat AND no wides in this over
            if over_bowler and over_legal_balls >= 6 and over_runs_bat == 0 and over_wide_runs == 0:
                if over_bowler in player_stats:
                    player_stats[over_bowler]["maidens"] += 1

    # legal_balls → overs_bowled (X.Y)
    for ps in player_stats.values():
        lb = ps.pop("legal_balls_bowled", 0)
        ps["overs_bowled"] = round(lb // 6 + (lb % 6) / 10, 1)

    return ball_rows, player_stats, powerplay_rows


def _resolve_teams(ball_rows: list, match_meta: dict, player_stats: dict) -> None:
    t1 = match_meta["team1"]
    t2 = match_meta["team2"]

    for row in ball_rows:
        if not row["bowling_team"]:
            row["bowling_team"] = t2 if row["batting_team"] == t1 else t1

    name_team: Dict[str, str] = {}
    for row in ball_rows:
        for key, team_key in [("batsman", "batting_team"), ("bowler", "bowling_team")]:
            n = row[key]
            t = row[team_key]
            if n and t and n not in name_team:
                name_team[n] = t

    for ps in player_stats.values():
        if not ps["team"] and ps["player_name"] in name_team:
            ps["team"] = name_team[ps["player_name"]]


# ─────────────────────────────────────────────────────────────────────────────
# SINGLE FILE IMPORT
# ─────────────────────────────────────────────────────────────────────────────

def import_file(
    filepath: Path,
    dry_run: bool = False,
    season_filter: Optional[str] = None,
    match_type_filter: Optional[str] = None,
) -> dict:
    result = {"match_id": "", "status": "error", "balls": 0, "players": 0, "message": ""}

    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        result["message"] = f"JSON parse error: {e}"
        return result

    try:
        meta = _parse_match_meta(data, filepath)
    except Exception as e:
        result["message"] = f"Meta parse error: {e}"
        return result

    result["match_id"] = meta["match_id"]

    if season_filter and meta["season"] != season_filter:
        result["status"] = "skipped"
        result["message"] = f"Season: {meta['season']}"
        return result

    if match_type_filter and meta["match_type"].upper() != match_type_filter.upper():
        result["status"] = "skipped"
        result["message"] = f"Type: {meta['match_type']}"
        return result

    ball_rows, player_stats, powerplay_rows = _parse_innings(meta["match_id"], data.get("innings", []))
    _resolve_teams(ball_rows, meta, player_stats)

    registry = data.get("info", {}).get("registry", {}).get("people", {}) or {}
    if not isinstance(registry, dict):
        registry = {}

    result["balls"]   = len(ball_rows)
    result["players"] = len(player_stats)

    if dry_run:
        result["status"]  = "imported"
        result["message"] = "[DRY-RUN] No DB writes."
        return result

    try:
        # insert_match and upsert_player manage their own db_session internally
        if not insert_match(meta):
            raise RuntimeError(f"Could not save match metadata for {meta['match_id']}")
        if not upsert_venue({
            "name": meta["venue"],
            "city": meta.get("city", ""),
            "country": "India",
        }):
            raise RuntimeError(f"Could not save venue for {meta['match_id']}")

        for ps in player_stats.values():
            if not upsert_player({"name": ps["player_name"], "team": ps.get("team", "")}):
                raise RuntimeError(f"Could not save player master row: {ps['player_name']}")

        # Replace match-scoped rows atomically so retries and corrected source
        # files cannot accumulate duplicate deliveries or stale player stats.
        with db_session() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s)::bigint)",
                (meta["match_id"],),
            )
            for table in (
                "ball_by_ball",
                "player_match_stats",
                "player_registry",
                "innings_powerplays",
            ):
                conn.execute(f"DELETE FROM {table} WHERE match_id=%s", (meta["match_id"],))
            for ps in player_stats.values():
                upsert_player_match_stats(conn, ps)
            for ball in ball_rows:
                insert_ball(conn, ball)
            insert_player_registry(conn, meta["match_id"], registry)
            insert_innings_powerplays(conn, meta["match_id"], powerplay_rows)

        result["status"]  = "imported"
        result["message"] = f"balls={len(ball_rows)}, players={len(player_stats)}"
    except Exception as e:
        result["status"]  = "error"
        result["message"] = str(e)
        logger.error(f"DB error [{filepath.name}]: {e}")

    return result


# ─────────────────────────────────────────────────────────────────────────────
# BULK IMPORT
# ─────────────────────────────────────────────────────────────────────────────

def import_folder(
    folder: Path = RAW_DIR,
    dry_run: bool = False,
    season_filter: Optional[str] = None,
    match_type_filter: Optional[str] = None,
) -> dict:
    files = sorted(folder.rglob("*.json"))
    if not files:
        logger.warning(f"No JSON files in: {folder}")
        return {
            "total": 0, "imported": 0, "skipped": 0, "duplicates": 0,
            "errors": 0, "files": [],
        }

    logger.info(f"📂  {len(files)} JSON files found in {folder}")
    counts = {"imported": 0, "skipped": 0, "duplicates": 0, "errors": 0}
    file_results = []
    seen_match_ids: dict[str, str] = {}
    t0 = time.time()

    for idx, fp in enumerate(files, 1):
        try:
            with open(fp, "r", encoding="utf-8") as source_file:
                source_data = json.load(source_file)
            match_id = _parse_match_meta(source_data, fp)["match_id"]
        except Exception:
            r = import_file(
                fp,
                dry_run=dry_run,
                season_filter=season_filter,
                match_type_filter=match_type_filter,
            )
        else:
            if match_id in seen_match_ids:
                r = {
                    "match_id": match_id,
                    "status": "duplicate",
                    "balls": 0,
                    "players": 0,
                    "message": f"Duplicate match ID; first found in {seen_match_ids[match_id]}",
                }
            else:
                seen_match_ids[match_id] = fp.name
                r = import_file(
                    fp,
                    dry_run=dry_run,
                    season_filter=season_filter,
                    match_type_filter=match_type_filter,
                )
        count_key = "duplicates" if r["status"] == "duplicate" else r["status"]
        counts[count_key] = counts.get(count_key, 0) + 1
        file_results.append(r)

        if idx % 50 == 0 or idx == len(files):
            elapsed = time.time() - t0
            rate = idx / max(elapsed, 0.001)
            logger.info(
                f"  [{idx}/{len(files)}]  "
                f"imported={counts['imported']}  skipped={counts['skipped']}  "
                f"duplicates={counts['duplicates']}  errors={counts['errors']}  "
                f"({rate:.1f} files/s)"
            )

    if not dry_run and counts["imported"] > 0:
        try:
            from backend.database import backfill_player_roles
            role_result = backfill_player_roles()
            logger.info(
                "Role backfill: WK=%s BOWL=%s AR=%s",
                role_result.get("wk"), role_result.get("bowl"), role_result.get("ar"),
            )
        except Exception as e:
            logger.warning(f"Role backfill skipped: {e}")

    return {
        "total":    len(files),
        "imported": counts["imported"],
        "skipped":  counts["skipped"],
        "duplicates": counts["duplicates"],
        "errors":   counts["errors"],
        "time_sec": round(time.time() - t0, 1),
        "files":    file_results,
    }


# ─────────────────────────────────────────────────────────────────────────────
# PROGRAMMATIC API
# ─────────────────────────────────────────────────────────────────────────────

def import_from_dict(data: dict, dry_run: bool = False) -> dict:
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".json", mode="w", delete=False) as tmp:
        json.dump(data, tmp)
        tmp_path = Path(tmp.name)
    try:
        return import_file(tmp_path, dry_run=dry_run)
    finally:
        tmp_path.unlink(missing_ok=True)


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def _maybe_auto_retrain(
    imported_matches: int,
    season_filter: Optional[str],
    match_type_filter: Optional[str],
    force: bool = False,
) -> Optional[dict]:
    enabled = force or os.getenv("AUTO_RETRAIN_ON_IMPORT", "").strip().lower() in {
        "1", "true", "yes", "on"
    }
    if not enabled:
        return None

    try:
        min_matches = max(1, int(os.getenv("AUTO_RETRAIN_MIN_MATCHES", "10")))
    except ValueError as exc:
        raise ValueError("AUTO_RETRAIN_MIN_MATCHES must be a positive integer.") from exc

    if imported_matches < min_matches:
        return {
            "status": "skipped",
            "reason": f"{imported_matches} imported matches; {min_matches} required",
        }

    if season_filter and (
        "ipl" in season_filter.casefold()
        or "indian premier league" in season_filter.casefold()
    ):
        formats = ["IPL"]
    elif match_type_filter:
        normalized_type = match_type_filter.strip().upper()
        format_key = {
            "ODI": "ODI",
            "TEST": "TEST",
            "TESTS": "TEST",
            "T20": "T20",
            "T20I": "T20",
        }.get(normalized_type)
        formats = [format_key] if format_key else ["IPL", "T20", "ODI", "TEST"]
    elif season_filter:
        formats = ["T20"]
    else:
        formats = ["IPL", "T20", "ODI", "TEST"]

    from backend.train_real import train_one_format

    results = {}
    for format_key in formats:
        logger.info("Auto-retraining %s model after importing %d matches", format_key, imported_matches)
        results[format_key] = train_one_format(
            format_key=format_key,
            min_innings=5,
            do_eval=True,
            test_frac=0.15,
        )

    trained = [format_key for format_key, succeeded in results.items() if succeeded]
    skipped = [format_key for format_key, succeeded in results.items() if not succeeded]
    if not trained:
        raise RuntimeError(
            "Auto-retraining ran but no model had enough data to train. "
            f"Formats skipped: {', '.join(skipped)}"
        )
    if skipped:
        logger.warning("Auto-retraining skipped formats with insufficient data: %s", ", ".join(skipped))
    return {"status": "trained", "trained_formats": trained, "skipped_formats": skipped}


def _report_auto_retrain(result: Optional[dict]) -> None:
    if result is None:
        return
    print(f"   🤖 Model retraining: {result['status']}")
    if result["status"] == "skipped":
        print(f"      {result['reason']}")
    else:
        print(f"      trained={', '.join(result['trained_formats']) or 'none'}")
        if result["skipped_formats"]:
            print(f"      insufficient data={', '.join(result['skipped_formats'])}")

def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Cricket AI — Cricsheet JSON Data Importer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 backend/import_data.py
  python3 backend/import_data.py --file data/raw_matches/ipl_male_json/1234567.json
  python3 backend/import_data.py --season "Indian Premier League"
  python3 backend/import_data.py --match-type T20 --dry-run
        """,
    )
    p.add_argument("--file",       type=str, default=None, help="Single JSON file ka path")
    p.add_argument("--folder",     type=str, default=str(RAW_DIR), help=f"Folder (default: {RAW_DIR})")
    p.add_argument("--season",     type=str, default=None, help='Season filter e.g. "Indian Premier League"')
    p.add_argument("--match-type", type=str, default=None, help="T20 / ODI / Test")
    p.add_argument("--dry-run",    action="store_true", help="Parse only, no DB writes")
    p.add_argument("--validate-db", action="store_true", help="Generate a read-only database quality report and exit")
    p.add_argument("--report", type=Path, default=None, help="Write the import or database validation report as JSON")
    p.add_argument("--verbose","-v", action="store_true", help="Debug logging")
    p.add_argument("--wipe",       action="store_true",
                    help="Import se pehle purana match data (matches/ball_by_ball/"
                         "player_match_stats/players) poora clear karo. Use this for "
                         "a clean reimport so old + new data don't mix.")
    p.add_argument("--yes","-y",   action="store_true", help="--wipe ke confirmation prompt ko skip karo")
    p.add_argument(
        "--auto-retrain",
        action="store_true",
        help="After a successful import, retrain applicable format models (minimum-match threshold still applies).",
    )
    return p


def _write_report(report: dict, report_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    if args.validate_db and args.dry_run:
        parser.error("--validate-db cannot be combined with --dry-run")

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    print("\n🏏  Cricket AI — Data Importer v2.0")
    if args.dry_run:
        print("    ⚠️  DRY-RUN mode — koi DB write nahi hogi\n")

    if not args.dry_run:
        print("    Initialising database …")
        init_db()
        run_migrations()
        print("    ✅ Database ready\n")

    if args.validate_db:
        report = get_data_validation_report()
        if args.report:
            _write_report(report, args.report)
            print(f"   Validation report written: {args.report}")
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str))
        return

    if args.wipe:
        if args.dry_run:
            print("    ⚠️  --wipe ko --dry-run ke saath ignore kiya (dry-run mein DB write hi nahi hoti)\n")
        else:
            before = db_stats()
            print("    ⚠️  --wipe diya gaya hai. Yeh SAARA match data delete kar dega:")
            print(f"        matches={before.get('total_matches')}  "
                  f"deliveries={before.get('total_deliveries')}  "
                  f"players={before.get('total_players')}")
            print("        (venues/pitch-seed data touch nahi hoga)")
            if not args.yes:
                ans = input("    Confirm karo (type 'yes' to proceed): ").strip().lower()
                if ans != "yes":
                    print("    ❌ Cancelled — koi data delete nahi hua.\n")
                    sys.exit(0)
            result = wipe_match_data(confirm=True)
            if not result.get("wiped"):
                print(f"    ❌ Wipe fail hua: {result.get('message') or result.get('error')}\n")
                sys.exit(1)
            print("    ✅ Purana data clear ho gaya. Fresh import shuru ho raha hai...\n")

    if args.file:
        fp = Path(args.file)
        if not fp.exists():
            print(f"❌ File not found: {fp}")
            sys.exit(1)
        r = import_file(fp, dry_run=args.dry_run, season_filter=args.season, match_type_filter=args.match_type)
        file_report = {
            "total": 1,
            "imported": int(r["status"] == "imported"),
            "skipped": int(r["status"] == "skipped"),
            "duplicates": 0,
            "errors": int(r["status"] == "error"),
            "files": [r],
        }
        if args.report:
            _write_report(file_report, args.report)
            print(f"   Import report written: {args.report}")
        icon = (
            "✅" if r["status"] == "imported" else
            "🔁" if r["status"] == "duplicate" else
            "⏭️" if r["status"] == "skipped" else "❌"
        )
        print(f"\n{icon} [{r['status'].upper()}]  match_id={r['match_id']}")
        print(f"   balls={r['balls']}  players={r['players']}")
        print(f"   {r['message']}\n")
        if not args.dry_run and r["status"] == "imported":
            from backend.database import backfill_player_roles
            backfill_player_roles()
            try:
                retrain = _maybe_auto_retrain(
                    1, args.season, args.match_type, force=args.auto_retrain
                )
                _report_auto_retrain(retrain)
            except Exception as exc:
                logger.exception("Import succeeded but automatic model retraining failed.")
                print(f"❌ Import succeeded, but model retraining failed: {exc}")
                sys.exit(1)
        sys.exit(0 if r["status"] != "error" else 1)

    folder = Path(args.folder)
    if not folder.exists():
        print(f"\n⚠️  Folder not found: {folder}")
        print("   Cricsheet se JSON files download karo:")
        print("   https://cricsheet.org/downloads/ipl_male_json.zip")
        print(f"   Unzip → {folder}\n")
        sys.exit(1)

    summary = import_folder(folder, dry_run=args.dry_run, season_filter=args.season, match_type_filter=args.match_type)
    if args.report:
        _write_report(summary, args.report)
        print(f"   Import report written: {args.report}")

    print("\n" + "═" * 50)
    print("📊  IMPORT SUMMARY")
    print("═" * 50)
    print(f"   Total files  : {summary['total']}")
    print(f"   ✅ Imported  : {summary['imported']}")
    print(f"   ⏭️  Skipped   : {summary['skipped']}")
    print(f"   🔁 Duplicates : {summary['duplicates']}")
    print(f"   ❌ Errors    : {summary['errors']}")
    print(f"   ⏱️  Time      : {summary.get('time_sec', 0)}s")

    if summary["errors"]:
        print("\n   Error details:")
        for r in summary["files"]:
            if r["status"] == "error":
                print(f"     • {r.get('match_id') or '?'}: {r['message']}")

    try:
        retrain = _maybe_auto_retrain(
            summary["imported"], args.season, args.match_type, force=args.auto_retrain
        )
        _report_auto_retrain(retrain)
    except Exception as exc:
        logger.exception("Import completed but automatic model retraining failed.")
        print(f"❌ Import completed, but model retraining failed: {exc}")
        sys.exit(1)

    print("\n✅  Done!")
    print("   uvicorn backend.api:app --reload\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Scheduled PostgreSQL backup, retention, and isolated restore smoke test."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import database

BACKUP_DIR = ROOT / "database" / "backups"


def _client_env() -> dict[str, str]:
    env = os.environ.copy()
    if database.DB_PASSWORD:
        env["PGPASSWORD"] = database.DB_PASSWORD
    return env


def _run(command: list[str], *, timeout: int = 1800) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        command,
        env=_client_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Command failed: {command[0]}")
    return result


def cleanup_old_backups(backup_dir: Path, retention_days: int) -> int:
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    removed = 0
    for path in backup_dir.glob("cricket_*.sql"):
        if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff:
            path.unlink()
            removed += 1
    return removed


def latest_backup(backup_dir: Path) -> Path:
    backups = sorted(
        backup_dir.glob("cricket_*.sql"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if not backups:
        raise FileNotFoundError(f"No SQL backups found in {backup_dir}")
    return backups[0]


def verify_restore(backup_path: Path) -> int:
    """Restore a plain SQL dump into a newly-created disposable database."""
    backup_path = backup_path.resolve()
    if not backup_path.is_file() or backup_path.stat().st_size == 0:
        raise ValueError(f"Backup is missing or empty: {backup_path}")
    if backup_path.suffix.lower() != ".sql":
        raise ValueError("Restore smoke tests currently accept plain .sql backups only")

    restore_db = f"cricket_restore_check_{uuid.uuid4().hex}"
    if restore_db == database.DB_NAME:
        raise RuntimeError("Refusing to use the configured database as a restore target")
    common = [
        "--host", database.DB_HOST,
        "--port", str(database.DB_PORT),
        "--username", database.DB_USER,
    ]
    created = False
    try:
        _run(["createdb", *common, restore_db], timeout=120)
        created = True
        _run(
            [
                "psql", *common, "--dbname", restore_db,
                "--set", "ON_ERROR_STOP=1",
                "--file", str(backup_path),
            ],
            timeout=1800,
        )
        result = _run(
            [
                "psql", *common, "--dbname", restore_db,
                "--tuples-only", "--no-align",
                "--command",
                "SELECT COUNT(*) FROM information_schema.tables "
                "WHERE table_schema = 'public'",
            ],
            timeout=120,
        )
        table_count = int(result.stdout.strip())
        if table_count < 1:
            raise RuntimeError("Restore completed but produced no public tables")
        return table_count
    finally:
        if created:
            _run(["dropdb", *common, "--if-exists", restore_db], timeout=120)


def run_backup(retention_days: int) -> Path:
    if retention_days < 1:
        raise ValueError("retention_days must be at least 1")
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    previous_cwd = Path.cwd()
    try:
        os.chdir(ROOT)
        result = database.backup_db()
    finally:
        os.chdir(previous_cwd)
    if not result.endswith(".sql"):
        raise RuntimeError(f"Database backup failed: {result}")
    path = Path(result)
    if not path.is_absolute():
        path = (ROOT / path).resolve()
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError(f"Database backup did not produce a non-empty SQL dump: {result}")
    removed = cleanup_old_backups(BACKUP_DIR, retention_days)
    print(f"Backup verified: {path} ({path.stat().st_size} bytes); old backups removed: {removed}")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--retention-days", type=int, default=30)
    parser.add_argument(
        "--restore-test",
        nargs="?",
        const="latest",
        metavar="BACKUP.sql",
        help="restore a selected backup, or the latest backup, to a disposable database",
    )
    args = parser.parse_args()

    if args.restore_test is not None:
        source = latest_backup(BACKUP_DIR) if args.restore_test == "latest" else Path(args.restore_test)
        count = verify_restore(source)
        print(f"Restore test passed: {source} ({count} public tables)")
        return 0

    run_backup(args.retention_days)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"Database maintenance failed: {exc}", file=sys.stderr)
        raise SystemExit(1)

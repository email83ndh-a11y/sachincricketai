from datetime import datetime, timedelta, timezone

import pytest

from scripts import database_maintenance as maintenance


def test_cleanup_removes_only_expired_project_backups(tmp_path):
    expired = tmp_path / "cricket_old.sql"
    recent = tmp_path / "cricket_recent.sql"
    unrelated = tmp_path / "other.sql"
    for path in (expired, recent, unrelated):
        path.write_text("backup")
    old_timestamp = (datetime.now(timezone.utc) - timedelta(days=40)).timestamp()
    expired.touch()
    import os

    os.utime(expired, (old_timestamp, old_timestamp))

    assert maintenance.cleanup_old_backups(tmp_path, retention_days=30) == 1
    assert not expired.exists()
    assert recent.exists()
    assert unrelated.exists()


def test_cleanup_rejects_non_positive_retention(tmp_path):
    with pytest.raises(ValueError, match="at least 1"):
        maintenance.cleanup_old_backups(tmp_path, retention_days=0)


def test_restore_test_rejects_missing_or_empty_backup(tmp_path):
    empty_backup = tmp_path / "empty.sql"
    empty_backup.touch()

    with pytest.raises(ValueError, match="missing or empty"):
        maintenance.verify_restore(empty_backup)

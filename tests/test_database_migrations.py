import os

import pytest

from backend import database
from backend.payment import ensure_payments_table
from scripts import database_maintenance as maintenance
from tests.conftest import requires_db


requires_disposable_db = pytest.mark.skipif(
    os.getenv("CI") != "true",
    reason="PostgreSQL schema tests run only in the isolated CI database"
)


@requires_disposable_db
@requires_db
def test_schema_initialization_and_migrations_are_idempotent():
    database.init_db()
    database.run_migrations()
    database.init_db()
    assert ensure_payments_table()

    with database.read_session() as conn:
        audit_table = database._fetchone(
            conn,
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name='audit_log'",
        )
        accuracy_column = database._fetchone(
            conn,
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='prediction_log' "
            "AND column_name='predicted_batting_pts'",
        )
        audit_index = database._fetchone(
            conn,
            "SELECT 1 FROM pg_indexes WHERE schemaname='public' "
            "AND indexname='idx_audit_log_created'",
        )
        payments_table = database._fetchone(
            conn,
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_schema='public' AND table_name='payments'",
        )

    assert audit_table
    assert accuracy_column
    assert audit_index
    assert payments_table
    report = database.get_data_validation_report()
    assert report["total_matches"] >= 0
    assert "ipl_season_coverage" in report


@requires_disposable_db
@requires_db
def test_restore_smoke_test_uses_and_drops_a_disposable_database(tmp_path, monkeypatch):
    backup = tmp_path / "restore-smoke.sql"
    backup.write_text(
        "CREATE TABLE public.restore_smoke_test (id integer PRIMARY KEY);\n"
        "INSERT INTO public.restore_smoke_test VALUES (1);\n"
    )
    calls = []
    real_run = maintenance._run

    def tracking_run(command, **kwargs):
        calls.append(command)
        return real_run(command, **kwargs)

    monkeypatch.setattr(maintenance, "_run", tracking_run)
    assert maintenance.verify_restore(backup) == 1
    assert calls[0][0] == "createdb"
    assert calls[1][0] == "psql"
    assert calls[2][0] == "psql"
    assert calls[3][0] == "dropdb"
    assert calls[0][-1] == calls[3][-1]

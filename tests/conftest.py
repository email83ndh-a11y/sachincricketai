"""
conftest.py — Shared pytest fixtures and markers.

Provides:
  - `requires_db` mark: skip tests when PostgreSQL is not reachable.
  - `db_available` fixture: boolean True/False.
"""

import pytest
import psycopg2


def _check_db() -> bool:
    """Return True if the PostgreSQL instance is reachable."""
    try:
        from backend.database import DB_HOST, DB_PORT, DB_NAME, DB_USER, DB_PASSWORD
    except Exception:
        # Fallback: read .env or use defaults
        import os
        DB_HOST = os.getenv("DB_HOST", "localhost")
        DB_PORT = int(os.getenv("DB_PORT", "5432"))
        DB_NAME = os.getenv("DB_NAME", "cricket_ai")
        DB_USER = os.getenv("DB_USER", "cricket_user")
        DB_PASSWORD = os.getenv("DB_PASSWORD", "")

    try:
        conn = psycopg2.connect(
            host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
            user=DB_USER, password=DB_PASSWORD,
            connect_timeout=3,
        )
        conn.close()
        return True
    except Exception:
        return False


_DB_REACHABLE: bool | None = None   # cached after first check


def _db_reachable() -> bool:
    global _DB_REACHABLE
    if _DB_REACHABLE is None:
        _DB_REACHABLE = _check_db()
    return _DB_REACHABLE


# ---------------------------------------------------------------------------
# Mark & fixture
# ---------------------------------------------------------------------------

requires_db = pytest.mark.skipif(
    not _db_reachable(),
    reason="PostgreSQL not reachable — skipping DB-dependent test",
)


@pytest.fixture(scope="session")
def db_available() -> bool:
    return _db_reachable()

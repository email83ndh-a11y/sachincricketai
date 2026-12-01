import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))


def test_config_imports_successfully():
    import config
    assert config is not None

def test_admin_token_exists():
    import config
    assert hasattr(config, "ADMIN_TOKEN")

def test_allowed_origins_is_list():
    import config
    assert isinstance(config.ALLOWED_ORIGINS, list)

def test_role_min_max_maps_match_database_safe_contract():
    import config
    assert config.MIN_PLAYERS_PER_ROLE["BOWL"] == 3
    assert config.MAX_PLAYERS_PER_ROLE["BOWL"] == 5


def test_api_file_uses_lifespan_context_manager_not_deprecated_startup_hook():
    from pathlib import Path

    api_source = Path(__file__).resolve().parents[1] / "backend" / "api.py"
    text = api_source.read_text()

    assert '@app.on_event("startup")' not in text
    assert 'asynccontextmanager' in text


def test_generate_unique_teams_source_has_no_same_xi_clone_fallback():
    from pathlib import Path

    fantasy_source = Path(__file__).resolve().parents[1] / "backend" / "fantasy_team.py"
    text = fantasy_source.read_text()

    assert 'existing_xis = list(results)' not in text
    assert 'while len(results) < num_teams and xi_idx < num_teams * 10' not in text


def test_fantasy_quality_gate_and_deeper_local_improve_are_present():
    from pathlib import Path

    fantasy_source = Path(__file__).resolve().parents[1] / "backend" / "fantasy_team.py"
    text = fantasy_source.read_text()

    assert 'def _team_quality_gate' in text
    assert 'max_iterations: int = 8' in text


def test_database_pool_status_exposes_scalable_metadata():
    from backend.database import get_pool_status

    status = get_pool_status()
    assert isinstance(status, dict)
    assert status["enabled"] is True
    assert status["min_connections"] >= 1
    assert status["max_connections"] >= status["min_connections"]
    assert status["status"] in {"idle", "busy", "unavailable"}


def test_production_rejects_example_admin_token():
    env = os.environ.copy()
    env.update(
        ENV=" PRODUCTION ",
        ADMIN_TOKEN="your_strong_random_token_here",
        JWT_SECRET="b" * 64,
    )
    result = subprocess.run(
        [sys.executable, "-c", "import backend.config"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "ADMIN_TOKEN is not set" in result.stderr


def test_production_rejects_example_jwt_secret():
    env = os.environ.copy()
    env.update(
        ENV="production",
        ADMIN_TOKEN="a" * 64,
        JWT_SECRET="generate_a_long_random_secret_here",
    )
    result = subprocess.run(
        [sys.executable, "-c", "import backend.config"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert "JWT_SECRET is not set" in result.stderr


@pytest.mark.parametrize(
    ("secret_name", "expected_message"),
    [
        ("ADMIN_TOKEN", "ADMIN_TOKEN must be at least 32 characters"),
        ("JWT_SECRET", "JWT_SECRET must be at least 32 characters"),
    ],
)
def test_production_rejects_short_secrets(secret_name, expected_message):
    env = os.environ.copy()
    env.update(
        ENV="production",
        ADMIN_TOKEN="a" * 64,
        JWT_SECRET="b" * 64,
    )
    env[secret_name] = "too-short"
    result = subprocess.run(
        [sys.executable, "-c", "import backend.config"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode != 0
    assert expected_message in result.stderr

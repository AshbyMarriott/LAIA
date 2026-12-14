"""pytest refuses databases whose name doesn't mark them as disposable."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.db_guard import unsafe_test_database_reason

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://laia:laia@postgres:5432/laia",
        "postgresql+asyncpg://laia:laia@localhost:5432/laia_evals",
        "postgresql+asyncpg://laia:laia@localhost:5432/production",
        "postgresql+asyncpg://laia:laia@localhost:5432",
    ],
)
def test_refuses_databases_that_arent_disposable(url: str) -> None:
    assert "Refusing to run" in (unsafe_test_database_reason(url) or "")


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://laia:laia@localhost:5433/laia_test",
        "postgresql+asyncpg://laia:laia@localhost:5432/TEST_db",
    ],
)
def test_accepts_test_databases(url: str) -> None:
    assert unsafe_test_database_reason(url) is None


def test_pytest_exits_before_running_any_test_on_a_real_database() -> None:
    # A host that can't resolve: if the guard ever broke, there is still no database to reach.
    env = os.environ | {"DATABASE_URL": "postgresql+asyncpg://laia:laia@db.invalid:1/laia"}

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "tests/test_db_guard.py", "-k", "accepts"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    output = result.stdout + result.stderr
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, output
    assert "Refusing to run" in output
    assert "passed" not in output

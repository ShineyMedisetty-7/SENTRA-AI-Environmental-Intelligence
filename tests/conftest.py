"""Shared pytest configuration ensuring isolated test database across test modules."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

SESSION_DB_PATH = PROJECT_ROOT / "tests" / "test_sentra_session.db"
if SESSION_DB_PATH.exists():
    SESSION_DB_PATH.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{SESSION_DB_PATH.as_posix()}"
os.environ["ENABLE_SCHEDULER"] = "false"
os.environ["RATE_LIMIT_REQUESTS"] = "500"
os.environ["UPLOAD_MAX_BYTES"] = "2048"

import main as backend_main  # noqa: E402
from services.scheduler import stop_scheduler  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _cleanup_session_db():
    backend_main.init_database()
    yield
    stop_scheduler()
    backend_main.engine.dispose()
    if SESSION_DB_PATH.exists():
        SESSION_DB_PATH.unlink(missing_ok=True)

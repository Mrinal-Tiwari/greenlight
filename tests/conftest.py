"""Test isolation. This file is imported by pytest BEFORE any test module, so these variables are set
before `app.config` is first imported anywhere. Without it, whichever test module imported `app` first
(test_grounding.py) locked in the real data/ap.db, and store.reset() in test_samples.py wiped it."""
import os
import tempfile
from pathlib import Path

import pytest

_TMP = Path(tempfile.mkdtemp(prefix="ap-tests-"))
os.environ["AP_DB_PATH"] = str(_TMP / "test.db")
os.environ["USE_LLM"] = "0"          # deterministic, offline: rule-based extraction only


@pytest.fixture(scope="session", autouse=True)
def _guard_real_database():
    """Fail loudly (before any test runs) if the app is not pointed at the throwaway database."""
    from app import config
    db = Path(config.DB_PATH).resolve()
    if _TMP.resolve() not in db.parents:
        pytest.exit(f"Refusing to run: tests would use {db}, not a temp database. Real data would be wiped.", returncode=2)
    yield

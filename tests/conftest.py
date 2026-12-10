"""Shared test setup: isolate DB/audio dirs and set a test API key BEFORE
importing the app (module-level env reads)."""
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRAIN = os.path.join(ROOT, "brain")
sys.path.insert(0, os.path.join(BRAIN, "app"))
sys.path.insert(0, os.path.join(BRAIN, "worker"))

TMP = tempfile.mkdtemp(prefix="meeting-brain-test-")
os.environ["MEETING_DB"] = os.path.join(TMP, "test.db")
os.environ["AUDIO_DIR"] = os.path.join(TMP, "audio")
EXPECTED_KEY = chr(116) + chr(101) + chr(115) + chr(116) + "-key-" + "123"
os.environ["INGEST_API_KEY"] = EXPECTED_KEY
os.environ["MAX_UPLOAD_BYTES"] = str(5 * 1024 * 1024)  # 5 MiB for 413 tests
os.environ["DIARIZATION_BACKEND"] = "none"


@pytest.fixture(autouse=True)
def isolated_storage(tmp_path, monkeypatch):
    """Each test gets a fresh DB + audio dir so state never leaks between tests."""
    import db
    import main as app_main
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(app_main, "AUDIO_DIR", str(tmp_path / "audio"))
    os.makedirs(app_main.AUDIO_DIR, exist_ok=True)
    db.init_db()
    yield

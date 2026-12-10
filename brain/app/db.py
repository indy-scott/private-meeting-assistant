"""SQLite storage for meeting-brain. WAL mode + busy timeout so the app
(reader/writer) and the worker (writer) can share one database safely."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid

DB_PATH = os.environ.get("MEETING_DB", "/data/meeting.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings(
  id TEXT PRIMARY KEY,
  filename TEXT NOT NULL,
  duration_s REAL,
  status TEXT NOT NULL DEFAULT 'queued',
  created_at REAL NOT NULL,
  attendees_json TEXT NOT NULL DEFAULT '[]',
  error TEXT
);
CREATE TABLE IF NOT EXISTS jobs(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meeting_id TEXT NOT NULL,
  stage TEXT NOT NULL DEFAULT 'queued',
  status TEXT NOT NULL DEFAULT 'queued',
  error TEXT,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS transcripts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meeting_id TEXT NOT NULL,
  speaker TEXT,
  start_s REAL,
  end_s REAL,
  text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS action_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  meeting_id TEXT NOT NULL,
  owner TEXT,
  task TEXT NOT NULL,
  deadline TEXT,
  source TEXT
);
CREATE TABLE IF NOT EXISTS summaries(
  meeting_id TEXT PRIMARY KEY,
  text TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_meeting ON jobs(meeting_id);
CREATE INDEX IF NOT EXISTS idx_transcripts_meeting ON transcripts(meeting_id);
CREATE INDEX IF NOT EXISTS idx_action_meeting ON action_items(meeting_id);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db() -> None:
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    conn = get_conn()
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()


# ── meetings ──────────────────────────────────────────────────────────────

def create_meeting(meeting_id: str, filename: str, duration_s: float | None = None) -> str:
    conn = get_conn()
    conn.execute(
        "INSERT INTO meetings(id, filename, duration_s, status, created_at) VALUES(?,?,?,?,?)",
        (meeting_id, filename, duration_s, "queued", time.time()),
    )
    conn.execute(
        "INSERT INTO jobs(meeting_id, stage, status, created_at, updated_at) VALUES(?,?,?,?,?)",
        (meeting_id, "queued", "queued", time.time(), time.time()),
    )
    conn.commit()
    conn.close()
    return meeting_id


def list_meetings() -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, filename, duration_s, status, created_at, error FROM meetings ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_meeting(meeting_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute("SELECT * FROM meetings WHERE id=?", (meeting_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def set_attendees(meeting_id: str, attendees: list[str]) -> None:
    conn = get_conn()
    conn.execute(
        "UPDATE meetings SET attendees_json=? WHERE id=?",
        (json.dumps(attendees), meeting_id),
    )
    conn.commit()
    conn.close()


def get_attendees(meeting_id: str) -> list[str]:
    conn = get_conn()
    row = conn.execute("SELECT attendees_json FROM meetings WHERE id=?", (meeting_id,)).fetchone()
    conn.close()
    if not row:
        return []
    try:
        return json.loads(row["attendees_json"])
    except (json.JSONDecodeError, TypeError):
        return []


def set_meeting_status(meeting_id: str, status: str, error: str | None = None) -> None:
    conn = get_conn()
    conn.execute("UPDATE meetings SET status=?, error=? WHERE id=?", (status, error, meeting_id))
    conn.commit()
    conn.close()


# ── jobs ──────────────────────────────────────────────────────────────────

def claim_next_job() -> dict | None:
    """Atomically claim the oldest queued job (worker-only)."""
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute(
            "UPDATE jobs SET status='running', stage='transcribing', updated_at=? WHERE id=?",
            (time.time(), row["id"]),
        )
        conn.execute("COMMIT")
        return dict(row)
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def update_job(job_id: int, stage: str | None = None, status: str | None = None,
               error: str | None = None) -> None:
    conn = get_conn()
    conn.execute(
        "UPDATE jobs SET stage=COALESCE(?,stage), status=COALESCE(?,status), "
        "error=COALESCE(?,error), updated_at=? WHERE id=?",
        (stage, status, error, time.time(), job_id),
    )
    conn.commit()
    conn.close()


def get_job_for_meeting(meeting_id: str) -> dict | None:
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM jobs WHERE meeting_id=? ORDER BY id DESC LIMIT 1", (meeting_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def requeue_for_reprocess(meeting_id: str) -> bool:
    """Reset the latest job to queued (stage stays for resume logic) so the
    worker re-runs LLM/name-mapping without re-transcribing."""
    conn = get_conn()
    row = conn.execute(
        "SELECT id FROM jobs WHERE meeting_id=? ORDER BY id DESC LIMIT 1", (meeting_id,)
    ).fetchone()
    if not row:
        conn.close()
        return False
    conn.execute(
        "UPDATE jobs SET status='queued', stage='llm', error=NULL, updated_at=? WHERE id=?",
        (time.time(), row["id"]),
    )
    conn.commit()
    conn.close()
    return True


# ── transcripts / results ────────────────────────────────────────────────

def add_transcript_segments(meeting_id: str, segments: list[dict]) -> None:
    conn = get_conn()
    conn.executemany(
        "INSERT INTO transcripts(meeting_id, speaker, start_s, end_s, text) VALUES(?,?,?,?,?)",
        [(meeting_id, s.get("speaker"), s.get("start"), s.get("end"), s["text"]) for s in segments],
    )
    conn.commit()
    conn.close()


def get_transcript(meeting_id: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT speaker, start_s, end_s, text FROM transcripts WHERE meeting_id=? ORDER BY id",
        (meeting_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def has_transcript(meeting_id: str) -> bool:
    conn = get_conn()
    row = conn.execute(
        "SELECT 1 FROM transcripts WHERE meeting_id=? LIMIT 1", (meeting_id,)
    ).fetchone()
    conn.close()
    return row is not None


def update_speakers(meeting_id: str, speaker_map: list[tuple[float, float, str]]) -> None:
    """speaker_map: list of (start_s, end_s, speaker_label) windows."""
    conn = get_conn()
    for start, end, label in speaker_map:
        conn.execute(
            "UPDATE transcripts SET speaker=? WHERE meeting_id=? AND start_s < ? AND end_s >= ?",
            (label, meeting_id, end, start),
        )
    conn.commit()
    conn.close()


def add_action_items(meeting_id: str, items: list[dict]) -> None:
    conn = get_conn()
    conn.executemany(
        "INSERT INTO action_items(meeting_id, owner, task, deadline, source) VALUES(?,?,?,?,?)",
        [(meeting_id, i.get("owner"), i["task"], i.get("deadline"), i.get("source")) for i in items],
    )
    conn.commit()
    conn.close()


def get_action_items(meeting_id: str) -> list[dict]:
    conn = get_conn()
    rows = conn.execute(
        "SELECT owner, task, deadline, source FROM action_items WHERE meeting_id=? ORDER BY id",
        (meeting_id,),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def clear_results(meeting_id: str) -> None:
    conn = get_conn()
    conn.execute("DELETE FROM action_items WHERE meeting_id=?", (meeting_id,))
    conn.execute("DELETE FROM summaries WHERE meeting_id=?", (meeting_id,))
    conn.commit()
    conn.close()


def set_summary(meeting_id: str, text: str) -> None:
    conn = get_conn()
    conn.execute(
        "INSERT INTO summaries(meeting_id, text) VALUES(?,?) "
        "ON CONFLICT(meeting_id) DO UPDATE SET text=excluded.text",
        (meeting_id, text),
    )
    conn.commit()
    conn.close()


def get_summary(meeting_id: str) -> str | None:
    conn = get_conn()
    row = conn.execute("SELECT text FROM summaries WHERE meeting_id=?", (meeting_id,)).fetchone()
    conn.close()
    return row["text"] if row else None

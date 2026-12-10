"""API + worker-logic tests for meeting-brain. Run: python -m pytest tests/ -v"""
import io
import math
import os
import struct
import wave

import pytest
from fastapi.testclient import TestClient

import main as app_main
import db
from pipeline import parse_llm_json

HEADERS = {"X-API-Key": "test-key-123"}


def make_wav(seconds: float = 1.0, rate: int = 16000, freq: float = 440.0) -> bytes:
    """Generate a valid 16-bit PCM mono WAV in memory."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = bytearray()
        n = int(seconds * rate)
        for i in range(n):
            value = int(0.3 * 32767 * math.sin(2 * math.pi * freq * i / rate))
            frames += struct.pack("<h", value)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


@pytest.fixture()
def client():
    with TestClient(app_main.app) as c:
        yield c


def upload(client, wav_bytes: bytes, filename="meeting.wav", headers=HEADERS):
    return client.post(
        "/api/v1/recordings",
        files={"file": (filename, wav_bytes, "audio/wav")},
        headers=headers,
    )


# ── health / auth ────────────────────────────────────────────────────────

def test_health_no_auth(client):
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json()["status"] == "ok"


def test_upload_requires_key(client):
    assert upload(client, make_wav(), headers={}).status_code == 401
    assert upload(client, make_wav(), headers={"X-API-Key": "wrong"}).status_code == 401


# ── upload happy path ────────────────────────────────────────────────────

def test_upload_valid_wav(client):
    res = upload(client, make_wav(2.0))
    assert res.status_code == 201, res.text
    body = res.json()
    mid = body["id"]
    assert body["status"] == "queued"
    assert abs(body["duration_s"] - 2.0) < 0.1
    # file stored + meeting/job rows created
    assert os.path.exists(os.path.join(app_main.AUDIO_DIR, f"{mid}.wav"))
    meeting = db.get_meeting(mid)
    assert meeting is not None and meeting["status"] == "queued"
    job = db.get_job_for_meeting(mid)
    assert job is not None and job["status"] == "queued"


def test_upload_lists_and_details(client):
    mid = upload(client, make_wav()).json()["id"]
    listed = client.get("/api/v1/meetings", headers=HEADERS).json()
    assert any(m["id"] == mid for m in listed)
    detail = client.get(f"/api/v1/meetings/{mid}", headers=HEADERS).json()
    assert detail["meeting"]["id"] == mid
    assert detail["transcript"] == []
    assert detail["action_items"] == []
    assert detail["summary"] is None


def test_upload_rejects_non_wav(client):
    res = upload(client, b"RIFF....WAVEdata", filename="notes.txt")
    assert res.status_code == 400


def test_upload_rejects_invalid_wav_content(client):
    res = upload(client, b"this is not a wav file at all", filename="bad.wav")
    assert res.status_code == 400
    # nothing stored, no meeting row
    listed = client.get("/api/v1/meetings", headers=HEADERS).json()
    assert listed == []


def test_upload_rejects_8bit_wav(client):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(1)  # 8-bit — unsupported
        wf.setframerate(16000)
        wf.writeframes(b"\x80" * 1600)
    res = upload(client, buf.getvalue())
    assert res.status_code == 400


def test_upload_size_limit(client, monkeypatch):
    monkeypatch.setattr(app_main, "MAX_UPLOAD_BYTES", 1024)
    res = upload(client, make_wav(1.0))  # ~32 KB > 1 KiB
    assert res.status_code == 413


# ── attendees / reprocess ────────────────────────────────────────────────

def test_attendees_roundtrip(client):
    mid = upload(client, make_wav()).json()["id"]
    res = client.post(f"/api/v1/meetings/{mid}/attendees",
                      json={"attendees": ["Scott", "Mike"]}, headers=HEADERS)
    assert res.status_code == 200
    detail = client.get(f"/api/v1/meetings/{mid}", headers=HEADERS).json()
    assert detail["attendees"] == ["Scott", "Mike"]


def test_attendees_rejects_bad_payload(client):
    mid = upload(client, make_wav()).json()["id"]
    res = client.post(f"/api/v1/meetings/{mid}/attendees",
                      json={"attendees": "Scott"}, headers=HEADERS)
    assert res.status_code == 400


def test_reprocess_without_transcript_conflicts(client):
    mid = upload(client, make_wav()).json()["id"]
    res = client.post(f"/api/v1/meetings/{mid}/reprocess", headers=HEADERS)
    assert res.status_code == 409


def test_reprocess_with_transcript_requeues(client):
    mid = upload(client, make_wav()).json()["id"]
    db.add_transcript_segments(mid, [{"start": 0.0, "end": 1.0, "text": "hello"}])
    res = client.post(f"/api/v1/meetings/{mid}/reprocess", headers=HEADERS)
    assert res.status_code == 200
    job = db.get_job_for_meeting(mid)
    assert job["status"] == "queued" and job["stage"] == "llm"


def test_meeting_404(client):
    assert client.get("/api/v1/meetings/nope", headers=HEADERS).status_code == 404
    assert client.post("/api/v1/meetings/nope/attendees",
                       json={"attendees": []}, headers=HEADERS).status_code == 404


# ── worker: job claiming is atomic and exclusive ─────────────────────────

def _raw_client():
    with TestClient(app_main.app) as c:
        return c


def test_claim_next_job():
    with TestClient(app_main.app) as client:
        mid = upload(client, make_wav()).json()["id"]
    job = db.claim_next_job()
    assert job is not None
    assert job["meeting_id"] == mid
    # second claim must not return the same job
    job2 = db.claim_next_job()
    assert job2 is None or job2["id"] != job["id"]
    db.update_job(job["id"], status="done", stage="done")


# ── worker: LLM output parsing ───────────────────────────────────────────

def test_parse_llm_json_plain():
    data = parse_llm_json('{"summary": "s", "action_items": []}')
    assert data["summary"] == "s"


def test_parse_llm_json_fenced():
    data = parse_llm_json('```json\n{"summary": "s", "action_items": []}\n```')
    assert data["summary"] == "s"


def test_parse_llm_json_prose_around():
    data = parse_llm_json('Here you go:\n{"summary": "s", "action_items": [{"owner": "A"}]}\nHope that helps!')
    assert data["action_items"][0]["owner"] == "A"


def test_parse_llm_json_invalid_raises():
    with pytest.raises(ValueError):
        parse_llm_json("no json here at all")

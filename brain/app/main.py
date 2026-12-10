"""meeting-brain app: ingest API + SQLite store + phone-friendly web UI.

LAN-only service. All /api/v1/* routes require an X-API-Key header when
INGEST_API_KEY is set (production injects it via the Arcane sync envContent;
it is never stored in the repo). /health is unauthenticated so container
orchestrators can probe it.
"""
from __future__ import annotations

import os
import shutil
import time
import uuid
import wave
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles

import db
from version import __version__

INGEST_API_KEY=os.environ.get("INGEST_API_KEY", "")
AUDIO_DIR = os.environ.get("AUDIO_DIR", "/data/audio")
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(2 * 1024 * 1024 * 1024)))

TEMPLATES = Jinja2Templates(directory=os.path.join(os.path.dirname(__file__), "templates"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    os.makedirs(AUDIO_DIR, exist_ok=True)
    if not INGEST_API_KEY:
        print("WARNING: INGEST_API_KEY is not set - ingest API is unauthenticated")
    yield


app = FastAPI(title="meeting-brain", lifespan=lifespan)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ── auth ──────────────────────────────────────────────────────────────────

async def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    if INGEST_API_KEY and x_api_key != INGEST_API_KEY:
        raise HTTPException(status_code=401, detail="invalid or missing X-API-Key")


# ── health (unauthenticated, for orchestrators) ─────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "time": time.time(), "version": __version__}


# ── API ──────────────────────────────────────────────────────────────────

@app.post("/api/v1/recordings", dependencies=[Depends(require_api_key)])
async def upload_recording(request: Request, file: UploadFile):
    if not (file.filename or "").lower().endswith(".wav"):
        raise HTTPException(status_code=400, detail="only .wav uploads are supported")

    meeting_id = uuid.uuid4().hex[:12]
    dest = os.path.join(AUDIO_DIR, f"{meeting_id}.wav")
    size = 0
    try:
        with open(dest, "wb") as out:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    out.close()
                    os.remove(dest)
                    raise HTTPException(status_code=413, detail="upload exceeds MAX_UPLOAD_BYTES")
                out.write(chunk)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        if os.path.exists(dest):
            os.remove(dest)
        raise HTTPException(status_code=500, detail=f"failed to store upload: {exc}") from exc

    # Validate it is a real 16-bit PCM WAV before queueing it.
    duration_s = None
    try:
        with wave.open(dest, "rb") as wf:
            if wf.getsampwidth() != 2:
                raise HTTPException(status_code=400, detail="WAV must be 16-bit PCM")
            duration_s = wf.getnframes() / float(wf.getframerate())
    except HTTPException:
        os.remove(dest)
        raise
    except Exception as exc:  # noqa: BLE001
        os.remove(dest)
        raise HTTPException(status_code=400, detail=f"not a valid WAV file: {exc}") from exc

    db.create_meeting(meeting_id, file.filename or "meeting.wav", duration_s)
    return JSONResponse({"id": meeting_id, "status": "queued", "duration_s": duration_s}, status_code=201)


@app.get("/api/v1/meetings", dependencies=[Depends(require_api_key)])
async def meetings():
    return db.list_meetings()


@app.get("/api/v1/meetings/{meeting_id}", dependencies=[Depends(require_api_key)])
async def meeting_detail(meeting_id: str):
    meeting = db.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="meeting not found")
    job = db.get_job_for_meeting(meeting_id)
    return {
        "meeting": meeting,
        "job": job,
        "attendees": db.get_attendees(meeting_id),
        "transcript": db.get_transcript(meeting_id),
        "action_items": db.get_action_items(meeting_id),
        "summary": db.get_summary(meeting_id),
    }


@app.post("/api/v1/meetings/{meeting_id}/attendees", dependencies=[Depends(require_api_key)])
async def set_attendees(meeting_id: str, payload: dict):
    attendees = payload.get("attendees")
    if not isinstance(attendees, list) or not all(isinstance(a, str) for a in attendees):
        raise HTTPException(status_code=400, detail="attendees must be a list of strings")
    if not db.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="meeting not found")
    db.set_attendees(meeting_id, [a.strip() for a in attendees if a.strip()])
    return {"ok": True, "attendees": [a.strip() for a in attendees if a.strip()]}


@app.post("/api/v1/meetings/{meeting_id}/reprocess", dependencies=[Depends(require_api_key)])
async def reprocess(meeting_id: str):
    if not db.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="meeting not found")
    if not db.has_transcript(meeting_id):
        raise HTTPException(status_code=409, detail="no transcript yet — nothing to reprocess")
    db.clear_results(meeting_id)
    if not db.requeue_for_reprocess(meeting_id):
        raise HTTPException(status_code=500, detail="failed to requeue job")
    db.set_meeting_status(meeting_id, "queued")
    return {"ok": True}


# ── UI (LAN; data comes from the authenticated API above) ───────────────

@app.get("/", response_class=HTMLResponse)
async def ui_index(request: Request):
    return TEMPLATES.TemplateResponse(request, "index.html", {"version": __version__})


@app.get("/meetings/{meeting_id}", response_class=HTMLResponse)
async def ui_meeting(request: Request, meeting_id: str):
    return TEMPLATES.TemplateResponse(
        request, "meeting.html", {"meeting_id": meeting_id, "version": __version__}
    )

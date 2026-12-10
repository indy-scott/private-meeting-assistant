"""meeting-brain worker — async pipeline: transcribe → diarize → LLM notes.

Polls the shared SQLite job queue, processes one meeting at a time, and is
fully idempotent per stage so a crashed job can be safely re-queued:
  * transcription is skipped when a transcript already exists
  * diarization overwrites speaker labels (safe to redo)
  * the LLM stage clears prior results before writing new ones

Diarization is best-effort: any failure is logged and the pipeline continues
without speaker labels (the LLM still attributes tasks from transcript text
plus the attendee list).
"""
from __future__ import annotations

import json
import os
import time
import traceback
import urllib.request
from pathlib import Path

import db

AUDIO_DIR = os.environ.get("AUDIO_DIR", "/data/audio")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "large-v3")
WHISPER_COMPUTE = os.environ.get("WHISPER_COMPUTE", "int8")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemma3:12b-it-qat")
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://ollama:11434").rstrip("/")
DIARIZATION_BACKEND = os.environ.get("DIARIZATION_BACKEND", "resemblyzer").lower()
POLL_INTERVAL = float(os.environ.get("POLL_INTERVAL", "5"))
PROMPTS_DIR = Path(__file__).parent / "prompts"

_whisper_model = None


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def log(msg: str) -> None:
    print(f"[meeting-brain worker] {msg}", flush=True)


# ── stage 1: transcription ───────────────────────────────────────────────

def get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel
        log(f"loading whisper model={WHISPER_MODEL} compute={WHISPER_COMPUTE}")
        _whisper_model = WhisperModel(
            WHISPER_MODEL, device="cpu", compute_type=WHISPER_COMPUTE,
            download_root="/models/whisper",
        )
    return _whisper_model


def transcribe(audio_path: str) -> list[dict]:
    model = get_whisper()
    segments, info = model.transcribe(audio_path, vad_filter=True)
    out = []
    for seg in segments:
        out.append({"start": round(seg.start, 2), "end": round(seg.end, 2),
                    "text": seg.text.strip()})
    log(f"transcribed {len(out)} segments "
        f"(lang={getattr(info, 'language', '?')}, {getattr(info, 'duration', 0):.0f}s audio)")
    return out


# ── stage 2: diarization (best effort) ───────────────────────────────────

def _load_audio_16k(audio_path: str):
    import numpy as np
    import soundfile as sf
    wav, sr = sf.read(audio_path, dtype="float32")
    if wav.ndim > 1:
        wav = wav.mean(axis=1)
    if sr != 16000:
        from scipy.signal import resample
        wav = resample(wav, int(len(wav) * 16000 / sr))
    return wav, 16000


def diarize_resemblyzer(audio_path: str, segments: list[dict]) -> list[tuple[float, float, str]]:
    """Embed each transcript segment, cluster by voice, map labels back."""
    import numpy as np
    from resemblyzer.voice_encoder import VoiceEncoder
    from sklearn.cluster import AgglomerativeClustering

    encoder = VoiceEncoder()
    wav, _ = _load_audio_16k(audio_path)

    windows = []  # (start, end, embedding|None)
    for seg in segments:
        # segments come from db.get_transcript(), which uses start_s/end_s keys
        start, end = seg["start_s"], seg["end_s"]
        a, b = int(start * 16000), int(end * 16000)
        chunk = wav[a:b]
        if len(chunk) < int(0.4 * 16000):  # too short to fingerprint reliably
            windows.append((start, end, None))
        else:
            emb = encoder.embed_utterance(chunk)
            windows.append((start, end, emb))

    labeled = [(i, w) for i, w in enumerate(windows) if w[2] is not None]
    if len(labeled) < 2:
        return []

    embs = np.stack([w[2] for _, w in labeled])
    # cosine distance threshold ~0.35 keeps 2-4 typical meeting speakers separate
    cluster = AgglomerativeClustering(
        n_clusters=None, metric="cosine", linkage="average", distance_threshold=0.35
    ).fit(embs)

    # short segments inherit the label of the nearest labeled neighbour
    labels: dict[int, str] = {}
    for idx, (i, _) in enumerate(labeled):
        labels[i] = f"SPEAKER_{cluster.labels_[idx]:02d}"
    order = sorted(labels)
    for i, w in enumerate(windows):
        if i in labels:
            continue
        nearest = min(order, key=lambda j: min(abs(w[0] - windows[j][1]), abs(w[1] - windows[j][0])))
        labels[i] = labels[nearest]

    return [(windows[i][0], windows[i][1], labels[i]) for i in sorted(labels)]


def diarize_pyannote(audio_path: str) -> list[tuple[float, float, str]]:
    token = env("HF_TOKEN")
    if not token:
        log("diarization=pyannote selected but its token env var is empty - skipping")
        return []
    from pyannote.audio import Pipeline
    try:
        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", use_auth_token=token)
    except TypeError:  # pyannote 4.x renamed the argument
        pipeline = Pipeline.from_pretrained("pyannote/speaker-diarization-3.1", token=token)
    diarization = pipeline(audio_path, num_speakers=None)
    out = []
    for seg, _, label in diarization.itertracks(yield_label=True):
        out.append((round(seg.start, 2), round(seg.end, 2), f"SPEAKER_{label}"))
    return out


def run_diarization(meeting_id: str, audio_path: str) -> None:
    if DIARIZATION_BACKEND in ("", "none", "off"):
        log("diarization disabled")
        return
    segments = db.get_transcript(meeting_id)
    if not segments:
        return
    try:
        if DIARIZATION_BACKEND == "pyannote":
            windows = diarize_pyannote(audio_path)
        else:
            windows = diarize_resemblyzer(audio_path, segments)
        if windows:
            db.update_speakers(meeting_id, windows)
            speakers = sorted({w[2] for w in windows})
            log(f"diarized: {len(speakers)} speaker(s) {speakers}")
        else:
            log("diarization produced no labels — continuing without speaker tags")
    except Exception as exc:  # noqa: BLE001 — diarization must never block notes
        log(f"WARNING: diarization failed ({exc}); continuing without speaker labels")
        log(traceback.format_exc())


# ── stage 3: LLM notes ───────────────────────────────────────────────────

def build_transcript_text(segments: list[dict]) -> str:
    lines = []
    for seg in segments:
        speaker = seg.get("speaker") or "UNKNOWN"
        lines.append(f"[{fmt_ts(seg.get('start_s'))}] {speaker}: {seg['text']}")
    return "\n".join(lines)


def fmt_ts(s) -> str:
    if s is None:
        return "00:00"
    s = int(s)
    return f"{s // 60:02d}:{s % 60:02d}"


def ollama_generate(prompt: str, timeout_s: int = 3600) -> str:
    payload = json.dumps({
        "model": LLM_MODEL,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1},
    }).encode()
    req = urllib.request.Request(
        OLLAMA_HOST + "/api/generate", data=payload,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        return json.loads(resp.read())["response"]


def parse_llm_json(text: str) -> dict:
    """Tolerant JSON extraction: strip code fences, take the outermost object."""
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    return json.loads(t[start:end + 1])


def run_llm(meeting_id: str) -> None:
    template = (PROMPTS_DIR / "action_items.md").read_text()
    segments = db.get_transcript(meeting_id)
    attendees = db.get_attendees(meeting_id)
    transcript_text = build_transcript_text(segments)

    prompt = template.replace("{attendees}", ", ".join(attendees) if attendees else "(not provided)")
    prompt = prompt.replace("{transcript}", transcript_text)

    raw = ollama_generate(prompt)
    try:
        data = parse_llm_json(raw)
    except (ValueError, json.JSONDecodeError):
        log("model returned invalid JSON; retrying once with stricter instruction")
        retry_prompt = prompt + "\n\nIMPORTANT: respond with ONLY a valid JSON object. No prose, no markdown."
        raw = ollama_generate(retry_prompt)
        data = parse_llm_json(raw)

    items = data.get("action_items") or []
    clean_items = [
        {"owner": str(i.get("owner") or ""), "task": str(i.get("task") or ""),
         "deadline": str(i.get("deadline") or ""), "source": str(i.get("source") or "")}
        for i in items if i.get("task")
    ]
    db.clear_results(meeting_id)
    db.add_action_items(meeting_id, clean_items)
    db.set_summary(meeting_id, str(data.get("summary") or ""))
    log(f"LLM notes: {len(clean_items)} action item(s), summary {len(str(data.get('summary') or ''))} chars")


# ── job loop ─────────────────────────────────────────────────────────────

def reset_stale_jobs() -> None:
    """Jobs left 'running' by a previous crash are safe to redo (stages are
    idempotent), so re-queue them on startup."""
    conn = db.get_conn()
    n = conn.execute("UPDATE jobs SET status='queued', updated_at=? WHERE status='running'",
                     (time.time(),)).rowcount
    conn.commit()
    conn.close()
    if n:
        log(f"re-queued {n} stale job(s) from a previous run")


def process_job(job: dict) -> None:
    meeting_id = job["meeting_id"]
    audio_path = os.path.join(AUDIO_DIR, f"{meeting_id}.wav")
    log(f"job {job['id']} meeting {meeting_id}: start")
    db.set_meeting_status(meeting_id, "running")

    if not os.path.exists(audio_path):
        raise FileNotFoundError(f"audio missing: {audio_path}")

    if not db.has_transcript(meeting_id):
        db.update_job(job["id"], stage="transcribing")
        segments = transcribe(audio_path)
        if not segments:
            raise RuntimeError("transcription produced no segments")
        db.add_transcript_segments(meeting_id, segments)
    else:
        log("transcript exists — skipping transcription (resume)")

    db.update_job(job["id"], stage="diarizing")
    run_diarization(meeting_id, audio_path)

    db.update_job(job["id"], stage="llm")
    run_llm(meeting_id)

    db.update_job(job["id"], stage="done", status="done")
    db.set_meeting_status(meeting_id, "done")
    log(f"job {job['id']} meeting {meeting_id}: done")


def main() -> None:
    db.init_db()
    reset_stale_jobs()
    log(f"worker up (whisper={WHISPER_MODEL}, llm={LLM_MODEL}, "
        f"diarization={DIARIZATION_BACKEND}, poll={POLL_INTERVAL}s)")
    while True:
        try:
            job = db.claim_next_job()
            if job is None:
                time.sleep(POLL_INTERVAL)
                continue
            try:
                process_job(job)
            except Exception as exc:  # noqa: BLE001
                log(f"job {job['id']} FAILED: {exc}")
                log(traceback.format_exc())
                db.update_job(job["id"], status="failed", error=str(exc)[:500])
                db.set_meeting_status(job["meeting_id"], "failed", str(exc)[:500])
        except KeyboardInterrupt:
            log("worker stopping")
            return
        except Exception as exc:  # noqa: BLE001 — keep the loop alive
            log(f"loop error: {exc}")
            time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()

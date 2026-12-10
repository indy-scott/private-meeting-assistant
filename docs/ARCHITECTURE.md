# Architecture

## Overview

meeting-brain turns a meeting recording into structured notes — transcript,
speaker labels, summary, and action items — entirely on local hardware.
Three containers share one SQLite database and a docker volume for audio:

```
recorder / phone ──WAV──► app (FastAPI) ──job row──► worker ──► ollama
                            │                        │
                            │   transcribe           │  faster-whisper (STT)
                            │   diarize              │  resemblyzer / pyannote
                            │   extract notes        │  Gemma via Ollama (LLM)
                            ▼                        ▼
                        SQLite (meetings, jobs, transcripts, action_items, summaries)
                            ▲
                        web UI (Jinja2 + fetch, no build step)
```

## Why a job queue in SQLite?

The whole system is one compose project on a single host, so an external
broker (Redis, RabbitMQ) would be operational overhead without benefit. The
`jobs` table is the queue:

- `claim_next_job()` uses `BEGIN IMMEDIATE` so multiple workers could not
  double-process a job (the stack runs one worker, but the claim is safe if
  you scale out).
- Stages are **idempotent**, so a crashed job can be re-queued on startup
  (`reset_stale_jobs`) and resumed:
  - transcription is skipped when a transcript already exists;
  - diarization overwrites speaker labels (safe to redo);
  - the LLM stage clears prior results before writing new ones.
- Job state (`queued → running → done/failed`, with a `stage` column) is
  what the UI polls to show progress.

## Pipeline stages

### 1. Transcription (faster-whisper)

`faster-whisper` (CTranslate2 backend) runs on CPU with `int8` quantization
and VAD filtering. Model weights are cached in a named volume so restarts
don't re-download. Whisper alone produced more accurate names than a
general-purpose audio LLM in the source-video experiments, and is far
faster (37 s vs ~4 min per 90 s of audio on a Pi-class box).

### 2. Diarization (best effort, never blocking)

Speaker fingerprints ("voice embeddings") let the LLM attribute commitments
to the right person — without them it assigns tasks to the wrong speaker
(the central failure mode of flat-transcript note-takers).

- **resemblyzer** (default): embed each transcript segment ≥0.4 s, cluster
  with agglomerative clustering (cosine distance, threshold 0.35), label
  clusters `SPEAKER_00/01/...`. No token required.
- **pyannote** (optional, higher quality): requires a HuggingFace token and
  one-time model-license acceptance (`HF_TOKEN` env var).
- Any diarization failure is logged and the pipeline **continues without
  labels** — notes are still produced; the LLM falls back to transcript
  context plus the attendee list.

### 3. Notes extraction (local LLM)

The worker builds a prompt from the speaker-labeled transcript plus the
attendee list and calls Ollama's `/api/generate` with `format: "json"` and
low temperature. The prompt encodes the attribution rules:

- assign each item to the person who **promised** it ("I'll ...", "let me
  ..."), never to the most prominent speaker;
- prefer exact attendee names as owners; `UNKNOWN` for unlabeled voices;
- capture deadlines verbatim; empty string when none stated;
- never invent tasks, people, dates, or numbers.

Output parsing is tolerant (strips code fences, extracts the outermost JSON
object) with one strict-instruction retry on failure.

## Storage

SQLite in WAL mode with `busy_timeout` so the app (reads + ingest writes)
and the worker (stage writes) can share one database file safely. Audio
files live beside the database under generated UUID names — user-controlled
filenames are never used for storage paths.

## Data model

| Table | Contents |
|---|---|
| `meetings` | id, filename, duration, status, created_at, attendees (JSON), error |
| `jobs` | per-meeting pipeline state: stage, status, error |
| `transcripts` | speaker, start/end, text per segment |
| `action_items` | owner, task, deadline, source quote |
| `summaries` | one summary text per meeting |

## Extension points

- **Recorder firmware** (ESP32-S3-BOX-3): records to microSD offline, then
  POSTs WAVs to `/api/v1/recordings` opportunistically (LAN or via an
  authenticated tunnel). The API above is its entire contract.
- **Q&A over history**: transcripts are stored per meeting; a retrieval step
  over `transcripts` + the local LLM answers questions like "what did Mike
  promise, and by when?" without any external service.
- **Scaling out**: the SQLite-queue design tolerates multiple worker
  containers on one host (atomic claims). Beyond one host, swap the queue
  for a real broker — the stage functions are already standalone.

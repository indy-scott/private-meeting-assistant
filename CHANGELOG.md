# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.4] - 2026-12-10

### Fixed
- App: mount the `/static` directory. The web UI templates reference
  `/static/style.css`, but the static files were never mounted, so the page
  rendered unstyled (CSS 404). Caught during E2E UI verification.

### Security
- Compose: published port is now `${APP_BIND_IP:-0.0.0.0}:${APP_PORT}:8000`.
  On a multi-homed host the app was reachable on every interface; `APP_BIND_IP`
  lets you pin it to the LAN address you want (default unchanged: 0.0.0.0).

## [0.1.3] - 2026-12-10

### Changed
- Compose: raise the `ollama` memory limit 10G → 16G. gemma3:12b-it-qat (8.8 GB
  weights) + 4096-token context peaks ~11-12 GB and was OOM-killed by the 10G cap
  mid-generation (ollama 500 → job failed). 16G gives headroom; the host has ~27 GB
  free and the worker idles ~5 GB during the LLM stage.

## [0.1.2] - 2026-12-10

### Fixed
- Worker diarization: `diarize_resemblyzer` read `seg["start"]`/`seg["end"]`, but
  segments come from `db.get_transcript()`, which uses `start_s`/`end_s` keys.
  This raised `KeyError: 'start'`, which the graceful-degradation wrapper caught —
  so notes were still produced but **without speaker labels**. Corrected the key
  names; caught by the two-speaker end-to-end test.

## [0.1.1] - 2026-12-10

### Fixed
- Worker: pin `av<19` — faster-whisper 1.2.x calls `av.open(..., metadata_errors=...)`
  which PyAV 19 removed (TypeError at transcribe time). Verified: faster-whisper
  1.2.1 + av 18.1.1 + ctranslate2 4.9.2 transcribe correctly.
- Worker: add `webrtcvad-wheels` + `librosa` — resemblyzer's package `__init__`
  imports `resemblyzer.audio`, which imports webrtcvad and librosa at import
  time; plain `webrtcvad` has no wheels and fails to compile on slim images.
  Verified: VoiceEncoder loads and produces 256-dim embeddings.
- Upload route: pass the generated meeting id into `db.create_meeting` (the DB
  layer previously generated a different id internally, so the returned id,
  stored audio filename, and DB row diverged — this also broke the worker's
  audio lookup).
- Compose: `env_file` entries marked `required: false` so the stack starts
  before any `.env` exists (secrets are injected by the orchestrator).

### Changed
- Worker Dockerfile layer order: stable torch layer before the requirements
  layer so app-dependency changes don't re-download torch.

## [0.1.0] - 2026-12-10

### Added
- Initial release: private, on-prem meeting-note brain.
- `app` service: FastAPI ingest API (`POST /api/v1/recordings`, meeting
  list/detail, attendee management, reprocess), SQLite store (WAL), and a
  phone-friendly web UI (meeting list, transcript, action items, summary).
- `worker` service: async job pipeline — faster-whisper transcription
  (int8 CPU), speaker diarization (resemblyzer default; optional pyannote
  backend), and local-LLM action-item extraction via Ollama
  (`gemma3:12b-it-qat` default) with speaker-attribution prompt rules.
- `ollama` service for fully local inference.
- X-API-Key authentication for all `/api/v1/*` routes (key injected at
  deploy time; never committed).
- Docker Compose stack with CPU/memory resource limits and healthchecks.
- Test suite (API + job-queue + LLM-output parsing).
- Documentation: architecture, API reference, deployment guide, security
  notes.

### Security
- Uploads validated (16-bit PCM WAV only, size-capped, UUID storage names).
- No secrets in the repository; `.env` gitignored; `.env.example` documents
  keys with empty values.

[Unreleased]: https://github.com/indy-scott/private-meeting-assistant/compare/v0.1.4...HEAD
[0.1.4]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.4
[0.1.3]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.3
[0.1.2]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.2
[0.1.1]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.1
[0.1.0]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.0

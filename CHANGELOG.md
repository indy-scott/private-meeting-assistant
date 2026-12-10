# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/indy-scott/private-meeting-assistant/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/indy-scott/private-meeting-assistant/releases/tag/v0.1.0

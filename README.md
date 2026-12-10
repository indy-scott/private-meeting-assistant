# private-meeting-assistant

A **private, on-prem AI meeting note-taker**. Record a meeting on a small
ESP32 device (or just upload a WAV), and a local pipeline transcribes it,
labels the speakers, and extracts action items — **who promised what, by
when** — using open models on your own hardware. No cloud, no subscription,
no third party ever hears your meeting.

Source concept: [I Built a Private AI Note Taker on a Raspberry Pi (Plaud
Alternative)](https://youtu.be/XCpkjhzfubI) — this is that pattern, rebuilt
for a docker homelab instead of a Raspberry Pi.

## Why

Cloud recorders (Plaud, etc.) upload your meeting audio to someone else's
servers to transcribe it, and charge a subscription on top. Your client
names, prices, and staff conversations leave the room. This project keeps
everything on hardware you own:

- **Private** — audio and transcripts never leave your network.
- **No subscription** — open models (Whisper + Gemma via Ollama), free.
- **Yours** — MIT-licensed code, your data in a SQLite file you control.

## Architecture

```
┌─────────────────┐   WAV over LAN    ┌──────────────────────────────────────┐
│ ESP32 recorder  │ ────────────────► │  docker host (any Linux box)         │
│ (BOX-3 / S3,    │   POST /recordings│  ┌──────┐  ┌────────┐  ┌──────────┐  │
│  firmware TBD)  │                   │  │ app  │─►│ worker │─►│ ollama   │  │
└─────────────────┘                   │  │FastAPI│  │whisper │  │ gemma3   │  │
                                      │  │ + UI  │  │diarize │  │ (local)  │  │
   phone/laptop ──── LAN ────────────► │  └──────┘  │  + LLM  │  └──────────┘  │
   (web UI: notes,                     │   SQLite    └────────┘                │
    transcripts, action items)         │                                        │
                                       └──────────────────────────────────────┘
```

Three containers, one compose project:

| Service | Role |
|---|---|
| `app` | FastAPI ingest API + SQLite store + phone-friendly web UI |
| `worker` | Async pipeline: **faster-whisper** (STT) → speaker diarization → **Gemma via Ollama** (summary + action items) |
| `ollama` | Local LLM runtime (no cloud calls) |

### Key design lessons (from the source video)

- **Split STT from reasoning.** A single audio-capable LLM took ~4 minutes
  per 90 seconds of audio on a Pi-class box; Whisper did the same job in 37
  seconds with better name accuracy. Whisper transcribes; Gemma thinks.
- **Diarization is not optional.** A flat transcript caused the LLM to
  assign tasks to the wrong person ("like reading a play with all the
  character names erased"). Speaker fingerprints ("voice embeddings") +
  labeled segments fixed it: 6/6, then 8/8 correct task assignments.
- **Attendee list before processing.** The UI lets you declare who's in the
  meeting so the LLM can map `SPEAKER_N` → real names.

## Quick start (local / LAN)

```bash
cd brain
cp .env.example .env        # then set INGEST_API_KEY (see below)
docker compose up -d --build

# pull the models (one-time, persisted in docker volumes)
docker compose exec ollama ollama pull gemma3:12b-it-qat

# open the UI
open http://localhost:8100
```

Generate an ingest key:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Upload a meeting:

```bash
curl -X POST http://localhost:8100/api/v1/recordings \
  -H "X-API-Key: ***" \
  -F "file=@meeting.wav"
```

Recording format: **16-bit PCM WAV, 16 kHz mono** is ideal (what the ESP32
firmware will produce; other rates are resampled).

## Configuration

All via environment variables (see `.env.example`). Injected at deploy time
by your orchestrator — **never committed**.

| Variable | Default | Notes |
|---|---|---|
| `INGEST_API_KEY` | *(empty)* | Required in production. All `/api/v1/*` routes need it as `X-API-Key`. |
| `APP_PORT` | `8100` | Published port on the docker host. |
| `WHISPER_MODEL` | `large-v3` | `small`/`medium` are faster; `large-v3` most accurate. |
| `WHISPER_COMPUTE` | `int8` | CPU inference quantization. |
| `LLM_MODEL` | `gemma3:12b-it-qat` | `gemma3:4b-it-qat` is ~2× faster on modest hardware. |
| `DIARIZATION_BACKEND` | `resemblyzer` | `resemblyzer` (no token) or `pyannote` (needs `HF_TOKEN` + model-license acceptance); `none` disables. |
| `MAX_UPLOAD_BYTES` | 2 GiB | Upload size cap. |

## API

All routes under `/api/v1/*` require the `X-API-Key` header (when
`INGEST_API_KEY` is set). `/health` is unauthenticated for orchestrators.

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/recordings` | Upload a WAV (multipart field `file`) → `{id, status}` |
| `GET` | `/meetings` | List meetings |
| `GET` | `/meetings/{id}` | Meeting + job status + transcript + action items + summary |
| `POST` | `/meetings/{id}/attendees` | Set attendee names (used for speaker→name mapping) |
| `POST` | `/meetings/{id}/reprocess` | Re-run notes (e.g. after editing attendees) without re-transcribing |

## Documentation

| Doc | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Pipeline design, job-queue rationale, stage details, data model, extension points |
| [docs/API.md](docs/API.md) | Full endpoint reference with examples |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Docker compose + GitOps deployment, sizing, secrets handling, backup, troubleshooting |
| [docs/SECURITY.md](docs/SECURITY.md) | Threat model, auth, input validation, secret handling, known limitations |
| [CHANGELOG.md](CHANGELOG.md) | Release history (Keep a Changelog format) |

## Versioning

This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html):

- `MAJOR.MINOR.PATCH` — breaking changes / features / fixes.
- Every release is tagged `vX.Y.Z` in git and listed in
  [CHANGELOG.md](CHANGELOG.md).
- The single source of truth for the running version is
  `brain/app/version.py`; it is reported by `GET /health` and shown in the
  UI footer.

## Security posture

- **LAN-only by design.** The app publishes one port on the docker host.
  Do not port-forward or expose it via a tunnel without adding auth in
  front of it. If you later expose it remotely, put it behind a reverse
  proxy with TLS + authentication.
- **Ingest API authentication.** Every `/api/v1/*` route requires
  `X-API-Key` matching `INGEST_API_KEY` when that variable is set. The app
  logs a warning at startup if it is not.
- **No secrets in the repo.** `.env` is gitignored; production secrets are
  injected by the deployment system (e.g. an Arcane GitOps sync's
  `envContent`). `.env.example` documents the keys with empty values.
- **Upload validation.** Only 16-bit PCM WAV is accepted; size-capped;
  files are stored under generated UUID names (no user-controlled paths).
- **Resource limits.** Each container has CPU/memory limits in compose so a
  long transcription cannot starve the host.
- **Data at rest** lives in docker volumes on your host. Back them up like
  any other private data.

## Roadmap

- [x] Ingest API + SQLite store + web UI
- [x] Whisper transcription pipeline
- [x] Speaker diarization (resemblyzer default, pyannote optional)
- [x] Local-LLM action items with speaker attribution
- [ ] ESP32-S3-BOX-3 recorder firmware (record-to-SD, one-button start/stop,
      Wi-Fi upload to the ingest API)
- [ ] Q&A over meeting history ("what did Mike promise, and by when?")
- [ ] Remote access via authenticated reverse proxy (optional)

## Hardware (recorder, future phase)

The brain runs on any docker host. The recorder is an **ESP32-S3-BOX-3**
(dual mics → better diarization, touch UI, microSD offline recording,
18650 battery) running custom firmware that records to SD and syncs
opportunistically over Wi-Fi. Firmware is a later phase; the ingest API
above is all it needs to work with.

## License

MIT — see [LICENSE](LICENSE).

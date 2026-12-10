# Security notes

Threat model and hardening for a self-hosted meeting-notes service. The
short version: **meetings are private by default because nothing leaves
your network, and the API is authenticated because anything on your LAN
should not be able to read or inject your meetings.**

## Principles

1. **No cloud dependency.** Transcription, diarization, and note extraction
   all run locally (faster-whisper + Ollama). No audio, transcripts, or
   summaries are sent to any external service.
2. **LAN-first exposure.** The stack publishes one port on the docker host.
   It is not internet-facing by default. **Multi-homed caveat:** if the host
   has several interfaces (e.g. multiple VLANs), the default `0.0.0.0` bind
   makes the port reachable on *every* segment. Set `APP_BIND_IP` to the one
   LAN address your recorder/phone should use, and/or add a firewall rule
   denying the published port from untrusted VLANs. The `X-API-Key` is still
   required regardless — binding is defense-in-depth, not the only gate.
3. **Secrets never live in git.** See "Secret handling" below.
4. **Least surprise.** Uploads are validated strictly; storage paths are
   generated, never user-controlled; containers have resource limits.

## Authentication

- Every `/api/v1/*` route requires `X-API-Key` matching `INGEST_API_KEY`
  when that variable is set. The app prints a startup warning if it is
  empty — treat that warning as a misconfiguration in production.
- The key is a shared secret: generate with a CSPRNG
  (`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`),
  inject via your orchestrator's secret mechanism, and rotate by
  redeploying with a new value.
- `/health` is intentionally unauthenticated (liveness probe only; it
  discloses nothing but status).
- The web UI reads/writes only through the authenticated API; the key is
  kept in the browser's localStorage (per-device). The HTML shell itself
  is not secret — it contains no data.

### Known limitations (v0.1.0)

- **Single shared key, no per-user accounts, no TLS.** Fine for a trusted
  LAN; not fine for internet exposure.
- **No rate limiting** on the API.
- If you expose the service beyond your LAN, put it behind a reverse proxy
  with TLS **and** authentication (e.g. OAuth proxy / access policy), and
  consider per-device keys. Do not port-forward the app port directly.

## Input validation & storage

- Uploads must be `.wav` **and** parse as 16-bit PCM (`wave` module);
  anything else is rejected with `400` and not stored.
- Size is capped (`MAX_UPLOAD_BYTES`, default 2 GiB) with streaming writes,
  so an oversized upload cannot fill the disk before rejection.
- Stored filenames are generated UUIDs; the client-supplied filename is
  kept only as a display label. No path traversal surface.
- The SQLite database and audio live in a docker volume on the host;
  protect host access accordingly.

## Container hardening

- CPU and memory limits per service (`deploy.resources.limits`) so a heavy
  transcription cannot starve co-located services.
- `restart: unless-stopped` for availability without masking crashes
  (failed jobs are recorded in the DB and UI).
- Images are built from pinned-family bases (`python:3.12-slim`,
  `ollama/ollama:latest` — pin a digest if your threat model requires
  reproducible builds).

## Secret handling

- `.env` is gitignored; `.env.example` contains key **names** with empty
  values only.
- Production secrets are injected at deploy time (orchestrator env
  injection, docker secrets, or a `chmod 600` EnvironmentFile).
- Before publishing any fork/derivative, run a secret scan over the staged
  diff (`gitleaks`, `trufflehog`, or `git diff --cached` + manual review).
  CI enforcement (e.g. a gitleaks action) is a recommended addition for
  teams.
- The HuggingFace token for the optional pyannote backend is a deploy-time
  secret like any other — never commit it, never bake it into an image.

## Data lifecycle

- Recordings are kept until you delete them (currently: no automatic
  retention; delete audio files / DB rows as needed — a retention policy
  is a reasonable future addition).
- Back up the `meeting_data` volume if the meetings matter; they are
  personal data — treat them with the same care as any confidential
  business record.

## Reporting issues

Please report security issues privately to the repository owner rather
than via public issues.

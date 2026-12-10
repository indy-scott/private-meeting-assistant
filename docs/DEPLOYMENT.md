# Deployment guide

meeting-brain is a single docker compose project. It runs anywhere Docker
runs — a homelab VM, a NUC, a spare server. This guide covers plain
`docker compose` and the GitOps pattern used by the author's homelab
(Arcane); adapt the GitOps part to whatever orchestrator you use.

## Requirements

- Docker Engine + compose v2
- ~20 GB free disk (models + images; Whisper large-v3 ≈ 3 GB, Gemma 12B ≈ 8 GB)
- 16 GB+ RAM recommended for the default model choices (see sizing below)
- A LAN the recorder/phone can reach

## Plain docker compose

```bash
git clone https://github.com/indy-scott/private-meeting-assistant
cd private-meeting-assistant/brain

cp .env.example .env
# set INGEST_API_KEY at minimum:
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

docker compose up -d --build

# one-time model pulls (persisted in named volumes)
docker compose exec ollama ollama pull gemma3:12b-it-qat

# verify
curl -s http://localhost:8100/health
```

Open `http://<host>:8100`, enter your ingest key when prompted, upload a
WAV, and watch the job progress.

## Secrets handling (important)

- **Never commit `.env` or any real key.** `.env` is gitignored;
  `.env.example` ships with empty values.
- In production, inject `INGEST_API_KEY` (and `HF_TOKEN` if using the
  pyannote diarization backend) through your orchestrator's secret
  mechanism — e.g. Arcane GitOps sync `envContent`, Docker secrets, or a
  systemd-escaped EnvironmentFile with `chmod 600`.
- Rotate the ingest key if it ever leaks: set a new value, redeploy, and
  update your recorder/UI.

## Sizing

Default `brain/docker-compose.yml` limits:

| Service | CPU | Memory | Notes |
|---|---|---|---|
| app | 1 | 1 GB | FastAPI + UI, light |
| worker | 6 | 12 GB | Whisper + diarization peak |
| ollama | 4 | 16 GB | Gemma 12B Q4 ≈ 8.8 GB weights + ~1-2 GB KV cache; 10G was OOM-killed mid-generation |

On smaller hosts, reduce the limits and switch models:

- `WHISPER_MODEL=medium` or `small` — faster, slightly less accurate.
- `LLM_MODEL=gemma3:4b-it-qat` — ~2× faster, ~5 GB resident; drop the
  ollama memory limit to 6 GB.
- Lower the worker/ollama `deploy.resources.limits` accordingly.

A 30-minute meeting takes roughly 6–12 min to transcribe (Whisper large-v3,
int8, 8 cores) plus a few minutes for the LLM stage — all asynchronous, so
the UI simply shows progress.

## GitOps deployment pattern (Arcane example)

The author deploys via [Arcane](https://github.com/getarcaneapp/arcane)
GitOps on a Docker host:

1. The repo is public; **no secrets are stored in it**.
2. Register the repository with the orchestrator (public repo → no auth
   credentials needed).
3. Create a **deploy sync** pointing at `brain/docker-compose.yml` with:
   - whole-directory sync enabled (build contexts live next to the compose
     file),
   - "redeploy after sync" enabled → every `git push` rebuilds and
     redeploys automatically,
   - an `envContent` block carrying `INGEST_API_KEY` (and model choices) —
     this is where secrets enter the system, injected at deploy time and
     never written to git.
4. Deploy loop: edit → commit → `git push` → orchestrator pulls, builds,
   redeploys → verify `/health` and a test upload.

Any orchestrator with compose-file sync + env injection (Portainer
stacks, Watchtower + a sync job, Coolify, Dokploy, ...) maps to the same
shape.

## Upgrading

```bash
git pull
docker compose build && docker compose up -d
```

Model volumes persist across upgrades. Check `CHANGELOG.md` for breaking
changes between versions.

## Backup

Everything private lives in three docker volumes:

- `meeting_data` — SQLite DB + recorded audio
- `whisper_models`, `ollama_models` — re-downloadable caches (not urgent)

Back up `meeting_data` like any other personal data:

```bash
docker run --rm -v meeting-brain_meeting_data:/data -v "$PWD:/backup" \
  alpine tar czf /backup/meeting-data-$(date +%F).tar.gz -C /data .
```

## Troubleshooting

| Symptom | Check |
|---|---|
| `401` on every API call | `INGEST_API_KEY` set on the server but key missing/wrong in client (UI stores it in localStorage — clear it and re-enter) |
| Job stuck `queued` | `docker compose logs worker` — is the worker up? DB writable? |
| Job `failed` | Error text is stored on the job/meeting rows and shown in the UI; `docker compose logs worker` for the traceback |
| No speaker labels | Worker log says why (e.g. resemblyzer model download failed). Notes still generate; set `DIARIZATION_BACKEND=none` to silence, or use pyannote with `HF_TOKEN` for higher quality |
| Ollama 404 on model | Pull it: `docker compose exec ollama ollama pull <LLM_MODEL>` |
| Port already in use | Change `APP_PORT` in `.env` |

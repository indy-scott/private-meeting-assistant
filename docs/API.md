# API reference

Base URL: `http://<host>:8100` (default port; see `APP_PORT`).

All `/api/v1/*` routes require the header `X-API-Key: *** when the
server has `INGEST_API_KEY` set (it should be, in any real deployment).
`/health` is unauthenticated for orchestrator probes.

## Health

```
GET /health
```

```json
{"status": "ok", "time": 1765400000.0, "version": "0.1.0"}
```

## Upload a recording

```
POST /api/v1/recordings
Content-Type: multipart/form-data
X-API-Key: ***

file: <16-bit PCM .wav>
```

- Only `.wav` files are accepted; the content is validated as 16-bit PCM
  (other widths/formats → `400`).
- Uploads larger than `MAX_UPLOAD_BYTES` → `413`.
- Missing/incorrect `X-API-Key` → `401`.

Response `201`:

```json
{"id": "a1b2c3d4e5f6", "status": "queued", "duration_s": 187.4}
```

Ideal recording format: 16 kHz mono 16-bit PCM WAV (the ESP32 recorder
firmware produces this; other sample rates are resampled by the pipeline).

## List meetings

```
GET /api/v1/meetings
```

Response `200` — newest first:

```json
[{"id": "a1b2c3d4e5f6", "filename": "meeting.wav", "duration_s": 187.4,
  "status": "done", "created_at": 1765400000.0, "error": null}]
```

Status values: `queued`, `running`, `done`, `failed`.

## Meeting detail

```
GET /api/v1/meetings/{id}
```

Response `200`:

```json
{
  "meeting": {"id": "...", "status": "done", "duration_s": 187.4, "...": "..."},
  "job": {"stage": "done", "status": "done", "error": null},
  "attendees": ["Scott", "Mike"],
  "transcript": [{"speaker": "SPEAKER_00", "start_s": 0.5, "end_s": 3.2,
                  "text": "I'd like to order 50 lbs of the medium roast."}],
  "action_items": [{"owner": "Mike", "task": "Deliver 50 lbs medium roast and bring two decaf samples",
                    "deadline": "Monday the 8th", "source": "I'll watch for that order and get the samples ready"}],
  "summary": "Adriana ordered ..."
}
```

`job.stage` progresses `transcribing → diarizing → llm → done` while the
pipeline runs; poll this endpoint (the UI does, every few seconds).

## Set attendees

```
POST /api/v1/meetings/{id}/attendees
Content-Type: application/json

{"attendees": ["Scott", "Mike"]}
```

Attendee names are passed to the LLM so it can map `SPEAKER_N` labels to
people and choose owner names for action items.

## Re-run notes

```
POST /api/v1/meetings/{id}/reprocess
```

Clears summary + action items and re-queues the LLM stage **without**
re-transcribing (useful after editing attendees). Returns `409` if no
transcript exists yet.

## Error shapes

```json
{"detail": "invalid or missing X-API-Key"}
```

`400` bad request · `401` auth · `404` unknown meeting · `409` conflict ·
`413` upload too large · `500` server error.

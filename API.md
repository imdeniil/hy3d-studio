# HY3D Studio API v1

Base URL: `https://api.example.com` (set via `HY3D_PUBLIC_BASE_URL` on the server).

Authentication for every `/api/v1/*` request:

```http
X-API-Key: <HY3D_API_KEY>
```

or `Authorization: Bearer <HY3D_API_KEY>`. The key is read from the process
environment (see `.env.example`); keep the real `.env` file at mode `600`.

If the service is reachable from untrusted networks, expose only `/api/v1/*`
behind TLS and keep the local UI unexposed; the UI is intentionally not part of
this API and is unauthenticated. See `Caddyfile.example` for an example.

## Agent scenario (what an external agent does)

The five supported steps, in the order a consumer agent uses them:

1. **Submit a text prompt** — `POST /api/v1/jobs/text` with `{"prompt": ...}`.
2. **Or submit a ZIP of 4 views** — `POST /api/v1/jobs/shape` (multipart `file`).
   (A single image goes to `/api/v1/jobs/image`.) Both return `job_id`.
3. **Optionally watch one generation** — `GET /api/v1/jobs/{id}/progress?wait=20`.
   This is optional; the notification in step 5 is enough. Print
   `status`/`stage`/`stage_progress`/`stalled`; do **not** loop on `log_tail`
   being empty (a queued job has no log yet — see `waiting_reason`).
4. **Get notified on completion** — the server POSTs `job.completed` /
   `job.failed` to `callback_url`, and (if given) uploads the result ZIP to
   `result_upload_url` first. Verify `X-HY3D-Signature`.
5. **Download + ACK** — `GET /api/v1/jobs/{id}/download`, then
   `POST /api/v1/jobs/{id}/ack`. On `success: true` the result directory is
   deleted; the job keeps `status: "delivered"`.

A runnable reference implementation of exactly this flow is
[`agent_scenario.py`](./agent_scenario.py):

```bash
export HY3D_API_BASE=http://127.0.0.1:7860
export HY3D_API_KEY=... HY3D_WEBHOOK_SECRET=...
python agent_scenario.py text "a small blue ceramic teapot"
python agent_scenario.py shape views.zip
```

Polling hints: use `callback_url` as the primary completion signal; poll at
most once every 10–20 s, or use the long poll (`?wait=20`) which returns as soon
as status/stage/progress changes. A job is hung only when `stalled` is `true`
(stage timeout exceeded, or the stage child process died).

## Queue / job creation

All creation endpoints return `{"job_id": "...", "status": "queued"}` and place
the job into the same internal queue as the UI. Full-pipeline jobs run one at a
time; shape-only jobs run up to `HY3D_SHAPE_WORKERS` in parallel (default 2, up
to 4).

Optional fields:

- `callback_url` — webhook URL for completion (`http`/`https`).
- `result_upload_url` — if set, on completion the server uploads a ZIP bundle
  there (multipart field `file`). The upload result is included in the webhook.
- `generation` — optional generation-parameter override for text/image jobs
  (JSON object for text, JSON-encoded multipart field for image). Shape-only
  jobs do not accept it (422). Full field reference and defaults:
  [PARAMETERS.md](PARAMETERS.md).
- If none of these is set, poll `GET /api/v1/jobs/{id}` and download manually.

If `callback_url` or `result_upload_url` is set, `HY3D_WEBHOOK_SECRET` must be
configured; otherwise the creation request returns 503.

### text

`POST /api/v1/jobs/text` (JSON)

```json
{
  "prompt": "a single red apple",
  "callback_url": "https://agent.example.com/hy3d/callback",
  "result_upload_url": "https://agent.example.com/hy3d/upload"
}
```

### image

`POST /api/v1/jobs/image` (multipart form)

```bash
curl -H "X-API-Key: KEY" \
  -F file=@object.png \
  -F callback_url=https://agent.example.com/hy3d/callback \
  -F result_upload_url=https://agent.example.com/hy3d/upload \
  https://api.example.com/api/v1/jobs/image
```

### shape-only

`POST /api/v1/jobs/shape` (multipart form) with a ZIP containing
`front`/`left`/`back`/`right` images.

```bash
curl -H "X-API-Key: KEY" \
  -F file=@views.zip \
  https://api.example.com/api/v1/jobs/shape
```

## Status / queue / progress

```http
GET /api/v1/jobs/{job_id}
GET /api/v1/jobs/{job_id}/progress
GET /api/v1/jobs/{job_id}/progress?wait=20
GET /api/v1/queue
```

Job status includes `status`, `stage`, `kind`, `shape`, `textured`, views and
`download_url` when done. For API jobs, `notification_status` and `upload_status`
report delivery state.

Progress (`/progress`, also nested as `progress` in the status response) is for
detecting a hung generation. It returns:

```json
{
  "status": "running",
  "stage": "shape",
  "stage_started_at": 123,
  "stage_elapsed_seconds": 42,
  "stage_timeout_seconds": 600,
  "job_elapsed_seconds": 96,
  "child_pid": 4567,
  "pid_alive": true,
  "heartbeat_at": 165,
  "heartbeat_age_seconds": 4,
  "stage_progress": {"current": 20, "total": 30, "percent": 66.7},
  "stalled": false,
  "waiting_reason": null,
  "log_available": true,
  "log_tail": ["..."]
}
```

`stage_progress` is parsed from the current stage's log progress bar (can be
`null` while loading or for Paint). `stalled` becomes true if the stage exceeds
its timeout or if `child_pid` was set but is no longer alive. The progress
heartbeat is updated every 5 seconds while the stage child process exists.
`log_available`/`log_tail` are empty for a queued job; `waiting_reason` then
explains why (`queued: ...` / `starting: ...`). Do not treat an empty
`log_tail` as "no progress" — use `status`, `stage`, `stage_progress` and
`stalled`. `stage_progress` is parsed from the **current stage only**, so a new stage
starts at `null` instead of showing the previous stage's 100%. `log_tail` is
always the tail of the whole job log.

`?wait=N` (0–30 s) long-polls: it returns immediately when status, stage or
progress changes, otherwise after N seconds. This lets an agent wait without
spamming the endpoint. `stage_elapsed_seconds` is frozen after completion.

Job metadata is persisted to `HY3D_STATE_DIR/<job_id>.json` (default:
`<project>/state/`), so status queries work after an app restart. On startup: queued jobs are put back in the
queue; jobs that were `running` are marked `failed` (`stage: "interrupted"`,
`error: "server restarted during generation; ..."`) and their owner receives the
normal `job.failed` webhook; finished API jobs whose notification never went
out are re-delivered (at-least-once). Disk artifacts survive until ACK/TTL.

## Webhook on completion

When an API job finishes (`done` or `failed`), the server POSTs JSON to
`callback_url` (up to 3 attempts). Headers:

```http
Content-Type: application/json
X-HY3D-Event: job.completed | job.failed
X-HY3D-Job-Id: <job_id>
X-HY3D-Signature: sha256=<HMAC-SHA256 over raw body using HY3D_WEBHOOK_SECRET>
```

Example:

```json
{
  "event": "job.completed",
  "job_id": "abc123def456",
  "status": "done",
  "kind": "full",
  "download_url": "https://api.example.com/api/v1/jobs/abc123def456/download",
  "files": {
    "shape": "/jobs/abc123def456/shape.glb",
    "textured": "/jobs/abc123def456/textured_mesh.glb",
    "views": ["..."],
    "generated": "/jobs/abc123def456/t2i.png"
  },
  "upload": {"url": "https://agent.example.com/hy3d/upload", "status": "ok", "http_status": 200, "attempts": 1},
  "created": 123,
  "completed_at": 124
}
```

If `result_upload_url` is set, the server uploads the ZIP **before** sending the
webhook; `upload.status` is `ok`, `failed` or `skipped`. The upload request has
`X-HY3D-Signature`, which is HMAC-SHA256 over the **raw ZIP file bytes** (not the
multipart body). Webhook `X-HY3D-Signature` is over the raw JSON body.

## Download / confirm / delete

Download the complete ZIP (textured GLB, shape, views, generated image, maps,
logs, `job.json`):

```bash
curl -H "X-API-Key: KEY" -o result.zip \
  https://api.example.com/api/v1/jobs/<job_id>/download
```

After the agent has successfully received/uploaded the result, send an ACK:

```bash
curl -H "X-API-Key: KEY" -H "Content-Type: application/json" \
  -d '{"success": true}' \
  https://api.example.com/api/v1/jobs/<job_id>/ack
```

The body is optional: `POST .../ack` with no body is treated as
`{"success": true}` (so a plain `curl -X POST` works and does not return 422).
ACK is accepted only for a finished job (`done`/`failed`); ACK during
`queued`/`running` returns **409** and deletes nothing.

The ZIP uploaded by the server and the ZIP returned by `/download` are built
separately, so their archive metadata/bytes may differ. Compare the extracted
file contents (or per-file hashes), not the raw `.zip` bytes.

On `{"success": true}` the server **deletes the entire job directory** (inputs,
views, shapes, textures, logs) and marks the job `delivered`; the job metadata
is kept for status queries. `success: false` keeps the result.

If no ACK arrives, API results are auto-deleted after
`HY3D_RESULT_TTL_HOURS` (default 24 h). UI jobs are not auto-deleted.

## Error handling (do not loop forever)

| Code | Meaning | What an agent should do |
|---|---|---|
| 401 | bad/missing API key | fix credentials; do not retry |
| 404 | job not found | treat as fatal (job never existed or was purged) |
| 409 | ACK before completion, or download before `done` | wait for `status` to finish, then retry |
| 410 | download after ACK/TTL (result deleted) | already delivered; stop |
| 422 / 400 | malformed request | fix the request; do not retry unchanged |
| 503 | server misconfigured (missing API key or webhook secret) | contact the operator; do not retry |

A job with `status: "queued"` is waiting for a worker and has no log yet — that
is not a hang. Use `stalled: true` (stage timeout exceeded or stage process
dead) as the hang signal, and prefer the webhook over polling.

## Security notes

- API key is the only inbound auth — use a long random key and TLS.
- Callback and upload URLs must be `http(s)`; the API key holder can direct the
  server to make outbound requests. Restrict at network/proxy level if needed.
- The UI (`/`, `/api/generate*`, `/api/shape_batch`) is not protected by this
  API key. Keep the UI off untrusted networks or block non-`/api/v1` paths at
  the proxy.

# HY3D Studio

A local text/image-to-3D pipeline with PBR texturing, exposed as a single FastAPI
app with a minimal web UI and an HTTP API for external agents.

Pipeline:

```text
text prompt ──► SDXL image ──┐
                              ├─► MV-Adapter (4 views) ─► Hunyuan3D-2mv shape ─► Hunyuan3D 2.1 Paint ─► textured GLB
image ────────────────────────┘
4-view ZIP ──────────────────────────────────────────────► Hunyuan3D-2mv shape ─► shape.glb
```

## Example

Prompt: `a small blue ceramic teapot`

![Example output](examples/preview.png)

[**examples/example.glb**](examples/example.glb) — the final PBR-textured mesh
(textures are embedded). Also see [examples/](examples/).

## Features

- **Text input**: SDXL generates the image, then the normal full pipeline runs.
- **Image input**: one PNG/JPG/WebP image goes through the full pipeline.
- **4-view ZIP input**: shape-only generation (`shape.glb`, no texture pass).
- **Web UI** and **API v1** in the same process.
- **API v1**: API key, callback webhook, optional ZIP upload, download, ACK,
  TTL cleanup, long-poll progress.
- **Progress / hang detection**: stage, stage progress, heartbeat, `stalled`.
- **Persistent job metadata** across app restarts (queued jobs are re-queued;
  interrupted jobs are marked failed and their callbacks are sent).

## Requirements

- NVIDIA CUDA GPU. The pipeline was built and measured on 32 GB V100-class
  cards with FP16; smaller cards may need lower resolutions/settings.
- Python 3.10+ and three Python environments:
  - **studio** — this app (FastAPI/uvicorn/httpx/Pillow);
  - **hunyuan** — Hunyuan3D-2 and Hunyuan3D-2.1 (PyTorch, `rembg`, upstream extras);
  - **mvadapter** — MV-Adapter and SDXL (PyTorch/diffusers).
- The upstream repositories include their own setup steps. In particular,
  Hunyuan3D-2.1 Paint compiles custom CUDA extensions; follow its README.
- Approximate host-RAM needs measured on a V100 test host:
  - MV-Adapter: ~20 GB;
  - Hunyuan3D-2mv: ~7.5–9.7 GB per process;
  - Hunyuan3D 2.1 Paint: ~6 GB.
  The full pipeline therefore runs one object at a time; shape-only mode can
  run up to `HY3D_SHAPE_WORKERS` shapes in parallel (default 2, up to 4). A
  single object cannot use more than one GPU (the models have no
  tensor/pipeline parallel mode).

## Repository layout

```text
app.py                    FastAPI app, queues, scheduler, API v1, UI
scripts/                  per-stage scripts
agent_scenario.py         reference consumer for the agent scenario
consumer_test.py          callback/upload/download/ACK test client
API.md                    API v1 reference
AGENT_EXTERNAL.example.md guide for an external agent (placeholders)
requirements.txt          dependencies for the studio environment
.env.example              all configuration variables
start-studio.sh           single-process launcher
hy3d-studio.service       example systemd unit
Caddyfile.example         example reverse proxy (API only)
examples/                 one sample result (preview + GLB)
```

## Configuration

Every filesystem path, model location and runtime setting is an environment
variable. Start from [`.env.example`](.env.example) and create `.env`
(`chmod 600`; it is ignored by git). The launcher sources `.env` if present
(the systemd example loads it with `EnvironmentFile`); if you run
`uvicorn app:app` directly, export the variables first.

| Variable | Purpose / default |
|---|---|
| `HY3D_HOME` | Project home; default is the directory containing `app.py` |
| `HY3D_JOBS_DIR` | Job directories; default `$HY3D_HOME/jobs` |
| `HY3D_STATE_DIR` | Persistent job metadata; default `$HY3D_HOME/state` |
| `HY3D_SCRIPTS_DIR` | Stage scripts; default `$HY3D_HOME/scripts` |
| `HY3D_HOST`, `HY3D_PORT` | Listen address for `start-studio.sh` |
| `HY3D_STUDIO_PYTHON` | Python of the studio environment (launcher) |
| `HY3D_HUNYUAN_PYTHON` | Python of the Hunyuan environment |
| `HY3D_MVADAPTER_PYTHON` | Python of the MV-Adapter/SDXL environment |
| `HY3D_MVADAPTER_DIR` | Path to the cloned MV-Adapter source |
| `HY3D_HUNYUAN3D2_DIR` | Path to the cloned Hunyuan3D-2 source |
| `HY3D_HUNYUAN3D21_DIR` | Path to the cloned Hunyuan3D-2.1 source |
| `HY3D_HF_HOME` | Hugging Face cache used by the pipeline |
| `HY3D_U2NET_HOME` | `rembg` model directory (default `~/.u2net`) |
| `HY3D_SDXL_MODEL` | Local SDXL diffusers directory (loaded with `local_files_only=True`) |
| `HY3D_SDXL_VAE_MODEL` | Local SDXL VAE directory (loaded with `local_files_only=True`) |
| `HY3D_MVADAPTER_MODEL` | Local MV-Adapter weights directory or repo id |
| `HY3D_SHAPE_MODEL` | Shape model; default `tencent/Hunyuan3D-2mv` |
| `HY3D_PAINT_MODEL` | Paint model; default `tencent/Hunyuan3D-2.1` |
| `HY3D_DINO_MODEL` | DINOv2 model; default `facebook/dinov2-giant` |
| `HY3D_REALESRGAN_CKPT` | Path to `RealESRGAN_x4plus.pth` |
| `HY3D_T2I_SEED`, `HY3D_T2I_STEPS` | SDXL seed / steps (default 42 / 20) |
| `HY3D_SHAPE_WORKERS` | Shape workers / GPU count (1–4, default 2) |
| `HY3D_BATCH_SIZE` | Full-pipeline batch size (default 1; RAM constraint) |
| `HY3D_BATCH_WINDOW` | Queue merge window in seconds (default 3.0) |
| `HY3D_API_KEY` | API v1 key (required for `/api/v1/*`) |
| `HY3D_WEBHOOK_SECRET` | HMAC secret for callback/upload signatures (required if either URL is used) |
| `HY3D_PUBLIC_BASE_URL` | Base URL used in `download_url` / callbacks |
| `HY3D_RESULT_TTL_HOURS` | Auto-delete unacknowledged API results (default 24) |

If a path is relative, it is resolved against the current working directory by
the process that receives it; the app's own defaults are project-relative.

## Installation

### 1. App environment and source tree

```bash
git clone https://github.com/imdeniil/hy3d-studio.git
cd hy3d-studio
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

### 2. Upstream pipelines

Clone the upstream repositories outside git tracking (the `vendor/` directory is
ignored):

```bash
mkdir -p vendor
git clone https://github.com/huanngzh/MV-Adapter.git vendor/MV-Adapter
git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.git vendor/Hunyuan3D-2
git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1.git vendor/Hunyuan3D-2.1
```

Create the **mvadapter** and **hunyuan** Python environments following each
upstream repository's installation instructions. Notes:

- `MV-Adapter` needs SDXL/diffusers and its own requirements; use that
  environment as `HY3D_MVADAPTER_PYTHON`.
- `Hunyuan3D-2` and `Hunyuan3D-2.1` share one environment in this project
  (`HY3D_HUNYUAN_PYTHON`). Follow the upstream requirements and compile the
  custom CUDA extensions required by Hunyuan3D-2.1 Paint.
- Install `rembg` in the **hunyuan** environment (used by background removal in
  `prep_input.py` and `split_views.py`).

### 3. Models

No model weights are included in this repository. Sources:

| Component | Source code | Weights |
|---|---|---|
| SDXL base | — | [stabilityai/stable-diffusion-xl-base-1.0](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0) |
| SDXL VAE | — | [madebyollin/sdxl-vae-fp16-fix](https://huggingface.co/madebyollin/sdxl-vae-fp16-fix) |
| MV-Adapter | [huanngzh/MV-Adapter](https://github.com/huanngzh/MV-Adapter) | [huanngzh/mv-adapter](https://huggingface.co/huanngzh/mv-adapter) (`mvadapter_i2mv_sdxl.safetensors`) |
| Hunyuan3D-2 (shape) | [Tencent-Hunyuan/Hunyuan3D-2](https://github.com/Tencent-Hunyuan/Hunyuan3D-2) | [tencent/Hunyuan3D-2mv](https://huggingface.co/tencent/Hunyuan3D-2mv) (`hunyuan3d-dit-v2-mv`) + VAE from [tencent/Hunyuan3D-2](https://huggingface.co/tencent/Hunyuan3D-2) (`hunyuan3d-vae-v2-0`) |
| Hunyuan3D-2.1 (Paint) | [Tencent-Hunyuan/Hunyuan3D-2.1](https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1) | [tencent/Hunyuan3D-2.1](https://huggingface.co/tencent/Hunyuan3D-2.1) (`hunyuan3d-paintpbr-v2-1`) |
| DINOv2 | — | [facebook/dinov2-giant](https://huggingface.co/facebook/dinov2-giant) |
| Real-ESRGAN | [xinntao/Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) | [RealESRGAN_x4plus.pth](https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth) |
| Background removal | [danielgatis/rembg](https://github.com/danielgatis/rembg) | `u2net` (downloaded by rembg on first use) |

Example downloads (paths match `.env.example`; adjust to your install):

```bash
pip install -U huggingface_hub
export HF_HOME=/opt/models/hf

hf download stabilityai/stable-diffusion-xl-base-1.0 --local-dir /opt/models/sdxl-fp16
hf download madebyollin/sdxl-vae-fp16-fix --local-dir /opt/models/sdxl-vae-fp16-fix
hf download huanngzh/mv-adapter --local-dir /opt/models/mv-adapter

hf download tencent/Hunyuan3D-2mv
hf download tencent/Hunyuan3D-2
hf download tencent/Hunyuan3D-2.1
hf download facebook/dinov2-giant

mkdir -p vendor/Hunyuan3D-2.1/hy3dpaint/ckpt
curl -L -o vendor/Hunyuan3D-2.1/hy3dpaint/ckpt/RealESRGAN_x4plus.pth \
  https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth
```

`HY3D_SHAPE_MODEL`, `HY3D_PAINT_MODEL` and `HY3D_DINO_MODEL` accept either a
Hugging Face repo id or a local path. The shape pipeline fetches the VAE from
`tencent/Hunyuan3D-2` automatically. `HY3D_SDXL_MODEL` and
`HY3D_SDXL_VAE_MODEL` are local diffusers directories (the scripts load them
with `local_files_only=True`). The `u2net` model is stored under
`HY3D_U2NET_HOME`; let `rembg` download it once or place `u2net.onnx` there
manually.

### 4. Configure and run

```bash
cp .env.example .env
chmod 600 .env
# edit paths, API key, webhook secret, public URL
./start-studio.sh
```

The example `.env` assumes the repository is at `/opt/hy3d-studio` and the
models are under `/opt/models`; adjust those values to your layout.

Run exactly **one** app process. Job queues and the in-memory job index are
per-process; multiple uvicorn workers are not supported. The app creates the
jobs/state directories automatically.

The service is then available at the configured listen address. The same
process serves the local UI and `/api/v1/*`; the UI is not protected by the API
key (see [API.md](API.md)). For an example systemd unit see
[`hy3d-studio.service`](hy3d-studio.service).

## API v1

Full reference: [API.md](API.md).

- `POST /api/v1/jobs/text`, `/image`, `/shape` — create a job.
- `GET /api/v1/jobs/{id}` — status and progress.
- `GET /api/v1/jobs/{id}/progress[?wait=0..30]` — long-poll progress.
- `GET /api/v1/jobs/{id}/download` — result ZIP.
- `POST /api/v1/jobs/{id}/ack` — confirm and delete the result.
- `GET /api/v1/queue` — queue state.

Required header: `X-API-Key: <HY3D_API_KEY>` (or `Authorization: Bearer ...`).
Use the optional `callback_url` to receive completion notifications, and
`result_upload_url` to receive the ZIP. Both are documented in `API.md`.

Reference consumers:

- [agent_scenario.py](agent_scenario.py) — text/image/shape job, progress
  long-poll, callback/upload verification, download, ACK.
- [consumer_test.py](consumer_test.py) — HMAC and upload/download/ACK test.

For an external agent, see [AGENT_EXTERNAL.example.md](AGENT_EXTERNAL.example.md)
(replace placeholders and point `HY3D_API_BASE` at your deployment).

Both reference clients read `HY3D_API_BASE` (default `http://127.0.0.1:7860`),
`HY3D_API_KEY`, `HY3D_WEBHOOK_SECRET`, `HY3D_CALLBACK_HOST` (default
`127.0.0.1`) and `HY3D_CALLBACK_PORT` (default `9999`); `consumer_test.py` also
reads `HY3D_PROMPT` (default `a small blue ceramic teapot`).

## Operational notes

- **One process only.** Do not start multiple workers/replicas: queues, job
  state and GPU scheduler locking are in-process.
- **Restart behavior:** metadata is stored as JSON in `HY3D_STATE_DIR`. On
  startup, queued jobs are re-queued; jobs that were `running` are marked
  `failed` (`stage: "interrupted"`) and their callbacks are sent. Delivered
  jobs keep their final status; artifacts are removed by ACK/TTL.
- **Memory:** the full pipeline runs one object at a time; shape-only uses up to
  `HY3D_SHAPE_WORKERS` workers/GPUs (default 2, max 4). Increase it only if your
  host RAM allows one 2mv process per worker.
- **UI exposure:** the UI and `/api/generate*` endpoints are unauthenticated;
  expose only `/api/v1/*` if the service is reachable from untrusted networks.
- **Text prompts:** SDXL is English-first; prompts are augmented with
  single-object/plain-background instructions.
- **UI preview:** the built-in web UI loads `model-viewer` from a public CDN;
  the 3D preview needs internet access.

## License

No license file is included for this repository's code. Third-party source code,
models and weights linked above retain their own licenses; review them before
use or redistribution.

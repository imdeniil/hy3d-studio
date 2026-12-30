from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

APP_DIR = Path(__file__).resolve().parent
BASE = Path(os.environ.get("HY3D_HOME", str(APP_DIR))).expanduser().resolve()
JOBS = Path(os.environ.get("HY3D_JOBS_DIR", str(BASE / "jobs"))).expanduser().resolve()
STATE_DIR = Path(os.environ.get("HY3D_STATE_DIR", str(BASE / "state"))).expanduser().resolve()
SCRIPTS = Path(os.environ.get("HY3D_SCRIPTS_DIR", str(BASE / "scripts"))).expanduser().resolve()
JOBS.mkdir(parents=True, exist_ok=True)
STATE_DIR.mkdir(parents=True, exist_ok=True)

HUN_PY = os.path.expanduser(os.environ.get("HY3D_HUNYUAN_PYTHON", sys.executable))
MV_PY = os.path.expanduser(os.environ.get("HY3D_MVADAPTER_PYTHON", sys.executable))
MV_DIR = Path(os.environ.get("HY3D_MVADAPTER_DIR", str(BASE / "vendor" / "MV-Adapter"))).expanduser().resolve()
HUN2_DIR = Path(os.environ.get("HY3D_HUNYUAN3D2_DIR", str(BASE / "vendor" / "Hunyuan3D-2"))).expanduser().resolve()
HUN21_DIR = Path(os.environ.get("HY3D_HUNYUAN3D21_DIR", str(BASE / "vendor" / "Hunyuan3D-2.1"))).expanduser().resolve()
PAINT_PATH = f"{HUN21_DIR}/hy3dpaint:{HUN21_DIR}"

HF_HOME = str(Path(os.environ.get("HY3D_HF_HOME", str(Path.home() / ".cache" / "huggingface"))).expanduser().resolve())
U2NET_HOME = str(Path(os.environ.get("HY3D_U2NET_HOME", str(Path.home() / ".u2net"))).expanduser().resolve())
SDXL_MODEL = os.path.expanduser(os.environ.get("HY3D_SDXL_MODEL", str(BASE / "models" / "sdxl-fp16")))
SDXL_VAE_MODEL = os.path.expanduser(os.environ.get("HY3D_SDXL_VAE_MODEL", str(BASE / "models" / "sdxl-vae-fp16-fix")))
MVADAPTER_MODEL = os.path.expanduser(os.environ.get("HY3D_MVADAPTER_MODEL", str(BASE / "models" / "mv-adapter")))

# Shape stage is the only parallel stage. Views/Paint use one GPU per batch.
SHAPE_WORKERS = max(1, min(4, int(os.environ.get("HY3D_SHAPE_WORKERS", "2"))))
BATCH_SIZE = max(1, min(SHAPE_WORKERS, int(os.environ.get("HY3D_BATCH_SIZE", "1"))))
BATCH_WINDOW = float(os.environ.get("HY3D_BATCH_WINDOW", "3.0"))

JOB_QUEUE: "queue.Queue[str]" = queue.Queue()
SHAPE_QUEUE: "queue.Queue[str]" = queue.Queue()
DELIVERY_QUEUE: "queue.Queue[str]" = queue.Queue()
API_KEY = os.environ.get("HY3D_API_KEY", "")
WEBHOOK_SECRET = os.environ.get("HY3D_WEBHOOK_SECRET", "")
PUBLIC_BASE_URL = os.environ.get("HY3D_PUBLIC_BASE_URL", "http://127.0.0.1:7860").rstrip("/")
RESULT_TTL_HOURS = float(os.environ.get("HY3D_RESULT_TTL_HOURS", "24"))
SHAPE_GPUS: "queue.Queue[int]" = queue.Queue()
for _gpu in range(SHAPE_WORKERS):
    SHAPE_GPUS.put(_gpu)
STATE: dict[str, dict[str, Any]] = {}
STATE_LOCK = threading.Lock()
# Job metadata survives an app restart: one JSON per job, kept even after ACK/TTL.


def _persist_state(job_id: str, snapshot: dict[str, Any]) -> None:
    """Write job metadata atomically. Never raise: metadata must not break a job."""
    try:
        tmp = STATE_DIR / f"{job_id}.json.tmp"
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, STATE_DIR / f"{job_id}.json")
    except OSError:
        pass


class _ReadWriteLock:
    """Full pipeline takes write (exclusive); shape-only workers take read."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writer = False

    def acquire_read(self) -> None:
        with self._cond:
            while self._writer:
                self._cond.wait()
            self._readers += 1

    def release_read(self) -> None:
        with self._cond:
            self._readers -= 1
            if self._readers == 0:
                self._cond.notify_all()

    def acquire_write(self) -> None:
        with self._cond:
            while self._writer or self._readers:
                self._cond.wait()
            self._writer = True

    def release_write(self) -> None:
        with self._cond:
            self._writer = False
            self._cond.notify_all()


MODE_LOCK = _ReadWriteLock()


def _update(job_id: str, **kwargs: Any) -> None:
    notify = False
    with STATE_LOCK:
        state = STATE.setdefault(job_id, {})
        old_stage = state.get("stage")
        state.update(kwargs)
        if "stage" in kwargs and kwargs["stage"] != old_stage:
            state["stage_started_at"] = time.time()
            # Progress bars and log_tail are parsed from this stage only.
            try:
                log_path = JOBS / job_id / "log.txt"
                state["stage_log_offset"] = log_path.stat().st_size if log_path.exists() else 0
            except OSError:
                state["stage_log_offset"] = 0
        if kwargs.get("status") in ("done", "failed"):
            state.setdefault("completed_at", time.time())
            if state.get("api_job") and not state.get("notify_queued"):
                state["notify_queued"] = True
                notify = True
        snapshot = dict(state)
    # Heartbeat churn is not worth a disk write on every 5 s tick.
    if set(kwargs) - {"heartbeat_at", "pid_alive"}:
        _persist_state(job_id, snapshot)
    if notify:
        DELIVERY_QUEUE.put(job_id)


def _state(job_id: str) -> dict[str, Any]:
    with STATE_LOCK:
        if job_id not in STATE:
            raise HTTPException(status_code=404, detail="job not found")
        return dict(STATE[job_id])


def _env(gpu: int | None, pythonpath: str | Path | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env["HF_HOME"] = HF_HOME
    env["U2NET_HOME"] = U2NET_HOME
    env["HY3D_SDXL_MODEL"] = SDXL_MODEL
    env["HY3D_SDXL_VAE_MODEL"] = SDXL_VAE_MODEL
    env["HY3D_MVADAPTER_MODEL"] = MVADAPTER_MODEL
    env["HY3D_HUNYUAN3D2_DIR"] = str(HUN2_DIR)
    env["HY3D_HUNYUAN3D21_DIR"] = str(HUN21_DIR)
    env["PYTHONUNBUFFERED"] = "1"
    env["HF_HUB_DISABLE_XET"] = "1"
    if gpu is None:
        env.pop("CUDA_VISIBLE_DEVICES", None)
    else:
        env["CUDA_VISIBLE_DEVICES"] = str(gpu)
    if pythonpath:
        env["PYTHONPATH"] = str(pythonpath)
    return env


def _run(
    cmd: list[str],
    env: dict[str, str],
    log_path: Path,
    timeout: int = 7200,
    job_id: str | None = None,
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log:
        log.write("\n$ " + " ".join(cmd) + "\n")
        log.flush()
        proc = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)
        if job_id:
            _update(
                job_id,
                child_pid=proc.pid,
                pid_alive=True,
                heartbeat_at=time.time(),
            )
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait()
            if job_id:
                _update(job_id, child_pid=None, pid_alive=False)
            raise RuntimeError(f"stage timeout after {timeout}s") from exc
        finally:
            if job_id:
                _update(job_id, child_pid=None, pid_alive=False)
    if proc.returncode != 0:
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
            tail_txt = " | ".join(tail)
        except Exception:
            tail_txt = ""
        raise RuntimeError(f"stage failed ({proc.returncode}): {tail_txt}")


STAGE_TIMEOUTS = {
    "text": 300,
    "prep": 180,
    "views": 900,
    "views_split": 240,
    "shape": 600,
    "paint": 600,
}


def _log_progress(job_id: str, offset: int = 0) -> dict[str, Any] | None:
    path = JOBS / job_id / "log.txt"
    if not path.exists():
        return None
    try:
        raw = path.read_bytes()
        text = raw[offset:][-65536:].decode("utf-8", errors="replace")
    except OSError:
        return None
    matches = re.findall(r"(\d+)/(\d+)", text)
    for current, total in reversed(matches):
        cur, tot = int(current), int(total)
        if tot >= 2 and cur <= tot:
            return {"current": cur, "total": tot, "percent": round(100.0 * cur / tot, 1)}
    return None


def _progress_payload(job_id: str) -> dict[str, Any]:
    state = _state(job_id)
    now = time.time()
    status = state.get("status")
    stage = state.get("stage")
    terminal = status in ("done", "failed", "delivered", "expired")
    created = state.get("created")
    completed = state.get("completed_at")
    # For finished jobs freeze the clock at completion instead of growing forever.
    end = completed if terminal and completed else now
    started = state.get("stage_started_at") or created or now
    elapsed = max(0.0, end - started)
    child_pid = state.get("child_pid")
    pid_alive = bool(child_pid and Path(f"/proc/{child_pid}").exists()) if child_pid else None
    heartbeat = state.get("heartbeat_at")
    timeout = STAGE_TIMEOUTS.get(stage, 900)
    stalled = bool(
        status == "running"
        and (
            elapsed > timeout
            or (child_pid is not None and pid_alive is False)
        )
    )
    log_tail: list[str] = []
    log_path = JOBS / job_id / "log.txt"
    log_bytes = 0
    stage_bytes = 0
    stage_offset = int(state.get("stage_log_offset") or 0)
    if log_path.exists():
        try:
            size = log_path.stat().st_size
            log_bytes = size
            with log_path.open("rb") as fh:
                fh.seek(stage_offset)
                stage_bytes = len(fh.read())
                fh.seek(max(0, size - 4000))
                log_tail = fh.read().decode("utf-8", errors="replace").splitlines()[-12:]
        except OSError:
            pass
    if status == "queued":
        waiting_reason = "queued: waiting for a worker"
    elif status == "running" and stage_bytes == 0:
        waiting_reason = "starting: no output for this stage yet"
    else:
        waiting_reason = None
    return {
        "job_id": job_id,
        "status": status,
        "stage": stage,
        "stage_started_at": started,
        "stage_elapsed_seconds": round(elapsed, 1),
        "stage_timeout_seconds": timeout,
        "job_elapsed_seconds": round(max(0.0, end - created), 1) if created else None,
        "child_pid": child_pid,
        "pid_alive": pid_alive,
        "heartbeat_at": heartbeat,
        "heartbeat_age_seconds": round(max(0.0, now - heartbeat), 1) if heartbeat else None,
        "stage_progress": _log_progress(job_id, 0 if terminal else stage_offset),
        "stalled": stalled,
        "waiting_reason": waiting_reason,
        "log_available": log_bytes > 0,
        "created": created,
        "completed_at": completed,
        "log_tail": log_tail,
    }


def _progress_marker(job_id: str) -> tuple[Any, ...]:
    """Cheap change detector for long-polling /progress."""
    with STATE_LOCK:
        state = dict(STATE.get(job_id) or {})
    if not state:
        raise HTTPException(status_code=404, detail="job not found")
    prog = _log_progress(
        job_id,
        0
        if state.get("status") in ("done", "failed", "delivered", "expired")
        else int(state.get("stage_log_offset") or 0),
    )
    return (
        state.get("status"),
        state.get("stage"),
        state.get("completed_at"),
        (prog or {}).get("current"),
        (prog or {}).get("total"),
    )


def _progress_worker() -> None:
    while True:
        time.sleep(5)
        with STATE_LOCK:
            active = [
                (jid, dict(st))
                for jid, st in STATE.items()
                if st.get("status") == "running" and st.get("child_pid")
            ]
        now = time.time()
        for job_id, snapshot in active:
            pid = snapshot.get("child_pid")
            if pid and Path(f"/proc/{pid}").exists():
                _update(job_id, heartbeat_at=now, pid_alive=True)


class GenerationParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    num_views: int = 6
    azimuth_deg: list[int] = Field(default_factory=lambda: [0, 45, 90, 180, 270, 315])
    view_indices: list[int] = Field(default_factory=lambda: [0, 2, 3, 4])
    shift_mode: Literal["default", "interpolated"] = "interpolated"
    shift_scale: float = Field(default=8.0, gt=0)
    guidance_scale: float = Field(default=7.0, gt=0)
    num_inference_steps: int = Field(default=40, gt=0)
    background_color: str = "#FFFFFF"
    object_scale: float = Field(default=0.65, gt=0, le=1.0)
    front_view: bool = True

    @field_validator("background_color")
    @classmethod
    def _validate_background_color(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", value):
            raise ValueError("background_color must be a #RRGGBB hex color")
        return value.upper()

    @model_validator(mode="after")
    def _validate_consistency(self) -> "GenerationParams":
        if self.num_views not in (4, 6):
            raise ValueError("num_views must be 4 or 6")
        if len(self.azimuth_deg) != self.num_views:
            raise ValueError("azimuth_deg must contain num_views values")
        if len(set(self.azimuth_deg)) != len(self.azimuth_deg):
            raise ValueError("azimuth_deg values must be unique")
        if len(self.view_indices) != 4 or len(set(self.view_indices)) != 4:
            raise ValueError("view_indices must contain four unique indices")
        if any(i < 0 or i >= self.num_views for i in self.view_indices):
            raise ValueError("view_indices are out of range")
        return self


class TextJobRequest(BaseModel):
    prompt: str
    callback_url: str | None = None
    result_upload_url: str | None = None
    generation: GenerationParams | None = None


class AckRequest(BaseModel):
    success: bool = True


def _parse_generation(raw: str | None) -> GenerationParams:
    if not raw or not raw.strip():
        return GenerationParams()
    try:
        return GenerationParams.model_validate_json(raw)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


_COLOR_NAMES = {
    "#FFFFFF": "pure white",
    "#F5F5F5": "light gray",
    "#808080": "gray",
    "#000000": "black",
}


def _t2i_prompt_suffix(gen: GenerationParams) -> str:
    color = _COLOR_NAMES.get(gen.background_color, "plain solid-color")
    parts = [
        "single object only",
        "centered",
        "full object visible with margins",
        f"object occupies about {round(gen.object_scale * 100)}% of the frame",
        f"plain {color} background",
        "studio lighting",
        "high detail",
    ]
    if gen.front_view:
        parts.append("strict front view")
    return ", ".join(parts)


def _t2i_negative_prompt(gen: GenerationParams) -> str:
    parts = [
        "multiple objects",
        "two objects",
        "text",
        "letters",
        "watermark",
        "logo",
        "collage",
        "cropped",
        "part of object",
        "blurry",
        "low quality",
        "deformed",
    ]
    if gen.front_view:
        parts.extend(["three-quarter view", "side view", "back view", "top view", "angled view"])
    if gen.background_color == "#FFFFFF":
        parts.append("gray background")
    return ", ".join(parts)


def _generation_for_job(job_id: str) -> GenerationParams:
    return GenerationParams.model_validate(_state(job_id).get("generation") or {})


def _require_api_key(request: Request) -> None:
    if not API_KEY:
        raise HTTPException(status_code=503, detail="HY3D_API_KEY is not configured")
    supplied = request.headers.get("x-api-key")
    if not supplied:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
    if not supplied or not hmac.compare_digest(supplied, API_KEY):
        raise HTTPException(status_code=401, detail="invalid API key", headers={"WWW-Authenticate": "ApiKey"})


def _check_job_id(job_id: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{12}", job_id):
        raise HTTPException(status_code=400, detail="invalid job id")


def _check_url(value: str | None, field: str) -> str | None:
    if not value:
        return None
    value = value.strip()
    if not value.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail=f"{field} must be http(s)")
    return value


def _sign(data: bytes) -> str:
    if not WEBHOOK_SECRET:
        raise RuntimeError("HY3D_WEBHOOK_SECRET is not configured")
    return "sha256=" + hmac.new(WEBHOOK_SECRET.encode("utf-8"), data, hashlib.sha256).hexdigest()


def _require_delivery_secret(callback_url: str | None, upload_url: str | None) -> None:
    if (callback_url or upload_url) and not WEBHOOK_SECRET:
        raise HTTPException(status_code=503, detail="HY3D_WEBHOOK_SECRET is not configured")


def _build_bundle(job_id: str) -> bytes:
    job = JOBS / job_id
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in (
            "shape.glb",
            "textured_mesh.glb",
            "textured_mesh.jpg",
            "textured_mesh_metallic.jpg",
            "textured_mesh_roughness.jpg",
            "views_grid.png",
            "t2i.png",
            "log.txt",
            "prompt.txt",
        ):
            path = job / name
            if path.exists():
                zf.write(path, name)
        views = job / "views"
        if views.exists():
            for path in sorted(views.glob("*.png")):
                zf.write(path, f"views/{path.name}")
        state = _state(job_id)
        meta = {
            k: state.get(k)
            for k in ("kind", "status", "stage", "prompt", "generation", "created", "completed_at")
        }
        meta["job_id"] = job_id
        zf.writestr("job.json", json.dumps(meta, ensure_ascii=False, indent=2))
    return buf.getvalue()


def _post_upload(url: str, job_id: str, data: bytes) -> dict[str, Any]:
    headers = {"X-HY3D-Job-Id": job_id, "X-HY3D-Signature": _sign(data)}
    last_error = ""
    for attempt in range(1, 4):
        try:
            response = httpx.post(
                url,
                files={"file": (f"{job_id}.zip", data, "application/zip")},
                headers=headers,
                timeout=120,
            )
            if 200 <= response.status_code < 300:
                return {"status": "ok", "http_status": response.status_code, "attempts": attempt}
            last_error = f"http {response.status_code}"
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(min(3 * attempt, 10))
    return {"status": "failed", "error": last_error, "attempts": 3}


def _post_callback(url: str, payload: dict[str, Any], job_id: str, event: str) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-HY3D-Event": event,
        "X-HY3D-Job-Id": job_id,
        "X-HY3D-Signature": _sign(body),
    }
    last_error = ""
    for attempt in range(1, 4):
        try:
            response = httpx.post(url, content=body, headers=headers, timeout=30)
            if 200 <= response.status_code < 300:
                return {"status": "ok", "http_status": response.status_code, "attempts": attempt}
            last_error = f"http {response.status_code}"
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
        time.sleep(min(3 * attempt, 10))
    return {"status": "failed", "error": last_error, "attempts": 3}


def _deliver_job(job_id: str) -> None:
    state = _state(job_id)
    if state.get("deleted"):
        return
    if (state.get("callback_url") or state.get("upload_url")) and not WEBHOOK_SECRET:
        _update(
            job_id,
            notification_status="failed",
            notification_error="HY3D_WEBHOOK_SECRET is not configured",
        )
        return
    status = state.get("status")
    bundle: bytes | None = None
    upload: dict[str, Any] = {"status": "skipped", "url": state.get("upload_url")}
    if status == "done":
        bundle = _build_bundle(job_id)
        upload_url = state.get("upload_url")
        if upload_url and bundle is not None:
            upload = _post_upload(upload_url, job_id, bundle)
            upload["url"] = upload_url
            _update(job_id, upload_status=upload.get("status"))
    event = "job.completed" if status == "done" else "job.failed"
    payload = {
        "event": event,
        "job_id": job_id,
        "status": status,
        "kind": state.get("kind"),
        "stage": state.get("stage"),
        "error": state.get("error"),
        "download_url": f"{PUBLIC_BASE_URL}/api/v1/jobs/{job_id}/download" if status == "done" else None,
        "files": {
            "shape": state.get("shape"),
            "textured": state.get("textured"),
            "views": state.get("views"),
            "generated": state.get("generated"),
        },
        "upload": upload,
        "created": state.get("created"),
        "completed_at": state.get("completed_at"),
        "duration_seconds": (
            round(max(0.0, (state.get("completed_at") or time.time()) - state.get("created", time.time())), 1)
        ),
    }
    callback_url = state.get("callback_url")
    if callback_url:
        result = _post_callback(callback_url, payload, job_id, event)
        _update(job_id, notification_status=result["status"], notification_error=result.get("error"))
    else:
        _update(job_id, notification_status="no_callback")


def _delivery_worker() -> None:
    while True:
        job_id = DELIVERY_QUEUE.get()
        try:
            _deliver_job(job_id)
        except Exception as exc:  # noqa: BLE001
            _update(job_id, notification_status="failed", notification_error=str(exc))


def _expiry_worker() -> None:
    while True:
        time.sleep(300)
        cutoff = time.time() - RESULT_TTL_HOURS * 3600
        with STATE_LOCK:
            candidates = [
                (job_id, dict(state))
                for job_id, state in STATE.items()
                if state.get("api_job")
                and not state.get("deleted")
                and state.get("status") in ("done", "failed")
                and state.get("completed_at", 0) < cutoff
            ]
        for job_id, _state_snapshot in candidates:
            shutil.rmtree(JOBS / job_id, ignore_errors=True)
            _update(job_id, deleted=True, status="expired", deleted_at=time.time())


def _views_stage(job_id: str) -> None:
    job = JOBS / job_id
    log_path = job / "log.txt"
    gen = _generation_for_job(job_id)
    _update(job_id, status="running", stage="prep", gpu=0)
    source = job / "input.png"
    prompt_file = job / "prompt.txt"
    if prompt_file.exists():
        _update(job_id, stage="text", gpu=0)
        generated = job / "t2i.png"
        t2i_env = _env(0)
        t2i_env["HY3D_T2I_SUFFIX"] = _t2i_prompt_suffix(gen)
        t2i_env["HY3D_T2I_NEGATIVE"] = _t2i_negative_prompt(gen)
        _run(
            [MV_PY, str(SCRIPTS / "run_t2i.py"), str(prompt_file), str(generated)],
            t2i_env,
            log_path,
            job_id=job_id,
        )
        _update(job_id, generated=f"/jobs/{job_id}/t2i.png")
        source = generated
    _update(job_id, stage="prep")
    _run(
        [HUN_PY, str(SCRIPTS / "prep_input.py"), str(source), str(job / "input_rgba.png")],
        _env(None),
        log_path,
        job_id=job_id,
    )
    _update(job_id, stage="views")
    _run(
        [
            MV_PY,
            f"{MV_DIR}/scripts/inference_i2mv_sdxl.py",
            "--base_model", SDXL_MODEL,
            "--vae_model", SDXL_VAE_MODEL,
            "--adapter_path", MVADAPTER_MODEL,
            "--num_views", str(gen.num_views),
            "--azimuth_deg", *[str(a) for a in gen.azimuth_deg],
            "--shift_mode", gen.shift_mode,
            "--shift_scale", str(gen.shift_scale),
            "--object_scale", str(gen.object_scale),
            "--background_color", gen.background_color,
            "--image", str(job / "input_rgba.png"),
            "--output", str(job / "views_grid.png"),
            "--num_inference_steps", str(gen.num_inference_steps),
            "--guidance_scale", str(gen.guidance_scale),
            "--seed", "42",
            "--text", "high quality",
        ],
        _env(0, MV_DIR),
        log_path,
        job_id=job_id,
    )
    _update(job_id, stage="views_split")
    _run(
        [
            HUN_PY,
            str(SCRIPTS / "split_views.py"),
            str(job / "views_grid.png"),
            str(job / "views"),
            "--num-views", str(gen.num_views),
            "--indices", ",".join(str(i) for i in gen.view_indices),
        ],
        _env(None),
        log_path,
        job_id=job_id,
    )


def _shape_stage(job_id: str, gpu: int) -> None:
    job = JOBS / job_id
    _update(job_id, status="running", stage="shape", gpu=gpu)
    _run(
        [HUN_PY, str(SCRIPTS / "run_2mv.py"), str(job / "views"), str(job / "shape.glb")],
        _env(gpu, HUN2_DIR),
        job / "log.txt",
        job_id=job_id,
    )


def _paint_stage(job_id: str) -> None:
    job = JOBS / job_id
    _update(job_id, stage="paint", gpu=0)
    _run(
        [
            HUN_PY,
            str(SCRIPTS / "run_paint.py"),
            str(job / "shape.glb"),
            str(job / "views" / "front.png"),
            str(job),
        ],
        _env(0, PAINT_PATH),
        job / "log.txt",
        job_id=job_id,
    )
    textured = job / "textured_mesh.glb"
    if not textured.exists():
        candidates = sorted(job.glob("*textured*.glb"), key=lambda p: p.stat().st_mtime)
        if candidates:
            textured = candidates[-1]
    if not textured.exists():
        raise RuntimeError("textured GLB was not produced")
    views = []
    for name in ("front", "left", "back", "right"):
        p = job / "views" / f"{name}.png"
        if p.exists():
            views.append(f"/jobs/{job_id}/views/{name}.png")
    _update(
        job_id,
        status="done",
        stage="done",
        views=views,
        grid=f"/jobs/{job_id}/views_grid.png",
        shape=f"/jobs/{job_id}/shape.glb",
        textured=f"/jobs/{job_id}/{textured.name}",
        log=f"/jobs/{job_id}/log.txt",
    )


def _finish_shape_job(job_id: str) -> None:
    job = JOBS / job_id
    shape = job / "shape.glb"
    if not shape.exists():
        raise RuntimeError("shape GLB was not produced")
    views = []
    for name in ("front", "left", "back", "right"):
        p = job / "views" / f"{name}.png"
        if p.exists():
            views.append(f"/jobs/{job_id}/views/{name}.png")
    _update(
        job_id,
        status="done",
        stage="done",
        views=views,
        shape=f"/jobs/{job_id}/shape.glb",
        log=f"/jobs/{job_id}/log.txt",
    )


def _shape_worker() -> None:
    while True:
        job_id = SHAPE_QUEUE.get()
        gpu = SHAPE_GPUS.get()
        MODE_LOCK.acquire_read()
        try:
            _shape_stage(job_id, gpu)
            _finish_shape_job(job_id)
        except Exception as exc:  # noqa: BLE001
            _update(job_id, status="failed", stage="shape", error=str(exc))
        finally:
            MODE_LOCK.release_read()
            SHAPE_GPUS.put(gpu)


def _process_batch(batch: list[str]) -> None:
    ready: list[str] = []
    for job_id in batch:
        try:
            _views_stage(job_id)
            ready.append(job_id)
        except Exception as exc:  # noqa: BLE001
            _update(job_id, status="failed", stage="views", error=str(exc))
    if not ready:
        return

    def shape_one(item: tuple[int, str]) -> tuple[str, str | None]:
        idx, job_id = item
        try:
            _shape_stage(job_id, idx)
            return job_id, None
        except Exception as exc:  # noqa: BLE001
            _update(job_id, status="failed", stage="shape", error=str(exc))
            return job_id, str(exc)

    with ThreadPoolExecutor(max_workers=min(SHAPE_WORKERS, len(ready))) as pool:
        results = list(pool.map(shape_one, list(enumerate(ready))))

    for job_id, shape_error in results:
        if shape_error:
            continue
        try:
            _paint_stage(job_id)
        except Exception as exc:  # noqa: BLE001
            _update(job_id, status="failed", stage="paint", error=str(exc))


def _scheduler_loop() -> None:
    while True:
        first = JOB_QUEUE.get()
        batch = [first]
        deadline = time.time() + BATCH_WINDOW
        while len(batch) < BATCH_SIZE:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                batch.append(JOB_QUEUE.get(timeout=remaining))
            except queue.Empty:
                break
        MODE_LOCK.acquire_write()
        try:
            _process_batch(batch)
        except Exception as exc:  # noqa: BLE001
            for job_id in batch:
                _update(job_id, status="failed", stage="scheduler", error=str(exc))
        finally:
            MODE_LOCK.release_write()


def _restore_state() -> None:
    """Reload job metadata after a restart.

    - queued jobs are re-queued (their inputs are on disk);
    - running jobs cannot survive: they are marked failed and the owner is
      notified through the normal delivery path;
    - finished API jobs whose notification was never sent are delivered again;
    - deleted jobs keep their final status (for ACK/TTL queries).
    """
    if not STATE_DIR.exists():
        return
    for path in sorted(STATE_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        job_id = data.get("job_id") or path.stem
        data["job_id"] = job_id
        status = data.get("status")
        job_dir = JOBS / job_id
        if not data.get("deleted") and not job_dir.exists():
            # Artifacts were removed behind our back: keep metadata, drop queueing.
            data["deleted"] = True
            data["status"] = "expired" if status not in ("delivered", "expired") else status
            data["deleted_at"] = data.get("deleted_at") or time.time()
        reloaded = False
        if status == "running" and not data.get("deleted"):
            data.update(
                status="failed",
                stage="interrupted",
                error="server restarted during generation; please resubmit the job",
                completed_at=time.time(),
                child_pid=None,
                pid_alive=False,
                notify_queued=False,
                notification_status=None,
                upload_status=None,
            )
            reloaded = True
        with STATE_LOCK:
            STATE[job_id] = data
        if data.get("deleted"):
            _persist_state(job_id, data)
            continue
        if reloaded:
            if data.get("api_job"):
                with STATE_LOCK:
                    STATE[job_id]["notify_queued"] = True
                DELIVERY_QUEUE.put(job_id)
            _persist_state(job_id, STATE[job_id])
        elif status == "queued":
            if data.get("kind") == "shape":
                SHAPE_QUEUE.put(job_id)
            else:
                JOB_QUEUE.put(job_id)
        elif data.get("api_job") and data.get("notification_status") is None:
            with STATE_LOCK:
                STATE[job_id]["notify_queued"] = True
            DELIVERY_QUEUE.put(job_id)


_restore_state()
threading.Thread(target=_scheduler_loop, name="hy3d-batch-scheduler", daemon=True).start()
for _i in range(SHAPE_WORKERS):
    threading.Thread(target=_shape_worker, name=f"hy3d-shape-{_i}", daemon=True).start()
threading.Thread(target=_delivery_worker, name="hy3d-delivery", daemon=True).start()
threading.Thread(target=_expiry_worker, name="hy3d-expiry", daemon=True).start()
threading.Thread(target=_progress_worker, name="hy3d-progress", daemon=True).start()

app = FastAPI(title="HY3D Studio", version="0.2")
app.mount("/jobs", StaticFiles(directory=str(JOBS)), name="jobs")


@app.get("/health")
def health() -> dict[str, Any]:
    with STATE_LOCK:
        active = sum(1 for s in STATE.values() if s.get("status") in ("queued", "running"))
    return {
        "ok": True,
        "shape_workers": SHAPE_WORKERS,
        "shape_queue": SHAPE_QUEUE.qsize(),
        "batch_size": BATCH_SIZE,
        "batch_window_s": BATCH_WINDOW,
        "active_jobs": active,
    }


async def _save_upload(file: UploadFile, **meta: Any) -> str:
    meta.setdefault("generation", GenerationParams().model_dump())
    job_id = uuid.uuid4().hex[:12]
    job = JOBS / job_id
    job.mkdir(parents=True, exist_ok=True)
    suffix = Path(file.filename or "input").suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        suffix = ".png"
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty file")
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"not an image: {exc}") from exc
    (job / f"input{suffix}").write_bytes(data)
    _update(job_id, kind="full", status="queued", stage="queued", created=time.time(), **meta)
    JOB_QUEUE.put(job_id)
    return job_id


async def _save_shape_upload(file: UploadFile, **meta: Any) -> str:
    job_id = uuid.uuid4().hex[:12]
    job = JOBS / job_id
    job.mkdir(parents=True, exist_ok=True)
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="empty zip")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"not a zip: {exc}") from exc
    found: dict[str, str] = {}
    with zf:
        for name in zf.namelist():
            base = Path(name).name.lower()
            stem = base.split(".")[0]
            if stem in ("front", "left", "back", "right") and base.endswith((".png", ".jpg", ".jpeg", ".webp")):
                found.setdefault(stem, name)
        missing = [n for n in ("front", "left", "back", "right") if n not in found]
        if missing:
            raise HTTPException(status_code=400, detail=f"zip missing views: {missing}")
        views_dir = job / "views"
        views_dir.mkdir(parents=True, exist_ok=True)
        for name in ("front", "left", "back", "right"):
            raw = zf.read(found[name])
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    im.convert("RGBA").save(views_dir / f"{name}.png")
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(status_code=400, detail=f"bad view {name}: {exc}") from exc
    _update(
        job_id,
        kind="shape",
        status="queued",
        stage="queued",
        created=time.time(),
        views=[f"/jobs/{job_id}/views/{n}.png" for n in ("front", "left", "back", "right")],
        **meta,
    )
    SHAPE_QUEUE.put(job_id)
    return job_id


def _create_text_job(prompt: str, **meta: Any) -> str:
    meta.setdefault("generation", GenerationParams().model_dump())
    prompt = prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="empty prompt")
    if len(prompt) > 2000:
        raise HTTPException(status_code=400, detail="prompt too long")
    job_id = uuid.uuid4().hex[:12]
    job = JOBS / job_id
    job.mkdir(parents=True, exist_ok=True)
    (job / "prompt.txt").write_text(prompt, encoding="utf-8")
    _update(job_id, kind="full", status="queued", stage="queued", created=time.time(), prompt=prompt, **meta)
    JOB_QUEUE.put(job_id)
    return job_id


@app.post("/api/generate")
async def generate(file: UploadFile = File(...)) -> dict[str, Any]:
    return {"job_id": await _save_upload(file)}


@app.post("/api/generate_batch")
async def generate_batch(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    return {"job_ids": [await _save_upload(f) for f in files]}


@app.post("/api/generate_text")
async def generate_text(prompt: str = Form(...)) -> dict[str, Any]:
    return {"job_id": _create_text_job(prompt)}


@app.post("/api/shape_batch")
async def shape_batch(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    return {"job_ids": [await _save_shape_upload(f) for f in files]}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str) -> dict[str, Any]:
    data = _state(job_id)
    data["job_id"] = job_id
    return data


@app.post("/api/v1/jobs/text", dependencies=[Depends(_require_api_key)])
def api_text_job(req: TextJobRequest) -> dict[str, Any]:
    callback_url = _check_url(req.callback_url, "callback_url")
    upload_url = _check_url(req.result_upload_url, "result_upload_url")
    _require_delivery_secret(callback_url, upload_url)
    gen = req.generation or GenerationParams()
    job_id = _create_text_job(
        req.prompt,
        api_job=True,
        callback_url=callback_url,
        upload_url=upload_url,
        generation=gen.model_dump(),
    )
    return {"job_id": job_id, "status": "queued"}


@app.post("/api/v1/jobs/image", dependencies=[Depends(_require_api_key)])
async def api_image_job(
    file: UploadFile = File(...),
    callback_url: str | None = Form(None),
    result_upload_url: str | None = Form(None),
    generation: str | None = Form(None),
) -> dict[str, Any]:
    callback_url = _check_url(callback_url, "callback_url")
    upload_url = _check_url(result_upload_url, "result_upload_url")
    _require_delivery_secret(callback_url, upload_url)
    gen = _parse_generation(generation)
    job_id = await _save_upload(
        file,
        api_job=True,
        callback_url=callback_url,
        upload_url=upload_url,
        generation=gen.model_dump(),
    )
    return {"job_id": job_id, "status": "queued"}


@app.post("/api/v1/jobs/shape", dependencies=[Depends(_require_api_key)])
async def api_shape_job(
    file: UploadFile = File(...),
    callback_url: str | None = Form(None),
    result_upload_url: str | None = Form(None),
    generation: str | None = Form(None),
) -> dict[str, Any]:
    callback_url = _check_url(callback_url, "callback_url")
    upload_url = _check_url(result_upload_url, "result_upload_url")
    _require_delivery_secret(callback_url, upload_url)
    if generation:
        raise HTTPException(
            status_code=422,
            detail="generation parameters are only supported for text/image jobs",
        )
    job_id = await _save_shape_upload(file, api_job=True, callback_url=callback_url, upload_url=upload_url)
    return {"job_id": job_id, "status": "queued"}


@app.get("/api/v1/queue", dependencies=[Depends(_require_api_key)])
def api_queue() -> dict[str, Any]:
    with STATE_LOCK:
        active = sum(1 for s in STATE.values() if s.get("status") in ("queued", "running"))
    return {
        "full_queue": JOB_QUEUE.qsize(),
        "shape_queue": SHAPE_QUEUE.qsize(),
        "active_jobs": active,
        "shape_workers": SHAPE_WORKERS,
        "batch_size": BATCH_SIZE,
    }


@app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(_require_api_key)])
def api_job_status(job_id: str) -> dict[str, Any]:
    _check_job_id(job_id)
    data = _state(job_id)
    data["job_id"] = job_id
    if data.get("status") == "done" and not data.get("deleted"):
        data["download_url"] = f"{PUBLIC_BASE_URL}/api/v1/jobs/{job_id}/download"
    data["progress"] = _progress_payload(job_id)
    return data


@app.get("/api/v1/jobs/{job_id}/progress", dependencies=[Depends(_require_api_key)])
def api_job_progress(job_id: str, wait: float = Query(0, ge=0, le=30)) -> dict[str, Any]:
    _check_job_id(job_id)
    if wait > 0:
        # Long poll: return as soon as status/stage/progress changes, else after `wait` s.
        deadline = time.time() + wait
        marker = _progress_marker(job_id)
        while time.time() < deadline:
            time.sleep(0.5)
            if _progress_marker(job_id) != marker:
                break
    return _progress_payload(job_id)


@app.get("/api/v1/jobs/{job_id}/download", dependencies=[Depends(_require_api_key)])
def api_download(job_id: str) -> Response:
    _check_job_id(job_id)
    data = _state(job_id)
    if data.get("deleted"):
        raise HTTPException(status_code=410, detail="result deleted")
    if data.get("status") != "done":
        raise HTTPException(status_code=409, detail="job is not done")
    bundle = _build_bundle(job_id)
    return Response(
        content=bundle,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{job_id}.zip"'},
    )


@app.post("/api/v1/jobs/{job_id}/ack", dependencies=[Depends(_require_api_key)])
async def api_ack(job_id: str, request: Request) -> dict[str, Any]:
    _check_job_id(job_id)
    data = _state(job_id)
    if data.get("deleted"):
        return {"deleted": True, "already": True}
    raw = await request.body()
    success = True
    if raw.strip():
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="JSON body must be an object")
        success = bool(payload.get("success", True))
    if not success:
        _update(job_id, ack_status="rejected", ack_at=time.time())
        return {"deleted": False, "success": False}
    if data.get("status") not in ("done", "failed"):
        raise HTTPException(
            status_code=409,
            detail=f"job is {data.get('status')}; ack is accepted only after completion",
        )
    shutil.rmtree(JOBS / job_id, ignore_errors=True)
    _update(job_id, status="delivered", deleted=True, ack_status="ok", ack_at=time.time(), deleted_at=time.time())
    return {"deleted": True, "success": True}


HTML = r"""
<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>HY3D Studio</title>
<script type="module" src="https://ajax.googleapis.com/ajax/libs/model-viewer/3.5.0/model-viewer.min.js"></script>
<style>
body{font-family:system-ui,sans-serif;margin:2rem;max-width:1200px}
h1{margin:0 0 .25rem}
.sub{color:#666;margin-bottom:1.5rem}
button{padding:.6rem 1.2rem;font-size:1rem;cursor:pointer}
input[type=file]{padding:.4rem 0}
textarea{width:100%;max-width:700px;padding:.6rem;font:inherit}
.card{border:1px solid #ddd;border-radius:10px;padding:1rem;margin:1rem 0}
.status{margin:.5rem 0;white-space:pre-wrap}
.views{display:flex;gap:8px;flex-wrap:wrap}
.views img{width:170px;height:170px;object-fit:contain;background:#ddd;border-radius:6px}
.models{display:flex;gap:1.5rem;flex-wrap:wrap;margin-top:.5rem}
model-viewer{width:260px;height:260px;background:#eee;border-radius:8px}
a{color:#0645ad}
.err{color:#a00;white-space:pre-wrap}
</style>
</head>
<body>
<h1>HY3D Studio</h1>
<div class="sub">Полный пайплайн: один объект за раз. Shape-only: 2 объекта одновременно на 2 GPU.</div>

<h2>Текст → картинка → 3D</h2>
<div class="sub">SDXL лучше понимает English. Опишите один объект: «a red apple», «a vintage brass lantern»...</div>
<textarea id="prompt" rows="3" placeholder="a single red apple"></textarea>
<button id="textGo">Сгенерировать по тексту</button>
<div id="textStatus" class="status">Ожидание.</div>

<h2>Картинка → 3D</h2>
<input id="file" type="file" accept="image/*">
<button id="go">Сгенерировать полный пайплайн</button>
<div id="status" class="status">Ожидание.</div>

<h2>Shape-only (2 GPU)</h2>
<div class="sub">Загрузите один или несколько zip. В каждом zip должны быть front.png, left.png, back.png, right.png.</div>
<input id="views" type="file" accept=".zip,application/zip" multiple>
<button id="shapeGo">Сгенерировать shape</button>
<div id="shapeStatus" class="status">Ожидание.</div>
<div id="jobs"></div>
<script>
const $ = id => document.getElementById(id);
let jobs = [];
let timer = null;

function render(states) {
  const cards = states.map((s, i) => {
    const views = (s.views || []).map(u => `<img src="${u}?t=${Date.now()}">`).join('');
    const err = s.error ? `<div class="err">${s.error}</div>` : '';
    const gen = s.generated ? `<div class="status">Сгенерированный исходник</div><div class="views"><img src="${s.generated}?t=${Date.now()}"></div>` : '';
    return `<div class="card">
      <div><b>${s.job_id}</b> — ${s.status || ''} / ${s.stage || ''}</div>
      <div class="status">${s.status === 'failed' ? 'ошибка' : (s.status === 'done' ? 'готово' : 'выполняется...')}</div>
      ${err}
      ${gen}
      <div class="views">${views}</div>
      <div class="models">
        <div><div>Shape (GLB)</div><model-viewer id="shape-${i}" camera-controls auto-rotate></model-viewer><div id="shapelink-${i}"></div></div>
        <div><div>Textured PBR (GLB)</div><model-viewer id="textured-${i}" camera-controls auto-rotate></model-viewer><div id="texturedlink-${i}"></div></div>
      </div>
    </div>`;
  }).join('');
  $('jobs').innerHTML = cards;
  states.forEach((s, i) => {
    if (s.shape) {
      const e = $('shape-' + i); if (e) e.src = s.shape;
      const l = $('shapelink-' + i); if (l) l.innerHTML = `<a href="${s.shape}" target="_blank">скачать shape.glb</a>`;
    }
    if (s.textured) {
      const e = $('textured-' + i); if (e) e.src = s.textured;
      const l = $('texturedlink-' + i); if (l) l.innerHTML = `<a href="${s.textured}" target="_blank">скачать textured GLB</a> <span>·</span> <a href="${s.log}" target="_blank">лог</a>`;
    }
  });
}

async function poll() {
  if (!jobs.length) return;
  const states = [];
  for (const id of jobs) {
    const r = await fetch('/api/jobs/' + id);
    if (r.ok) states.push(await r.json());
  }
  if (states.length) render(states);
  if (states.every(s => s.status === 'done' || s.status === 'failed')) {
    if (timer) { clearInterval(timer); timer = null; }
  }
}

$('go').onclick = async () => {
  const files = Array.from($('file').files);
  if (!files.length) { alert('Выберите изображение'); return; }
  $('status').textContent = 'Отправка...';
  const fd = new FormData();
  files.forEach(f => fd.append('files', f));
  const r = await fetch('/api/generate_batch', {method: 'POST', body: fd});
  const j = await r.json();
  if (!r.ok) { $('status').textContent = 'Ошибка: ' + JSON.stringify(j); return; }
  jobs = j.job_ids || [];
  $('status').textContent = 'Задача: ' + jobs.join(', ');
  poll();
  if (timer) clearInterval(timer);
  timer = setInterval(poll, 3000);
};

$('textGo').onclick = async () => {
  const prompt = $('prompt').value.trim();
  if (!prompt) { alert('Введите описание объекта'); return; }
  $('textStatus').textContent = 'Генерация...';
  const fd = new FormData();
  fd.append('prompt', prompt);
  const r = await fetch('/api/generate_text', {method: 'POST', body: fd});
  const j = await r.json();
  if (!r.ok) { $('textStatus').textContent = 'Ошибка: ' + JSON.stringify(j); return; }
  jobs = j.job_id ? [j.job_id] : [];
  $('textStatus').textContent = 'Задача: ' + jobs.join(', ');
  poll();
  if (timer) clearInterval(timer);
  timer = setInterval(poll, 3000);
};

$('shapeGo').onclick = async () => {
  const files = Array.from($('views').files);
  if (!files.length) { alert('Выберите zip с 4 видами'); return; }
  $('shapeStatus').textContent = 'Отправка ' + files.length + ' zip...';
  const fd = new FormData();
  files.forEach(f => fd.append('files', f));
  const r = await fetch('/api/shape_batch', {method: 'POST', body: fd});
  const j = await r.json();
  if (!r.ok) { $('shapeStatus').textContent = 'Ошибка: ' + JSON.stringify(j); return; }
  jobs = j.job_ids || [];
  $('shapeStatus').textContent = 'Shape-задачи: ' + jobs.join(', ');
  poll();
  if (timer) clearInterval(timer);
  timer = setInterval(poll, 3000);
};
</script>
</body>
</html>
"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(HTML)

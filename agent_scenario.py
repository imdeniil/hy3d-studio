"""Reference consumer for the HY3D Studio agent scenario.

Usage:
    python agent_scenario.py text  "a small blue ceramic teapot"
    python agent_scenario.py image object.png
    python agent_scenario.py shape views.zip          # zip with front/left/back/right

Environment:
    HY3D_API_BASE         default http://127.0.0.1:7860
    HY3D_API_KEY          required (X-API-Key)
    HY3D_WEBHOOK_SECRET   required (verifies callback/upload HMAC)
    HY3D_CALLBACK_HOST    address the server can reach us on (default 127.0.0.1)
    HY3D_CALLBACK_PORT    default 9999

Flow (matches API.md "Agent scenario"):
    1. submit text / image / shape-zip job with callback_url + result_upload_url
    2. poll GET /api/v1/jobs/{id}/progress?wait=20 (one compact line per change)
    3. receive job.completed webhook and/or ZIP upload (HMAC verified)
    4. download the result ZIP
    5. ACK the job -> server deletes the result directory
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

API_BASE = os.environ.get("HY3D_API_BASE", "http://127.0.0.1:7860").rstrip("/")
API_KEY = os.environ["HY3D_API_KEY"]
WEBHOOK_SECRET = os.environ["HY3D_WEBHOOK_SECRET"]
CALLBACK_HOST = os.environ.get("HY3D_CALLBACK_HOST", "127.0.0.1")
CALLBACK_PORT = int(os.environ.get("HY3D_CALLBACK_PORT", "9999"))
CALLBACK_URL = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/cb"
UPLOAD_URL = f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/upload"
OUT = Path("agent_result")
OUT.mkdir(exist_ok=True)


def _sign(raw: bytes) -> str:
    return "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()


def _verify(raw: bytes, header: str | None) -> bool:
    return bool(header) and hmac.compare_digest(_sign(raw), header)


class Receiver:
    def __init__(self) -> None:
        self.upload: bytes | None = None
        self.callback: dict | None = None
        self.errors: list[str] = []
        self.callback_event = threading.Event()
        self.upload_event = threading.Event()

    def handler(self):
        state = self

        class Handler(BaseHTTPRequestHandler):
            def _reply(self, code: int = 200, text: str = "ok") -> None:
                body = text.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                try:
                    if self.path.startswith("/upload"):
                        ctype = self.headers.get("Content-Type", "")
                        msg = BytesParser(policy=email_policy).parsebytes(
                            b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
                        )
                        blob = None
                        for part in msg.iter_attachments():
                            if part.get_filename():
                                blob = part.get_payload(decode=True)
                                break
                        if blob is None:
                            raise ValueError("no file part in upload")
                        if not _verify(blob, self.headers.get("X-HY3D-Signature")):
                            raise ValueError("upload signature mismatch")
                        state.upload = blob
                        OUT.joinpath("upload.zip").write_bytes(blob)
                        state.upload_event.set()
                    elif self.path.startswith("/cb"):
                        if not _verify(body, self.headers.get("X-HY3D-Signature")):
                            raise ValueError("callback signature mismatch")
                        state.callback = json.loads(body)
                        OUT.joinpath("callback.json").write_text(
                            json.dumps(state.callback, ensure_ascii=False, indent=2), encoding="utf-8"
                        )
                        state.callback_event.set()
                    else:
                        self._reply(404)
                        return
                except Exception as exc:  # noqa: BLE001
                    state.errors.append(str(exc))
                self._reply(200)

            def log_message(self, *args) -> None:  # silence request spam
                pass

        return Handler

    def start(self) -> ThreadingHTTPServer:
        server = ThreadingHTTPServer(("0.0.0.0", CALLBACK_PORT), self.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server


def api(method: str, path: str, data: bytes | None = None, ctype: str | None = None) -> tuple[int, bytes]:
    headers = {"X-API-Key": API_KEY}
    if ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(API_BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def multipart(field: str, file_path: Path, extra: dict[str, str]) -> tuple[bytes, str]:
    boundary = "----hy3d" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in extra.items():
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
        )
    chunks.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
        f'filename="{file_path.name}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        + file_path.read_bytes()
        + b"\r\n"
    )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def submit(kind: str, value: str) -> str:
    meta = {"callback_url": CALLBACK_URL, "result_upload_url": UPLOAD_URL}
    if kind == "text":
        body = json.dumps({"prompt": value, **meta}).encode()
        code, raw = api("POST", "/api/v1/jobs/text", body, "application/json")
    elif kind in ("image", "shape"):
        path = Path(value)
        if not path.is_file():
            raise SystemExit(f"file not found: {path}")
        body, ctype = multipart("file", path, meta)
        code, raw = api("POST", f"/api/v1/jobs/{kind}", body, ctype)
    else:
        raise SystemExit("kind must be text | image | shape")
    if code != 200:
        raise SystemExit(f"create failed: http {code}: {raw[:400]!r}")
    return json.loads(raw)["job_id"]


def wait_for_job(job_id: str) -> dict:
    print("job submitted; polling /progress?wait=20 (Ctrl+C is safe, the job keeps running)", flush=True)
    last_line = None
    while True:
        code, raw = api("GET", f"/api/v1/jobs/{job_id}/progress?wait=20")
        if code != 200:
            raise SystemExit(f"progress failed: http {code}: {raw[:300]!r}")
        p = json.loads(raw)
        prog = p.get("stage_progress") or {}
        line = (
            f"{p.get('status')}/{p.get('stage')} "
            f"{prog.get('current', '-')}/{prog.get('total', '-')} {prog.get('percent', '-')}% "
            f"elapsed={p.get('stage_elapsed_seconds')}s stalled={p.get('stalled')}"
        )
        if p.get("waiting_reason"):
            line += f" waiting={p['waiting_reason']}"
        tail = (p.get("log_tail") or [None])[-1]
        if not tail and p.get("log_available") is False:
            tail = None
        if line != last_line:
            print(f"  {line}", flush=True)
            if tail:
                print(f"    {tail}", flush=True)
            last_line = line
        if p.get("status") in ("done", "failed"):
            return p


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    kind, value = sys.argv[1], sys.argv[2]
    receiver = Receiver()
    server = receiver.start()
    print(f"callback listener on {CALLBACK_URL}", flush=True)
    job_id = submit(kind, value)
    print(f"job_id={job_id}", flush=True)
    progress = wait_for_job(job_id)

    # Wait briefly for the asynchronous webhook/upload after the job reports done.
    deadline = time.time() + 60
    while time.time() < deadline and not receiver.callback_event.is_set():
        time.sleep(0.5)
    if receiver.errors:
        raise SystemExit(f"consumer errors: {receiver.errors}")
    if receiver.callback is None:
        print("no callback received (poll-only mode); downloading directly", flush=True)
    elif receiver.callback.get("job_id") != job_id:
        raise SystemExit(f"callback job_id mismatch: {receiver.callback}")

    code, downloaded = api("GET", f"/api/v1/jobs/{job_id}/download")
    if code != 200:
        raise SystemExit(f"download failed: http {code}: {downloaded[:300]!r}")
    OUT.joinpath("download.zip").write_bytes(downloaded)
    with zipfile.ZipFile(OUT / "download.zip") as zf:
        names = zf.namelist()
    print(f"download ok: {len(downloaded)} bytes, files={len(names)}", flush=True)
    if receiver.upload is not None and receiver.upload != downloaded:
        with zipfile.ZipFile(Path(OUT / "upload.zip")) as a, zipfile.ZipFile(OUT / "download.zip") as b:
            same = {n: hashlib.sha256(a.read(n)).hexdigest() for n in a.namelist()} == {
                n: hashlib.sha256(b.read(n)).hexdigest() for n in b.namelist()
            }
        print(f"uploaded content matches download: {same}", flush=True)
        if not same:
            raise SystemExit("uploaded ZIP contents differ from download")

    # Empty body is accepted: {"success": true} is equivalent.
    code, raw = api("POST", f"/api/v1/jobs/{job_id}/ack")
    if code != 200:
        raise SystemExit(f"ack failed: http {code}: {raw[:300]!r}")
    print(f"ack: {raw.decode()}", flush=True)
    code, raw = api("GET", f"/api/v1/jobs/{job_id}")
    print(f"after ack: {raw[:200].decode(errors='replace')}", flush=True)
    print(f"CHAIN OK (job {job_id}, status {progress.get('status')})", flush=True)
    server.shutdown()


if __name__ == "__main__":
    main()

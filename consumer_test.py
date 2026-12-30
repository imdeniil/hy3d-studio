import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
import zipfile
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

API_BASE = os.environ.get("HY3D_API_BASE", "http://127.0.0.1:7860").rstrip("/")
CALLBACK_HOST = os.environ.get("HY3D_CALLBACK_HOST", "127.0.0.1")
CALLBACK_PORT = int(os.environ.get("HY3D_CALLBACK_PORT", "9999"))
API_KEY = os.environ["HY3D_API_KEY"]
WEBHOOK_SECRET = os.environ["HY3D_WEBHOOK_SECRET"]
PROMPT = os.environ.get("HY3D_PROMPT", "a small blue ceramic teapot")
OUT = Path("consumer_result")
OUT.mkdir(exist_ok=True)


class State:
    upload_bytes: bytes | None = None
    upload_name: str | None = None
    upload_error: str | None = None
    callback: dict | None = None
    callback_error: str | None = None
    upload_event = threading.Event()
    callback_event = threading.Event()


STATE = State()


def verify_signature(raw: bytes, header: str | None) -> bool:
    if not header:
        return False
    expected = "sha256=" + hmac.new(WEBHOOK_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header)


class Handler(BaseHTTPRequestHandler):
    def reply(self, code: int, text: str = "ok") -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(text)))
        self.end_headers()
        self.wfile.write(text.encode())

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path.startswith("/upload"):
            try:
                ctype = self.headers.get("Content-Type", "")
                msg = BytesParser(policy=email_policy).parsebytes(
                    b"Content-Type: " + ctype.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + body
                )
                for part in msg.iter_attachments():
                    if part.get_filename():
                        STATE.upload_name = part.get_filename()
                        STATE.upload_bytes = part.get_payload(decode=True)
                        break
                if STATE.upload_bytes is None:
                    raise ValueError("no file attachment in upload")
                # Upload signature is over the raw ZIP file bytes, not the multipart body.
                if not verify_signature(STATE.upload_bytes, self.headers.get("X-HY3D-Signature")):
                    raise ValueError("upload signature mismatch")
                OUT.joinpath("upload.zip").write_bytes(STATE.upload_bytes)
            except Exception as exc:  # noqa: BLE001
                STATE.upload_error = str(exc)
            STATE.upload_event.set()
            self.reply(200)
            return
        if self.path.startswith("/cb"):
            try:
                if not verify_signature(body, self.headers.get("X-HY3D-Signature")):
                    raise ValueError("callback signature mismatch")
                STATE.callback = json.loads(body)
                OUT.joinpath("callback.json").write_text(
                    json.dumps(STATE.callback, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception as exc:  # noqa: BLE001
                STATE.callback_error = str(exc)
            STATE.callback_event.set()
            self.reply(200)
            return
        self.reply(404)

    def log_message(self, *args) -> None:
        pass


def api_request(method: str, path: str, payload: dict | None = None) -> tuple[int, bytes, dict]:
    data = None
    headers = {"X-API-Key": API_KEY}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(API_BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), dict(exc.headers)


def api_json(path: str) -> dict:
    code, body, _ = api_request("GET", path)
    if code != 200:
        raise RuntimeError(f"GET {path} -> {code}: {body[:300]!r}")
    return json.loads(body)


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", CALLBACK_PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"callback listener on http://0.0.0.0:{CALLBACK_PORT}", flush=True)
    payload = {
        "prompt": PROMPT,
        "callback_url": f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/cb",
        "result_upload_url": f"http://{CALLBACK_HOST}:{CALLBACK_PORT}/upload",
    }
    code, body, _ = api_request("POST", "/api/v1/jobs/text", payload)
    if code != 200:
        raise RuntimeError(f"create -> {code}: {body[:500]!r}")
    job_id = json.loads(body)["job_id"]
    print(f"job_id={job_id} prompt={PROMPT!r}", flush=True)
    deadline = time.time() + 1200
    last_print = 0.0
    while time.time() < deadline:
        now = time.time()
        if now - last_print > 30:
            state = api_json(f"/api/v1/jobs/{job_id}")
            print(f"status={state.get('status')} stage={state.get('stage')}", flush=True)
            last_print = now
        if STATE.upload_event.is_set() and STATE.callback_event.is_set():
            break
        time.sleep(2)
    if not (STATE.upload_event.is_set() and STATE.callback_event.is_set()):
        raise RuntimeError("timeout waiting for upload/callback")
    if STATE.upload_error or STATE.callback_error:
        raise RuntimeError(f"consumer errors: upload={STATE.upload_error} callback={STATE.callback_error}")
    if not STATE.upload_bytes or not STATE.callback:
        raise RuntimeError("missing upload or callback")
    with zipfile.ZipFile(Path(OUT) / "upload.zip") as zf:
        names = zf.namelist()
    print(f"upload ok: {len(STATE.upload_bytes)} bytes, {len(names)} files, callback={STATE.callback.get('event')}", flush=True)
    if "textured_mesh.glb" not in names or "shape.glb" not in names or "t2i.png" not in names:
        raise RuntimeError(f"bundle missing expected files: {names}")
    if STATE.callback.get("job_id") != job_id or STATE.callback.get("status") != "done":
        raise RuntimeError(f"bad callback payload: {STATE.callback}")
    if (STATE.callback.get("upload") or {}).get("status") != "ok":
        raise RuntimeError(f"upload status not ok: {STATE.callback.get('upload')}")
    download_url = STATE.callback["download_url"]
    code, downloaded, headers = api_request("GET", download_url.replace(API_BASE, ""))
    if code != 200:
        raise RuntimeError(f"download -> {code}: {downloaded[:300]!r}")
    OUT.joinpath("download.zip").write_bytes(downloaded)
    print(f"download ok: {len(downloaded)} bytes, sha256={hashlib.sha256(downloaded).hexdigest()[:16]}", flush=True)
    if downloaded != STATE.upload_bytes:
        def zip_hashes(data: bytes) -> dict[str, str]:
            import io
            result = {}
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for name in zf.namelist():
                    result[name] = hashlib.sha256(zf.read(name)).hexdigest()
            return result

        upload_map = zip_hashes(STATE.upload_bytes)
        download_map = zip_hashes(downloaded)
        if upload_map != download_map:
            raise RuntimeError("download contents differ from uploaded bundle")
        print(f"content ok: {len(upload_map)} files identical (zip metadata differs)", flush=True)
    else:
        print("zip bytes identical", flush=True)
    code, body, _ = api_request("POST", f"/api/v1/jobs/{job_id}/ack", {"success": True})
    if code != 200:
        raise RuntimeError(f"ack -> {code}: {body[:300]!r}")
    ack = json.loads(body)
    print(f"ack ok: {ack}", flush=True)
    state = api_json(f"/api/v1/jobs/{job_id}")
    print(f"post-ack status={state.get('status')} deleted={state.get('deleted')}", flush=True)
    code, body, _ = api_request("GET", f"/api/v1/jobs/{job_id}/download")
    print(f"post-ack download code={code}", flush=True)
    server.shutdown()
    print("CHAIN OK", flush=True)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Local OpenAI-compatible proxy: OpenClaw -> OpenRouter (free models).

OpenClaw points its OpenRouter provider baseUrl at this proxy
(http://127.0.0.1:18790/v1). The proxy forwards requests to
https://openrouter.ai/api/v1, attaching the OpenRouter credential via the
sanctioned dynamic-credential surrogate (custom.openrouter). The real API key
is NEVER visible here: it is never read, printed, logged, or stored — the
runtime swaps the hsurr: surrogate for the real key on egress to
openrouter.ai. Any Authorization header OpenClaw sends (a placeholder) is
stripped and replaced.

Endpoints (loopback only):
  GET  /v1/models            -> OpenRouter model list
  GET  /v1/key               -> OpenRouter key/account info (label, usage,
                                 limit, free tier, rate limit) for the
                                 active key — surrogate, or the app-entered
                                 key when X-Bridge-Key carries one. The key
                                 value is never logged or returned.
  POST /v1/chat/completions  -> chat completion; streams SSE through when
                                 the request asks for stream:true
  GET  /health               -> {"ok": true} (local check, no upstream call)

Free-model handling: for models ending in ":free", if the request has no
"reasoning" field, inject {"enabled": false} (most :free models are
reasoning models that otherwise return empty replies). If max_tokens is
absent, default it to 2048.

Logs contain only method, path, upstream status and byte counts — never
headers or bodies.

App-entered key: the bridge may pass the key the user applied in the app
via the loopback-only `X-Bridge-Key` header on chat completions. When the
header carries a well-formed OpenRouter key (sk-or-…), it is used as the
Bearer token instead of the surrogate; anything else falls back to the
surrogate, so a bad header can never break chat. The header value is never
logged. The gateway (Telegram) keeps using the surrogate.
"""

import json
import sys
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
try:
    from dynamic_credentials import dynamic_credential_entry
except ImportError:
    # Hermes runs on the VPS, where the Hatch surrogate module does not
    # exist. The proxy then uses ONLY the app-entered key (X-Bridge-Key),
    # which the Hermes bridge always sends. No surrogate, no dependency
    # on Muse-Claw's infrastructure.
    dynamic_credential_entry = None

CONNECTOR = "custom.openrouter"
UPSTREAM = "https://openrouter.ai/api/v1"
HOST = "127.0.0.1"
PORT = 18793
DEFAULT_MAX_TOKENS = 2048
UPSTREAM_TIMEOUT = 300


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused, verify the endpoint")


def surrogate_token():
    if dynamic_credential_entry is None:
        return None
    entry = dynamic_credential_entry(CONNECTOR)
    token = str(entry["surrogate"]).strip()
    if not token.startswith("hsurr:"):
        raise RuntimeError("credential surrogate has unexpected form")
    return token


def upstream_request(method: str, path: str, body: bytes | None, bearer: str | None = None):
    """Build an upstream request with a Bearer header.

    `bearer` is a caller-supplied OpenRouter key (the app-entered key, loopback
    only); when absent, the sanctioned surrogate is used. The token value is
    never logged.
    """
    token = bearer if bearer else surrogate_token()
    if not token:
        raise RuntimeError("no OpenRouter credential available (no app key, no surrogate)")
    req = urllib.request.Request(
        UPSTREAM + path,
        data=body,
        method=method,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    return req


def log(msg: str) -> None:
    print(msg, flush=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep stdout clean; we log our own lines
        pass

    def _send_json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health" or self.path == "/":
            self._send_json(200, {"ok": True, "service": "hermes-openrouter-proxy"})
            return
        if self.path == "/v1/key":
            # Account info for the ACTIVE key: the app-entered key when the
            # bridge passes one (X-Bridge-Key, loopback only), else the
            # surrogate. Upstream body passes through verbatim; the key
            # value is never logged. Mirrors the chat path's key handling.
            bridge_key = (self.headers.get("X-Bridge-Key") or "").strip()
            if not bridge_key.startswith("sk-or-"):
                bridge_key = ""
            try:
                req = upstream_request("GET", "/key", None, bearer=bridge_key or None)
                with urllib.request.build_opener(NoRedirect()).open(
                    req, timeout=30
                ) as resp:
                    body = resp.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                log("GET /v1/key -> 200")
            except urllib.error.HTTPError as e:
                body = e.read()
                self.send_response(e.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                log(f"GET /v1/key -> {e.code}")
            except Exception:  # noqa: BLE001 - report as 502, no secrets
                log("GET /v1/key -> proxy error")
                self._send_json(502, {"error": "proxy error"})
            return
        if self.path == "/v1/models":
            try:
                req = upstream_request("GET", "/models", None)
                with urllib.request.build_opener(NoRedirect()).open(
                    req, timeout=60
                ) as resp:
                    body = resp.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                log(f"GET /v1/models -> 200 ({len(body)} bytes)")
            except urllib.error.HTTPError as e:
                body = e.read()
                self.send_response(e.code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                log(f"GET /v1/models -> {e.code} ({len(body)} bytes)")
            except Exception as e:  # noqa: BLE001 - report as 502, no secrets
                log(f"GET /v1/models -> proxy error: {type(e).__name__}")
                self._send_json(502, {"error": "proxy error", "detail": type(e).__name__})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self._send_json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON body"})
            return

        model = str(payload.get("model") or "")
        # Free-model handling: disable reasoning (empty replies otherwise).
        if model.endswith(":free") and "reasoning" not in payload:
            payload["reasoning"] = {"enabled": False}
        if "max_tokens" not in payload and "max_completion_tokens" not in payload:
            payload["max_tokens"] = DEFAULT_MAX_TOKENS
        stream = bool(payload.get("stream"))
        body = json.dumps(payload).encode("utf-8")

        try:
            # App-entered key (loopback only): a well-formed sk-or- value in
            # X-Bridge-Key is used as the Bearer token; anything else falls
            # back to the surrogate. The header value is never logged.
            bridge_key = (self.headers.get("X-Bridge-Key") or "").strip()
            if not bridge_key.startswith("sk-or-"):
                bridge_key = ""
            req = upstream_request(
                "POST", "/chat/completions", body,
                bearer=bridge_key or None,
            )
            opener = urllib.request.build_opener(NoRedirect())
            resp = opener.open(req, timeout=UPSTREAM_TIMEOUT)
            if stream:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                total = 0
                try:
                    while True:
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        total += len(chunk)
                        # Chunked framing so HTTP/1.1 clients see each
                        # SSE chunk arrive and the stream end promptly.
                        self.wfile.write(
                            f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n"
                        )
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                finally:
                    resp.close()
                log(f"POST /v1/chat/completions stream model={model} -> 200 ({total} bytes)")
            else:
                data = resp.read()
                status = resp.status
                resp.close()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                log(f"POST /v1/chat/completions model={model} -> {status} ({len(data)} bytes)")
        except urllib.error.HTTPError as e:
            data = e.read()
            self.send_response(e.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            log(f"POST /v1/chat/completions model={model} -> {e.code} ({len(data)} bytes)")
        except Exception as e:  # noqa: BLE001 - report as 502, no secrets
            log(f"POST /v1/chat/completions model={model} -> proxy error: {type(e).__name__}")
            self._send_json(502, {"error": "proxy error", "detail": type(e).__name__})


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    log(f"hermes-openrouter-proxy listening on http://{HOST}:{PORT} (loopback only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

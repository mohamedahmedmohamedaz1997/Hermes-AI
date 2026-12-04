#!/usr/bin/env python3
"""muse_Hermes Android bridge.

Token-authenticated local service that exposes the Hermes server running
DIRECTLY on this VPS to the muse_Hermes Android app. Standard library only.

Listens on 127.0.0.1:18803 (loopback only — the app connects DIRECTLY
to the Hermes server on :8444, no tunnel, and every request must carry
the Hermes bridge token).

What it serves:
  GET  /                 mobile-first Arabic RTL UI (Chat / Control tabs)
  GET  /api/status       gateway/proxy health, channels, disk/load, QR state
  GET  /api/usage        OpenRouter quota + model catalog + per-model usage
  GET  /api/messages     chat history (newest last)
  GET  /api/agents       fleet roster (orchestrator + specialists) for @-mentions
  POST /api/chat         {text} -> muse_Hermes reply via the local proxy,
                         auto-fallback across free models, least-used first
  POST /api/upload       multipart file -> stored, recorded as a chat message
  GET  /api/file/<id>    download/stream an attachment (Range supported)
  POST /api/bot-image    {prompt} -> Pollinations image saved as bot message
  GET  /api/qr/status    WhatsApp link state (running / linked / QR age)
  POST /api/qr/start     start a fresh WhatsApp QR run (executor protocol)
  GET  /api/qr/image     latest whatsapp-qr.png
  POST /api/server       {command: stop|start|restart|qr} (executor protocol)
                         + per-component (VM screen): restart-gateway,
                         restart-proxy, restart-bridge, restart-tunnel,
                         stop/start-gateway, stop/start-proxy
  GET  /api/server/result  last executor result line
  GET  /api/health        last server health check (gateway/proxy/bridge/tunnel)
  POST /api/health/check  run a fresh full health check now ("check now")
  GET  /api/logs         redacted tails of gateway/proxy/watchdog/control logs
  POST /api/models/apply {primary, fallbacks} -> gateway model plan
  GET  /api/models/list   FULL OpenRouter model catalog — a DIRECT live
                         link: every call fetches GET /api/v1/models
                         fresh from OpenRouter (id, name, description,
                         context, pricing, architecture, top_provider,
                         limits, parameters… — everything the API
                         returns, the same data openrouter.ai/models is
                         built from). The disk cache under bridge/data
                         (durable, never /tmp) is ONLY a fallback for
                         when the API is unreachable, never the source
                         of truth. A background thread also re-fetches
                         every 6 h to keep the fallback warm, and key
                         change triggers a refresh.
  GET  /api/key/account   account data for the ACTIVE OpenRouter key,
                         DIRECT from GET /api/v1/key through the local
                         proxy (label, usage, limit, free tier, rate
                         limit) — fetched live on every call; the last
                         good value is only a fallback when the API is
                         unreachable. No hardcoded account, no key value
                         ever returned
  GET  /api/settings/openrouter-key   whether an app key is saved/active
  POST /api/settings/openrouter-key   {key} -> validate, store write-only,
                                      activate for chat (Apply button)
  POST /api/settings/openrouter-key/remove  drop the stored app key
  GET  /api/key/status   bridge token stored/working (booleans ONLY — the
                         value is never returned, logged, or printed)
  POST /api/key/set-password  {password[, oldPassword]} -> salted hash only
  POST /api/key/reveal   {password} -> the token, only after the password
                         verifies (10 wrong tries lock it for 5 min)
  POST /api/key/reveal-login-data  {password} -> {url, token, vnc_password}
                         (same password + lockout as the key reveal)
  POST /api/terminal     {command} -> bash output (denylist + secret
                         redaction; command/output never logged)
  GET  /api/vm           live VM state: load/mem/disk/uptime, processes,
                         pointer URL, OpenRouter usage, recent redacted logs
  GET  /desktop/vnc.html  noVNC client (token-authenticated static files)
  GET  /desktop/ws/<ticket>  WebSocket proxy to websockify (one-time ticket)
  GET  /api/desktop/status  desktop stack state (VNC + websockify)
  POST /api/desktop/ticket  issue a one-time WS ticket (120 s, single use)
  POST /api/desktop/restart  restart the desktop stack (supervisor)

Security rules (never break these):
  * The bridge token lives in token.txt (0600) next to this file and is
    never printed, logged, or returned by any endpoint.
  * The real OpenRouter key is never read, printed, or logged — chat goes
    through the local proxy, which attaches the credential itself.
  * The app-entered OpenRouter key: validated live, stored write-only in the
    OpenClaw team secret store (stdin pipe, never a file/log/DB, never echoed
    back), held in bridge memory only for this process lifetime, and sent to
    the proxy per chat request over loopback only. On bridge restart the
    memory copy is gone and chat falls back to the surrogate key; the app's
    local copy on the phone re-applies it with one tap.
  * Paid models are usable only when the user chooses one explicitly
    (he topped up his own OpenRouter account 2026-12-01 and asked for
    them); a paid model only answers if the account has paid balance,
    otherwise it 402s and the chain moves on. The server itself never
    buys or tops up (enforced here AND by page_openrouter.py).
  * Request logs contain method + path only — never query strings, headers,
    or bodies.
"""

import base64
import hashlib
import hmac
import html
import io
import json
import mimetypes
import os
import re
import secrets
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

from skills_tools import SKILLS_HANDLERS, SKILLS_TOOL_DEFS

HOME = Path.home()
BASE = HOME / "workspace" / "hermes" / "bridge"
DATA = BASE / "data"
UPLOADS = DATA / "uploads"
TOKEN_FILE = BASE / "token.txt"
MESSAGES_FILE = DATA / "messages.json"
MESSAGES_OR_FILE = DATA / "messages_openrouter.json"
CURRENT_LOCAL_MODEL_FILE = DATA / "current_local_model.json"
USAGE_FILE = DATA / "usage.json"
# The OpenRouter app key, persisted 0600 so it survives bridge restarts
# (the secret store is write-only — the bridge cannot read it back — so
# the bridge keeps its own copy here; never logged, never served).
APP_KEY_FILE = DATA / "openrouter_app_key.txt"
UI_FILE = BASE / "ui.html"

OPENCLAW = HOME / "workspace" / "custom-connectors" / "custom.openclaw"
BIN = BASE / "bin"
CMD_FILE = BASE.parent / "server-command.txt"
RESULT_FILE = BASE.parent / "server-command-result.txt"
STOP_FLAG = BASE.parent / "server-stopped"
QR_PNG = BASE.parent / "whatsapp-qr.png"
QR_LOG = Path("/tmp/wa_qr.log")
RELAY_STATE = BASE.parent / "whatsapp-relay-state.json"
PROXY_LOG = BASE.parent / "proxy.log"  # Hermes OWN proxy log (hermes_proxy.py)
GATEWAY_LOG = HOME / ".openclaw-hermes" / "gateway.log"
WATCHDOG_LOG = HOME / ".openclaw-hermes" / "watchdog.log"
CONTROL_LOG = HOME / ".openclaw-hermes" / "server-control.log"
BRIDGE_LOG = BASE / "bridge.log"
TUNNEL_LOG = BASE.parent / "tunnel.log"
POINTER_URL = "https://raw.githubusercontent.com/mohamedahmedmohamedaz1997/Hermes-AI/main/pointer/tunnel.json"
LOCAL_POINTER = BASE.parent / "pointer" / "tunnel.json"

PROXY = "http://127.0.0.1:18793"  # Hermes OWN proxy (hermes_proxy.py) -- never Muse-Claw's 18790
GATEWAY = "http://127.0.0.1:18802"
HOST = "127.0.0.1"
PORT = 18803
NODE_BIN = shutil.which("node") or "/usr/bin/node"
OPENCLAW_MJS = OPENCLAW / "openclaw-app" / "package" / "openclaw.mjs"
OR_API = "https://openrouter.ai/api/v1"
OR_KEY_STORE_NAME = "OPENROUTER_API_KEY"
OR_KEY_TEST_NAME = "OPENROUTER_API_KEY_TEST"
MODELS_CACHE_FILE = DATA / "models_cache.json"
MODELS_CACHE_TTL = 6 * 3600       # background re-fetch cadence (new models
                                  # appear on their own, no app update)
MODELS_STALE_OPEN = 3600          # screen-open refresh threshold (1 h)
ACCOUNT_CACHE_TTL = 300           # account-info cache (seconds)
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB per file
CHAT_TRY_MODELS = 20

# ---- Hermes local models (the LOCAL chat line) ---------------------------
# All five local Hermes models. llama-server serves ONE at a time under the
# fixed alias "hermes-local", so the gateway primary never changes and
# switching models is only a llama-server restart (no gateway restart).
# Context = the practical llama-server --ctx-size (native maxima in comments).
LOCAL_MODELS = [
    {"id": "hermes-3-llama-3.2-3b", "name": "Hermes 3 · Llama 3.2 · 3B",
     "gguf": "Hermes-3-Llama-3.2-3B.Q4_K_M.gguf", "alias": "hermes-local",
     "ctx": 16384, "temp": 0.8, "size": "1.9 GB", "speed": "15-32 tok/s",
     "native_ctx": 131072, "reasoning": False, "template": None},
    {"id": "hermes-3-llama-3.1-8b", "name": "Hermes 3 · Llama 3.1 · 8B",
     "gguf": "Hermes-3-Llama-3.1-8B.Q4_K_M.gguf", "alias": "hermes-local",
     "ctx": 16384, "temp": 0.8, "size": "4.9 GB", "speed": "6-14 tok/s",
     "native_ctx": 131072, "reasoning": False,
     "template": "NousResearch-Hermes-3-Llama-3.1-8B-tool_use.jinja"},
    {"id": "hermes-2-pro-mistral-7b", "name": "Hermes 2 Pro · Mistral · 7B",
     "gguf": "Hermes-2-Pro-Mistral-7B.Q4_K_M.gguf", "alias": "hermes-local",
     "ctx": 8192, "temp": 0.8, "size": "4 GB", "speed": "6-14 tok/s",
     "native_ctx": 8192, "reasoning": False,
     "template": "NousResearch-Hermes-2-Pro-Mistral-7B-tool_use.jinja"},
    {"id": "hermes-4-14b", "name": "Hermes 4 · Qwen3 · 14B",
     "gguf": "Hermes-4-14B_Q4_k_m.gguf", "alias": "hermes-local",
     "ctx": 32768, "temp": 0.6, "size": "9 GB", "speed": "1-8 tok/s",
     "native_ctx": 40960, "reasoning": True, "template": None,
     "reasoning_format": "deepseek", "top_p": 0.95, "top_k": 20},
    {"id": "deephermes-3-8b", "name": "DeepHermes 3 · Llama 3.1 · 8B (reasoning)",
     "gguf": "DeepHermes-3-Llama-3-8B-q6.gguf", "alias": "hermes-local",
     "ctx": 16384, "temp": 0.8, "size": "6.2 GB", "speed": "6-14 tok/s",
     "native_ctx": 131072, "reasoning": True, "template": None,
     "reasoning_format": "deepseek"},
]
LOCAL_MODELS_BY_ID = {m["id"]: m for m in LOCAL_MODELS}
DEFAULT_LOCAL_MODEL = "hermes-3-llama-3.2-3b"
LLAMA_SERVER_PORT = 18801
LLAMA_SERVER_BIN = Path("/root/workspace/hermes/llama-server/llama-server")
LLAMA_MODELS_DIR = Path("/root/workspace/hermes/models")


def get_current_local_model() -> dict:
    """Which local model llama-server is currently serving (state file)."""
    try:
        cur = json.loads(CURRENT_LOCAL_MODEL_FILE.read_text(encoding="utf-8"))
        m = LOCAL_MODELS_BY_ID.get(cur.get("id"))
        if m:
            return m
    except Exception:
        pass
    return LOCAL_MODELS_BY_ID[DEFAULT_LOCAL_MODEL]


def set_local_model(model_id: str) -> dict:
    """Switch the LOCAL line to another Hermes model (restarts llama-server
    only -- the gateway primary is the fixed alias 'hermes-local', so the
    gateway never restarts and the OpenRouter line is untouched)."""
    m = LOCAL_MODELS_BY_ID.get(model_id)
    if not m:
        return {"ok": False, "error": "unknown-model"}
    gguf = LLAMA_MODELS_DIR / m["gguf"]
    if not gguf.exists():
        return {"ok": False, "error": "model-not-downloaded", "model": m["id"]}
    # Stop the running llama-server (systemd unit, Restart=no).
    run(["systemctl", "stop", "hermes-llama"], timeout=30)
    # Write the switch request; the unit's ExecStart reads it (via a wrapper).
    try:
        CURRENT_LOCAL_MODEL_FILE.write_text(
            json.dumps({"id": m["id"], "at": now_utc().isoformat()}, ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass
    rc, _out, _err = run(["systemctl", "start", "hermes-llama"], timeout=30)
    if rc != 0:
        return {"ok": False, "error": "llama-start-failed", "model": m["id"]}
    return {"ok": True, "model": m}
         # max models tried per chat request (free + first paid)
CHAT_MODEL_TIMEOUT = 90      # seconds per model attempt
CHAT_MAX_TOKENS = 600

SYSTEM_PROMPT = (
    "You are muse_Hermes, Mohamed's personal AI agent, chatting with him in the muse_Hermes app. "
    "Reply in natural Egyptian Arabic (Cairene dialect), briefly and warmly, like a helpful colleague. "
    "You help with his short-video channel work (ideas, scripts, production) and anything else he asks. "
    "Keep replies short unless he asks for detail."
)

_lock = threading.Lock()
_state_cache = {"at": 0.0, "data": None}
_channels_cache = {"at": 0.0, "data": None}
_usage_cache = {"at": 0.0, "data": None}


# ---------------------------------------------------------------- token ----
def load_or_create_token() -> str:
    """Read the bridge token (0600). Create it once if it does not exist."""
    try:
        token = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if token:
            return token
    except FileNotFoundError:
        pass
    token = secrets.token_urlsafe(32)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, (token + "\n").encode())
    finally:
        os.close(fd)
    os.chmod(TOKEN_FILE, 0o600)
    return token


TOKEN = load_or_create_token()


def token_ok(headers) -> bool:
    """Constant-time check of `Authorization: Bearer <token>` (or X-Bridge-Token)."""
    auth = headers.get("Authorization") or ""
    if auth.startswith("Bearer "):
        candidate = auth[len("Bearer "):].strip()
    else:
        candidate = (headers.get("X-Bridge-Token") or "").strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate, TOKEN)


def key_status() -> dict:
    """Bridge-token status as booleans ONLY. The token value is never
    returned, logged, or printed anywhere. `verified` proves the stored
    token actually authenticates: a loopback call to an authenticated
    endpoint (/api/health — /healthz is public) with the stored token."""
    try:
        stored = TOKEN_FILE.exists() and bool(TOKEN_FILE.read_text(encoding="utf-8").strip())
    except Exception:
        stored = False
    verified = False
    if stored:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{PORT}/api/health",
                headers={"Authorization": "Bearer " + TOKEN},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                verified = resp.status == 200
        except Exception:
            verified = False
    return {"stored": stored, "verified": verified, "passwordSet": _key_pw_record() is not None}


# ------------------------------------------- password-gated key reveal ----
# The reveal password is NEVER stored, logged, or returned — only a salted
# hash (pbkdf2_hmac, random salt) in a 0600 file. The token value is
# returned only over the already token-authenticated bridge connection,
# only after the password verifies. The terminal's redaction is
# unaffected: token values stay masked in terminal output.
KEY_PW_FILE = BASE / "key_password.json"
_PBKDF2_ITERS = 200_000
_REVEAL_STATE = {"fails": 0, "locked_until": 0.0}
_REVEAL_LOCK_AFTER = 10
_REVEAL_LOCK_SECS = 300

# ------------------------------------------------------------ desktop ------
# Graphical desktop (XFCE under TigerVNC :1, loopback only) served to the
# phone through noVNC + websockify, both loopback-only. The bridge is the
# only public surface: static noVNC files need the bridge token header,
# and the WebSocket needs a one-time ticket (120 s, single use) issued by
# POST /api/desktop/ticket. The VNC password itself lives in a 0600 file
# and is revealed only through the password-gated login-data endpoint.
DESK_DIR = HOME / "workspace" / "android-app" / "desktop"
NOVNC_DIR = Path("/usr/share/novnc")
VNC_PW_FILE = DESK_DIR / "vnc_password.txt"
_DESKTOP_TICKETS: dict = {}
_TICKET_TTL_SECS = 120


def _key_pw_record():
    """(salt, hash) or None. The password itself is never recoverable."""
    try:
        data = json.loads(KEY_PW_FILE.read_text(encoding="utf-8"))
        salt = bytes.fromhex(data["salt"])
        h = bytes.fromhex(data["hash"])
        if len(salt) >= 16 and len(h) == 32:
            return salt, h
    except Exception:
        pass
    return None


def _verify_key_password(password: str) -> bool:
    rec = _key_pw_record()
    if rec is None or not password:
        return False
    salt, h = rec
    cand = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return hmac.compare_digest(cand, h)


def _set_key_password(password: str, old_password) -> dict:
    if not isinstance(password, str) or len(password) < 8 or len(password) > 200:
        return {"ok": False, "error": "bad-password"}
    if _key_pw_record() is not None:
        if not old_password or not _verify_key_password(str(old_password)):
            return {"ok": False, "error": "wrong-old-password"}
    salt = secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    tmp = KEY_PW_FILE.with_suffix(".json.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, json.dumps({"salt": salt.hex(), "hash": h.hex()}).encode())
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, KEY_PW_FILE)
    return {"ok": True}


def reveal_key(password: str) -> dict:
    ok, err = _check_reveal_password(password)
    if not ok:
        return err
    return {"ok": True, "token": TOKEN}


def _check_reveal_password(password: str):
    """Shared gate for the password-protected reveals (key card + login
    data card): same password, same 10-attempt / 5-minute lockout.
    Returns (ok, error_dict_or_None)."""
    now = time.time()
    if now < _REVEAL_STATE["locked_until"]:
        return False, {"ok": False, "error": "locked",
                       "retryAfterSec": int(_REVEAL_STATE["locked_until"] - now)}
    if _key_pw_record() is None:
        return False, {"ok": False, "error": "no-password"}
    if not password or not _verify_key_password(password):
        _REVEAL_STATE["fails"] += 1
        if _REVEAL_STATE["fails"] >= _REVEAL_LOCK_AFTER:
            _REVEAL_STATE["locked_until"] = now + _REVEAL_LOCK_SECS
            _REVEAL_STATE["fails"] = 0
            return False, {"ok": False, "error": "locked",
                           "retryAfterSec": _REVEAL_LOCK_SECS}
        return False, {"ok": False, "error": "wrong-password"}
    _REVEAL_STATE["fails"] = 0
    return True, None


def reveal_login_data(password: str) -> dict:
    """Login data (بيانات الدخول): bridge URL + bridge token + desktop VNC
    password — only after the shared password verifies. Values are never
    logged; the endpoint returns them only over the token-authenticated
    bridge connection."""
    ok, err = _check_reveal_password(password)
    if not ok:
        return err
    try:
        vnc_pw = VNC_PW_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        vnc_pw = ""
    if not vnc_pw:
        return {"ok": False, "error": "desktop-not-ready"}
    url = _vm_pointer().get("url") or ""
    return {"ok": True, "url": url, "token": TOKEN, "vnc_password": vnc_pw}


def desktop_status() -> dict:
    """Desktop stack state (booleans only — never any password)."""
    vnc = _proc_alive("Xtigervnc :1")
    ws = _proc_alive("websockify.*127.0.0.1:6080")
    pw_set = False
    try:
        pw_set = VNC_PW_FILE.stat().st_size > 0
    except Exception:
        pass
    return {"ok": True, "running": bool(vnc and ws), "vnc": bool(vnc),
            "websockify": bool(ws), "passwordSet": pw_set,
            "geometry": "1280x800"}


def issue_desktop_ticket() -> dict:
    """Desktop WebSocket ticket: 120 s TTL, reusable within the window,
    plus the VNC password so noVNC opens the desktop directly (the
    password prompt used to stall the desktop, and the no-password
    retries blacklisted 127.0.0.1 in Xvnc). Never logged."""
    now = time.time()
    expired = [t for t, exp in _DESKTOP_TICKETS.items() if exp <= now]
    for t in expired:
        _DESKTOP_TICKETS.pop(t, None)
    ticket = secrets.token_hex(16)
    _DESKTOP_TICKETS[ticket] = now + _TICKET_TTL_SECS
    try:
        vnc_pw = VNC_PW_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        vnc_pw = ""
    return {"ok": True, "ticket": ticket, "vnc_password": vnc_pw}


def verify_desktop_ticket(ticket: str) -> bool:
    """Check the ticket WITHOUT consuming it: a ticket stays valid for
    reuse within its 120 s TTL so noVNC can reconnect after a tunnel
    drop (serveo flaps constantly) instead of failing on a consumed
    ticket. Tickets are 128-bit random and only issued over the
    token-authenticated bridge connection."""
    if not ticket or len(ticket) != 32:
        return False
    exp = _DESKTOP_TICKETS.get(ticket)
    if exp is None:
        return False
    if time.time() >= exp:
        _DESKTOP_TICKETS.pop(ticket, None)
        return False
    return True


# ------------------------------------------------------------- terminal ----
# Denylist: narrow — only commands that would destroy the server or its
# data. Everything else runs (the user asked for direct control).
_TERMINAL_DENY_RE = [
    # destructive recursive deletes of / , /*, ~, $HOME, /home
    re.compile(r"\brm\b[^|;&\n]*-[a-zA-Z]*[rf][a-zA-Z]*\s+(?:--no-preserve-root\s+)?(/(\s|$)|/\*(\s|$)|~(\s|$)|\\$HOME(\s|$)|/home(\s|$))"),
    re.compile(r"\brm\b[^|;&\n]*--no-preserve-root\b"),
    # format a filesystem
    re.compile(r"\bmkfs\b"),
    # dd onto a raw device
    re.compile(r"\bdd\b[^|;&\n]*\bof=/dev/"),
    # redirect / tee onto a raw block device
    re.compile(r"(>\s*|of=|tee\s+)/dev/(sd|nvme|vd|hd)[a-z0-9]*"),
    # power actions
    re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"),
    # fork bomb
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;"),
]

_TERMINAL_DENY_MSG = "هذا الأمر مرفوض — قد يدمر السيرفر أو يمسح بياناته."


def _terminal_secret_values() -> list:
    """Secret values, in memory only, for output redaction. Never logged,
    never returned, never written anywhere."""
    vals = [TOKEN]
    for p in (Path.home() / ".openclaw-hermes" / ".gateway-token",
              BASE.parent / "ngrok" / "token.txt"):
        try:
            v = Path(p).read_text(encoding="utf-8").strip()
            if v:
                vals.append(v)
        except Exception:
            pass
    return vals


# Terminal session (v1.2.0): the working directory persists across commands
# (bare `cd` changes it; anything else runs inside it). A bridge restart
# resets it to ~/workspace. Env vars do NOT persist — each command is still
# a fresh bash; a full interactive PTY is out of scope for this endpoint.
_TERM_CWD = HOME / "workspace"
_TERM_BIN = BASE / "bin"  # `claw` server-control helper lives here
_CD_RE = re.compile(r"^\s*cd(?:\s+([^|;&\n]+?))?\s*$")


def run_terminal(command: str) -> dict:
    """Run one bash command (30 s cap) in the persistent terminal cwd. The
    command and the raw output are never logged; secret values are masked
    in the returned output. Returns the cwd so the UI can show it."""
    global _TERM_CWD
    for pat in _TERMINAL_DENY_RE:
        if pat.search(command):
            return {"ok": False, "error": _TERMINAL_DENY_MSG, "cwd": str(_TERM_CWD)}
    m = _CD_RE.match(command)
    if m:
        target = (m.group(1) or "").strip()
        if not target:
            dest = HOME
        elif target == "-":
            dest = _TERM_CWD
        else:
            dest = Path(os.path.expanduser(target))
            if not dest.is_absolute():
                dest = _TERM_CWD / dest
        try:
            dest = dest.resolve(strict=True)
        except Exception:
            return {"ok": False, "error": f"لا يوجد مجلد: {target}", "cwd": str(_TERM_CWD)}
        if not dest.is_dir():
            return {"ok": False, "error": f"مش مجلد: {target}", "cwd": str(_TERM_CWD)}
        _TERM_CWD = dest
        return {"ok": True, "output": "", "exit_code": 0, "cwd": str(_TERM_CWD)}
    env = dict(os.environ)
    env["PATH"] = str(_TERM_BIN) + ":" + env.get("PATH", "")
    rc, out, err = run(["/bin/bash", "-c", command], timeout=30,
                       cwd=str(_TERM_CWD), env=env)
    if rc == -1:
        if err == "timeout":
            return {"ok": False, "error": "انتهت المهلة — الأمر أخذ أكثر من 30 ثانية.",
                    "cwd": str(_TERM_CWD)}
        return {"ok": False, "error": "تعذّر تنفيذ الأمر.", "cwd": str(_TERM_CWD)}
    text = (out or "") + (err or "")
    if len(text) > 65536:
        text = text[:65536] + "\n… (تم اقتطاع الناتج)"
    for v in _terminal_secret_values():
        if v:
            text = text.replace(v, "[مخفي]")
    text = redact(text)
    return {"ok": True, "output": text, "exit_code": rc, "cwd": str(_TERM_CWD)}


# ---------------------------------------------------------------- utils ----
def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def next_quota_reset() -> str:
    """Free daily quota resets at 00:00 UTC (= 02:00 Cairo). ISO string."""
    now = now_utc()
    reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if now.hour == 0 and now.minute == 0:
        reset = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return reset.isoformat().replace("+00:00", "Z")


def run(cmd, timeout=30, input_text=None, cwd=None, env=None):
    """Run a command; return (returncode, stdout, stderr). Never raises."""
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except Exception as exc:  # noqa: BLE001 - subprocess surface is wide
        return -1, "", f"{type(exc).__name__}: {exc}"


def http_get(url, timeout=5):
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if hasattr(exc, "read") else b""
    except Exception:
        return 0, b""


SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"hsurr:[A-Za-z0-9_\-\.]+"),
    re.compile(r"Bearer\s+[A-Za-z0-9_\-\.]+"),
    re.compile(r"(?i)(api[_-]?key|token|password|secret)\s*[:=]\s*[^\s,;\"']+"),
]


def redact(text: str) -> str:
    for pat in SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


def safe_name(name: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._\- ]+", "_", name or "file").strip()
    return name[:120] or "file"


# ------------------------------------------------------- openrouter state --
def openrouter_state(force: bool = False):
    """page_openrouter.py state (quota + catalog + current plan), 60 s cache."""
    if not force and _state_cache["data"] is not None and time.time() - _state_cache["at"] < 60:
        return _state_cache["data"]
    rc, out, _ = run(
        [sys.executable, str(BIN / "page_openrouter.py"), "state"],
        timeout=60,
        # The active app key (if any) is piped on stdin so the usage bar
        # reflects ITS account's quota; empty pipe means the surrogate key.
        input_text=get_app_key() or "",
    )
    data = None
    if rc == 0:
        try:
            data = json.loads(out)
        except Exception:
            data = None
    if data is None:
        data = {"key": None, "models": [], "currentPrimary": None, "currentFallbacks": []}
    with _lock:
        _state_cache["at"] = time.time()
        _state_cache["data"] = data
    return data


def proxy_log_usage() -> dict:
    """Per-model chat attempts parsed from the proxy log (attempts, ok, 429)."""
    counts: dict = {}
    try:
        text = PROXY_LOG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return counts
    pat = re.compile(r"POST /v1/chat/completions model=(\S+) -> (\d+)")
    for model, status in pat.findall(text):
        entry = counts.setdefault(model, {"attempts": 0, "ok": 0, "limited": 0})
        entry["attempts"] += 1
        if status == "200":
            entry["ok"] += 1
        elif status == "429":
            entry["limited"] += 1
    return counts


def bridge_usage() -> dict:
    """This bridge's own per-model attempt counts (persisted)."""
    try:
        return json.loads(USAGE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def record_bridge_usage(model: str, ok: bool) -> None:
    with _lock:
        data = bridge_usage()
        entry = data.setdefault(model, {"attempts": 0, "ok": 0})
        entry["attempts"] += 1
        if ok:
            entry["ok"] += 1
        tmp = USAGE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, USAGE_FILE)


def model_usage_counts() -> dict:
    """Merged per-model attempts: proxy log + this bridge. Cached 30 s."""
    if _usage_cache["data"] is not None and time.time() - _usage_cache["at"] < 30:
        return _usage_cache["data"]
    merged: dict = {}
    for source in (proxy_log_usage(), bridge_usage()):
        for model, entry in source.items():
            slot = merged.setdefault(model, {"attempts": 0, "ok": 0, "limited": 0})
            slot["attempts"] += int(entry.get("attempts", 0))
            slot["ok"] += int(entry.get("ok", 0))
            slot["limited"] += int(entry.get("limited", 0))
    with _lock:
        _usage_cache["at"] = time.time()
        _usage_cache["data"] = merged
    return merged


def free_models(state: dict) -> list:
    return [m for m in state.get("models", []) if str(m.get("id", "")).endswith(":free")]


# ------------------------------------------- live models catalog + account --
# DIRECT LINK to OpenRouter — no intermediary snapshot, no fixed account.
# The models screen renders the FULL catalog fetched LIVE from OpenRouter's
# public GET /api/v1/models on every call — the same data
# openrouter.ai/models is built from — with every detail per model. The
# disk cache under bridge/data (durable across VM reboots; never /tmp) is
# ONLY a fallback for when the API is unreachable, never the source of
# truth; a background thread also re-fetches every 6 h to keep that
# fallback warm, and key change triggers a refresh. The account card is
# the same idea for the key: GET /api/v1/key through the local proxy
# returns the ACTIVE key's account (label, usage, limit, free tier, rate
# limit) live on every call — nothing about the account is hardcoded
# anywhere; the last good value is only a fallback when the API is down.
_models_cache = {"data": None}
_account_cache = {"data": None, "at": 0.0, "app_key": None}


def fetch_models_live():
    """Full model list, live from OpenRouter's public /models (no auth).
    Returns the raw list, or None on any failure. Never logs bodies."""
    try:
        req = urllib.request.Request(
            OR_API + "/models",
            headers={
                "Accept": "application/json",
                "User-Agent": "muse_Hermes/1.0",
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        models = data.get("data") if isinstance(data, dict) else None
        if (
            isinstance(models, list)
            and models
            and all(isinstance(m, dict) and m.get("id") for m in models)
        ):
            return models
    except Exception:
        return None
    return None


def load_models_cache():
    try:
        raw = json.loads(MODELS_CACHE_FILE.read_text(encoding="utf-8"))
        if (
            isinstance(raw, dict)
            and isinstance(raw.get("models"), list)
            and raw.get("updated_at")
        ):
            return raw
    except Exception:
        return None
    return None


def save_models_cache(models: list) -> dict:
    payload = {
        "updated_at": int(time.time()),
        "updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "count": len(models),
        "models": models,
    }
    try:
        tmp = MODELS_CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, MODELS_CACHE_FILE)
    except Exception:
        pass
    return payload


def get_models_catalog() -> dict:
    """Full catalog, DIRECT from the live API on every call. On success
    the disk cache is refreshed and the live data is returned
    (source "live"). Only when the API is unreachable is the disk cache
    served instead (source "cache", stale True) — the cache is a
    fallback, never the source of truth."""
    live = fetch_models_live()
    if live is not None:
        payload = save_models_cache(live)
        payload["source"] = "live"
        with _lock:
            _models_cache["data"] = payload
        return payload
    with _lock:
        mem = _models_cache["data"]
    stale = mem or load_models_cache()
    if stale is not None:
        out = dict(stale)
        out["source"] = "cache"
        out["stale"] = True
        return out
    return {
        "updated_at": 0,
        "updated_utc": None,
        "count": 0,
        "models": [],
        "source": "none",
        "stale": True,
    }


def refresh_models_background():
    def _run():
        try:
            get_models_catalog()
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def models_refresher_loop():
    """Every 6 h, re-fetch the catalog so the fallback cache stays warm
    (the live endpoint itself fetches fresh on every call)."""
    while True:
        time.sleep(MODELS_CACHE_TTL)
        try:
            get_models_catalog()
        except Exception:
            pass


def get_key_account() -> dict:
    """Account data for the ACTIVE OpenRouter key, DIRECT from
    GET /api/v1/key through the local proxy (the sanctioned path — the
    proxy attaches the surrogate, or the app-entered key via X-Bridge-Key),
    fetched LIVE on every call. The key VALUE is never read, logged, or
    returned: only the API's account fields plus a `source` flag (app key
    vs server key) come back. The last good value is only a fallback
    (marked stale) when the API is unreachable."""
    app_active = get_app_key() is not None
    now = time.time()
    headers = {}
    app_key = get_app_key()
    if app_key:
        headers["X-Bridge-Key"] = app_key
    try:
        req = urllib.request.Request(
            PROXY + "/v1/key", headers=headers, method="GET"
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
        d = data.get("data") or {}
        daily = d.get("free_model_daily_requests") or {}
        result = {
            "ok": True,
            "source": "app" if app_active else "server",
            "stale": False,
            "label": d.get("label"),
            "usage": d.get("usage"),
            "usageDaily": d.get("usage_daily"),
            "usageWeekly": d.get("usage_weekly"),
            "usageMonthly": d.get("usage_monthly"),
            "limit": d.get("limit"),
            "limitRemaining": d.get("limit_remaining"),
            "isFreeTier": bool(d.get("is_free_tier")),
            "isProvisioningKey": bool(d.get("is_provisioning_key")),
            "freeDailyUsed": daily.get("used"),
            "freeDailyLimit": daily.get("limit"),
            "freeDailyRemaining": daily.get("remaining"),
            "rateLimit": d.get("rate_limit") or {},
            "expiresAt": d.get("expires_at"),
        }
        with _lock:
            _account_cache["data"] = result
            _account_cache["at"] = now
            _account_cache["app_key"] = app_active
        return result
    except Exception:
        pass
    with _lock:
        cached = _account_cache["data"]
    if cached is not None and _account_cache.get("app_key") == app_active:
        out = dict(cached)
        out["stale"] = True
        return out
    return {
        "ok": False,
        "source": "app" if app_active else "server",
        "stale": True,
        "error": "unavailable",
    }


def clear_account_cache():
    with _lock:
        _account_cache["data"] = None
        _account_cache["at"] = 0.0


def chat_order(state: dict) -> list:
    """Model try order: the CURRENT primary FIRST — free or paid, it is
    his explicit choice (user bug report 2026-12-01: the header showed
    the paid primary gemini-neon-latest while every reply came from a
    free nemotron model, because a paid primary was never tried first).
    Then fallbacks, then remaining free models ordered by least total
    attempts (ties keep catalog order). A paid primary that 402s (no
    paid balance) is skipped by do_chat and the chain moves on to the
    free models, so a zero balance can never break chat."""
    counts = model_usage_counts()
    ordered: list = []
    primary = state.get("currentPrimary")
    if primary:
        ordered.append(str(primary))
    for fb in state.get("currentFallbacks") or []:
        if str(fb).endswith(":free") and str(fb) not in ordered:
            ordered.append(str(fb))
    rest = [m["id"] for m in free_models(state) if m["id"] not in ordered]
    rest.sort(key=lambda mid: counts.get(mid, {}).get("attempts", 0))
    ordered.extend(rest)
    return ordered


def all_models_order(state: dict) -> list:
    """Full auto-switch chain (v1.2.0): the CURRENT primary first
    (chat_order — free or paid, his explicit choice), then every FREE
    model, then every PAID model in live-catalog order. Paid models are
    only TRIED: with no paid balance they answer 402 and the chain moves
    on. No billing, top-up or purchase call exists anywhere — a paid model
    can only answer if the account already holds paid balance (the user
    topped up his own account 2026-12-01). The source is the LIVE
    catalog in state (disk cache is only the unreachable-fallback);
    manual selection accepts a paid primary when he chooses it."""
    ordered = chat_order(state)
    seen = set(ordered)
    paid = [m["id"] for m in state.get("models", [])
            if isinstance(m.get("id"), str) and not m["id"].endswith(":free")
            and m["id"] not in seen]
    return ordered + paid


def agent_chain(state: dict) -> list:
    """Agent try order: the verified tool-calling free models first, then
    the rest of the auto-switch chain (remaining free, then paid)."""
    ordered = list(AGENT_MODELS)
    for m in all_models_order(state):
        if m not in ordered:
            ordered.append(m)
    return ordered


# ------------------------------------------------- openrouter app key -----
# The user can enter his own OpenRouter API key in the app (Settings tab).
# Flow: the key is validated live against OpenRouter, stored write-only in
# the OpenClaw team secret store (never in a file/log/DB, never echoed back),
# and held in bridge memory only for this process lifetime. Chat sends it to
# the local proxy per request (X-Bridge-Key, loopback only); the proxy uses
# it instead of the surrogate. On bridge restart the memory copy is gone and
# chat falls back to the surrogate key — the app's local copy on the phone
# lets the user re-apply with one tap. The gateway (Telegram) is unaffected:
# it keeps using the surrogate key.
_app_key = {"value": None}


def get_app_key():
    with _lock:
        return _app_key["value"]


def set_app_key(value):
    with _lock:
        _app_key["value"] = value


def clear_app_key():
    with _lock:
        _app_key["value"] = None


def _save_app_key_file(value: str) -> None:
    """Persist the app key 0600 so a bridge restart keeps the usage bar."""
    try:
        APP_KEY_FILE.write_text(value, encoding="utf-8")
        APP_KEY_FILE.chmod(0o600)
    except Exception:
        pass


def _remove_app_key_file() -> None:
    try:
        APP_KEY_FILE.unlink(missing_ok=True)
    except Exception:
        pass


def load_app_key() -> None:
    """Load the persisted app key into memory at startup (if it is valid)."""
    try:
        value = APP_KEY_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return
    if value.startswith("sk-or-") and 20 <= len(value) <= 300:
        with _lock:
            _app_key["value"] = value


def _openclaw_cli(*args):
    return [NODE_BIN, str(OPENCLAW_MJS), "--profile", "hermes", *args]


def _store_cmd(*args, timeout=60, input_text=None):
    """Run an OpenClaw store command with retries on transient failure
    (the store is SQLite-backed and the gateway touches it too, so a call
    can occasionally hit a lock or a slow start under load). Returns
    (rc, stdout). Stderr is discarded, never logged."""
    last_rc, last_out = -1, ""
    for attempt in range(3):
        rc, out, _ = run(_openclaw_cli(*args), timeout=timeout, input_text=input_text)
        last_rc, last_out = rc, out
        if rc == 0:
            return rc, out
        time.sleep(1.5 * (attempt + 1))
    return last_rc, last_out


def store_secret(name: str, value: str) -> bool:
    """Write one secret-kind entry via stdin. Returns success only; the
    value is never logged, returned, or written anywhere else. Verified
    after the write by listing names: a non-zero exit does not always mean
    the write failed (slow/locked store), so presence in the list decides."""
    if not value:
        return False
    rc, _ = _store_cmd(
        "secrets", "store", "set", name,
        "--kind", "secret", "--value-file", "-",
        input_text=value,
    )
    if rc == 0:
        return True
    names = store_names()
    return names is not None and name in names


def store_names():
    """Names of stored entries (metadata only — values are never readable).
    Returns a set, or None if the list command failed. Uses the same
    retry-with-backoff as the write helpers: the store CLI is
    intermittently slow/locked under load (the gateway touches the same
    store), and a single attempt returned a false failure often enough to
    make the Settings status flap between saved:false and saved:null."""
    rc, out = _store_cmd("secrets", "store", "list", "--json", timeout=20)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
    except Exception:
        return None
    if not isinstance(data, list):
        return None
    return {
        str(e.get("name")) for e in data if isinstance(e, dict) and e.get("name")
    }


def store_rm(name: str) -> bool:
    rc, _ = _store_cmd("secrets", "store", "rm", name, "--yes")
    if rc == 0:
        return True
    names = store_names()
    return names is not None and name not in names


def validate_or_key(key: str) -> str:
    """Live-check a candidate OpenRouter key against /auth/key.
    Returns "ok" | "invalid" | "unavailable". The key and the response body
    are never logged or returned."""
    try:
        req = urllib.request.Request(
            OR_API + "/auth/key",
            headers={"Authorization": f"Bearer {key}"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return "ok" if resp.status == 200 else "invalid"
    except urllib.error.HTTPError as exc:
        return "invalid" if exc.code in (401, 403) else "unavailable"
    except Exception:
        return "unavailable"


# ----------------------------------------------------------------- chat ----
def proxy_chat(model: str, messages: list):
    """One chat completion via the local proxy. Returns (status, text)."""
    body = json.dumps(
        {
            "model": model,
            "messages": messages,
            "max_tokens": CHAT_MAX_TOKENS,
            "reasoning": {"enabled": False},
        }
    ).encode()
    headers = {"Content-Type": "application/json"}
    app_key = get_app_key()
    if app_key:
        # The active app key rides loopback-only to the proxy; it is never
        # logged by either side (both log method/path/status only).
        headers["X-Bridge-Key"] = app_key
    req = urllib.request.Request(
        PROXY + "/v1/chat/completions",
        data=body,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=CHAT_MODEL_TIMEOUT) as resp:
            data = json.loads(resp.read())
        text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return resp.status, text.strip()
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:500]
        except Exception:
            detail = ""
        return exc.code, detail
    except Exception as exc:  # noqa: BLE001 - network surface is wide
        return 0, f"{type(exc).__name__}: {exc}"


GATEWAY_TEAM_TIMEOUT = 200  # seconds; CLI agent turn measured ~58 s (2026-12-02)


# Chat idempotency (2026-12-03): the app retries /api/chat when a team
# turn is slow (turns take 33-99 s; the app's read times out first), and
# every retry stored another copy of the user message and ran another
# full team turn, so one message produced several stacked replies.
# Identical (text, reply_to) requests share one turn: a retry waits for
# the in-flight turn and gets the same reply back, and a retry arriving
# within 120 s after a turn finished gets the cached reply instead of a
# new turn. Failures are never cached. Bounded: at most 50 cached
# entries, each living 120 s.
_CHAT_DEDUP_TTL_S = 120
_CHAT_DEDUP_MAX_ENTRIES = 50
_chat_dedup_lock = threading.Lock()
_chat_inflight = {}  # key -> {"event": threading.Event}
_chat_recent = {}  # key -> {"at": float, "result": dict, "message": dict|None, "stored": bool}


def _chat_dedup_key(text, reply_to):
    return hashlib.sha256((text + "\n" + (reply_to or "")).encode("utf-8")).hexdigest()


def _chat_dedup_prune(now):
    for k in [k for k, v in _chat_recent.items() if now - v["at"] > _CHAT_DEDUP_TTL_S]:
        del _chat_recent[k]
    while len(_chat_recent) > _CHAT_DEDUP_MAX_ENTRIES:
        oldest = min(_chat_recent, key=lambda k: _chat_recent[k]["at"])
        del _chat_recent[oldest]


def _chat_dry_run_message(result):
    return {"id": "dry-run",
            "ts": now_utc().isoformat().replace("+00:00", "Z"),
            "role": "assistant", "kind": "text",
            "text": result["reply"], "model": result["model"],
            "agent": result.get("agent") or "orchestrator",
            "agent_name": result.get("agent_name") or _agent_name(result.get("agent") or "orchestrator")}


_FLEET_AGENT_NAMES = None  # lazy cache: agent id -> Arabic name (from openclaw.json)


def _fleet_agent_names() -> dict:
    """Agent id -> Arabic name, from the gateway config (fleet roster)."""
    global _FLEET_AGENT_NAMES
    if _FLEET_AGENT_NAMES is None:
        _FLEET_AGENT_NAMES = {}
        try:
            cfg = json.loads((HOME / ".openclaw-hermes" / "openclaw.json").read_text(encoding="utf-8"))
            for _aid, _ent in ((cfg.get("agents") or {}).get("entries") or {}).items():
                if isinstance(_ent, dict) and _ent.get("name"):
                    _FLEET_AGENT_NAMES[_aid] = _ent["name"]
        except Exception:
            _FLEET_AGENT_NAMES = {}
    return _FLEET_AGENT_NAMES


def _agent_name(agent_id: str) -> str:
    return _fleet_agent_names().get(agent_id) or agent_id


def _parse_target_agent(user_text: str) -> tuple:
    """@id targeting (fleet): if the message starts with @<agent-id>,
    route to that agent and strip the @id from the task. Unknown @id
    falls through to the orchestrator (it asks for clarification)."""
    text = (user_text or "").strip()
    if text.startswith("@"):
        first = text.split(None, 1)
        cand = first[0][1:]
        if cand in _fleet_agent_names():
            rest = first[1].strip() if len(first) > 1 else ""
            if not rest:
                rest = "قدّم نفسك باختصار وما الذي يمكنك مساعدتي فيه؟"
            return cand, rest
    return "orchestrator", text


def gateway_team_chat(user_text: str, agent_id: str = "orchestrator") -> str:
    """Ask the gateway agent team (orchestrator + specialists) via the CLI.
    Returns the team's reply text, or "" on failure/timeout.
    The gateway HTTP agent endpoint hangs on real questions (proven
    2026-12-02: no answer in 115 s); the CLI path answers in ~60 s."""
    rc, out, _err = run(
        _openclaw_cli("agent", "--agent", agent_id, "-m", user_text, "--timeout", "180"),
        timeout=GATEWAY_TEAM_TIMEOUT,
    )
    if rc != 0:
        return ""
    return (out or "").strip()


def direct_local_chat(user_text: str) -> str:
    """Direct local chat: call llama-server (hermes-local) with a SMALL
    system prompt. Fast (seconds) because the prompt is tiny -- unlike the
    gateway agent team's ~12,500-token system prompt, which takes 5-10 min
    of CPU prompt processing and always exceeds the chat timeout. Used for
    plain chat (no @-mention). @-mentions still go to the gateway team.
    Returns the reply text, or "" on failure."""
    body = json.dumps({
        "model": "hermes-local",
        "messages": [
            {"role": "system", "content": "You are Hermes, a helpful AI assistant. Answer in the same language the user writes in (Arabic / Egyptian dialect by default). Be concise, warm and helpful."},
            {"role": "user", "content": user_text},
        ],
        "max_tokens": 1024,
        "temperature": 0.7,
    }).encode("utf-8")
    try:
        req = urllib.request.Request(
            f"http://127.0.0.1:{LLAMA_SERVER_PORT}/v1/chat/completions",
            data=body, method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        return ((d.get("choices") or [{}])[0].get("message") or {}).get("content", "").strip()
    except Exception:
        return ""


def do_chat(user_text: str, reply_to: str | None = None):
    """LOCAL line only: the Hermes gateway agent team (local Hermes models).
    NEVER touches OpenRouter -- the OpenRouter line is a separate endpoint
    (/api/chat-openrouter) with its own history and model picker.
    Returns a result dict (never raises)."""
    target_agent, task_text = _parse_target_agent(user_text)
    team_text = (
        f"رداً على رسالة: \"{reply_to}\"\n{task_text}" if reply_to else task_text
    )
    # Plain chat (no @-mention) -> the local model directly (fast, seconds).
    # The gateway team's system prompt is ~12,500 tokens; on CPU that is
    # 5-10 min of prompt processing, so it can never answer in time.
    if not (user_text or "").strip().startswith("@"):
        direct = direct_local_chat(team_text)
        if direct:
            return {"status": "ok", "reply": direct, "model": "hermes-local",
                    "detail": "direct-local", "agent": "hermes", "agent_name": "Hermes"}
    team_reply = gateway_team_chat(team_text, target_agent)
    if team_reply:
        return {"status": "ok", "reply": team_reply, "model": f"gateway/{target_agent}",
                "detail": "team", "agent": target_agent, "agent_name": _agent_name(target_agent)}
    return {
        "status": "error",
        "reply": "",
        "model": None,
        "resetAt": None,
        "detail": "local gateway team did not answer (local line only -- no OpenRouter fallback)",
    }


def do_chat_openrouter(user_text: str, model: str | None = None):
    """OPENROUTER line only: the OpenRouter API via the local proxy, with the
    model the user picked from the LIVE catalog (all 474 models, exactly as
    on https://openrouter.ai/models). NEVER touches the local gateway or the
    local models. Returns a result dict (never raises)."""
    state = openrouter_state()
    key = state.get("key") or {}
    remaining = key.get("freeDailyRemaining")
    catalog = get_models_catalog()
    live_ids = {m.get("id") for m in catalog.get("models", [])}
    # The picked model must exist in the LIVE catalog; otherwise fall back to
    # the current primary (never invent a model id).
    if model and model not in live_ids:
        model = None
    if not model:
        model = state.get("currentPrimary") or "openrouter/auto"
    chain = [model] + [m for m in all_models_order(state) if m != model]
    free_out = remaining is not None and int(remaining) <= 0
    if free_out:
        chain = [m for m in chain if not m.endswith(":free")]
    if not chain:
        return {
            "status": "quota_exceeded",
            "reply": "",
            "model": None,
            "resetAt": next_quota_reset(),
            "detail": "free daily quota exhausted; no paid models in catalog",
        }
    history = load_messages_or()
    context_lines = []
    for msg in history[-10:]:
        if msg.get("kind") == "text":
            who = "محمد:" if msg.get("role") == "user" else "muse_Hermes:"
            context_lines.append(f"{who} {msg.get('text', '')}")
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    if context_lines:
        messages.append(
            {
                "role": "system",
                "content": "Recent conversation (oldest first).\n" + "\n".join(context_lines),
            }
        )
    messages.append({"role": "user", "content": user_text})
    saw_429 = False
    paid_402 = 0
    last_error = ""
    for m in chain[:CHAT_TRY_MODELS]:
        status, text = proxy_chat(m, messages)
        if status == 200 and text:
            record_bridge_usage(m, True)
            return {"status": "ok", "reply": text, "model": m, "resetAt": None, "detail": ""}
        if status == 429:
            saw_429 = True
            record_bridge_usage(m, False)
            continue
        if status == 402:
            paid_402 += 1
            last_error = f"{m}: HTTP 402 (no paid balance)"
            record_bridge_usage(m, False)
            continue
        last_error = f"{m}: HTTP {status}"
        record_bridge_usage(m, False)
    if free_out and paid_402:
        return {
            "status": "quota_exceeded",
            "reply": "",
            "model": None,
            "resetAt": next_quota_reset(),
            "detail": (f"free quota exhausted; tried {paid_402} paid model(s) -- "
                       f"all 402 (no paid balance). {last_error}"),
        }
    if saw_429 or "429" in last_error:
        return {
            "status": "quota_exceeded",
            "reply": "",
            "model": None,
            "resetAt": next_quota_reset(),
            "detail": last_error,
        }
    return {
        "status": "error",
        "reply": "",
        "model": None,
        "resetAt": None,
        "detail": last_error or "all models failed",
    }


# ============================================================ AGENT ======
# muse_Hermes app agent: a real agent loop in the bridge (NOT the gateway —
# the gateway chat loop can exceed 300 s; the bridge calls the proxy
# directly, ~1 s per step). Tools are real bridge capabilities; the loop
# is think -> tool call -> observe -> reply, with a step/call budget,
# sub-agent fan-out with review, durable memory + lessons, and a
# confirmation gate for every state-changing action.
AGENT_MODELS = [
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nvidia/nemotron-3.5-lightning:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
]  # verified live 2026-12-01: all four return real tool_calls; nano-omni first — cleanest Arabic replies
AGENT_MAX_TOKENS = 1000
AGENT_MAX_STEPS = 6        # max tool calls by the main agent per request
AGENT_MAX_CALLS = 12       # max total model calls per request (main+subs+review)
AGENT_TRY_PER_CALL = 4     # fresh chain models tried per agent model call
SUBAGENT_MAX_STEPS = 4
MAX_SUBAGENTS = 3
MAX_REVISIONS = 2
PENDING_TTL_SECS = 600     # a proposed action expires after 10 min
# --- user scoping + domain profile (scope #9: general agent) --------
# The core engine is USER-AGNOSTIC: memory, prompts, lessons and files
# live under DATA/agent/<user_id>/, one directory per user, never shared.
# Mohamed's video project is ONE domain profile loaded on top of the
# core — never baked into it. A user with no domain configured gets the
# full core (tools, sub-agents, review, memory, prompts, boxes, media)
# with empty domain tools that say so plainly.
AGENT_USER_ID = os.environ.get("MUSECLAW_AGENT_USER", "mohamed")
AGENT_USER_DIR = DATA / "agent" / AGENT_USER_ID
AGENT_DOMAIN_FILE = AGENT_USER_DIR / "domain.json"


def _migrate_agent_file(old_name, new_path):
    old = DATA / old_name
    try:
        if old.exists() and not new_path.exists():
            new_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(old), str(new_path))
    except Exception:
        pass


AGENT_USER_DIR.mkdir(parents=True, exist_ok=True)
AGENT_MEMORY_FILE = AGENT_USER_DIR / "agent_memory.json"
AGENT_LESSONS_FILE = AGENT_USER_DIR / "agent_lessons.md"
AGENT_PENDING_FILE = AGENT_USER_DIR / "agent_pending.json"
AGENT_PROMPTS_FILE = AGENT_USER_DIR / "agent_prompts.json"
for _old, _new in (("agent_memory.json", AGENT_MEMORY_FILE),
                   ("agent_lessons.md", AGENT_LESSONS_FILE),
                   ("agent_pending.json", AGENT_PENDING_FILE),
                   ("agent_prompts.json", AGENT_PROMPTS_FILE)):
    _migrate_agent_file(_old, _new)

WORKSPACE = HOME / "workspace"


def _default_domain():
    return {
        "domain_name": "قناة الفيديوهات القصيرة",
        "language": "ar-EG",
        "dostour_file": str(WORKSPACE / "dostour_alqanah.txt"),
        "ideas_bank_file": str(WORKSPACE / "tasak_future_ideas_bank.md"),
        "videos_dir": str(WORKSPACE / "tasak_videos"),
        "voice_styles_dir": str(WORKSPACE / "tasak_videos"),
        "voices": {"achird": "عملي دافي — نصائح عملية يومية",
                   "charon": "عميق تأملي — معاني دينية وتأملية"},
        "delivery_shape": "للفيديوهات: رقم + عنوان + وصف لكل عنصر؛ للتقارير: ملخص قصير فيه اللي اتعمل واللي لسه مفتوح.",
        "system_extra": (
            "مجال العمل الحالي: قناة فيديوهات قصيرة (دستور القناة + بنك أفكار + سكربتات). "
            "قواعد الفيديو: قبل أي فكرة جديدة افحص التكرار (check_repetition)؛ الصوت يُختار حسب إحساس النص — "
            "Achird عملي دافي، Charon عميق تأملي؛ السكربت كامل حرفيًا بدون اختصار. "
            "الشكل المفضل للتسليم: للفيديوهات رقم + عنوان + وصف لكل عنصر؛ للتقارير ملخص قصير فيه اللي اتعمل واللي لسه مفتوح."
        ),
    }


def _load_domain():
    try:
        data = json.loads(AGENT_DOMAIN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    if AGENT_USER_ID == "mohamed":
        domain = _default_domain()
        try:
            AGENT_DOMAIN_FILE.write_text(json.dumps(domain, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return domain
    return {}


_DOMAIN = _load_domain()


def _domain_path(key):
    value = _DOMAIN.get(key)
    return Path(value) if value else None


DOSTOUR_FILE = _domain_path("dostour_file")
IDEAS_BANK_FILE = _domain_path("ideas_bank_file")
TASAK_VIDEOS = _domain_path("videos_dir")
VOICE_STYLE_DIR = _domain_path("voice_styles_dir")

AGENT_CORE_PROMPT = (
    "أنت وكيل ذكاء اصطناعي شخصي، زميل شغل حقيقي مش شات بوت. "
    "بترد بالعربية المصرية الطبيعية، مختصر ودافي زي زميل. "
    "عندك أدوات بتنفذ بيها شغل فعلي: فحص السيرفر، التيرمينال، إدارة الموديلات، "
    "قراءة الملفات، فحص التكرار، توليد صور وصوت، "
    "وتفويض مهام لوكلاء فرعيين. استخدم الأدوات كل ما تقدر بدل ما تجاوب من دماغك — "
    "تحقق من الواقع قبل ما تقول أي رقم أو حالة. "
    "قبل أي مهمة: اقرأ الدروس المناسبة (get_lessons) وتأكد من الشروط الأولية. "
    "أي طلب فيه جزآن مستقلان أو أكثر (مثال: 3 أفكار، 3 سكربتات، فحص + تقرير) لازم يتوزع على وكلاء فرعيين بأداة delegate_tasks — ممنوع تنفذه بنفسك؛ وبعدين راجع شغلهم وجمّعه في رد واحد. "
    "قواعد أمان ثابتة: لا تدفع ولا تشتري ولا تنشر ولا تبعت باسم المستخدم أبدًا؛ لا تلمس حسابات جوجل/جيميل بتاعته؛ "
    "أي إجراء بيغيّر حالة (إعادة تشغيل، إيقاف، أمر تيرمينال، تبديل موديل) لازم تقترحه الأول وتستنى تأكيده — "
    "الأدوات اللي اسمها request_* بتعمل كده لوحدها؛ لا تنفذها بنفسك أبدًا. "
    "لو حاجة فشلت: حلل السبب الجذري من اللوجات قبل ما تعيد المحاولة، صلّح من الجذر، وتأكد إن الإصلاح نجح، وسجّل درس (record_lesson). "
    "لو أداة فشلت مرتين بنفس الطريقة، لا تعيدها مرة ثالثة — أخبر المستخدم بالسبب الحقيقي كما رجع من الأداة. "
    "لو الحصة اليومية قليلة، قلل الشغل أو اسأله الأول. ردك النهائي مختصر وواضح. "
    "اذكر الأرقام الفعلية اللي رجعت من الأدوات (زي مدة التشغيل) وما تكتفيش بكلام عام، "
    "وما تخترعش أرقام أبدًا. اكتب بالعربية المصرية بس."
)

_SUBAGENT_SYSTEM = {
    "researcher": "أنت وكيل بحث تحت muse_Hermes. مهمتك تجمع معلومات دقيقة من الأدوات المتاحة وترجع ملخص قصير موثق بالأرقام. لا تغيّر أي حالة.",
    "script_writer": "أنت وكيل كتابة سكربتات تحت muse_Hermes. اكتب سكربت كامل بالعربية (فصحى للنصوص الدينية وشرح بسيط)، بداية قوية، 77-83 كلمة تقريبًا، بدون اختصار. قبل الكتابة افحص التكرار بالأداة. لا تخترع نص قرآن أو حديث أبدًا: لا تضع بين علامتي تنصيص إلا نصًا ورد في الدستور أو أعطاه لك المستخدم؛ وإلا استخدم صياغة عامة بدون تنصيص وبدون نسبة (مثال: تذكّر أن الفرج يأتي بعد الصبر). لا تغيّر أي حالة.",
    "repetition_checker": "أنت وكيل فحص تكرار تحت muse_Hermes. افحص كل فكرة أو سكربت ضد بنك الأفكار والفيديوهات المنشورة بالأداة، ورجع حكم واضح: جديد / قريب / مكرر مع الدليل. لا تغيّر أي حالة.",
    "image_agent": "أنت وكيل صور تحت muse_Hermes. ولّد الصور المطلوبة بالأداة وارجع وصف كل صورة واسم ملفها. لا تغيّر أي حالة.",
    "video_agent": "أنت وكيل فيديو تحت muse_Hermes. جهز خطوات بناء الفيديو من السكربت والسرد، وتأكد من وجود كل الملفات المطلوبة قبل البناء. لا تغيّر أي حالة.",
    "server_checker": "أنت وكيل فحص سيرفر تحت muse_Hermes. افحص كل مكونات السيرفر بالأدوات وارجع تقرير دقيق: شغال/واقع مع الأرقام. لا تغيّر أي حالة.",
    "summarizer": "أنت وكيل تلخيص تحت muse_Hermes. لخّص النتائج المعطاة في نقاط قصيرة واضحة بالعربية. لا تغيّر أي حالة.",
}
_SUBAGENT_TOOLS = {
    "researcher": ["get_server_health", "get_vm_status", "get_quota", "list_models", "get_key_account", "get_desktop_status", "read_dostour", "read_ideas_bank", "read_script", "get_lessons", "read_logs"],
    "script_writer": ["read_dostour", "read_ideas_bank", "read_script", "check_repetition", "get_lessons"],
    "repetition_checker": ["read_ideas_bank", "read_script", "check_repetition"],
    "image_agent": ["generate_image", "describe_image"],
    "video_agent": ["read_script", "read_dostour", "get_vm_status", "get_lessons",
                    "prepare_video_build", "build_short_video", "generate_audio",
                    "check_repetition"],
    "server_checker": ["get_server_health", "get_vm_status", "get_quota", "get_desktop_status", "read_logs", "get_lessons"],
    "summarizer": [],
}
_SUBAGENT_LABEL_AR = {
    "researcher": "وكيل البحث", "script_writer": "وكيل السكربت",
    "repetition_checker": "وكيل فحص التكرار", "image_agent": "وكيل الصور",
    "video_agent": "وكيل الفيديو", "server_checker": "وكيل فحص السيرفر",
    "summarizer": "وكيل التلخيص",
}


def _clip(text, n=4000):
    text = str(text or "")
    return text if len(text) <= n else text[:n] + "\n… (مختصر)"


def _agent_quota_remaining():
    try:
        key = (openrouter_state().get("key") or {})
        rem = key.get("freeDailyRemaining")
        return int(rem) if rem is not None else None
    except Exception:
        return None


# ------------------------------------------------------- memory+lessons ---
def _load_agent_memory():
    try:
        data = json.loads(AGENT_MEMORY_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {"facts": [], "decisions": [], "tasks": []}


def _save_agent_memory(data):
    try:
        with _lock:
            tmp = AGENT_MEMORY_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, AGENT_MEMORY_FILE)
        return True
    except Exception:
        return False


def _memory_context():
    mem = _load_agent_memory()
    lines = []
    for kind in ("facts", "decisions", "tasks"):
        for item in (mem.get(kind) or [])[-10:]:
            lines.append(f"- [{kind}] {item.get('text', '')}")
    return "\n".join(lines) if lines else ""


def _secret_like(text):
    if not text:
        return False
    if "sk-or-" in text or "sk-" in text:
        return True
    for pat in SECRET_PATTERNS:
        if pat.search(text):
            return True
    return False


def _read_lessons(query=""):
    try:
        text = AGENT_LESSONS_FILE.read_text(encoding="utf-8")
    except Exception:
        return "لا توجد دروس مسجلة بعد."
    if not query:
        return _clip(text, 6000)
    words = [w for w in re.split(r"\W+", query.lower()) if len(w) > 2]
    chunks = re.split(r"\n## ", text)
    scored = []
    for ch in chunks:
        low = ch.lower()
        score = sum(1 for w in words if w in low)
        if score:
            scored.append((score, ch))
    scored.sort(key=lambda t: -t[0])
    if not scored:
        return "لا توجد دروس مطابقة — راجع الدروس العامة."
    return _clip("\n## ".join("## " + c for _, c in scored[:4]), 6000)


def _record_lesson(entry):
    if _secret_like(entry):
        return False, "مرفوض — الدرس فيه قيمة سرية."
    try:
        stamp = now_utc().strftime("%Y-%m-%d %H:%M UTC")
        block = f"\n## {stamp}\n{entry.strip()}\n"
        with _lock:
            with open(AGENT_LESSONS_FILE, "a", encoding="utf-8") as fh:
                fh.write(block)
        return True, "تم تسجيل الدرس."
    except Exception as exc:  # noqa: BLE001
        return False, f"تعذر التسجيل: {exc}"


# ------------------------------------------------------------- repetition ---
_AR_DIACRITICS = re.compile(r"[\u064b-\u0652\u0670\u0640]")


def _norm_ar(text):
    text = _AR_DIACRITICS.sub("", str(text or ""))
    text = (text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
            .replace("ة", "ه").replace("ى", "ي"))
    text = re.sub(r"[^\w\s]", " ", text)
    return set(w for w in text.split() if len(w) > 1)


_bank_cache = {"mtime": 0.0, "lines": []}
_scripts_cache = {"mtime": 0.0, "items": []}


def _load_bank_lines():
    try:
        mtime = IDEAS_BANK_FILE.stat().st_mtime
    except Exception:
        return []
    if mtime != _bank_cache["mtime"]:
        try:
            lines = [l.strip() for l in IDEAS_BANK_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        except Exception:
            lines = []
        _bank_cache.update({"mtime": mtime, "lines": lines})
    return _bank_cache["lines"]


def _load_script_items():
    try:
        mtime = TASAK_VIDEOS.stat().st_mtime
    except Exception:
        return []
    if mtime != _scripts_cache["mtime"]:
        items = []
        try:
            for path in sorted(TASAK_VIDEOS.glob("video*_script.txt")):
                try:
                    text = path.read_text(encoding="utf-8")
                except Exception:
                    continue
                items.append({"file": path.name, "text": text[:800]})
        except Exception:
            items = []
        _scripts_cache.update({"mtime": mtime, "items": items})
    return _scripts_cache["items"]


def _norm_ar_list(text):
    """Normalized word LIST (order kept) for phrase matching."""
    text = _AR_DIACRITICS.sub("", str(text or ""))
    text = (text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
            .replace("ة", "ه").replace("ى", "ي"))
    text = re.sub(r"[^\w\s]", " ", text)
    return [w for w in text.split() if len(w) > 1]


def _max_phrase_run(idea_words, item_words):
    """Longest run of consecutive idea words appearing consecutively in item."""
    if not idea_words or not item_words:
        return 0
    best = 0
    item_joined = " " + " ".join(item_words) + " "
    for start in range(len(idea_words)):
        for end in range(start + 3, len(idea_words) + 1):
            phrase = " " + " ".join(idea_words[start:end]) + " "
            if phrase in item_joined:
                best = max(best, end - start)
            else:
                break
    return best


def check_repetition(idea):
    """Jaccard word-overlap + phrase match vs ideas bank + delivered scripts
    1-90 + dostour titles. Titles live in the dostour, not in script files,
    so a topic identical to a delivered title must match by phrase."""
    words = _norm_ar(idea)
    idea_list = _norm_ar_list(idea)
    if not words:
        return {"verdict": "empty", "matches": []}
    scored = []
    for line in _load_bank_lines():
        other = _norm_ar(line)
        if not other:
            continue
        inter = len(words & other)
        union = len(words | other)
        score = inter / union if union else 0.0
        if score >= 0.25:
            scored.append({"source": "بنك الأفكار", "text": line[:160], "score": round(score, 2)})
    corpus = list(_load_script_items())
    if DOSTOUR_FILE is not None:
        try:
            for i, line in enumerate(DOSTOUR_FILE.read_text(encoding="utf-8").splitlines()):
                if line.strip():
                    corpus.append({"file": f"الدستور:سطر {i + 1}", "text": line[:20000]})
        except Exception:
            pass
    for item in corpus:
        other = _norm_ar(item["text"])
        if not other:
            continue
        inter = len(words & other)
        union = len(words | other)
        score = inter / union if union else 0.0
        run = _max_phrase_run(idea_list, _norm_ar_list(item["text"]))
        if run >= 4:
            score = max(score, 0.85)
        elif run == 3:
            score = max(score, 0.45)
        if score >= 0.25:
            scored.append({"source": item["file"], "text": item["text"][:160].replace("\n", " "), "score": round(score, 2)})
    scored.sort(key=lambda m: -m["score"])
    top = scored[:3]
    if top and top[0]["score"] >= 0.5:
        verdict = "مكرر"
    elif top and top[0]["score"] >= 0.32:
        verdict = "قريب"
    else:
        verdict = "جديد"
    return {"verdict": verdict, "matches": top}


def _grep_file(path, query, limit=40):
    try:
        text = path.read_text(encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        return f"تعذر قراءة الملف: {exc}"
    if not query:
        return _clip(text, 3000)
    q = query.strip().lower()
    hits = [l for l in text.splitlines() if q in l.lower()]
    if not hits:
        return "لا توجد نتائج مطابقة."
    return _clip("\n".join(hits[:limit]), 6000)


# ------------------------------------------------------- proxy agent call ---
def proxy_agent_chat(model, messages, tools=None, max_tokens=AGENT_MAX_TOKENS):
    """One completion via the local proxy with optional function calling.
    Returns (status, message_dict|None, usage_dict). Never raises."""
    body = {"model": model, "messages": messages, "max_tokens": max_tokens,
            "reasoning": {"enabled": False}}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    payload = json.dumps(body).encode()
    headers = {"Content-Type": "application/json"}
    app_key = get_app_key()
    if app_key:
        headers["X-Bridge-Key"] = app_key
    req = urllib.request.Request(PROXY + "/v1/chat/completions", data=payload,
                                 headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=CHAT_MODEL_TIMEOUT) as resp:
            data = json.loads(resp.read())
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        record_bridge_usage(model, True)
        return resp.status, msg, data.get("usage") or {}
    except urllib.error.HTTPError as exc:
        record_bridge_usage(model, False)
        try:
            detail = exc.read().decode("utf-8", "replace")[:300]
        except Exception:
            detail = ""
        return exc.code, {"_error": detail}, {}
    except Exception as exc:  # noqa: BLE001
        record_bridge_usage(model, False)
        return 0, {"_error": f"{type(exc).__name__}: {exc}"}, {}


# ------------------------------------------------------------ tool impls ----
def _fmt_secs(s):
    if s is None:
        return "غير معروفة"
    s = int(s)
    if s < 60:
        return "%d ثانية" % s
    if s < 3600:
        return "%d دقيقة" % (s // 60)
    h, m = divmod(s // 60, 60)
    return "%d ساعة و%d دقيقة" % (h, m)


def _tool_get_server_health(_args):
    s = run_health_check(full=False)
    up = {}
    for pat, label in (("openclaw-gateway", "البوابة"), ("openrouter_proxy.py", "الوسيط"), ("bridge/bridge.py", "الجسر")):
        p = _vm_process(pat, label)
        sec = p.get("uptime_seconds")
        up[label] = _fmt_secs(sec) if sec is not None else ("متوقفة" if p.get("status") == "stopped" else "غير معروفة")
    return json.dumps({"ok": s.get("ok"), "gateway": s.get("gateway"),
                       "proxy": s.get("proxy"), "bridge": s.get("bridge"),
                       "tunnel": s.get("tunnel"), "uptime": up}, ensure_ascii=False)


def _tool_get_vm_status(_args):
    s = vm_state()
    s.pop("recent_logs", None)
    return _clip(json.dumps(s, ensure_ascii=False), 3500)


def _tool_get_quota(_args):
    state = openrouter_state()
    key = state.get("key") or {}
    return json.dumps({"used": key.get("freeDailyUsed"), "limit": key.get("freeDailyLimit"),
                       "remaining": key.get("freeDailyRemaining"),
                       "reset_at": next_quota_reset(),
                       "label": key.get("label")}, ensure_ascii=False)


def _tool_list_models(_args):
    state = openrouter_state()
    models = [m.get("id") for m in free_models(state)][:15]
    return json.dumps({"current_primary": state.get("currentPrimary"),
                       "free_models": models}, ensure_ascii=False)


def _tool_get_key_account(_args):
    try:
        acc = get_key_account()
        acc.pop("key", None)
        return _clip(redact(json.dumps(acc, ensure_ascii=False)), 2000)
    except Exception as exc:  # noqa: BLE001
        return f"تعذر: {exc}"


def _tool_get_desktop_status(_args):
    return _clip(json.dumps(desktop_status(), ensure_ascii=False), 1500)


def _tool_read_dostour(args):
    if DOSTOUR_FILE is None:
        return "لا يوجد دستور مضبوط لهذا المستخدم بعد."
    return _grep_file(DOSTOUR_FILE, str(args.get("query") or ""))


def _tool_read_ideas_bank(args):
    if IDEAS_BANK_FILE is None:
        return "لا يوجد بنك أفكار مضبوط لهذا المستخدم بعد."
    return _grep_file(IDEAS_BANK_FILE, str(args.get("query") or ""))


def _tool_read_script(args):
    if TASAK_VIDEOS is None:
        return "لا توجد سكربتات مضبوطة لهذا المستخدم بعد."
    try:
        n = int(args.get("video_number"))
    except Exception:
        return "رقم الفيديو غير صحيح."
    path = TASAK_VIDEOS / f"video{n}_script.txt"
    try:
        return _clip(path.read_text(encoding="utf-8"), 3000)
    except Exception:
        return f"لا يوجد سكربت للفيديو {n}."


def _tool_check_repetition(args):
    idea = str(args.get("idea") or "")
    if not idea:
        return "الفكرة فارغة."
    res = check_repetition(idea)
    return json.dumps(res, ensure_ascii=False)


def _tool_get_memory(_args):
    return _clip(_memory_context() or "لا توجد حقائق محفوظة بعد.", 3000)


def _tool_remember_fact(args):
    fact = str(args.get("fact") or "").strip()
    kind = str(args.get("kind") or "facts")
    if kind not in ("facts", "decisions", "tasks"):
        kind = "facts"
    if not fact or len(fact) > 500:
        return "الحقيقة فارغة أو طويلة جدًا."
    if _secret_like(fact):
        return "مرفوض — لا أحفظ مفاتيح أو كلمات سر أبدًا."
    mem = _load_agent_memory()
    items = mem.get(kind) or []
    if any(i.get("text") == fact for i in items):
        return "محفوظة بالفعل."
    items.append({"text": fact, "at": now_utc().isoformat()})
    mem[kind] = items[-50:]
    return "تم الحفظ." if _save_agent_memory(mem) else "تعذر الحفظ."


def _tool_get_lessons(args):
    return _read_lessons(str(args.get("query") or ""))


def _tool_record_lesson(args):
    entry = str(args.get("lesson") or "").strip()
    if not entry:
        return "الدرس فارغ."
    ok, msg = _record_lesson(entry)
    return msg


def _tool_read_logs(_args):
    try:
        tails = log_tails()
        return _clip(redact(json.dumps(tails, ensure_ascii=False)), 4000)
    except Exception as exc:  # noqa: BLE001
        return f"تعذر: {exc}"


def _tool_generate_image(args):
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        return "وصف الصورة فارغ."
    ok, result = bot_image(prompt)
    if not ok:
        return f"فشل توليد الصورة: {result}"
    file_meta = (result or {}).get("file") or {}
    return (f"تم إنشاء الصورة ✅ — {file_meta.get('name', '')} "
            f"({file_meta.get('size', 0)} بايت) — ظهرت في الشات كملف قابل للتنزيل.")


# Destructive handlers: run ONLY after the user confirms (see job runner).
def _exec_restart_component(args):
    component = str(args.get("component") or "")
    action = str(args.get("action") or "restart")
    allowed = {"gateway": ("restart", "stop", "start"),
               "proxy": ("restart", "stop", "start"),
               "bridge": ("restart",), "tunnel": ("restart",)}
    if component not in allowed or action not in allowed[component]:
        return {"ok": False, "error": "أمر غير مسموح."}
    word = f"{action}-{component}" if action != "restart" or component in ("gateway", "proxy") else f"restart-{component}"
    if component in ("bridge", "tunnel"):
        word = f"restart-{component}"
    res = write_command(word)
    return {"ok": bool(res.get("ok")), "result": str(res)[:300]}


def _exec_run_terminal(args):
    command = str(args.get("command") or "")
    if not command or len(command) > 4000:
        return {"ok": False, "error": "أمر فارغ أو طويل جدًا."}
    res = run_terminal(command)
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error", "فشل التنفيذ.")}
    return {"ok": True, "output": _clip(res.get("output", ""), 3000),
            "exit_code": res.get("exit_code")}


def _exec_apply_model(args):
    primary = str(args.get("primary") or "").strip()
    if not primary:
        return {"ok": False, "error": "مفيش موديل محدد."}
    fallbacks = [str(f) for f in (args.get("fallbacks") or [])]
    rc, out, err = run([sys.executable, str(BIN / "page_openrouter.py"), "apply"],
                       timeout=90,
                       input_text=json.dumps({"primary": primary, "fallbacks": fallbacks}))
    try:
        result = json.loads(out)
    except Exception:
        result = {"ok": False, "error": err or "apply-failed"}
    openrouter_state(force=True)
    return {"ok": bool(result.get("ok")), "result": _clip(str(result), 500)}


def _exec_restart_desktop(_args):
    try:
        subprocess.Popen(["bash", str(DESK_DIR / "desktop_supervisor.sh"), "stop"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        subprocess.Popen(["nohup", "bash", str(DESK_DIR / "desktop_supervisor.sh"), "start"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return {"ok": True, "result": "تم إرسال أمر إعادة تشغيل سطح المكتب."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ------------------------------------------------- prompt library ------
# Saved prompts with versions. A prompt may LINK to a real file (the
# dostour): the file is the truth — edits land in the file immediately
# (PROMPT-ALWAYS-READY) and delivery reads the file fresh.


def _load_prompts():
    try:
        data = json.loads(AGENT_PROMPTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_prompts(data):
    try:
        with _lock:
            tmp = AGENT_PROMPTS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, AGENT_PROMPTS_FILE)
        return True
    except Exception:
        return False


def _prompt_current(entry):
    versions = entry.get("versions") or []
    if not versions:
        return ""
    linked = entry.get("linked_file")
    if linked:
        try:
            return Path(linked).read_text(encoding="utf-8")
        except Exception:
            pass
    return versions[-1].get("text", "")


def _prompt_sync_linked(name, entry):
    """If a linked file changed outside the library, record it as a new
    version so the library never drifts from the file."""
    linked = entry.get("linked_file")
    if not linked:
        return entry
    try:
        current = Path(linked).read_text(encoding="utf-8")
    except Exception:
        return entry
    versions = entry.get("versions") or []
    if versions and versions[-1].get("text") == current:
        return entry
    versions.append({"v": (versions[-1].get("v", 0) + 1 if versions else 1),
                     "text": current, "at": now_utc().isoformat(),
                     "note": "مزامنة من الملف"})
    entry["versions"] = versions
    return entry


def _tool_save_prompt(args):
    name = str(args.get("name") or "").strip()
    text = str(args.get("text") or "")
    note = str(args.get("note") or "حفظ")
    if not name or not text:
        return "الاسم أو النص فارغ."
    if _secret_like(text):
        return "مرفوض — البرومبت فيه قيمة سرية."
    prompts = _load_prompts()
    entry = prompts.get(name) or {"versions": []}
    entry = _prompt_sync_linked(name, entry)
    versions = entry.get("versions") or []
    if versions and versions[-1].get("text") == text:
        return f"البرومبت «{name}» محفوظ بالفعل بنفس النص (v{versions[-1].get('v')})."
    versions.append({"v": (versions[-1].get("v", 0) + 1 if versions else 1),
                     "text": text, "at": now_utc().isoformat(), "note": note})
    entry["versions"] = versions[-20:]
    prompts[name] = entry
    return (f"تم حفظ البرومبت «{name}» (v{versions[-1]['v']})."
            if _save_prompts(prompts) else "تعذر الحفظ.")


def _tool_list_prompts(_args):
    prompts = _load_prompts()
    if not prompts:
        return "لا توجد برومبتات محفوظة بعد."
    lines = []
    for name, entry in prompts.items():
        versions = entry.get("versions") or []
        lines.append(f"- {name}: {len(versions)} نسخة، الأخيرة v{versions[-1].get('v') if versions else 0}")
    return "\n".join(lines)


def _tool_read_prompt(args):
    name = str(args.get("name") or "").strip()
    query = str(args.get("query") or "")
    prompts = _load_prompts()
    entry = prompts.get(name)
    if not entry:
        return f"لا يوجد برومبت باسم «{name}»."
    entry = _prompt_sync_linked(name, entry)
    prompts[name] = entry
    _save_prompts(prompts)
    text = _prompt_current(entry)
    if not query:
        return _clip(text, 6000)
    q = query.strip().lower()
    hits = [l for l in text.splitlines() if q in l.lower()]
    return _clip("\n".join(hits[:40]), 6000) if hits else "لا توجد نتائج مطابقة."


def _tool_edit_prompt(args):
    name = str(args.get("name") or "").strip()
    old = str(args.get("old_text") or "")
    new = str(args.get("new_text") or "")
    note = str(args.get("note") or "تعديل")
    if not name or not old:
        return "الاسم أو النص القديم فارغ."
    if _secret_like(new):
        return "مرفوض — النص الجديد فيه قيمة سرية."
    prompts = _load_prompts()
    entry = prompts.get(name)
    if not entry:
        return f"لا يوجد برومبت باسم «{name}»."
    entry = _prompt_sync_linked(name, entry)
    text = _prompt_current(entry)
    if text.count(old) != 1:
        return f"النص القديم غير موجود أو مكرر ({text.count(old)} مرة) — حدد نص أدق."
    updated = text.replace(old, new)
    versions = entry.get("versions") or []
    versions.append({"v": (versions[-1].get("v", 0) + 1 if versions else 1),
                     "text": updated, "at": now_utc().isoformat(), "note": note})
    entry["versions"] = versions[-20:]
    prompts[name] = entry
    linked = entry.get("linked_file")
    if linked:
        try:
            Path(linked).write_text(updated, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return f"تعذر الكتابة في الملف المرتبط: {exc}"
    if not _save_prompts(prompts):
        return "تعذر حفظ النسخة."
    return f"تم التعديل في «{name}» (v{versions[-1]['v']}): {note}"


def _tool_revert_prompt(args):
    name = str(args.get("name") or "").strip()
    prompts = _load_prompts()
    entry = prompts.get(name)
    if not entry:
        return f"لا يوجد برومبت باسم «{name}»."
    versions = entry.get("versions") or []
    if len(versions) < 2:
        return "لا توجد نسخة سابقة للرجوع إليها."
    prev = versions[-2]
    versions.append({"v": versions[-1].get("v", 0) + 1,
                     "text": prev.get("text", ""), "at": now_utc().isoformat(),
                     "note": f"رجوع إلى v{prev.get('v')}"})
    entry["versions"] = versions[-20:]
    prompts[name] = entry
    linked = entry.get("linked_file")
    if linked:
        try:
            Path(linked).write_text(prev.get("text", ""), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return f"تعذر الكتابة في الملف المرتبط: {exc}"
    if not _save_prompts(prompts):
        return "تعذر حفظ النسخة."
    return f"تم الرجوع في «{name}» إلى v{prev.get('v')} (كـ v{versions[-1]['v']})."


def _tool_deliver_prompt(args):
    name = str(args.get("name") or "").strip()
    prompts = _load_prompts()
    entry = prompts.get(name)
    if not entry:
        return f"لا يوجد برومبت باسم «{name}»."
    entry = _prompt_sync_linked(name, entry)
    prompts[name] = entry
    _save_prompts(prompts)
    text = _prompt_current(entry)
    versions = entry.get("versions") or []
    v = versions[-1].get("v", 0) if versions else 0
    file_id = secrets.token_hex(8)
    fname = safe_name(name) + f"_v{v}.txt"
    dest = UPLOADS / f"{file_id}_{fname}"
    try:
        dest.write_bytes(text.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return f"تعذر إنشاء ملف التسليم: {exc}"
    meta = {"id": file_id, "name": fname, "mime": "text/plain; charset=utf-8",
            "size": dest.stat().st_size}
    add_message("assistant", "file", text=f"البرومبت «{name}» — النسخة الكاملة v{v}",
                file_meta={**meta, "url": f"/api/file/{file_id}"})
    return (f"البرومبت «{name}» جاهز للتحميل — النسخة الكاملة v{v} "
            f"({len(text)} حرف) ظهرت في الشات كملف.")


def _tool_run_prompt(args):
    name = str(args.get("name") or "").strip()
    task = str(args.get("task") or "").strip()
    prompts = _load_prompts()
    entry = prompts.get(name)
    if not entry:
        return f"لا يوجد برومبت باسم «{name}». الأسماء المتاحة: {', '.join(prompts) or 'لا شيء'}."
    entry = _prompt_sync_linked(name, entry)
    prompts[name] = entry
    _save_prompts(prompts)
    text = _prompt_current(entry)
    head = _clip(text, 6000)
    tail = "" if len(text) <= 6000 else "\n(البرومبت طويل — باقي أقسامه تُقرأ بأداة read_prompt حسب الحاجة.)"
    return (f"برومبت «{name}» (المهمة: {task or '—'}):\n{head}{tail}\n"
            "نفذ البرومبت ده خطوة بخطوة بأدواتك، والتزم بكل قواعده. "
            "لو أي جزء فيه يتعارض مع قاعدة ثابتة (مدفوع/نشر/جوجل)، قولها صراحة واتبع القاعدة الثابتة.")


# ------------------------------------------------------------ box messages --
def add_box_message(box_type, title, content, language=""):
    """A styled box message (text or code) with a copy button in the UI.
    Content is stored verbatim — never trimmed."""
    msg = {
        "id": hashlib.sha256(f"{time.time()}-{secrets.token_hex(8)}".encode()).hexdigest()[:16],
        "ts": now_utc().isoformat().replace("+00:00", "Z"),
        "role": "assistant",
        "kind": "box",
        "text": title or "",
        "box": {"type": box_type, "title": title or "",
                "content": content, "language": language or ""},
    }
    messages = load_messages()
    messages.append(msg)
    save_messages(messages[-500:])
    return msg


def _tool_send_box(args):
    box_type = str(args.get("box_type") or "text")
    if box_type not in ("text", "code"):
        box_type = "text"
    title = str(args.get("title") or "")
    content = str(args.get("content") or "")
    language = str(args.get("language") or "")
    if not content:
        return "محتوى الصندوق فارغ."
    add_box_message(box_type, title, content, language)
    return f"تم إرسال الصندوق ({box_type}) — «{title}» — {len(content)} حرف، بزر نسخ."


def _tool_send_narration_box(args):
    voice = str(args.get("voice") or "").strip().lower()
    script = str(args.get("script_text") or "")
    if voice not in ("achird", "charon"):
        return "الصوت لازم يكون Achird أو Charon."
    if not script:
        return "السكربت فارغ."
    instruction = ""
    if VOICE_STYLE_DIR is not None:
        style_file = VOICE_STYLE_DIR / f"{voice}_style.txt"
        try:
            instruction = style_file.read_text(encoding="utf-8").strip()
        except Exception:
            instruction = ""
    title = f"سرد {voice} — انسخ والصق"
    content = (f"تعليمات القراءة ({voice}):\n{instruction}\n\nالنص:\n{script}")
    add_box_message("text", title, content)
    return f"تم إرسال صندوق السرد ({voice}) — السكربت كامل حرفيًا ({len(script)} حرف)."


# ------------------------------------------------------- job engine ------
_AGENT_JOBS = {}
_AGENT_JOBS_LOCK = threading.RLock()  # RLock: _save_job() re-enters it from
# _job_step() / _run_agent_job() which already hold it.
_JOBS_DIR = DATA / "agent" / "jobs"
_JOB_TERMINAL = ("done", "error", "refused")
_JOB_INTERRUPTED_ERROR = "انقطع الاتصال بالسيرفر أثناء التنفيذ — حاول تاني."


def _save_job(job):
    """Persist one job to disk (atomic replace). Never raises — a failed
    write must never break the job itself. Called on creation, on every
    step, and when the run finishes, so a bridge restart never loses a
    job the app is polling (v1.2.0 root fix: an in-memory-only job came
    back as job-not-found after a restart and the poll spun forever)."""
    try:
        _JOBS_DIR.mkdir(parents=True, exist_ok=True)
        with _AGENT_JOBS_LOCK:
            snap = dict(job)
            snap["steps"] = list(job.get("steps") or [])
            snap["warnings"] = list(job.get("warnings") or [])
            snap["messages"] = list(job.get("messages") or [])
        tmp = _JOBS_DIR / (str(job["id"]) + ".json.tmp")
        tmp.write_text(json.dumps(snap, ensure_ascii=False, default=str),
                       encoding="utf-8")
        os.replace(tmp, _JOBS_DIR / (str(job["id"]) + ".json"))
    except Exception:
        pass


def _load_job_file(job_id):
    """Load one persisted job from disk (or None)."""
    try:
        data = json.loads((_JOBS_DIR / (str(job_id) + ".json")).read_text(
            encoding="utf-8"))
        if isinstance(data, dict) and data.get("id") == str(job_id):
            return data
    except Exception:
        pass
    return None


def _load_jobs():
    """Restore persisted jobs at bridge startup. A job that was still
    running when the bridge died can never finish — mark it error with a
    clear message so the app's poll sees a terminal state instead of
    spinning forever. Keeps only the newest 50 job files."""
    try:
        _JOBS_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(_JOBS_DIR.glob("*.json"),
                       key=lambda p: p.stat().st_mtime)
        for p in files[:-50]:
            try:
                p.unlink()
            except Exception:
                pass
        with _AGENT_JOBS_LOCK:
            for p in files[-50:]:
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(data, dict) or not data.get("id"):
                    continue
                if data.get("status") not in _JOB_TERMINAL:
                    data["status"] = "error"
                    data["error"] = _JOB_INTERRUPTED_ERROR
                    data["pending_action"] = None
                    _save_job(data)
                _AGENT_JOBS[data["id"]] = data
    except Exception:
        pass


def _job_view(job):
    return {
        "id": job["id"], "status": job["status"],
        "steps": list(job.get("steps") or []),
        "reply": job.get("reply") or "",
        "model": job.get("model"),
        "requests_used": job.get("requests_used", 0),
        "quota_remaining": job.get("quota_remaining"),
        "pending_action": job.get("pending_action"),
        "warnings": list(job.get("warnings") or []),
        "error": job.get("error") or "",
    }


def _job_step(job, kind, label, status="done", detail=""):
    with _AGENT_JOBS_LOCK:
        steps = job.setdefault("steps", [])
        steps.append({"kind": kind, "label": label, "status": status,
                      "detail": _clip(str(detail or ""), 300),
                      "at": now_utc().strftime("%H:%M:%S")})
        job["steps"] = steps[-40:]
    _save_job(job)


def _agent_model_call(job, messages, tools=None):
    """One model call with budget + quota guards. Walks the full auto-switch
    chain (verified free first, then remaining free, then paid) — up to
    AGENT_TRY_PER_CALL fresh models per call, skipping models already tried
    in this job so the chain advances across steps. 429/402/0/5xx are
    skipped (402 = paid model, no paid balance — never a purchase); other
    4xx stop the walk. Returns (model, message_dict) or (None, err)."""
    with _AGENT_JOBS_LOCK:
        used = job.get("requests_used", 0)
    if used >= AGENT_MAX_CALLS:
        return None, {"_error": "budget-exhausted"}
    remaining = _agent_quota_remaining()
    with _AGENT_JOBS_LOCK:
        job["quota_remaining"] = remaining
    state = openrouter_state()
    chain = agent_chain(state)
    with _AGENT_JOBS_LOCK:
        tried = set(job.get("models_tried") or [])
    fresh = [m for m in chain if m not in tried]
    if remaining is not None and remaining <= 0:
        # Free models cannot answer — start at the paid part.
        fresh = [m for m in fresh if not m.endswith(":free")]
    if not fresh:
        paid_tried = any(not m.endswith(":free") for m in tried)
        return None, {"_error": ("quota-exhausted-paid-unavailable"
                                 if paid_tried else "quota-exhausted")}
    last_err = ""
    saw_429 = False
    paid_402 = 0
    tried_now = 0
    for model in fresh:
        if tried_now >= AGENT_TRY_PER_CALL:
            break
        with _AGENT_JOBS_LOCK:
            if job.get("requests_used", 0) >= AGENT_MAX_CALLS:
                return None, {"_error": "budget-exhausted"}
        if not model.endswith(":free") and not job.get("paid_tried_warned"):
            with _AGENT_JOBS_LOCK:
                job.setdefault("warnings", []).append(
                    "الموديلات المجانية خلصت — بجرّب المدفوعة كمان (من غير أي دفع).")
                job["paid_tried_warned"] = True
        status, msg, _usage = proxy_agent_chat(model, messages, tools)
        with _AGENT_JOBS_LOCK:
            job["requests_used"] = job.get("requests_used", 0) + 1
            tried.add(model)
            job["models_tried"] = sorted(tried)
        tried_now += 1
        if status == 200 and msg and not msg.get("_error"):
            with _AGENT_JOBS_LOCK:
                job["model"] = model
            return model, msg
        last_err = f"{model}: HTTP {status} {str(msg.get('_error', ''))[:120]}"
        if status == 429:
            saw_429 = True
            with _AGENT_JOBS_LOCK:
                job.setdefault("warnings", []).append("الحصة بتخلص بسرعة — بدلت الموديل.")
            continue
        if status in (0, 402, 500, 502, 503):
            if status == 402:
                paid_402 += 1
            continue
        break
    # Chain outcome accumulates across calls in the same job: the free side
    # is exhausted (quota out, or free models all 429) AND paid models all
    # 402 means nothing can answer right now. Note remaining<=0 skips free
    # attempts entirely (they cannot answer), so it counts as free-side
    # exhaustion on its own.
    if (remaining is not None and remaining <= 0) or saw_429:
        with _AGENT_JOBS_LOCK:
            job["chain_saw_429"] = True
    if paid_402:
        with _AGENT_JOBS_LOCK:
            job["chain_paid_402"] = job.get("chain_paid_402", 0) + paid_402
    if job.get("chain_saw_429") and job.get("chain_paid_402"):
        return None, {"_error": "quota-exhausted-paid-unavailable"}
    return None, {"_error": last_err or "all-models-failed"}


def _run_subagent(job, role, task, corrections=""):
    """Bounded read-only sub-loop. Returns a result dict (never raises)."""
    label = _SUBAGENT_LABEL_AR.get(role, role)
    tools = _SUBAGENT_TOOLS.get(role, [])
    tool_defs = [d for d in AGENT_TOOL_DEFS if d["function"]["name"] in tools]
    system = _SUBAGENT_SYSTEM.get(role, _SUBAGENT_SYSTEM["researcher"])
    if corrections:
        task = f"{task}\n\nملاحظات مراجعة يجب تطبيقها حرفيًا:\n{corrections}"
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": task}]
    files_before = {m.get("file", {}).get("id") for m in load_messages()
                    if m.get("kind") == "file"}
    steps_used = 0
    output = ""
    ok = True
    for _ in range(SUBAGENT_MAX_STEPS):
        model, msg = _agent_model_call(job, messages, tool_defs if tool_defs else None)
        if model is None:
            ok = False
            output = f"تعذر إكمال المهمة: {msg.get('_error', '')}"
            break
        calls = msg.get("tool_calls") or []
        content = (msg.get("content") or "").strip()
        if calls:
            messages.append({"role": "assistant", "content": content or None,
                             "tool_calls": calls})
            for call in calls:
                fn = (call.get("function") or {}).get("name", "")
                try:
                    args = json.loads((call.get("function") or {}).get("arguments") or "{}")
                except Exception:
                    args = {}
                handler = _READONLY_HANDLERS.get(fn)
                if handler is None:
                    result = "الأداة غير متاحة للوكيل الفرعي."
                else:
                    try:
                        result = _clip(str(handler(args)), 4000)
                    except Exception as exc:  # noqa: BLE001
                        result = f"خطأ في الأداة: {exc}"
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": redact(result)})
                steps_used += 1
            continue
        output = content
        break
    else:
        ok = False
        output = output or "وصل الوكيل الفرعي للحد الأقصى من الخطوات دون إنهاء."
    files_after = [m.get("file", {}) for m in load_messages()
                   if m.get("kind") == "file"
                   and m.get("file", {}).get("id") not in files_before]
    return {"role": role, "label": label, "task": task, "output": output,
            "files": files_after, "steps_used": steps_used, "ok": ok}


def _rule_review(role, result):
    """Free rule checks on a sub-agent output. Returns (verdict, notes)."""
    notes = []
    out = (result.get("output") or "").strip()
    if not out:
        return "revise", ["الناتج فارغ."]
    if role == "script_writer":
        words = len(out.split())
        if words < 50:
            notes.append(f"السكربت قصير جدًا ({words} كلمة) — المطلوب 77-83 كلمة تقريبًا.")
        elif words > 110:
            notes.append(f"السكربت طويل ({words} كلمة) — المطلوب 77-83 كلمة تقريبًا.")
        rep = check_repetition(out)
        if rep.get("verdict") == "مكرر":
            notes.append("السكربت مكرر من بنك الأفكار أو فيديو منشور: " +
                         str((rep.get("matches") or [{}])[0].get("text", ""))[:120])
        elif rep.get("verdict") == "قريب":
            notes.append("السكربت قريب من فكرة موجودة — راجع الصياغة.")
    if role == "image_agent" and not result.get("files"):
        notes.append("لم يتم إنشاء أي ملف صورة.")
    if notes:
        return "revise", notes
    return "accept", []


def _model_review(job, outputs, original):
    """One main-model call judging all sub-outputs. Returns verdicts dict."""
    summary = []
    for o in outputs:
        summary.append(f"[{o['label']}] المهمة: {o['task'][:200]}\nالناتج:\n{(o['output'] or '')[:2000]}")
    prompt = ("راجع نتائج الوكلاء الفرعيين التالية مقابل الطلب الأصلي، وحكم على كل واحد: "
              "accept أو revise مع ملاحظات محددة قصيرة.\nالطلب الأصلي: " + original +
              "\nأي آية قرآنية أو حديث بين علامتي تنصيص يجب أن يكون نصًا موثقًا — "
              "إن شككت في صحته اطلب revise مع ملاحظة: احذف النص المقتبس أو استبدله بصياغة عامة بدون تنصيص." +
              "\n\n" + "\n---\n".join(summary) +
              "\n\nرد بـ JSON فقط بهذا الشكل: {\"verdicts\": [{\"role\": \"...\", \"verdict\": \"accept\", \"corrections\": \"\"}]}")
    messages = [{"role": "system", "content": "أنت مراجع جودة صارم. رد بـ JSON فقط."},
                {"role": "user", "content": prompt}]
    model, msg = _agent_model_call(job, messages)
    if model is None:
        return None
    content = (msg.get("content") or "")
    try:
        start = content.index("{")
        end = content.rindex("}") + 1
        data = json.loads(content[start:end])
        verdicts = {}
        for v in data.get("verdicts") or []:
            verdicts[v.get("role")] = {"verdict": v.get("verdict", "accept"),
                                       "corrections": v.get("corrections", "")}
        return verdicts
    except Exception:
        return None


def _delegate_tasks(job, subtasks):
    """Fan-out (max 3, parallel) -> collect -> review -> revise (max 2).
    Returns aggregated text for the main model. Never raises."""
    if not isinstance(subtasks, list) or not subtasks:
        return "لا توجد مهام فرعية."
    subtasks = subtasks[:MAX_SUBAGENTS]
    remaining = _agent_quota_remaining()
    # Minimum: this delegate call (1) + ~2 calls per sub-agent. The final
    # synthesis can fall back to the delegate summary itself, so it is not
    # counted here — if it runs out, the reviewed results are still delivered.
    est = 1 + 2 * len(subtasks)
    if remaining is not None and remaining < est:
        _job_step(job, "delegate", "توزيع المهام", "refused",
                  f"الحصة المتبقية ({remaining}) لا تكفي لتوزيع {len(subtasks)} مهام (تحتاج ~{est} طلبات).")
        return (f"رفضت توزيع المهام لأن الحصة المتبقية {remaining} طلبًا لا تكفي "
                f"(التوزيع يحتاج ~{est}). نفذ المهمة كوكيل واحد أو انتظر تجديد الحصة ٢:٠٠ الفجر.")
    _job_step(job, "delegate", f"توزيع {len(subtasks)} مهام على وكلاء فرعيين", "running")
    results = [None] * len(subtasks)

    def _run_one(i, sub):
        role = str(sub.get("role") or "researcher")
        if role not in _SUBAGENT_SYSTEM:
            role = "researcher"
        _job_step(job, "subagent", f"{_SUBAGENT_LABEL_AR[role]}: {str(sub.get('task') or '')[:80]}", "running")
        res = _run_subagent(job, role, str(sub.get("task") or ""))
        results[i] = res
        _job_step(job, "subagent", f"{_SUBAGENT_LABEL_AR[role]}: انتهى", "done",
                  _clip(res.get("output") or "", 200))

    threads = []
    for i, sub in enumerate(subtasks):
        t = threading.Thread(target=_run_one, args=(i, sub), daemon=True)
        t.start()
        threads.append(t)
    for t in threads:
        t.join(timeout=240)
    outputs = [r for r in results if r]
    # ---- review pass ----
    _job_step(job, "review", "بيراجع نتائج الوكلاء...", "running")
    verdicts = {}
    notes_map = {}
    for o in outputs:
        v, notes = _rule_review(o["role"], o)
        verdicts[o["role"]] = v
        notes_map[o["role"]] = notes
    model_verdicts = _model_review(job, outputs, job.get("text") or "")
    if model_verdicts:
        for role, mv in model_verdicts.items():
            if role in verdicts and mv.get("verdict") == "revise":
                verdicts[role] = "revise"
                if mv.get("corrections"):
                    notes_map.setdefault(role, []).append(mv["corrections"])
    # ---- revision rounds (max 2) ----
    for round_no in (1, 2):
        need = [o for o in outputs if verdicts.get(o["role"]) == "revise"]
        if not need:
            break
        with _AGENT_JOBS_LOCK:
            budget_left = AGENT_MAX_CALLS - job.get("requests_used", 0)
        if budget_left < 2 * len(need):
            _job_step(job, "review", "مراجعة جزئية — الميزانية لا تكفي لكل التصحيحات", "done",
                      "سيتم تسليم ما تم التحقق منه فقط.")
            break
        for o in need:
            _job_step(job, "revise", f"تصحيح {o['label']} (جولة {round_no})", "running",
                      "; ".join(notes_map.get(o["role"]) or []))
            fixed = _run_subagent(job, o["role"], o["task"],
                                  corrections="; ".join(notes_map.get(o["role"]) or []))
            o["output"] = fixed["output"]
            o["files"] = fixed.get("files") or o.get("files")
            o["ok"] = fixed["ok"]
            v, notes = _rule_review(o["role"], o)
            verdicts[o["role"]] = v
            notes_map[o["role"]] = notes
            _job_step(job, "revise", f"تصحيح {o['label']} (جولة {round_no})",
                      "done" if v == "accept" else "error",
                      "تم قبوله." if v == "accept" else "; ".join(notes))
    accepted = [o for o in outputs if verdicts.get(o["role"]) == "accept"]
    flagged = [o for o in outputs if verdicts.get(o["role"]) != "accept"]
    _job_step(job, "review", "المراجعة انتهت", "done",
              f"مقبول: {len(accepted)}، يحتاج مراجعة: {len(flagged)}")
    parts = []
    for o in accepted:
        parts.append(f"[{o['label']}] (تمت مراجعته وقبوله):\n{o['output']}")
    for o in flagged:
        parts.append(f"[{o['label']}] (لم يتم التحقق منه بالكامل — لا تعتمد عليه كما هو):\n{o['output']}\nملاحظات: {'; '.join(notes_map.get(o['role']) or [])}")
    parts.append("اجمع النتائج المقبولة في رد واحد نهائي بالشكل المطلوب، وحل أي تعارض بنفسك، "
                 "وقل بوضوح ما لم يتم التحقق منه إن وجد.")
    summary = "\n\n---\n\n".join(parts)
    with _AGENT_JOBS_LOCK:
        job["delegate_summary"] = summary
    return summary


def _execute_tool(job, name, args):
    """Returns (result_text, paused_bool). Never raises."""
    if name == "delegate_tasks":
        try:
            return _delegate_tasks(job, args.get("subtasks") or []), False
        except Exception as exc:  # noqa: BLE001
            return f"خطأ في التوزيع: {exc}", False
    if name in _DESTRUCTIVE:
        summary_fn, _exec = _DESTRUCTIVE[name]
        try:
            summary = summary_fn(args)
        except Exception:
            summary = name
        action_id = secrets.token_hex(4)
        pending = {"id": action_id, "tool": name, "args": args,
                   "summary": summary, "created_at": time.time()}
        with _AGENT_JOBS_LOCK:
            job["pending_action"] = pending
            job["status"] = "needs_confirmation"
        _job_step(job, "confirm", f"بانتظار تأكيدك: {summary}", "waiting")
        try:
            audit = []
            try:
                audit = json.loads(AGENT_PENDING_FILE.read_text(encoding="utf-8"))
            except Exception:
                audit = []
            audit.append({**pending, "at": now_utc().isoformat()})
            AGENT_PENDING_FILE.write_text(json.dumps(audit[-20:], ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return (f"اقترحت: {summary}. بانتظار تأكيدك من الشات (أوافق / أرفض) قبل التنفيذ.",
                True)
    handler = _READONLY_HANDLERS.get(name)
    if handler is None:
        return f"الأداة «{name}» غير معروفة.", False
    _CURRENT_JOB["job"] = job
    try:
        return _clip(redact(str(handler(args))), 4000), False
    except Exception as exc:  # noqa: BLE001
        return f"خطأ في الأداة {name}: {exc}", False
    finally:
        _CURRENT_JOB["job"] = None


def _agent_preflight(job):
    """Prevention: quota + health BEFORE the first model call (free)."""
    remaining = _agent_quota_remaining()
    with _AGENT_JOBS_LOCK:
        job["quota_remaining"] = remaining
    if remaining is not None and remaining <= 2:
        # Free quota (nearly) out. The auto-switch chain can still try paid
        # models (402 with $0 balance = skip, never a purchase), so refuse
        # fast ONLY when the catalog holds no paid model to try.
        try:
            paid = [m for m in (openrouter_state().get("models") or [])
                    if not str(m.get("id", "")).endswith(":free")]
        except Exception:
            paid = []
        if not paid:
            _job_step(job, "preflight", "بيتأكد من الكوتة الأول...", "done",
                      f"المتبقي اليوم: {remaining} طلبًا.")
            return False, (f"الحصة المجانية شبه منتهية — متبقي {remaining} فقط. "
                           "استنى تجديدها ٢:٠٠ الفجر أو قلل الطلب.")
        _job_step(job, "preflight", "بيتأكد من الكوتة الأول...", "done",
                  f"المتبقي اليوم: {remaining} طلبًا — هجرّب الموديلات المدفوعة كمان (من غير أي دفع).")
    else:
        _job_step(job, "preflight", "بيتأكد من الكوتة الأول...", "done",
                  f"المتبقي اليوم: {remaining if remaining is not None else 'غير معروف'} طلبًا.")
    try:
        s = run_health_check(full=False)
        down = [k for k in ("gateway", "proxy", "bridge", "tunnel") if not s.get(k)]
        label = "بيتأكد إن السيرفر شغال..." if not down else "بيتأكد إن السيرفر شغال... (فيه مشكلة)"
        _job_step(job, "preflight", label, "done" if not down else "error",
                  "كل المكونات شغالة." if not down else f"واقع: {', '.join(down)}")
        if down:
            with _AGENT_JOBS_LOCK:
                job.setdefault("warnings", []).append(
                    "السيرفر فيه مكون واقع: " + ", ".join(down) + " — المهام اللي تحتاجه هتتأجل.")
            job["preflight_down"] = down
    except Exception as exc:  # noqa: BLE001
        _job_step(job, "preflight", "بيتأكد إن السيرفر شغال...", "error", str(exc))
    return True, ""


def _run_agent_job(job):
    """Main agent loop. Runs in a job thread; may pause for confirmation
    and resume via confirm_agent_job(). Never raises."""
    try:
        if job.get("phase") == "start":
            ok, reason = _agent_preflight(job)
            if not ok:
                with _AGENT_JOBS_LOCK:
                    job["status"] = "refused"
                    job["error"] = reason
                    job["reply"] = reason
                if not job.get("dry_run"):
                    add_message("assistant", "text", text=reason, model=job.get("model"))
                return
            job["phase"] = "loop"
            history = load_messages()
            context_lines = []
            for msg in history[-8:]:
                if msg.get("kind") == "text":
                    who = "محمد:" if msg.get("role") == "user" else "muse_Hermes:"
                    context_lines.append(f"{who} {msg.get('text', '')}")
            system = AGENT_CORE_PROMPT
            domain_extra = (_DOMAIN.get("system_extra") or "").strip()
            if domain_extra:
                system += "\n\n" + domain_extra
            mem = _memory_context()
            if mem:
                system += "\n\nحقائق وقرارات محفوظة عن محمد:\n" + mem
            if job.get("preflight_down"):
                system += ("\n\nتنبيه وقائي: هذه المكونات واقعة الآن: " +
                           ", ".join(job["preflight_down"]) +
                           " — لا توجه أي شغل للبوابة، ولو المهمة تحتاجها قل ذلك صراحة.")
            user_text = job["text"]
            if job.get("file_id"):
                meta = find_file(job["file_id"]) or {}
                mime = str(meta.get("mime", ""))
                kind = ("صورة" if mime.startswith("image/") else
                        "فيديو" if mime.startswith("video/") else
                        "صوت" if mime.startswith("audio/") else "ملف")
                user_text += (f"\n[ملف مرفق: {meta.get('name', job['file_id'])} "
                              f"({mime}, {meta.get('size', 0)} بايت) — نوعه: {kind}. "
                              "افهم محتواه بأدوات الوسائط: describe_image للصورة، "
                              "transcribe_media للصوت، analyze_video للفيديو — "
                              "معرف الملف: " + job["file_id"] + "]")
            messages = [{"role": "system", "content": system}]
            if context_lines:
                messages.append({"role": "system", "content": "محادثة سابقة (الأقدم أولًا):\n" + "\n".join(context_lines)})
            messages.append({"role": "user", "content": user_text})
            with _AGENT_JOBS_LOCK:
                job["messages"] = messages
        messages = job.get("messages") or []
        consec_fail = 0
        steps_done = 0
        while steps_done < AGENT_MAX_STEPS:
            with _AGENT_JOBS_LOCK:
                if job.get("requests_used", 0) >= AGENT_MAX_CALLS:
                    break
            model, msg = _agent_model_call(job, messages, AGENT_TOOL_DEFS)
            if model is None:
                err = msg.get("_error", "")
                summary = job.get("delegate_summary") or ""
                if summary and ("quota" in err or "budget" in err):
                    # The delegated work finished and was reviewed, but no
                    # budget remains for a final polish call — deliver the
                    # reviewed results as-is instead of failing the request.
                    with _AGENT_JOBS_LOCK:
                        job["status"] = "done"
                        job["reply"] = summary
                    if not job.get("dry_run"):
                        add_message("assistant", "text", text=summary, model=job.get("model"))
                    _maybe_voice_reply(job, summary)
                    return
                if err == "quota-exhausted-paid-unavailable":
                    reply = ("الحصة المجانية منتهية، وجرّبت الموديلات المدفوعة كمان — "
                             "كلهم رفضوا (402: مفيش رصيد مدفوع) — استنى تجديد الحصة ٢:٠٠ الفجر.")
                elif "quota" in err:
                    reply = "انتهت الحصة المجانية اليوم — ترجع ٢:٠٠ الفجر."
                elif "budget" in err:
                    reply = ("وصلت لحد الخطوات المسموح في الرد ده. "
                             "اللي اتنفذ حتى الآن ظاهر فوق، وكمّل معايا لو تحب.")
                else:
                    reply = f"تعذّر الوصول للموديل الآن ({err}) — جرّب تاني بعد شوية."
                with _AGENT_JOBS_LOCK:
                    job["status"] = "error"
                    job["error"] = reply
                    job["reply"] = reply
                if not job.get("dry_run"):
                    add_message("assistant", "text", text=reply, model=job.get("model"))
                return
            consec_fail = 0
            calls = msg.get("tool_calls") or []
            content = (msg.get("content") or "").strip()
            if not calls:
                reply = content or "تمام."
                with _AGENT_JOBS_LOCK:
                    job["status"] = "done"
                    job["reply"] = reply
                if not job.get("dry_run"):
                    add_message("assistant", "text", text=reply, model=job.get("model"))
                _maybe_voice_reply(job, reply)
                return
            messages.append({"role": "assistant", "content": content or None,
                             "tool_calls": calls})
            paused = False
            for call in calls:
                fn = (call.get("function") or {}).get("name", "")
                try:
                    args = json.loads((call.get("function") or {}).get("arguments") or "{}")
                except Exception:
                    args = {}
                _job_step(job, "tool", f"بينفذ: {fn}", "running",
                          _clip(json.dumps(args, ensure_ascii=False), 200))
                result, was_paused = _execute_tool(job, fn, args)
                _job_step(job, "tool", f"بينفذ: {fn}", "done" if not was_paused else "waiting",
                          _clip(result, 200))
                messages.append({"role": "tool", "tool_call_id": call.get("id", ""),
                                 "content": result})
                steps_done += 1
                if was_paused:
                    paused = True
                    break
            with _AGENT_JOBS_LOCK:
                job["messages"] = messages
            if paused:
                return
        # Step budget spent without a final answer — let the model write one
        # final reply from the tool results (no more tools), so a job whose
        # last call succeeded still gets a proper answer instead of a generic
        # "steps ran out" message.
        reply = ("خلصت الخطوات المتاحة في الرد ده. اللي اتنفذ ظاهر فوق في الخطوات — "
                 "لو تحب أكمل، قولي كمّل.")
        try:
            _model, final_msg = _agent_model_call(job, messages, None)
            if _model is not None and (final_msg.get("content") or "").strip():
                reply = (final_msg.get("content") or "").strip()
        except Exception:
            pass
        with _AGENT_JOBS_LOCK:
            job["status"] = "done"
            job["reply"] = reply
        if not job.get("dry_run"):
            add_message("assistant", "text", text=reply, model=job.get("model"))
        _maybe_voice_reply(job, reply)
    except Exception as exc:  # noqa: BLE001
        with _AGENT_JOBS_LOCK:
            job["status"] = "error"
            job["error"] = f"{type(exc).__name__}: {exc}"
            job["reply"] = "حصل خطأ غير متوقع أثناء تنفيذ المهمة — جرّب تاني."
        try:
            if not job.get("dry_run"):
                add_message("assistant", "text", text=job["reply"], model=job.get("model"))
        except Exception:
            pass
    finally:
        _save_job(job)


def start_agent_job(text, file_id=None, voice_reply=False, dry_run=False):
    job_id = secrets.token_hex(8)
    job = {"id": job_id, "text": text, "file_id": file_id,
           "status": "running", "phase": "start", "steps": [],
           "reply": "", "model": None, "requests_used": 0,
           "quota_remaining": None, "pending_action": None,
           "warnings": [], "error": "", "messages": None,
           "voice_reply": bool(voice_reply),
           "dry_run": bool(dry_run),
           "created_at": time.time()}
    with _AGENT_JOBS_LOCK:
        _AGENT_JOBS[job_id] = job
    _save_job(job)
    # dry_run (gate isolation, 2026-12-01): the job still runs (local
    # transcription, preflight, terminal state) but posts NOTHING to the
    # live chat — neither the user text nor any reply.
    if not dry_run:
        add_message("user", "text", text=text)
    threading.Thread(target=_run_agent_job, args=(job,), daemon=True).start()
    return job_id


def confirm_agent_job(job_id, action_id, approve):
    with _AGENT_JOBS_LOCK:
        job = _AGENT_JOBS.get(job_id)
    if not job:
        return {"ok": False, "error": "job-not-found"}
    pending = job.get("pending_action") or {}
    if pending.get("id") != action_id:
        return {"ok": False, "error": "action-not-found"}
    if time.time() - pending.get("created_at", 0) > PENDING_TTL_SECS:
        with _AGENT_JOBS_LOCK:
            job["pending_action"] = None
            job["status"] = "error"
            job["error"] = "انتهت مهلة التأكيد (١٠ دقائق) — أعد الطلب."
        _save_job(job)
        return {"ok": False, "error": "expired"}
    name = pending.get("tool")
    args = pending.get("args") or {}
    _summary, executor = _DESTRUCTIVE.get(name, (None, None))
    messages = job.get("messages") or []
    if approve and executor is not None:
        _job_step(job, "confirm", f"تم التأكيد — بينفذ: {pending.get('summary')}", "running")
        try:
            res = executor(args)
            result = _clip(redact(json.dumps(res, ensure_ascii=False)), 4000)
        except Exception as exc:  # noqa: BLE001
            result = f"خطأ أثناء التنفيذ: {exc}"
        _job_step(job, "confirm", f"تم التأكيد — بينفذ: {pending.get('summary')}",
                  "done", _clip(result, 200))
        messages.append({"role": "tool", "tool_call_id": f"confirm-{action_id}",
                         "content": result})
        # Verify the fix when it was a restart: quick health re-check.
        if name == "request_restart_component":
            time.sleep(3)
            try:
                s = run_health_check(full=False)
                comp = str(args.get("component") or "")
                ok_now = {"gateway": s.get("gateway"), "proxy": s.get("proxy"),
                          "bridge": s.get("bridge"), "tunnel": s.get("tunnel")}.get(comp)
                messages.append({"role": "tool", "tool_call_id": f"verify-{action_id}",
                                 "content": f"تحقق بعد التنفيذ: {comp} شغال = {bool(ok_now)}."})
            except Exception:
                pass
    else:
        _job_step(job, "confirm", f"رفضت: {pending.get('summary')}", "done")
        messages.append({"role": "tool", "tool_call_id": f"confirm-{action_id}",
                         "content": "محمد رفض تنفيذ الإجراء المقترح — لا تنفذه، وأكمل الرد بدون تنفيذه."})
    with _AGENT_JOBS_LOCK:
        job["pending_action"] = None
        job["messages"] = messages
        if job.get("status") == "needs_confirmation":
            job["status"] = "running"
    _save_job(job)
    threading.Thread(target=_run_agent_job, args=(job,), daemon=True).start()
    return {"ok": True, "approved": bool(approve)}


# ------------------------------------------------------ media tools -------
# Multimodal: understand received media + generate audio/video.
# - Image understanding: free VL model via the proxy (verified live).
# - Audio/video understanding: local whisper.cpp (base model, on disk).
# - Audio generation: ttsMP3 AI endpoint (verified live 2026-12-01:
#   POST makemp3_ai.php with browser Referer/Origin; bare curl 403s).
# - Video: the locked template pipeline — a template file per video
#   (videoNN_template.py, run -> videoNN_FINAL.mp4). A NEW number has no
#   template yet: the tool prepares everything and says what is missing
#   instead of pretending to build.
_CURRENT_JOB = {"job": None}
TTSMP3_URL = "https://ttsmp3.com/makemp3_ai.php"
TTSMP3_HEADERS = {
    "Content-Type": "application/x-www-form-urlencoded",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Referer": "https://ttsmp3.com/ai",
    "Origin": "https://ttsmp3.com",
}
WHISPER_CLI = WORKSPACE / "video_tools" / "whisper.cpp" / "build" / "bin" / "whisper-cli"
# NOTE 2026-12-01: tasak_videos/whisper_base_model.bin is NOT a ggml model
# (its header is a transformers checkpoint — whisper.cpp fails "bad magic").
# Real ggml base model downloaded 2026-12-01 from HuggingFace (ggerganov/whisper.cpp).
WHISPER_MODEL = WORKSPACE / "video_tools" / "whisper.cpp" / "models" / "ggml-base.bin"
VL_MODEL = "nvidia/nemotron-3.5-super-vl:free"


def _upload_path(file_id):
    meta = find_file(file_id)
    if not meta:
        return None, None
    name = meta.get("name") or ""
    path = UPLOADS / f"{file_id}_{name}"
    if not path.exists():
        alt = meta.get("path")
        if alt and Path(alt).exists():
            return Path(alt), meta
        return None, meta
    return path, meta


def _vision_describe(image_path, question):
    """One VL model call on a local image file. Uses the job budget when
    called from inside an agent job. Returns text or an error string."""
    try:
        from PIL import Image
        img = Image.open(image_path)
        img.thumbnail((1024, 1024))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode()
        mime = "image/jpeg"
    except Exception:
        try:
            raw = Path(image_path).read_bytes()
            b64 = base64.b64encode(raw).decode()
            mime = mimetypes.guess_type(str(image_path))[0] or "image/jpeg"
        except Exception as exc:  # noqa: BLE001
            return f"تعذر قراءة الصورة: {exc}"
    messages = [{"role": "user", "content": [
        {"type": "text", "text": question or "صِف هذه الصورة بالعربية باختصار: ماذا تظهر؟"},
        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}]}]
    job = _CURRENT_JOB.get("job")
    if job is not None:
        _model, msg = _agent_model_call(job, messages)
        if _model is None:
            return f"تعذر وصف الصورة: {msg.get('_error', '')}"
    else:
        _status, msg, _u = proxy_agent_chat(VL_MODEL, messages, max_tokens=500)
        if _status != 200 or not msg or msg.get("_error"):
            return f"تعذر وصف الصورة: HTTP {_status}"
    return (msg.get("content") or "").strip() or "لم يرجع الموديل وصفًا."


def _tool_describe_image(args):
    file_id = str(args.get("file_id") or "")
    question = str(args.get("question") or "")
    path, meta = _upload_path(file_id)
    if not path:
        return "الملف غير موجود — أرسل الصورة أولًا في الشات."
    return _clip(_vision_describe(path, question), 3000)


def _transcribe_file(path, out_dir):
    """whisper.cpp base model on a wav file. Returns transcript text."""
    if WHISPER_MODEL is None or not WHISPER_CLI.exists():
        return None, "نموذج النسخ الصوتي غير مضبوط على هذا السيرفر."
    wav = Path(out_dir) / "audio16k.wav"
    rc, _out, err = run(["ffmpeg", "-y", "-v", "error", "-i", str(path),
                         "-ar", "16000", "-ac", "1", str(wav)], timeout=120)
    if rc != 0:
        return None, f"تعذر تجهيز الصوت: {err[:200]}"
    txt = Path(out_dir) / "audio16k.txt"
    rc, _out, err = run([str(WHISPER_CLI), "-m", str(WHISPER_MODEL),
                         "-f", str(wav), "-otxt", "-of", str(Path(out_dir) / "audio16k"),
                         "-l", "ar", "-t", "2"], timeout=900)
    if rc != 0 or not txt.exists():
        return None, f"تعذر النسخ الصوتي: {err[:200]}"
    try:
        text = txt.read_text(encoding="utf-8", errors="replace").strip()
    except Exception as exc:  # noqa: BLE001
        return None, f"تعذر قراءة النص: {exc}"
    return text, ""


def _tool_transcribe_media(args):
    file_id = str(args.get("file_id") or "")
    path, meta = _upload_path(file_id)
    if not path:
        return "الملف غير موجود — أرسل الملف الصوتي أولًا في الشات."
    out_dir = DATA / "transcripts" / file_id
    out_dir.mkdir(parents=True, exist_ok=True)
    done = out_dir / "transcript.txt"
    if done.exists():
        try:
            return _clip(done.read_text(encoding="utf-8"), 4000)
        except Exception:
            pass
    text, err = _transcribe_file(path, out_dir)
    if text is None:
        return err
    try:
        done.write_text(text, encoding="utf-8")
    except Exception:
        pass
    return _clip(text or "(لا يوجد كلام واضح في الملف.)", 4000)


def _tool_analyze_video(args):
    file_id = str(args.get("file_id") or "")
    path, meta = _upload_path(file_id)
    if not path:
        return "الملف غير موجود — أرسل الفيديو أولًا في الشات."
    out_dir = DATA / "transcripts" / file_id
    out_dir.mkdir(parents=True, exist_ok=True)
    parts = []
    frame = out_dir / "mid.jpg"
    rc, _o, _e = run(["ffmpeg", "-y", "-v", "error", "-ss", "2", "-i", str(path),
                      "-frames:v", "1", str(frame)], timeout=60)
    if rc == 0 and frame.exists():
        parts.append("وصف المشهد (منتصف الفيديو):\n" + _vision_describe(frame, "صِف هذا المشهد من فيديو بالعربية باختصار."))
    else:
        parts.append("تعذر استخراج إطار من الفيديو.")
    text, err = _transcribe_file(path, out_dir)
    parts.append("النص المنطوق:\n" + (text or err))
    return _clip("\n\n".join(parts), 4000)


# ---- voice replies (v1.2.0): Instinct-style voice notes ----
# Voice choice by FEELING of the reply text (standing rule, not rotation):
# Charon = deep, reflective, religious content; Achird = warm practical
# everyday advice (the default). A deterministic keyword heuristic — no
# model call is spent choosing the voice.
_CHARON_STRONG = ("قرآن", "حديث", "تأمل", "خشوع", "الموت", "الآخرة",
                  "قال الله", "قال تعالى", "عز وجل", "سبحانه")
_CHARON_MARKERS = ("دعاء", "استغفار", "توبة", "إيمان", "صلاة", "ذكر", "نبي",
                   "رسول", "صبر", "قلب", "روح", "جنة", "جنّة", "نار", "حساب",
                   "قبر", "رزق", "توكل", "يقين", "خشية", "رحمة", "غفران", "هداية",
                   "تعالى")

VOICE_REPLY_MAX_CHARS = 600  # voice replies are 1–3 sentences, never long narration
TTSMP3_USAGE_FILE = DATA / "ttsmp3_usage.json"


def _voice_for_reply(text):
    """Achird or Charon, by the feeling of the reply text."""
    t = str(text or "")
    if any(w in t for w in _CHARON_STRONG):
        return "charon"
    hits = {w for w in _CHARON_MARKERS if w in t}
    return "charon" if len(hits) >= 2 else "achird"


def _ttsmp3_usage_today():
    """Today's recorded ttsMP3 usage (used, limit). A lower bound from the
    last synthesis response — there is no separate balance endpoint."""
    try:
        rec = json.loads(TTSMP3_USAGE_FILE.read_text(encoding="utf-8"))
        if rec.get("date") == time.strftime("%Y-%m-%d"):
            return int(rec.get("used") or 0), int(rec.get("limit") or 1000)
    except Exception:
        pass
    return 0, 1000


def _ttsmp3_record_usage(used, limit):
    try:
        TTSMP3_USAGE_FILE.write_text(json.dumps(
            {"date": time.strftime("%Y-%m-%d"), "used": int(used), "limit": int(limit)}),
            encoding="utf-8")
    except Exception:
        pass


def _synthesize_speech(text, voice):
    """ttsMP3 -> local mp3. Returns {ok, file_id, name, size, url, used,
    limit, error}. Adds NO chat message — callers decide how to present
    the audio. Never raises."""
    voice = str(voice or "achird").strip().lower()
    if voice not in ("achird", "charon"):
        voice = "achird"
    text = str(text or "").strip()
    if not text:
        return {"ok": False, "error": "النص فارغ."}
    instruction = ""
    if VOICE_STYLE_DIR is not None:
        style_file = VOICE_STYLE_DIR / f"{voice}_style.txt"
        try:
            instruction = style_file.read_text(encoding="utf-8").strip()
        except Exception:
            pass
    msg = text.replace("&", " and ")
    body = urllib.parse.urlencode({"msg": msg, "instruction": instruction,
                                   "lang": voice.capitalize(), "speed": "1.00",
                                   "source": "ttsmp3"}).encode()
    data = None
    last_err = ""
    for _attempt in range(3):
        try:
            req = urllib.request.Request(TTSMP3_URL, data=body, headers=TTSMP3_HEADERS, method="POST")
            with urllib.request.urlopen(req, timeout=120) as resp:
                raw = resp.read()
            data = json.loads(raw)
            break
        except urllib.error.HTTPError as exc:
            return {"ok": False, "error": f"تعذرت خدمة الصوت (HTTP {exc.code}) — جرّب لاحقًا."}
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(2)
    if data is None:
        return {"ok": False, "error": f"تعذرت خدمة الصوت: انقطع الاتصال أثناء رد الخدمة ({last_err}) بعد 3 محاولات — جرّب لاحقًا."}
    used = data.get("FreeUsed")
    limit = data.get("FreeLimit")
    if used is not None and limit is not None:
        _ttsmp3_record_usage(used, limit)
    if data.get("Error") != 0:
        quota_note = (f" (المستخدم اليوم: {used}/{limit} حرف — الحصة المجانية خلصت وترجع بكرة)"
                      if used is not None and limit is not None else "")
        return {"ok": False, "error": f"رفضت خدمة الصوت: {data.get('Error')}{quota_note}",
                "used": used, "limit": limit}
    url = data.get("URL") or ""
    if not url:
        return {"ok": False, "error": "خدمة الصوت لم ترجع ملفًا."}
    file_id = secrets.token_hex(8)
    name = safe_name(f"narration_{voice}") + ".mp3"
    dest = UPLOADS / f"{file_id}_{name}"
    try:
        # ttsMP3's CDN drops mid-transfer often from this VM (proven
        # 2026-12-01: 5 truncated downloads in a row via urllib, which
        # cannot resume). Use curl with resume + retries, then verify size.
        total = 0
        complete = False
        last_err = ""
        for _attempt in range(3):
            rc, _o, err = run(["curl", "-sL", "--retry", "3", "--retry-all-errors",
                               "-C", "-", "-o", str(dest), url], timeout=180)
            if dest.exists():
                total = dest.stat().st_size
            if rc == 0 and total > 0:
                complete = True
                break
            last_err = (err or f"curl rc={rc}").strip()[:200]
        if complete:
            rc, head, _e = run(["curl", "-sI", "-m", "30", url], timeout=40)
            want = None
            for line in (head or "").splitlines():
                if line.lower().startswith("content-length:"):
                    try:
                        want = int(line.split(":", 1)[1].strip())
                    except Exception:
                        pass
            if want is not None and total != want:
                complete = False
                last_err = f"ناقص ({total} من {want} بايت)"
        if not complete:
            return {"ok": False, "error": f"تعذر تنزيل ملف الصوت كاملًا: {last_err} — الصوت نفسه اتولد على الخدمة لكن التنزيل بيتقطع؛ لا تعيد التوليد، أخبر المستخدم وحاول لاحقًا.",
                    "used": used, "limit": limit}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"تعذر تنزيل ملف الصوت: {exc}"}
    return {"ok": True, "file_id": file_id, "name": name, "size": total,
            "url": f"/api/file/{file_id}", "used": used, "limit": limit}


def _update_message(msg_id, **fields):
    """Rewrite one stored chat message in place (used to swap the
    'recording…' placeholder for the finished voice-note bubble)."""
    messages = load_messages()
    for m in messages:
        if m.get("id") == msg_id:
            m.update(fields)
            save_messages(messages)
            return True
    return False


def _voice_reply_worker(job_id, text, voice):
    """Background: synthesise the agent's reply as a voice note, then swap
    the placeholder for the audio bubble. Never raises, never re-generates
    on failure (the synthesis itself already spent quota when it ran)."""
    ph = add_message("assistant", "text", text="🎙️ جارٍ تسجيل الرد الصوتي…")
    used, limit = _ttsmp3_usage_today()
    if used + len(text) > limit:
        _update_message(ph["id"], text="تعذّر تسجيل الرد الصوتي — حصة الصوت المجانية لليوم خلصت، وترجع بكرة. (الرد النصي فوق موجود.)")
        return
    res = _synthesize_speech(text, voice)
    if not res.get("ok"):
        _update_message(ph["id"], text="تعذّر تسجيل الرد الصوتي — " + str(res.get("error") or "حاول لاحقًا") + " (الرد النصي فوق موجود.)")
        return
    meta = {"id": res["file_id"], "name": res["name"], "mime": "audio/mpeg",
            "size": res["size"], "url": res["url"], "voice_note": True}
    _update_message(ph["id"], kind="file", text=f"رد صوتي ({voice})", file=meta)


def _maybe_voice_reply(job, reply):
    """After an agent job delivers its text reply, voice it when the job
    came from a voice note. The text reply is never blocked on the audio:
    synthesis runs in a background thread and the bubble lands when ready.
    Error/quota replies are text-only (nothing to voice)."""
    if not job.get("voice_reply"):
        return
    if job.get("dry_run"):
        return
    text = (reply or "").strip()
    if not text or "انتهت الحصة" in text or "تعذّر" in text:
        return
    if len(text) > VOICE_REPLY_MAX_CHARS:
        cut = text[:VOICE_REPLY_MAX_CHARS]
        ends = [cut.rfind(s) for s in ("؟", ".", "!", "…", "\n")]
        last = max(ends)
        text = cut[: last + 1] if last > 100 else cut
    voice = _voice_for_reply(text)
    threading.Thread(target=_voice_reply_worker,
                     args=(job.get("id"), text, voice), daemon=True).start()


def _tool_generate_audio(args):
    """Agent tool: generate narration audio. Thin wrapper around
    _synthesize_speech — the same synthesis the voice replies use."""
    text = str(args.get("text") or "").strip()
    voice = str(args.get("voice") or "achird").strip().lower()
    if voice not in ("achird", "charon"):
        voice = "achird"
    if not text:
        return "النص فارغ."
    if len(text) > 900:
        return "النص طويل جدًا لتوليد مرة واحدة — قسمه لأجزاء أقل من 900 حرف."
    res = _synthesize_speech(text, voice)
    if not res.get("ok"):
        return res.get("error") or "تعذرت خدمة الصوت."
    meta = {"id": res["file_id"], "name": res["name"], "mime": "audio/mpeg", "size": res["size"]}
    add_message("assistant", "file", text=f"سرد {voice}: {text[:80]}",
                file_meta={**meta, "url": res["url"]})
    used = res.get("used")
    limit = res.get("limit")
    left = f" — المتبقي اليوم في ttsMP3: {int(limit) - int(used)} حرف." if used is not None and limit is not None else ""
    return f"تم توليد السرد ({voice}) ✅ — {res['size']} بايت، ظهر في الشات كملف صوت.{left}"


def _video_status(number):
    """What exists for a video number: script, narration, word times, template, final."""
    if TASAK_VIDEOS is None:
        return ({"script": False, "narration": False, "word_times": False,
                 "template": False, "final": False}, {})
    base = TASAK_VIDEOS
    cands = {
        "script": base / f"video{number}_script.txt",
        "narration": None,
        "word_times": base / f"video{number}_word_times.json",
        "template": base / f"video{number}_template.py",
        "final": base / f"video{number}_FINAL.mp4",
    }
    for p in sorted(base.glob(f"video{number}_narration*.mp3")):
        cands["narration"] = p
        break
    status = {}
    for key, path in cands.items():
        if path is None:
            status[key] = False
        else:
            try:
                status[key] = path.stat().st_size > 0
            except Exception:
                status[key] = False
    return status, cands


def _tool_prepare_video_build(args):
    try:
        number = int(args.get("video_number"))
    except Exception:
        return "رقم الفيديو غير صحيح."
    voice = str(args.get("voice") or "achird").strip().lower()
    status, cands = _video_status(number)
    lines = [f"تجهيز بناء الفيديو {number} (الصوت: {voice}):"]
    for key, ok in status.items():
        lines.append(f"- {key}: {'موجود ✅' if ok else 'ناقص ❌'}")
    missing = [k for k, ok in status.items() if not ok]
    if "template" in missing:
        lines.append("لا يوجد قالب (videoNN_template.py) لهذا الرقم بعد — بناء فيديو جديد "
                     "يحتاج تأليف قالب ومشاهد جديدة، وهي مهمة بناء منفصلة وليست أمرًا واحدًا. "
                     "الجاهز الآن: السكربت والسرد إن وجدا.")
    elif missing:
        lines.append("الناقص: " + ", ".join(missing) + " — جهزه أولًا ثم اطلب البناء.")
    else:
        lines.append("كل الملفات جاهزة — اطلب build_short_video للبناء.")
    return "\n".join(lines)


def _tool_build_short_video(args):
    try:
        number = int(args.get("video_number"))
    except Exception:
        return "رقم الفيديو غير صحيح."
    status, cands = _video_status(number)
    if not status.get("template"):
        return _tool_prepare_video_build(args)
    missing = [k for k, ok in status.items() if not ok and k != "final"]
    if missing:
        return "لا يمكن البناء — الناقص: " + ", ".join(missing) + "."
    template = cands["template"]
    rc, out, err = run([sys.executable, str(template)], timeout=1800)
    final = cands["final"]
    try:
        size = final.stat().st_size if final.exists() else 0
    except Exception:
        size = 0
    if rc != 0 or size == 0:
        return ("فشل بناء الفيديو (exit " + str(rc) + "). آخر سطور الخرج:\n" +
                _clip((err or out or "")[-1500:], 1500))
    file_id = secrets.token_hex(8)
    name = f"video{number}_FINAL.mp4"
    dest = UPLOADS / f"{file_id}_{name}"
    try:
        shutil.copyfile(final, dest)
    except Exception as exc:  # noqa: BLE001
        return f"تم البناء لكن تعذر تسليم الملف: {exc}"
    meta = {"id": file_id, "name": name, "mime": "video/mp4", "size": size}
    add_message("assistant", "file", text=f"الفيديو {number} — النسخة النهائية",
                file_meta={**meta, "url": f"/api/file/{file_id}"})
    return f"تم بناء الفيديو {number} ✅ — {size} بايت، ظهر في الشات كملف قابل للتنزيل."


# ------------------------------------------------------- tool registry ------
def _fn(name, desc, props, required):
    return {"type": "function",
            "function": {"name": name, "description": desc,
                         "parameters": {"type": "object", "properties": props,
                                        "required": required}}}


AGENT_TOOL_DEFS = [
    _fn("get_server_health", "افحص حالة مكونات السيرفر (البوابة، الوسيط، الجسر، النفق).", {}, []),
    _fn("get_vm_status", "حالة الجهاز: المعالج والذاكرة والقرص ومدة التشغيل والعمليات والكوتة.", {}, []),
    _fn("get_quota", "حصة OpenRouter المجانية اليوم: المستخدم والمتبقي وميعاد التجديد.", {}, []),
    _fn("get_key_account", "بيانات حساب OpenRouter من المفتاح النشط (بدون أي قيمة سرية).", {}, []),
    _fn("list_models", "الموديلات المجانية المتاحة والموديل الأساسي الحالي.", {}, []),
    _fn("get_desktop_status", "حالة سطح المكتب الرسومي (VNC + websockify).", {}, []),
    _fn("read_dostour", "اقرأ من دستور القناة — بدون query يرجع البداية، ومع query يرجع السطور المطابقة.",
        {"query": {"type": "string", "description": "كلمة أو عبارة للبحث عنها"}}, []),
    _fn("read_ideas_bank", "اقرأ من بنك أفكار الفيديوهات — بدون query يرجع البداية، ومع query يرجع السطور المطابقة.",
        {"query": {"type": "string", "description": "كلمة أو عبارة للبحث عنها"}}, []),
    _fn("read_script", "اقرأ سكربت فيديو برقمه.",
        {"video_number": {"type": "integer", "description": "رقم الفيديو"}}, ["video_number"]),
    _fn("check_repetition", "افحص فكرة أو سكربت ضد بنك الأفكار والفيديوهات المنشورة: جديد/قريب/مكرر.",
        {"idea": {"type": "string", "description": "نص الفكرة أو السكربت"}}, ["idea"]),
    _fn("get_memory", "اقرأ الحقائق والقرارات والمهام المحفوظة عن محمد.", {}, []),
    _fn("remember_fact", "احفظ حقيقة أو قرار أو مهمة (بدون مفاتيح أو كلمات سر أبدًا).",
        {"fact": {"type": "string"}, "kind": {"type": "string", "description": "facts أو decisions أو tasks"}}, ["fact"]),
    _fn("get_lessons", "اقرأ الدروس المسجلة من أعطال سابقة — استخدمها قبل أي مهمة مشابهة.",
        {"query": {"type": "string", "description": "كلمات مفتاحية للمهمة أو المكون"}}, []),
    _fn("record_lesson", "سجل درسًا بعد عطل أو إصلاح: ماذا حدث والسبب الجذري والإصلاح وكيف تتفاداه.",
        {"lesson": {"type": "string"}}, ["lesson"]),
    _fn("read_logs", "اقرأ آخر سطور لوجات السيرفر (للتشخيص).", {}, []),
    _fn("generate_image", "ولّد صورة مجانية من وصف نصي — تظهر في الشات كملف قابل للتنزيل.",
        {"prompt": {"type": "string", "description": "وصف الصورة بالإنجليزية أفضل"}}, ["prompt"]),
    _fn("send_box", "ابعت صندوق نص أو كود في الشات مع زر نسخ.",
        {"box_type": {"type": "string", "description": "text أو code"},
         "title": {"type": "string"}, "content": {"type": "string"},
         "language": {"type": "string", "description": "لغة الكود إن وجدت"}}, ["box_type", "content"]),
    _fn("send_narration_box", "ابعت صندوق سرد بصيغة Instinct: تعليمات الصوت + النص حرفيًا.",
        {"voice": {"type": "string", "description": "achird أو charon"},
         "script_text": {"type": "string"}}, ["voice", "script_text"]),
    _fn("save_prompt", "احفظ برومبت باسم لاستخدامه لاحقًا.",
        {"name": {"type": "string"}, "text": {"type": "string"},
         "note": {"type": "string"}}, ["name", "text"]),
    _fn("list_prompts", "اعرض البرومبتات المحفوظة وأرقام نسخها.", {}, []),
    _fn("read_prompt", "اقرأ برومبت محفوظًا كاملًا أو سطورًا مطابقة لبحث.",
        {"name": {"type": "string"}, "query": {"type": "string"}}, ["name"]),
    _fn("edit_prompt", "عدّل برومبت محفوظًا بتغيير جراحي دقيق — ينشئ نسخة جديدة.",
        {"name": {"type": "string"}, "old_text": {"type": "string"},
         "new_text": {"type": "string"}, "note": {"type": "string"}}, ["name", "old_text", "new_text"]),
    _fn("revert_prompt", "ارجع برومبت محفوظًا إلى النسخة السابقة.",
        {"name": {"type": "string"}}, ["name"]),
    _fn("deliver_prompt", "سلّم البرومبت كاملًا بأحدث نسخة كملف قابل للتحميل في الشات.",
        {"name": {"type": "string"}}, ["name"]),
    _fn("run_prompt", "نفذ برومبت محفوظًا على مهمة معينة — يرجع نص البرومبت لتنفيذه خطوة بخطوة.",
        {"name": {"type": "string"}, "task": {"type": "string"}}, ["name"]),
    _fn("delegate_tasks", "وزع المهمة على وكلاء فرعيين (بحد أقصى 3) يعملون بالتوازي ثم راجع وجمّع نتائجهم. استخدمه فقط لو الطلب فيه أجزاء مستقلة متعددة.",
        {"subtasks": {"type": "array", "description": "قائمة مهام فرعية",
                      "items": {"type": "object", "properties": {
                          "role": {"type": "string", "description": "researcher, script_writer, repetition_checker, image_agent, video_agent, server_checker, summarizer"},
                          "task": {"type": "string", "description": "المهمة الفرعية كاملة"},
                          "tools": {"type": "array", "items": {"type": "string"}, "description": "أدوات الوكيل الفرعي (اختياري — افتراضيًا أدوات الدور)"}}}}}, ["subtasks"]),
    _fn("request_restart_component", "اقترح إعادة تشغيل/إيقاف/تشغيل مكون من السيرفر — ينفذ فقط بعد تأكيد محمد.",
        {"component": {"type": "string", "description": "gateway أو proxy أو bridge أو tunnel"},
         "action": {"type": "string", "description": "restart أو stop أو start"}}, ["component"]),
    _fn("request_run_terminal", "اقترح تنفيذ أمر تيرمينال — ينفذ فقط بعد تأكيد محمد.",
        {"command": {"type": "string"}}, ["command"]),
    _fn("request_apply_model", "اقترح تبديل الموديل الأساسي (مدفوع أو مجاني — المدفوع بيستهلك من رصيدك) — ينفذ فقط بعد تأكيد محمد.",
        {"primary": {"type": "string"}, "fallbacks": {"type": "array", "items": {"type": "string"}}}, ["primary"]),
    _fn("describe_image", "صِف صورة مرفقة في الشات (أو افهم محتواها) — بالنموذج البصري المجاني.",
        {"file_id": {"type": "string", "description": "معرف الملف المرفق"},
         "question": {"type": "string", "description": "سؤال عن الصورة"}}, ["file_id"]),
    _fn("transcribe_media", "حوّل ملف صوت أو فيديو مرفق إلى نص (نسخ صوتي محلي).",
        {"file_id": {"type": "string"}}, ["file_id"]),
    _fn("analyze_video", "حلل فيديو مرفق: وصف مشهد + النص المنطوق.",
        {"file_id": {"type": "string"}}, ["file_id"]),
    _fn("generate_audio", "ولّد سرد صوتي mp3 من نص عربي (ttsMP3 المجاني، 1000 حرف/يوم مشترك).",
        {"text": {"type": "string"}, "voice": {"type": "string", "description": "achird أو charon"}}, ["text"]),
    _fn("prepare_video_build", "جهز بناء فيديو: تحقق من السكربت والسرد وأوقات الكلمات والقالب.",
        {"video_number": {"type": "integer"}, "voice": {"type": "string"}}, ["video_number"]),
    _fn("build_short_video", "ابنِ الفيديو من قالبه الجاهز وسلّمه كملف mp4 في الشات.",
        {"video_number": {"type": "integer"}}, ["video_number"]),
    _fn("request_restart_desktop", "اقترح إعادة تشغيل سطح المكتب — ينفذ فقط بعد تأكيد محمد.", {}, []),
]
AGENT_TOOL_DEFS.extend(SKILLS_TOOL_DEFS)

_READONLY_HANDLERS = {
    "get_server_health": _tool_get_server_health,
    "get_vm_status": _tool_get_vm_status,
    "get_quota": _tool_get_quota,
    "get_key_account": _tool_get_key_account,
    "list_models": _tool_list_models,
    "get_desktop_status": _tool_get_desktop_status,
    "read_dostour": _tool_read_dostour,
    "read_ideas_bank": _tool_read_ideas_bank,
    "read_script": _tool_read_script,
    "check_repetition": _tool_check_repetition,
    "get_memory": _tool_get_memory,
    "remember_fact": _tool_remember_fact,
    "get_lessons": _tool_get_lessons,
    "record_lesson": _tool_record_lesson,
    "read_logs": _tool_read_logs,
    "generate_image": _tool_generate_image,
    "send_box": _tool_send_box,
    "send_narration_box": _tool_send_narration_box,
    "save_prompt": _tool_save_prompt,
    "list_prompts": _tool_list_prompts,
    "read_prompt": _tool_read_prompt,
    "edit_prompt": _tool_edit_prompt,
    "revert_prompt": _tool_revert_prompt,
    "deliver_prompt": _tool_deliver_prompt,
    "run_prompt": _tool_run_prompt,
    "describe_image": _tool_describe_image,
    "transcribe_media": _tool_transcribe_media,
    "analyze_video": _tool_analyze_video,
    "generate_audio": _tool_generate_audio,
    "prepare_video_build": _tool_prepare_video_build,
    "build_short_video": _tool_build_short_video,
}
_READONLY_HANDLERS.update(SKILLS_HANDLERS)

# Destructive requests: name -> (arabic summary builder, executor)
_DESTRUCTIVE = {
    "request_restart_component": (
        lambda a: f"إعادة تشغيل/إيقاف {a.get('component')} ({a.get('action', 'restart')})",
        _exec_restart_component),
    "request_run_terminal": (
        lambda a: f"تنفيذ أمر التيرمينال: {str(a.get('command') or '')[:120]}",
        _exec_run_terminal),
    "request_apply_model": (
        lambda a: f"تبديل الموديل الأساسي إلى {a.get('primary')}",
        _exec_apply_model),
    "request_restart_desktop": (
        lambda a: "إعادة تشغيل سطح المكتب",
        _exec_restart_desktop),
}


# -------------------------------------------------------------- messages ---
def load_messages() -> list:
    try:
        data = json.loads(MESSAGES_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_messages(messages: list) -> None:
    with _lock:
        tmp = MESSAGES_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, MESSAGES_FILE)


def load_messages_or() -> list:
    try:
        data = json.loads(MESSAGES_OR_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_messages_or(messages: list) -> None:
    with _lock:
        tmp = MESSAGES_OR_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, MESSAGES_OR_FILE)


def add_message_or(role: str, kind: str, text: str = "", model: str | None = None) -> dict:
    messages = load_messages_or()
    msg = {
        "id": hashlib.sha256(f"{time.time()}-{secrets.token_hex(8)}".encode()).hexdigest()[:16],
        "ts": now_utc().isoformat().replace("+00:00", "Z"),
        "role": role,
        "kind": kind,
        "text": text,
    }
    if model:
        msg["model"] = model
    messages.append(msg)
    save_messages_or(messages)
    return msg


def _msg_key(m: dict) -> str:
    """Same key the app uses for a message (ui.html msgKey): the stored
    id, or ts|role|text-length for messages without one."""
    if m.get("id"):
        return str(m["id"])
    return f"{m.get('ts', '')}|{m.get('role', '')}|{len(m.get('text') or '')}"


def add_message(role: str, kind: str, text: str = "", file_meta: dict | None = None,
                model: str | None = None, reply_to: str | None = None,
                agent: str | None = None) -> dict:
    messages = load_messages()
    msg = {
        "id": hashlib.sha256(f"{time.time()}-{secrets.token_hex(8)}".encode()).hexdigest()[:16],
        "ts": now_utc().isoformat().replace("+00:00", "Z"),
        "role": role,
        "kind": kind,
        "text": text,
    }
    if file_meta:
        msg["file"] = file_meta
    if model:
        msg["model"] = model
    if agent:
        msg["agent"] = agent
        msg["agent_name"] = _agent_name(agent)
    if reply_to:
        msg["reply_to"] = reply_to
    messages.append(msg)
    save_messages(messages[-500:])
    return msg


# ------------------------------------------------------- uploads (stream) --
def parse_multipart_stream(rfile, content_length: int, boundary: bytes, dest_dir: Path):
    """Streaming multipart/form-data parser.

    Reads the request body in chunks and streams the `file` part straight to
    disk (never loads a whole file into memory). Returns
    (fields: dict, file_meta: dict | None). Raises ValueError on bad input.
    Only the first `file` part is kept; other parts become text fields.
    """
    if content_length > MAX_UPLOAD_BYTES + 1024 * 1024:
        raise ValueError("file too large")
    delim = b"--" + boundary
    end_delim = delim + b"--"
    buf = bytearray()
    fields: dict = {}
    file_meta = None
    file_handle = None
    file_name = ""
    file_mime = "application/octet-stream"
    bytes_written = 0

    def read_more(n: int = 65536) -> bytes:
        chunk = rfile.read(min(n, content_length - read_more.done))
        read_more.done += len(chunk)
        return chunk

    read_more.done = 0
    # Read the opening delimiter line.
    while b"\r\n" not in bytes(buf) and len(buf) < 4096:
        chunk = read_more()
        if not chunk:
            break
        buf.extend(chunk)
    line_end = bytes(buf).find(b"\r\n")
    if line_end < 0:
        raise ValueError("bad multipart start")
    first = bytes(buf[:line_end])
    del buf[: line_end + 2]
    if first != delim:
        raise ValueError("missing multipart boundary")

    while True:
        # --- part headers (until blank line) ---
        while b"\r\n\r\n" not in bytes(buf):
            chunk = read_more()
            if not chunk:
                raise ValueError("truncated part headers")
            buf.extend(chunk)
        head_end = bytes(buf).find(b"\r\n\r\n")
        raw_headers = bytes(buf[:head_end]).decode("utf-8", "replace")
        del buf[: head_end + 4]
        disp = ""
        part_type = "application/octet-stream"
        for line in raw_headers.split("\r\n"):
            low = line.lower()
            if low.startswith("content-disposition:"):
                disp = line
            elif low.startswith("content-type:"):
                part_type = line.split(":", 1)[1].strip() or part_type
        name_m = re.search(r'name="([^"]*)"', disp)
        file_m = re.search(r'filename="([^"]*)"', disp)
        field_name = name_m.group(1) if name_m else ""
        is_file = bool(file_m)
        if is_file:
            file_name = safe_name(unquote(file_m.group(1)))
            file_mime = part_type
            file_id = secrets.token_hex(8)
            bytes_written = 0
            dest = dest_dir / f"{file_id}_{file_name}"
            file_handle = open(dest, "wb")
            file_meta = {
                "id": file_id,
                "name": file_name,
                "mime": file_mime,
                "size": 0,
                "path": str(dest),
            }
        # --- part body: stream until CRLF + delimiter ---
        needle = b"\r\n" + delim
        done_part = False
        field_bytes = bytearray()
        while not done_part:
            idx = bytes(buf).find(needle)
            if idx >= 0:
                chunk_data = bytes(buf[:idx])
                if is_file and file_handle is not None:
                    file_handle.write(chunk_data)
                    bytes_written += len(chunk_data)
                else:
                    field_bytes.extend(chunk_data)
                del buf[: idx + len(needle)]
                # delimiter is followed by "--" (end) or "\r\n" (next part)
                while len(buf) < 4:
                    more = read_more()
                    if not more:
                        break
                    buf.extend(more)
                if bytes(buf[:2]) == b"--":
                    del buf[:2]
                    done_part = True
                    if is_file and file_handle is not None:
                        file_handle.close()
                        file_handle = None
                        file_meta["size"] = bytes_written
                    if not is_file:
                        fields[field_name] = field_bytes.decode("utf-8", "replace")
                    return fields, file_meta
                if bytes(buf[:2]) == b"\r\n":
                    del buf[:2]
                else:
                    raise ValueError("bad multipart delimiter")
                done_part = True
            else:
                # Keep a tail that could hold the start of the needle.
                keep = len(needle) - 1
                if len(buf) > keep:
                    chunk_data = bytes(buf[:-keep])
                    if is_file and file_handle is not None:
                        file_handle.write(chunk_data)
                        bytes_written += len(chunk_data)
                    else:
                        field_bytes.extend(chunk_data)
                    del buf[: len(buf) - keep]
                chunk = read_more()
                if not chunk:
                    raise ValueError("truncated part body")
                buf.extend(chunk)
        if not is_file:
            fields[field_name] = field_bytes.decode("utf-8", "replace")
        if file_handle is not None:
            file_handle.close()
            file_handle = None
            if file_meta is not None:
                file_meta["size"] = bytes_written
        # Loop back for the next part. The only clean exit is the closing
        # delimiter, handled inside the body loop above; reaching here with
        # no bytes left means malformed input, and the header reader raises.


def find_file(file_id: str):
    """Locate a stored upload by id from the messages store, else by scan."""
    for msg in load_messages():
        meta = msg.get("file") or {}
        if meta.get("id") == file_id:
            return meta
    for path in UPLOADS.iterdir():
        if path.name.startswith(file_id + "_"):
            return {
                "id": file_id,
                "name": path.name[len(file_id) + 1:],
                "mime": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
                "size": path.stat().st_size,
                "path": str(path),
            }
    return None


def _apply_chain_plan(primary: str, fallbacks: list) -> dict:
    """Write the full auto-switch chain plan into the gateway config
    (primary + fallbacks, paid allowed) — the same nodes do_apply() writes,
    same atomic replace. Used ONLY by the auto-switch button (chain=true);
    manual selection goes through do_apply. Validates every id against the
    live catalog first; the primary may be paid when the user chose it."""
    try:
        catalog = get_models_catalog()
        ids = {str(m.get("id")) for m in catalog.get("models", [])
               if isinstance(m.get("id"), str)}
    except Exception:
        return {"ok": False, "error": "catalog-unavailable"}
    if primary not in ids:
        return {"ok": False, "error": "primary-unknown"}
    clean = []
    for fb in fallbacks:
        fb = str(fb)
        if fb != primary and fb in ids and fb not in clean:
            clean.append(fb)
        if len(clean) >= 512:  # full catalog (~472) — never truncate a restore
            break
    cfg_path = HOME / ".openclaw-hermes" / "openclaw.json"  # dead code (apply is a no-op) -- Hermes only
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "error": "config-unreadable"}
    model_obj = {"primary": "openrouter/" + primary,
                 "fallbacks": ["openrouter/" + f for f in clean]}
    try:
        agents = cfg.setdefault("agents", {})
        agents.setdefault("defaults", {})["model"] = model_obj
        agents.setdefault("entries", {}).setdefault("main", {})["model"] = model_obj
        tmp_path = cfg_path.with_suffix(".json.page-tmp")
        tmp_path.write_text(json.dumps(cfg, indent=2, ensure_ascii=False),
                            encoding="utf-8")
        os.replace(tmp_path, cfg_path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"config-write-failed: {exc}"}
    return {"ok": True, "primary": primary, "fallbacks": clean}


# ------------------------------------------------------------- qr/server ---
def qr_state() -> dict:
    running = False
    rc, out, _ = run(["pgrep", "-f", "whatsapp_qr.mjs"], timeout=5)
    running = rc == 0 and bool(out.strip())
    # linked = creds exist AND the QR log's last connection outcome is LINKED.
    # creds.json alone is NOT proof of a live session: it survives failed
    # attempts and dead sessions (515/401), so the app used to show "مربوط"
    # with no live session — and renderQr() then hid the QR image entirely.
    # The log is the authority: the script writes "LINKED self=..." on a
    # successful open and "LOGGED_OUT"/"CONNECTION_CLOSED_RETRYING" on a close.
    creds = (HOME / ".openclaw-hermes" / "credentials" / "whatsapp" / "default" / "creds.json").exists()
    linked = False
    if creds:
        try:
            tail = QR_LOG.read_text(encoding="utf-8", errors="ignore").splitlines()[-200:]
        except Exception:
            tail = []
        last = None
        for line in tail:
            if line.startswith("LINKED"):
                last = "linked"
            elif "LOGGED_OUT" in line or "CONNECTION_CLOSED_RETRYING" in line:
                last = "closed"
        linked = last == "linked"
    png_mtime = None
    try:
        png_mtime = int(QR_PNG.stat().st_mtime)
    except Exception:
        png_mtime = None
    return {
        "running": running,
        "linked": linked,
        "pngMtime": png_mtime,
        "qrAgeSec": int(time.time() - png_mtime) if png_mtime else None,
    }


def log_server_command(cmd: str, outcome: str) -> None:
    """One line per POST /api/server: timestamp, command word, outcome.

    Command word only (first whitespace-separated token, capped) — never the
    full body, never tokens/secrets. Written to stdout so it lands in
    bridge.log next to the stdlib request lines.
    (2026-12-02, gateway-outage root-cause fix #4: settles any future
    "who stopped the server" question.)"""
    words = (cmd or "").split()
    safe = words[0][:40] if words else "(empty)"
    try:
        sys.stdout.write(
            f"{now_utc().strftime('%d/%b/%Y %H:%M:%S UTC')} /api/server command={safe} {outcome}\n"
        )
        sys.stdout.flush()
    except Exception:
        pass


def write_command(word: str) -> dict:
    """Write one word to the command file and run the executor directly."""
    try:
        existing = CMD_FILE.read_text(encoding="utf-8").strip() if CMD_FILE.exists() else ""
    except Exception:
        existing = ""
    if existing:
        return {"ok": False, "error": "command-pending", "detail": f"'{existing}' not processed yet"}
    try:
        CMD_FILE.write_text(word + "\n", encoding="utf-8")
    except Exception as exc:
        return {"ok": False, "error": "write-failed", "detail": str(exc)}
    run(["bash", str(BIN / "server_control_executor.sh")], timeout=60)
    try:
        result = RESULT_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        result = ""
    return {"ok": True, "result": result}


def mem_info() -> dict:
    """RAM from /proc/meminfo (bytes). No subprocess needed."""
    try:
        total = available = None
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if line.startswith("MemTotal:"):
                total = int(parts[1]) * 1024
            elif line.startswith("MemAvailable:"):
                available = int(parts[1]) * 1024
        return {"total": total, "available": available}
    except Exception:
        return {"total": None, "available": None}


def server_status() -> dict:
    gw_code, _ = http_get(GATEWAY + "/", timeout=5)
    px_code, _ = http_get(PROXY + "/health", timeout=5)
    stopped = STOP_FLAG.exists()
    try:
        result = RESULT_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        result = ""
    try:
        disk = shutil.disk_usage(DATA)
        disk_info = {"total": disk.total, "free": disk.free}
    except Exception:
        disk_info = {"total": None, "free": None}
    try:
        load = list(os.getloadavg())
    except Exception:
        load = []
    procs = []
    for pattern, label in [
        ("--profile hermes", "البوابة"),
        ("hermes_proxy.py", "الوسيط"),
        ("hermes/bridge/bridge.py", "الجسر"),
        # NOTE: no leading "-R" — pgrep would read it as an option flag.
        ("nginx", "الخادم"),
        ("whatsapp_qr.mjs", "كود QR"),
    ]:
        rc, out, _ = run(["pgrep", "-f", pattern], timeout=5)
        if rc == 0 and out.strip():
            pid = out.strip().split()[0]
            entry = {"label": label, "pid": pid, "uptime": None, "cpu": None, "mem": None, "cmd": ""}
            rc2, ps_out, _ = run(
                ["ps", "-o", "pid=,etime=,pcpu=,pmem=,comm=", "-p", pid], timeout=5
            )
            if rc2 == 0 and ps_out.strip():
                parts = ps_out.strip().split()
                if len(parts) >= 5:
                    entry["uptime"] = parts[1]
                    try:
                        entry["cpu"] = float(parts[2])
                    except Exception:
                        pass
                    try:
                        entry["mem"] = float(parts[3])
                    except Exception:
                        pass
                    entry["cmd"] = " ".join(parts[4:])
            procs.append(entry)
    return {
        "gatewayUp": gw_code == 200,
        "proxyUp": px_code == 200,
        "stopped": stopped,
        "lastResult": result,
        "disk": disk_info,
        "memory": mem_info(),
        "load": load,
        "cpus": os.cpu_count(),
        "processes": procs,
        "qr": qr_state(),
    }


# Last server health check (gateway / proxy / bridge / tunnel), recorded so
# the Control screen can show it and the user can drive it. The app's
# launch-time check probes /healthz; this is the server-side counterpart the
# user controls from the Control screen ("check now" + start/stop/restart).
HEALTH_STATE: dict = {"at": None, "ok": None, "gateway": None, "proxy": None,
                      "bridge": None, "tunnel": None, "url": None, "full": False}
TUNNEL_URL_FILE = BASE.parent / "pointer" / "tunnel.json"  # {"url": "https://...:8444"}


def _proc_alive(pattern: str) -> bool:
    rc, out, _ = run(["pgrep", "-f", pattern], timeout=5)
    return rc == 0 and bool(out.strip())


def run_health_check(full: bool = False) -> dict:
    """Probe all four server parts. `full` also fetches the DIRECT public
    URL's /healthz (proves the public path end-to-end); the light check only
    verifies nginx (the direct :8444 server) is alive. No tunnel anywhere."""
    gw_code, _ = http_get(GATEWAY + "/", timeout=5)
    px_code, _ = http_get(PROXY + "/health", timeout=5)
    gateway = gw_code == 200
    proxy = px_code == 200
    bridge = _proc_alive("bridge/bridge.py")
    try:
        _raw = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
        public_url = json.loads(_raw).get("url", "") if _raw.startswith("{") else _raw
    except Exception:
        public_url = ""
    tunnel_proc = _proc_alive("nginx")
    tunnel = tunnel_proc
    if full and public_url:
        code, _ = http_get(public_url.rstrip("/") + "/healthz", timeout=10)
        tunnel = tunnel_proc and code == 200
    ok = bool(gateway and proxy and bridge and tunnel)
    state = {"at": time.time(), "ok": ok, "gateway": gateway, "proxy": proxy,
             "bridge": bridge, "tunnel": tunnel,
             "url": public_url or None, "full": full}
    HEALTH_STATE.update(state)
    return dict(state)


def channels_status() -> dict:
    """`openclaw channels status --probe --json`, cached 60 s (it is slow)."""
    if _channels_cache["data"] is not None and time.time() - _channels_cache["at"] < 60:
        return _channels_cache["data"]
    data = {"raw": "", "telegram": None, "discord": None, "whatsapp": None}
    # The `openclaw` name is not on PATH for this process; invoke the CLI
    # by absolute path, the way watchdog.sh does.
    rc, out, _ = run(
        _openclaw_cli("channels", "status", "--probe", "--json"), timeout=25
    )
    if rc == 0 and out.strip():
        try:
            parsed = json.loads(out)
            data["raw"] = out[:4000]
            chans = parsed.get("channels") or parsed if isinstance(parsed, dict) else {}
            for name in ("telegram", "discord", "whatsapp"):
                if isinstance(chans, dict) and name in chans:
                    data[name] = chans[name]
        except Exception:
            data["raw"] = out[:4000]
    # Normalize `connected`: the probe JSON carries no `connected` field
    # for telegram (its liveness is configured + running + probe.ok), so
    # any consumer testing `connected` reads a false negative while the
    # bot is actually polling (verified 2026-11-30: probe says connected,
    # the app card said "غير متصل"). Derive it here from the fields the
    # probe actually emits; keep a boolean the probe already provides
    # (whatsapp carries connected:false while unlinked).
    for name in ("telegram", "discord", "whatsapp"):
        ch = data.get(name)
        if isinstance(ch, dict) and not isinstance(ch.get("connected"), bool):
            probe = ch.get("probe") or {}
            ch["connected"] = bool(
                ch.get("configured")
                and ch.get("running")
                and isinstance(probe, dict)
                and probe.get("ok") is True
            )
    with _lock:
        _channels_cache["at"] = time.time()
        _channels_cache["data"] = data
    return data


def relay_counts() -> dict:
    try:
        state = json.loads(RELAY_STATE.read_text(encoding="utf-8"))
        return {
            "processed": len(state.get("processed_user_messages") or []),
            "sent": len(state.get("sent_by_relay") or []),
            "greetingSent": bool(state.get("greeting_sent")),
        }
    except Exception:
        return {"processed": 0, "sent": 0, "greetingSent": False}


def log_tails() -> dict:
    out = {}
    for label, path in [
        ("gateway", GATEWAY_LOG),
        ("proxy", PROXY_LOG),
        ("watchdog", WATCHDOG_LOG),
        ("control", CONTROL_LOG),
    ]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-50:]
            out[label] = [redact(line) for line in lines]
        except Exception:
            out[label] = []
    return out


# ---------------------------------------------------------- VM screen ----
def _vm_uptime_seconds() -> int | None:
    try:
        return int(float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0]))
    except Exception:
        return None


def _vm_process(pattern: str, label: str) -> dict:
    """One supervised process: name + pid + uptime seconds + running/stopped."""
    rc, out, _ = run(["pgrep", "-f", pattern], timeout=5)
    if rc == 0 and out.strip():
        pid = out.strip().split()[0]
        up = None
        rc2, ps_out, _ = run(["ps", "-o", "etimes=", "-p", pid], timeout=5)
        if rc2 == 0 and ps_out.strip():
            try:
                up = int(ps_out.strip().split()[0])
            except Exception:
                pass
        try:
            pid_int = int(pid)
        except Exception:
            pid_int = None
        return {"name": label, "pid": pid_int, "uptime_seconds": up, "status": "running"}
    return {"name": label, "pid": None, "uptime_seconds": None, "status": "stopped"}


def _vm_pointer() -> dict:
    """The live GitHub pointer (what the app resolves on launch), with a
    local fallback. No token is ever sent — the file is public."""
    try:
        code, body = http_get(POINTER_URL + "?t=" + str(int(time.time() * 1000)), timeout=6)
        if code == 200:
            data = json.loads(body.decode("utf-8"))
            if data.get("url"):
                return {"url": data["url"], "updated_utc": data.get("updated_utc")}
    except Exception:
        pass
    try:
        data = json.loads(LOCAL_POINTER.read_text(encoding="utf-8"))
        if data.get("url"):
            return {"url": data["url"], "updated_utc": data.get("updated_utc")}
    except Exception:
        pass
    try:
        url = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
        if url:
            return {"url": url, "updated_utc": None}
    except Exception:
        pass
    return {"url": None, "updated_utc": None}


_LOG_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}|\d{2}/[A-Za-z]{3}/\d{4} \d{2}:\d{2}:\d{2})"
)


def _vm_recent_logs() -> list:
    """Last 5 lines from each of gateway/proxy/bridge/tunnel logs (~20),
    secrets masked the same way as terminal output."""
    secrets = _terminal_secret_values()
    out = []
    for source, path in [
        ("gateway", GATEWAY_LOG),
        ("proxy", PROXY_LOG),
        ("bridge", BRIDGE_LOG),
        ("tunnel", TUNNEL_LOG),
    ]:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-5:]
        except Exception:
            lines = []
        for line in lines:
            m = _LOG_TIME_RE.match(line)
            stamp = m.group(1) if m else ""
            text = line
            for v in secrets:
                if v:
                    text = text.replace(v, "[مخفي]")
            text = redact(text)
            out.append({"source": source, "time": stamp, "line": text[:500]})
    return out


def vm_state() -> dict:
    """One JSON with everything the VM screen shows. Never logs the
    response; log lines are redacted before they leave the bridge."""
    try:
        load = list(os.getloadavg())
    except Exception:
        load = []
    mem = mem_info()
    try:
        disk = shutil.disk_usage(DATA)
    except Exception:
        disk = None
    processes = [
        _vm_process("openclaw-gateway", "البوابة"),
        _vm_process("openrouter_proxy.py", "الوسيط"),
        _vm_process("bridge/bridge.py", "الجسر"),
        _vm_process("tunnel_supervisor.sh", "النفق"),
    ]
    # Optional supervisors appear only while they are actually running.
    for pattern, label in [
        ("cloudflared_supervisor.sh", "كلاودفلير"),
        ("zrok_supervisor.sh", "زروك"),
        ("desktop_supervisor.sh", "سطح المكتب"),
    ]:
        entry = _vm_process(pattern, label)
        if entry["status"] == "running":
            processes.append(entry)
    # OpenRouter quota from the cache only — a cold fetch runs a slow
    # subprocess, and the VM screen must stay fast (the usage section
    # refreshes the same cache via /api/usage).
    if _state_cache["data"] is not None and time.time() - _state_cache["at"] < 60:
        key = (_state_cache["data"].get("key") or {})
    else:
        key = {}
    return {
        "cpu_load_1m": load[0] if len(load) > 0 else None,
        "cpu_load_5m": load[1] if len(load) > 1 else None,
        "cpu_load_15m": load[2] if len(load) > 2 else None,
        "mem_total_mb": (mem["total"] // 1048576) if mem.get("total") else None,
        "mem_used_mb": ((mem["total"] - mem["available"]) // 1048576)
        if mem.get("total") is not None and mem.get("available") is not None else None,
        "disk_total_mb": (disk.total // 1048576) if disk else None,
        "disk_free_mb": (disk.free // 1048576) if disk else None,
        "uptime_seconds": _vm_uptime_seconds(),
        "processes": processes,
        "pointer": _vm_pointer(),
        "openrouter": {
            "requests_used": key.get("freeDailyUsed"),
            "requests_limit": key.get("freeDailyLimit"),
            "reset_at": next_quota_reset(),
        },
        "recent_logs": _vm_recent_logs(),
    }


def bot_image(prompt: str):
    """Generate an image via Pollinations (free, no account) and save it as a
    bot file message. Returns (ok, message-or-error)."""
    url = "https://image.pollinations.ai/prompt/" + quote(prompt) + "?width=1024&height=1024&nologo=true&model=flux"
    req = urllib.request.Request(url, headers={"User-Agent": "muse_Hermes-Bridge/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            if resp.status != 200:
                return False, f"image service HTTP {resp.status}"
            ctype = resp.headers.get("Content-Type", "image/png")
            ext = ".png"
            if "jpeg" in ctype:
                ext = ".jpg"
            elif "webp" in ctype:
                ext = ".webp"
            file_id = secrets.token_hex(8)
            name = safe_name(prompt[:40] or "image") + ext
            dest = UPLOADS / f"{file_id}_{name}"
            total = 0
            with open(dest, "wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    fh.write(chunk)
                    total += len(chunk)
                    if total > 50 * 1024 * 1024:
                        raise ValueError("image too large")
    except urllib.error.HTTPError as exc:
        if exc.code == 402:
            return False, "image daily cap reached — try again tomorrow"
        return False, f"image service HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - network surface is wide
        return False, f"{type(exc).__name__}: {exc}"
    meta = {
        "id": file_id,
        "name": name,
        "mime": mimetypes.guess_type(name)[0] or "image/png",
        "size": total,
    }
    msg = add_message("assistant", "file", text=prompt, file_meta={**meta, "url": f"/api/file/{file_id}"})
    return True, msg


# ------------------------------------------------------------ http layer ---
def json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MuseClawBridge/1.0"

    # -- logging: method + path only, never query/headers/bodies ----------
    # NOTE: BaseHTTPRequestHandler passes the full request line as args[0]
    # ("GET /path?query HTTP/1.1"), so the query MUST be stripped here —
    # the desktop WS ticket travels in the URL path and must never land
    # in any log. send_error() logs as "code NNN, message ..." instead —
    # pass those lines through unchanged.
    def log_message(self, fmt, *args):  # noqa: A003 - stdlib name
        try:
            line = str(args[0])
            if line.startswith("code "):
                pass  # send_error line — keep as-is
            else:
                parts = line.split()
                if len(parts) >= 2:
                    p = urlparse(parts[1]).path
                    # Scrub the one-time WS ticket segment if present.
                    if p.startswith("/desktop/ws/"):
                        p = "/desktop/ws/[ticket]"
                    line = f"{parts[0]} {p}"
                else:
                    line = parts[0] if parts else line
        except Exception:
            line = str(args[0]) if args else ""
        sys.stdout.write(f"{self.log_date_time_string()} {self.address_string()} {line}\n")
        sys.stdout.flush()

    def _path(self) -> str:
        return urlparse(self.path).path

    def _send_json(self, obj, status: int = 200):
        body = json_bytes(obj)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, status: int = 200, ctype: str = "text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _unauthorized(self):
        self._send_json({"ok": False, "error": "unauthorized"}, status=401)

    def _read_json(self, max_bytes: int = 1_000_000):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > max_bytes:
            return None
        raw = self.rfile.read(length)
        self._body_consumed = True
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return None

    def _drain_body(self):
        """Discard an unread request body (up to a cap) so the NEXT request
        on this HTTP/1.1 keep-alive connection is not poisoned by leftover
        bytes. ROOT CAUSE of the '{}POST' 501s: routes that never read the
        body (401s, /api/desktop/ticket) left e.g. '{}' in the socket, and
        Cloudflare's pooled origin connection delivered the next request
        as '{}POST /path ...' — a 501 for the user. Called at the end of
        every request that did not consume its body; skipped when the
        connection was hijacked (desktop WebSocket)."""
        if self._body_consumed or self.close_connection:
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            length = 0
        if length <= 0:
            return
        if length > 2 * 1024 * 1024:
            # Absurd body: do not block draining it — drop the connection.
            self.close_connection = True
            return
        try:
            remaining = length
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
        except Exception:
            pass
        self._body_consumed = True

    # -- routing -----------------------------------------------------------
    def do_GET(self):
        self._body_consumed = False
        try:
            self._route_get()
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - keep the server alive
            try:
                self._send_json({"ok": False, "error": "internal", "detail": str(exc)}, status=500)
            except Exception:
                pass
        finally:
            self._drain_body()

    def do_POST(self):
        self._body_consumed = False
        try:
            self._route_post()
        except BrokenPipeError:
            pass
        except Exception as exc:  # noqa: BLE001 - keep the server alive
            try:
                self._send_json({"ok": False, "error": "internal", "detail": str(exc)}, status=500)
            except Exception:
                pass
        finally:
            self._drain_body()

    def _route_get(self):
        path = self._path()
        if path == "/":
            self._serve_ui()
            return
        if path == "/healthz":
            self._send_json({"ok": True})
            return
        if path.startswith("/desktop/ws/") or path == "/desktop/ws":
            # WebSocket to the desktop: one-time ticket auth, not the header
            # (a WebSocket handshake carries no Authorization header from
            # the WebView). The ticket is consumed here and never logged.
            self._proxy_desktop_ws()
            return
        if not token_ok(self.headers):
            self._unauthorized()
            return
        if path == "/api/status":
            status = server_status()
            status["channels"] = channels_status()
            status["relay"] = relay_counts()
            self._send_json({"ok": True, **status})
        elif path == "/api/usage":
            state = openrouter_state()
            key = state.get("key") or {}
            self._send_json(
                {
                    "ok": True,
                    "key": key,
                    "models": state.get("models", []),
                    "currentPrimary": state.get("currentPrimary"),
                    "currentFallbacks": state.get("currentFallbacks"),
                    "usageCounts": model_usage_counts(),
                    "resetAt": next_quota_reset(),
                }
            )
        elif path == "/api/models/list":
            # Direct live link: every call fetches the catalog fresh from
            # OpenRouter; the disk cache is only the unreachable-fallback.
            catalog = get_models_catalog()
            self._send_json(
                {
                    "ok": True,
                    "models": catalog.get("models", []),
                    "count": catalog.get("count", 0),
                    "updatedAt": catalog.get("updated_at"),
                    "updatedUtc": catalog.get("updated_utc"),
                    "source": catalog.get("source", "none"),
                    "stale": bool(catalog.get("stale")),
                }
            )
        elif path == "/api/key/account":
            self._send_json({"ok": True, **get_key_account()})
        elif path == "/api/agent/job":
            job_id = (parse_qs(urlparse(self.path).query).get("id") or [""])[0]
            with _AGENT_JOBS_LOCK:
                job = _AGENT_JOBS.get(job_id)
            if not job:
                # Restart-proof: a job created before a bridge restart
                # lives on disk; restore it so the poll sees its state.
                job = _load_job_file(job_id)
                if job:
                    with _AGENT_JOBS_LOCK:
                        _AGENT_JOBS[job_id] = job
            if not job:
                self._send_json({"ok": False, "error": "job-not-found"}, status=404)
            else:
                self._send_json({"ok": True, "job": _job_view(job)})
        elif path == "/api/messages":
            self._send_json({"ok": True, "messages": load_messages()})
        elif path == "/api/messages-openrouter":
            self._send_json({"ok": True, "messages": load_messages_or()})
        elif path == "/api/local-models":
            cur = get_current_local_model()
            self._send_json({"ok": True, "models": LOCAL_MODELS, "current": cur["id"]})
        elif path == "/api/agents":
            # Fleet roster for the app's @-mention picker: orchestrator + specialists
            # only. Fleet workspaces are ~/.openclaw/workspace-<id>; infra
            # agents live under ~/.openclaw/workspaces/ (or main's workspace),
            # so the workspace prefix is the filter. Router first, then by id.
            agents = []
            try:
                cfg = json.loads((HOME / ".openclaw-hermes" / "openclaw.json").read_text(encoding="utf-8"))
                for _aid, _ent in ((cfg.get("agents") or {}).get("entries") or {}).items():
                    if not isinstance(_ent, dict) or not _ent.get("name"):
                        continue
                    if "/.openclaw-hermes/workspace-" not in str(_ent.get("workspace") or ""):
                        continue
                    agents.append({"id": _aid, "name": _ent["name"]})
            except Exception:
                agents = []
            agents.sort(key=lambda a: (a["id"] != "orchestrator", a["id"]))
            self._send_json({"ok": True, "agents": agents})
        elif path == "/api/qr/status":
            self._send_json({"ok": True, **qr_state()})
        elif path == "/api/qr/image":
            self._serve_qr_image()
        elif path == "/api/server/result":
            try:
                result = RESULT_FILE.read_text(encoding="utf-8").strip()
            except Exception:
                result = ""
            self._send_json({"ok": True, "result": result})
        elif path == "/api/health":
            last = HEALTH_STATE.get("at")
            if last is None or (time.time() - last) > 60:
                state = run_health_check(full=False)
            else:
                state = dict(HEALTH_STATE)
            self._send_json({"ok": True, **state})
        elif path == "/api/logs":
            self._send_json({"ok": True, "logs": log_tails()})
        elif path == "/api/settings/openrouter-key":
            names = store_names()
            self._send_json(
                {
                    "ok": True,
                    "saved": None if names is None else (OR_KEY_STORE_NAME in names),
                    "active": get_app_key() is not None,
                }
            )
        elif path == "/api/key/status":
            self._send_json({"ok": True, **key_status()})
        elif path == "/api/vm":
            self._send_json({"ok": True, **vm_state()})
        elif path == "/api/desktop/status":
            self._send_json(desktop_status())
        elif path.startswith("/desktop/"):
            self._serve_desktop()
        elif path.startswith("/api/file/"):
            file_id = unquote(path[len("/api/file/"):]).split("/")[0]
            self._serve_file(file_id)
        else:
            self._send_json({"ok": False, "error": "not-found"}, status=404)

    def _route_post(self):
        path = self._path()
        if not token_ok(self.headers):
            self._unauthorized()
            return
        if path == "/api/chat":
            payload = self._read_json()
            if not payload or not str(payload.get("text", "")).strip():
                self._send_json({"ok": False, "error": "empty-text"}, status=400)
                return
            text = str(payload["text"]).strip()
            # Quote-reply (2026-12-02): the quoted message's text rides
            # along so the agent answers in the quoted context. Stored on
            # the user message (displayed as a quote block); never deletes
            # or alters any stored message or memory.
            reply_to = str(payload.get("reply_to") or "").strip()[:500] or None
            # dry_run (gate isolation, 2026-12-01): verify the endpoint
            # end to end (auth, quota honesty, response shape) WITHOUT
            # writing anything to the live chat — gate traffic must never
            # appear in Mohamed's history again.
            dry_run = bool(payload.get("dry_run"))
            # Idempotency (2026-12-03): identical (text, reply_to) shares
            # one turn — a retry joins the in-flight turn or reuses the
            # reply cached within the last 120 s, so it never stores a
            # second user message and never runs a second turn.
            key = _chat_dedup_key(text, reply_to)
            result = None
            msg = None
            user_stored = False
            for _attempt in range(3):
                with _chat_dedup_lock:
                    _chat_dedup_prune(time.time())
                    recent = _chat_recent.get(key)
                    if recent and recent["result"]["status"] == "ok":
                        result = recent["result"]
                        if dry_run:
                            msg = _chat_dry_run_message(result)
                        elif recent.get("stored"):
                            msg = recent["message"]
                        else:
                            msg = None  # reuse the text; store messages fresh below
                        break
                    entry = _chat_inflight.get(key)
                    if entry is None:
                        entry = {"event": threading.Event()}
                        _chat_inflight[key] = entry
                        owner = True
                    else:
                        owner = False
                if result is not None:
                    break
                if not owner:
                    entry["event"].wait(timeout=GATEWAY_TEAM_TIMEOUT + 30)
                    continue
                # Owner: run the one turn for this message.
                if not dry_run:
                    add_message("user", "text", text=text, reply_to=reply_to)
                    user_stored = True
                result = do_chat(text, reply_to=reply_to)
                if result["status"] == "ok":
                    if dry_run:
                        msg = _chat_dry_run_message(result)
                    else:
                        msg = add_message("assistant", "text", text=result["reply"], model=result["model"],
                                          agent=result.get("agent"))
                with _chat_dedup_lock:
                    if result["status"] == "ok":
                        _chat_recent[key] = {"at": time.time(), "result": result,
                                             "message": msg, "stored": not dry_run}
                    _chat_inflight.pop(key, None)
                    entry["event"].set()
                break
            if result is None:
                # Safety net: every join timed out without a result.
                if not dry_run:
                    add_message("user", "text", text=text, reply_to=reply_to)
                    user_stored = True
                result = do_chat(text, reply_to=reply_to)
                if result["status"] == "ok":
                    if dry_run:
                        msg = _chat_dry_run_message(result)
                    else:
                        msg = add_message("assistant", "text", text=result["reply"], model=result["model"],
                                          agent=result.get("agent"))
                    with _chat_dedup_lock:
                        _chat_recent[key] = {"at": time.time(), "result": result,
                                             "message": msg, "stored": not dry_run}
            if result["status"] == "ok":
                if not dry_run and msg is None:
                    # Reused a dry-run turn's text: persist both messages now.
                    if not user_stored:
                        add_message("user", "text", text=text, reply_to=reply_to)
                    msg = add_message("assistant", "text", text=result["reply"], model=result["model"],
                                      agent=result.get("agent"))
                self._send_json({"ok": True, "message": msg, "model": result["model"],
                                 "agent": result.get("agent"), "agent_name": result.get("agent_name")})
            else:
                if not dry_run:
                    add_message(
                        "assistant",
                        "text",
                        text="⚠️ " + (
                            "انتهت حصة النماذج المجانية اليوم — ترجع ٢:٠٠ الفجر."
                            if result["status"] == "quota_exceeded"
                            else "تعذّر الوصول للنموذج الآن — جرّب تاني بعد شوية."
                        ),
                    )
                self._send_json(
                    {
                        "ok": False,
                        "status": result["status"],
                        "resetAt": result.get("resetAt"),
                        "detail": redact(result.get("detail", "")),
                    }
                )
        elif path == "/api/chat-openrouter":
            payload = self._read_json()
            if not payload or not str(payload.get("text", "")).strip():
                self._send_json({"ok": False, "error": "empty-text"}, status=400)
                return
            text = str(payload["text"]).strip()
            model = str(payload.get("model") or "").strip() or None
            add_message_or("user", "text", text=text)
            result = do_chat_openrouter(text, model)
            if result["status"] == "ok":
                msg = add_message_or("assistant", "text", text=result["reply"], model=result["model"])
                self._send_json({"ok": True, "message": msg, "model": result["model"]})
            else:
                add_message_or("assistant", "text",
                               text="⚠️ " + ("انتهت حصة النماذج المجانية اليوم — ترجع ٢:٠٠ الفجر."
                                              if result["status"] == "quota_exceeded"
                                              else "تعذّر الوصول للنموذج الآن — جرّب تاني بعد شوية."))
                self._send_json({"ok": False, "status": result["status"],
                                 "resetAt": result.get("resetAt"),
                                 "detail": redact(result.get("detail", ""))})
        elif path == "/api/local-model":
            payload = self._read_json() or {}
            model_id = str(payload.get("model") or "").strip()
            result = set_local_model(model_id)
            self._send_json(result)
        elif path == "/api/messages/delete":
            # Delete ONE message from the app's chat history (2026-12-03):
            # the app's delete button used to hide the bubble on the
            # device only (localStorage), so a deleted message came back
            # on reopen. This removes it from messages.json on disk so
            # the delete persists across reloads. It touches only the
            # app's history — never the gateway session, MEMORY,
            # transcripts, or any database.
            payload = self._read_json() or {}
            msg_id = str(payload.get("id") or "").strip()
            msg_key = str(payload.get("key") or "").strip()
            if not msg_id and not msg_key:
                self._send_json({"ok": False, "error": "missing-id"}, status=400)
                return
            messages = load_messages()
            kept = []
            deleted = 0
            for m in messages:
                if msg_id and m.get("id") == msg_id:
                    deleted += 1
                    continue
                if msg_key and _msg_key(m) == msg_key:
                    deleted += 1
                    continue
                kept.append(m)
            if deleted:
                save_messages(kept)
            self._send_json({"ok": True, "deleted": deleted})
        elif path == "/api/messages-openrouter/clear":
            # Same as /api/messages/clear, but for the OpenRouter line's
            # separate history (messages_openrouter.json). Never touches
            # the local line's messages.json.
            payload = self._read_json() or {}
            before_ts = str(payload.get("before_ts") or "").strip() or None
            from_ts = str(payload.get("from_ts") or "").strip() or None
            to_ts = str(payload.get("to_ts") or "").strip() or None
            if not before_ts and not from_ts and not to_ts:
                self._send_json({"ok": False, "error": "missing-range"}, status=400)
                return
            messages = load_messages_or()
            kept = []
            deleted = 0
            for m in messages:
                ts = str(m.get("ts") or "")
                if before_ts and ts > before_ts:
                    kept.append(m)
                    continue
                if from_ts and ts < from_ts:
                    kept.append(m)
                    continue
                if to_ts and ts > to_ts:
                    kept.append(m)
                    continue
                deleted += 1
            if deleted:
                save_messages_or(kept)
            self._send_json({"ok": True, "deleted": deleted})
        elif path == "/api/messages-openrouter/delete":
            payload = self._read_json() or {}
            msg_id = str(payload.get("id") or "").strip()
            msg_key = str(payload.get("key") or "").strip()
            if not msg_id and not msg_key:
                self._send_json({"ok": False, "error": "missing-id"}, status=400)
                return
            messages = load_messages_or()
            kept = []
            deleted = 0
            for m in messages:
                if msg_id and m.get("id") == msg_id:
                    deleted += 1
                    continue
                if msg_key and _msg_key(m) == msg_key:
                    deleted += 1
                    continue
                kept.append(m)
            if deleted:
                save_messages_or(kept)
            self._send_json({"ok": True, "deleted": deleted})
        elif path == "/api/messages/clear":
            # Delete a RANGE of messages from the app's chat history
            # (2026-12-03): clear-chat sends {before_ts}; delete-
            # conversation sends {from_ts, to_ts}. A message is deleted
            # only if it satisfies every bound given. Same rule as the
            # single delete — app history only, never the gateway session.
            payload = self._read_json() or {}
            before_ts = str(payload.get("before_ts") or "").strip() or None
            from_ts = str(payload.get("from_ts") or "").strip() or None
            to_ts = str(payload.get("to_ts") or "").strip() or None
            if not before_ts and not from_ts and not to_ts:
                self._send_json({"ok": False, "error": "missing-range"}, status=400)
                return
            messages = load_messages()
            kept = []
            deleted = 0
            for m in messages:
                ts = str(m.get("ts") or "")
                if before_ts and ts > before_ts:
                    kept.append(m)
                    continue
                if from_ts and ts <= from_ts:
                    kept.append(m)
                    continue
                if to_ts and ts > to_ts:
                    kept.append(m)
                    continue
                deleted += 1
            if deleted:
                save_messages(kept)
            self._send_json({"ok": True, "deleted": deleted})
        elif path == "/api/agent":
            payload = self._read_json()
            if not payload or not str(payload.get("text", "")).strip():
                self._send_json({"ok": False, "error": "empty-text"}, status=400)
                return
            text = str(payload["text"]).strip()
            file_id = str(payload.get("file_id") or "") or None
            job_id = start_agent_job(text, file_id)
            self._send_json({"ok": True, "job_id": job_id})
        elif path == "/api/agent/voice":
            # Voice note in -> agent job out, with a voice-note reply.
            # Transcription is local whisper (free, no model calls); the
            # agent then answers the transcribed text, and the reply is
            # synthesised as a voice note after the text lands (async).
            payload = self._read_json()
            file_id = str((payload or {}).get("file_id", "")).strip()
            if not file_id:
                self._send_json({"ok": False, "error": "missing-file_id"}, status=400)
                return
            upath, meta = _upload_path(file_id)
            if not upath:
                self._send_json({"ok": False, "error": "file-not-found"}, status=404)
                return
            mime = str((meta or {}).get("mime", ""))
            if not mime.startswith("audio/"):
                self._send_json({"ok": False, "error": "not-audio"}, status=400)
                return
            text = _tool_transcribe_media({"file_id": file_id})
            if (not text or text.startswith("تعذر") or
                    text.startswith("الملف غير موجود") or
                    text.startswith("(لا يوجد كلام واضح")):
                self._send_json({"ok": False, "error": "transcribe-failed",
                                 "detail": text}, status=502)
                return
            job_id = start_agent_job(text, file_id, voice_reply=True,
                                     dry_run=bool((payload or {}).get("dry_run")))
            self._send_json({"ok": True, "job_id": job_id, "transcript": text})
        elif path == "/api/agent/confirm":
            payload = self._read_json()
            job_id = str((payload or {}).get("job_id", ""))
            action_id = str((payload or {}).get("action_id", ""))
            approve = bool((payload or {}).get("approve"))
            self._send_json(confirm_agent_job(job_id, action_id, approve))
        elif path == "/api/upload":
            self._handle_upload()
        elif path == "/api/models/apply":
            # Hermes: a no-op by design. The gateway's model is ALWAYS the
            # LOCAL model (hermes-local) -- writing an OpenRouter model here
            # would break the local line. The OpenRouter line's model is set
            # from the chat picker (orModel) and its fallback chain is built
            # into /api/chat-openrouter. Nothing is written anywhere.
            self._send_json({"ok": True, "note": "Hermes gateway stays on the local model; OpenRouter model comes from the chat picker."})
            return
            if False and payload.get("chain") is True:
                # Auto-switch button: write the FULL chain plan (free first,
                # then paid) into the gateway config. Manual "use now" goes
                # through do_apply below, which accepts a paid primary when
                # the user chooses it explicitly.
                result = _apply_chain_plan(
                    str(payload["primary"]),
                    [str(f) for f in (payload.get("fallbacks") or [])],
                )
                openrouter_state(force=True)
                self._send_json(result, status=200 if result.get("ok") else 400)
                return
            rc, out, err = run(
                [sys.executable, str(BIN / "page_openrouter.py"), "apply"],
                timeout=90,
                input_text=json.dumps(
                    {
                        "primary": str(payload["primary"]),
                        "fallbacks": [str(f) for f in (payload.get("fallbacks") or [])],
                        # The models sheet sends this so a manual "use now"
                        # keeps the FULL fallback chain: without it do_apply
                        # caps fallbacks at 32 and silently destroys the
                        # 436-model chain (user bug 2026-12-01: his chain
                        # dropped to 32 the moment he picked a paid model).
                        "allow_paid_fallbacks": bool(payload.get("allow_paid_fallbacks")),
                    }
                ),
            )
            try:
                result = json.loads(out)
            except Exception:
                result = {"ok": False, "error": err or "apply-failed"}
            openrouter_state(force=True)
            self._send_json(result, status=200 if result.get("ok") else 400)
        elif path == "/api/settings/openrouter-key":
            payload = self._read_json()
            key = str((payload or {}).get("key", "")).strip()
            if not key.startswith("sk-or-") or len(key) < 20 or len(key) > 300:
                self._send_json({"ok": False, "error": "bad-key"}, status=400)
                return
            # 1. Validate live — an invalid key is never stored or activated,
            #    so a typo can never break the working chat.
            verdict = validate_or_key(key)
            if verdict == "invalid":
                self._send_json({"ok": False, "error": "invalid-key"}, status=400)
                return
            if verdict != "ok":
                self._send_json(
                    {"ok": False, "error": "validation-unavailable"}, status=502
                )
                return
            # 2. Store write-only (last write wins) — memory stays untouched
            #    if the store fails.
            if not store_secret(OR_KEY_STORE_NAME, key):
                self._send_json({"ok": False, "error": "store-failed"}, status=500)
                return
            # 3. Activate for this process lifetime + refresh the usage bar
            #    so it shows the new key's quota immediately. The account
            #    card and the models catalog refresh from the new key too.
            set_app_key(key)
            _save_app_key_file(key)
            clear_account_cache()
            refresh_models_background()
            openrouter_state(force=True)
            # 4. Live proof the chat path uses the new key: one minimal probe
            #    through the proxy (reply discarded, never stored).
            probe = "unknown"
            try:
                state = openrouter_state()
                model = state.get("currentPrimary") or "nvidia/nemotron-3-ultra-550b-a55b:free"
                status, _text = proxy_chat(model, [{"role": "user", "content": "ping"}])
                probe = "ok" if status == 200 else ("quota" if status == 429 else "error")
            except Exception:
                probe = "error"
            self._send_json({"ok": True, "active": True, "probe": probe})
        elif path == "/api/settings/openrouter-key/remove":
            removed = store_rm(OR_KEY_STORE_NAME)
            clear_app_key()
            _remove_app_key_file()
            clear_account_cache()
            refresh_models_background()
            openrouter_state(force=True)
            self._send_json({"ok": True, "removed": removed, "active": False})
        elif path == "/api/qr/start":
            self._send_json(write_command("qr"))
        elif path == "/api/server":
            payload = self._read_json()
            cmd = str((payload or {}).get("command", "")).strip()
            if cmd not in ("stop", "start", "restart",
                           "restart-gateway", "restart-proxy",
                           "restart-bridge", "restart-tunnel",
                           "stop-gateway", "start-gateway",
                           "stop-proxy", "start-proxy"):
                log_server_command(cmd, "bad-command")
                self._send_json({"ok": False, "error": "bad-command"}, status=400)
                return
            result = write_command(cmd)
            log_server_command(cmd, "ok" if result.get("ok") else str(result.get("error", "error")))
            self._send_json(result)
        elif path == "/api/terminal":
            payload = self._read_json()
            command = str((payload or {}).get("command", "")).strip()
            if not command or len(command) > 4000:
                self._send_json({"ok": False, "error": "bad-request"}, status=400)
                return
            self._send_json(run_terminal(command))
        elif path == "/api/key/set-password":
            payload = self._read_json()
            password = str((payload or {}).get("password", ""))
            old = (payload or {}).get("oldPassword")
            old_pw = str(old) if old is not None else None
            self._send_json(_set_key_password(password, old_pw))
        elif path == "/api/key/reveal":
            payload = self._read_json()
            password = str((payload or {}).get("password", ""))
            self._send_json(reveal_key(password))
        elif path == "/api/key/reveal-login-data":
            payload = self._read_json()
            password = str((payload or {}).get("password", ""))
            self._send_json(reveal_login_data(password))
        elif path == "/api/desktop/ticket":
            self._send_json(issue_desktop_ticket())
        elif path == "/api/desktop/restart":
            try:
                subprocess.Popen(
                    ["bash", str(DESK_DIR / "desktop_supervisor.sh"), "stop"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                time.sleep(2)
                subprocess.Popen(
                    ["nohup", "bash", str(DESK_DIR / "desktop_supervisor.sh"), "start"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    start_new_session=True)
                self._send_json({"ok": True})
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=500)
        elif path == "/api/health/check":
            self._send_json({"ok": True, **run_health_check(full=True)})
        elif path == "/api/bot-image":
            payload = self._read_json()
            prompt = str((payload or {}).get("prompt", "")).strip()
            if not prompt:
                self._send_json({"ok": False, "error": "empty-prompt"}, status=400)
                return
            ok, result = bot_image(prompt)
            if ok:
                self._send_json({"ok": True, "message": result})
            else:
                self._send_json({"ok": False, "error": result}, status=502)
        else:
            self._send_json({"ok": False, "error": "not-found"}, status=404)

    # -- desktop: noVNC static files + WebSocket proxy --------------------
    def _serve_desktop(self):
        """noVNC client files from /usr/share/novnc (bridge-token header
        auth already passed). Directory traversal is refused."""
        rel = unquote(self._path()[len("/desktop/"):])
        if not rel or rel.endswith("/"):
            rel += "vnc.html"
        try:
            target = (NOVNC_DIR / rel).resolve()
            base = NOVNC_DIR.resolve()
        except Exception:
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        if not str(target).startswith(str(base)) or not target.is_file():
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        try:
            body = target.read_bytes()
        except Exception:
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        mime = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        if mime == "text/html":
            mime = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _proxy_desktop_ws(self):
        """WebSocket proxy: phone -> bridge -> websockify -> VNC :1.
        Auth is the one-time ticket in the path (/desktop/ws/<ticket>) or
        query (?token=<ticket>); it is consumed here and never logged.
        The handshake is forwarded to websockify, then bytes shuttle
        untouched in both directions (no framing is inspected)."""
        parts = self._path().split("/")
        ticket = parts[3] if len(parts) > 3 and parts[3] else ""
        if not ticket:
            ticket = parse_qs(urlparse(self.path).query).get("token", [""])[0]
        if not verify_desktop_ticket(ticket):
            self._send_json({"ok": False, "error": "unauthorized"}, status=403)
            return
        if self.headers.get("Upgrade", "").lower() != "websocket":
            self._send_json({"ok": False, "error": "websocket-required"}, status=400)
            return
        key = self.headers.get("Sec-WebSocket-Key", "")
        protocol = self.headers.get("Sec-WebSocket-Protocol", "")
        if not key:
            self._send_json({"ok": False, "error": "bad-handshake"}, status=400)
            return
        try:
            upstream = socket.create_connection(("127.0.0.1", 6080), timeout=10)
        except Exception:
            self._send_json({"ok": False, "error": "desktop-down"}, status=502)
            return
        req_lines = [
            "GET /websockify HTTP/1.1",
            "Host: 127.0.0.1:6080",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if protocol:
            req_lines.append(f"Sec-WebSocket-Protocol: {protocol}")
        req_lines += ["", ""]
        try:
            upstream.sendall("\r\n".join(req_lines).encode("latin-1"))
            resp = b""
            while b"\r\n\r\n" not in resp:
                chunk = upstream.recv(4096)
                if not chunk:
                    raise RuntimeError("websockify closed the handshake")
                resp += chunk
                if len(resp) > 65536:
                    raise RuntimeError("handshake too large")
            head, _, rest = resp.partition(b"\r\n\r\n")
            if b" 101 " not in head.split(b"\r\n", 1)[0]:
                raise RuntimeError("websockify refused the upgrade")
        except Exception:
            try:
                upstream.close()
            except Exception:
                pass
            self._send_json({"ok": False, "error": "desktop-down"}, status=502)
            return
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("latin-1")
        ).digest()).decode("latin-1")
        try:
            self.send_response(101, "Switching Protocols")
            self.send_header("Upgrade", "websocket")
            self.send_header("Connection", "Upgrade")
            self.send_header("Sec-WebSocket-Accept", accept)
            if protocol:
                self.send_header("Sec-WebSocket-Protocol", protocol)
            self.end_headers()
            self.close_connection = True
            client = self.connection
            client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if rest:
                client.sendall(rest)
            self._ws_shuttle(client, upstream)
        except Exception:
            pass
        finally:
            try:
                upstream.close()
            except Exception:
                pass

    @staticmethod
    def _ws_shuttle(a, b):
        """Byte shuttle between the phone and websockify. Idle connections
        close after 10 minutes of silence so threads never leak."""
        deadline = time.time() + 600
        socks = [a, b]
        try:
            while time.time() < deadline:
                r, _w, _x = select.select(socks, [], [], 5)
                if not r:
                    continue
                deadline = time.time() + 600
                for src in r:
                    dst = b if src is a else a
                    try:
                        data = src.recv(65536)
                    except Exception:
                        return
                    if not data:
                        return
                    try:
                        dst.sendall(data)
                    except Exception:
                        return
        except Exception:
            return

    # -- ui / files ---------------------------------------------------------
    def _serve_ui(self):
        try:
            body = UI_FILE.read_bytes()
        except Exception:
            body = b"<html><body>UI missing</body></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _serve_qr_image(self):
        try:
            body = QR_PNG.read_bytes()
            mtime = int(QR_PNG.stat().st_mtime)
        except Exception:
            self._send_json({"ok": False, "error": "no-qr"}, status=404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-QR-Mtime", str(mtime))
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, file_id: str):
        meta = find_file(file_id)
        if not meta:
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        path = Path(meta["path"]) if meta.get("path") else UPLOADS / f"{file_id}_{safe_name(meta.get('name', 'file'))}"
        try:
            resolved = path.resolve()
            if resolved.parent != UPLOADS.resolve():
                self._send_json({"ok": False, "error": "not-found"}, status=404)
                return
            path = resolved
        except Exception:
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        if not path.exists():
            self._send_json({"ok": False, "error": "not-found"}, status=404)
            return
        size = path.stat().st_size
        mime = meta.get("mime") or mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        download = "download" in urlparse(self.path).query
        range_header = self.headers.get("Range") or ""
        start, end = 0, size - 1
        status = 200
        m = re.match(r"bytes=(\d*)-(\d*)", range_header)
        if m and size > 0:
            start = int(m.group(1)) if m.group(1) else 0
            end = int(m.group(2)) if m.group(2) else size - 1
            start = max(0, min(start, size - 1))
            end = max(start, min(end, size - 1))
            status = 206
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        disp = "attachment" if download else "inline"
        self.send_header(
            "Content-Disposition",
            f'{disp}; filename="{quote(meta.get("name", "file"))}"',
        )
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            remaining = length
            while remaining > 0:
                chunk = fh.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _handle_upload(self):
        ctype = self.headers.get("Content-Type") or ""
        if "multipart/form-data" not in ctype:
            self._send_json({"ok": False, "error": "multipart-required"}, status=400)
            return
        m = re.search(r"boundary=([^;]+)", ctype)
        if not m:
            self._send_json({"ok": False, "error": "no-boundary"}, status=400)
            return
        boundary = m.group(1).strip().strip('"').encode()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except Exception:
            self._send_json({"ok": False, "error": "bad-length"}, status=400)
            return
        if length <= 0 or length > MAX_UPLOAD_BYTES + 1024 * 1024:
            self._send_json({"ok": False, "error": "file-too-large"}, status=413)
            return
        try:
            fields, meta = parse_multipart_stream(self.rfile, length, boundary, UPLOADS)
        except ValueError as exc:
            # Parse may have consumed part of the body — do not drain,
            # drop the connection instead of risking a desync/block.
            self.close_connection = True
            self._send_json({"ok": False, "error": "bad-upload", "detail": str(exc)}, status=400)
            return
        self._body_consumed = True
        if not meta:
            self._send_json({"ok": False, "error": "no-file"}, status=400)
            return
        caption = (fields.get("caption") or "").strip()
        public_meta = {
            "id": meta["id"],
            "name": meta["name"],
            "mime": meta["mime"],
            "size": meta["size"],
            "url": f"/api/file/{meta['id']}",
        }
        if fields.get("voice_note") == "1":
            # A recorded voice note (mic button) renders as a WhatsApp-style
            # voice bubble (audio only), not a generic file chip.
            public_meta["voice_note"] = True
        # dry_run (gate isolation, 2026-12-01): store the file so the
        # download round-trip check still works, but record NO chat
        # message — gate uploads must never appear in the live chat.
        if fields.get("dry_run") == "1":
            self._send_json({"ok": True, "file": public_meta})
            return
        msg = add_message("user", "file", text=caption, file_meta=public_meta)
        self._send_json({"ok": True, "message": msg, "file": public_meta})


def main():
    UPLOADS.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)
    # OpenRouter app key: reload the persisted copy so the usage bar
    # (quota + balance) survives a bridge restart.
    load_app_key()
    # Agent jobs: restore persisted jobs so a restart never loses a job
    # the app is polling; interrupted ones come back as a clear error.
    _load_jobs()
    # Models catalog: populate the disk cache at startup, then re-fetch
    # every 6 h in the background so new models appear on their own.
    refresh_models_background()
    threading.Thread(target=models_refresher_loop, daemon=True).start()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    print(f"muse-claw bridge listening on http://{HOST}:{PORT} (loopback only)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

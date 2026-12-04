#!/usr/bin/env python3
"""Adapt the Muse-Claw bridge.py into the Hermes bridge (two separate chat lines).

Local line  (/api/chat):  Hermes gateway team ONLY -- never touches OpenRouter.
OpenRouter line (/api/chat-openrouter): OpenRouter API ONLY -- never touches
the local gateway/models. Two separate message stores, two separate model
pickers, two separate histories. The OpenRouter catalog is the LIVE list
from OpenRouter (all 474 models, exactly as on https://openrouter.ai/models).

Run: python3 adapt_bridge.py <path-to-bridge.py>
Verifies every replacement matched exactly once; aborts loudly otherwise.
"""
import re
import sys

P = sys.argv[1]
src = open(P, encoding="utf-8").read()
orig = src

def rep(old, new, count=1):
    global src
    n = src.count(old)
    assert n == count, f"REPLACE FAILED (found {n}, expected {count}): {old[:90]!r}"
    src = src.replace(old, new)

# ---- 1. Paths / ports / branding -------------------------------------------
rep('BASE = HOME / "workspace" / "android-app" / "bridge"',
    'BASE = HOME / "workspace" / "hermes" / "bridge"')
rep('MESSAGES_FILE = DATA / "messages.json"',
    'MESSAGES_FILE = DATA / "messages.json"\n'
    'MESSAGES_OR_FILE = DATA / "messages_openrouter.json"\n'
    'CURRENT_LOCAL_MODEL_FILE = DATA / "current_local_model.json"')
rep('BIN = OPENCLAW / "bin"',
    'BIN = BASE / "bin"')
rep('POINTER_URL = "https://raw.githubusercontent.com/MohamedAhmedMohamedAa1997/Openclaw.ai-az/main/tunnel.json"',
    'POINTER_URL = "https://raw.githubusercontent.com/mohamedahmedmohamedaz1997/Hermes-AI/main/pointer/tunnel.json"')
rep('LOCAL_POINTER = BASE.parent / "github-pointer" / "tunnel.json"',
    'LOCAL_POINTER = BASE.parent / "pointer" / "tunnel.json"')
rep('GATEWAY_LOG = HOME / ".openclaw" / "gateway.log"',
    'GATEWAY_LOG = HOME / ".openclaw-hermes" / "gateway.log"')
rep('WATCHDOG_LOG = HOME / ".openclaw" / "watchdog.log"',
    'WATCHDOG_LOG = HOME / ".openclaw-hermes" / "watchdog.log"')
rep('CONTROL_LOG = HOME / ".openclaw" / "server-control.log"',
    'CONTROL_LOG = HOME / ".openclaw-hermes" / "server-control.log"')
rep('GATEWAY = "http://127.0.0.1:18789"',
    'GATEWAY = "http://127.0.0.1:18802"')
rep('PORT = 18791',
    'PORT = 18803')
rep('"You are Muse-Claw, Mohamed\'s personal AI agent, chatting with him on WhatsApp. "',
    '"You are muse_Hermes, Mohamed\'s personal AI agent, chatting with him in the muse_Hermes app. "')

# ---- 2. OpenClaw CLI targets the Hermes profile ----------------------------
rep('    return [NODE_BIN, str(OPENCLAW_MJS), *args]',
    '    return [NODE_BIN, str(OPENCLAW_MJS), "--profile", "hermes", *args]')

# ---- 3. Local models registry (the 5 Hermes models) -------------------------
anchor = 'CHAT_TRY_MODELS = 20'
local_models_block = anchor + '''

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
     "gguf": "DeepHermes-3-Llama-3-8B-Preview-Q4_K_M.gguf", "alias": "hermes-local",
     "ctx": 16384, "temp": 0.8, "size": "4.9 GB", "speed": "6-14 tok/s",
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
'''
rep(anchor, local_models_block)

# ---- 4. OpenRouter message store (separate history) ------------------------
anchor2 = '''def save_messages(messages: list) -> None:
    with _lock:
        tmp = MESSAGES_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(messages, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, MESSAGES_FILE)'''
or_store = anchor2 + '''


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
    return msg'''
rep(anchor2, or_store)

# ---- 5. do_chat -> local-only; add do_chat_openrouter ----------------------
# Replace the whole do_chat (lines 1154-1259) with a local-only version plus
# the new OpenRouter-only function. Locate by function boundaries.
start = src.index("def do_chat(user_text: str, reply_to: str | None = None):")
end = src.index("# ============================================================ AGENT ======")
new_chat = '''def do_chat(user_text: str, reply_to: str | None = None):
    """LOCAL line only: the Hermes gateway agent team (local Hermes models).
    NEVER touches OpenRouter -- the OpenRouter line is a separate endpoint
    (/api/chat-openrouter) with its own history and model picker.
    Returns a result dict (never raises)."""
    target_agent, task_text = _parse_target_agent(user_text)
    team_text = (
        f"رداً على رسالة: \\"{reply_to}\\"\\n{task_text}" if reply_to else task_text
    )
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
                "content": "Recent conversation (oldest first).\\n" + "\\n".join(context_lines),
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


'''
src = src[:start] + new_chat + src[end:]

# ---- 6. Endpoints ------------------------------------------------------------
# GET /api/messages-openrouter + GET /api/local-models (after /api/messages).
rep('''        elif path == "/api/messages":
            self._send_json({"ok": True, "messages": load_messages()})''',
    '''        elif path == "/api/messages":
            self._send_json({"ok": True, "messages": load_messages()})
        elif path == "/api/messages-openrouter":
            self._send_json({"ok": True, "messages": load_messages_or()})
        elif path == "/api/local-models":
            cur = get_current_local_model()
            self._send_json({"ok": True, "models": LOCAL_MODELS, "current": cur["id"]})''')

# POST /api/chat-openrouter + POST /api/local-model (insert before /api/messages/delete).
rep('''        elif path == "/api/messages/delete":''',
    '''        elif path == "/api/chat-openrouter":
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
        elif path == "/api/messages/delete":''')

# The /api/agents roster reads the Muse-Claw config; point it at Hermes.
# (The config path appears twice: the agent-name helper + the /api/agents handler.)
rep('(HOME / ".openclaw" / "openclaw.json")',
    '(HOME / ".openclaw-hermes" / "openclaw.json")', count=2)
rep('if "/.openclaw/workspace-" not in str(_ent.get("workspace") or ""):',
    'if "/.openclaw-hermes/workspace-" not in str(_ent.get("workspace") or ""):')

# Branding in the remaining user-facing strings.
src = src.replace("Muse-Claw", "muse_Hermes")
src = src.replace("museclaw", "musehermes")

open(P, "w", encoding="utf-8").write(src)
print("OK - adapted", P)
print("changed bytes:", len(src) - len(orig))

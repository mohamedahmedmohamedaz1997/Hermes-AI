#!/usr/bin/env python3
"""Make the Hermes bridge DIRECT: no Muse-Claw dependency anywhere.

- The app connects straight to the Hermes server (direct URL :8444, no tunnel).
- The local chat goes bridge -> Hermes gateway -> llama-server (all Hermes).
- The OpenRouter chat goes bridge -> Hermes OWN proxy (18793) -> OpenRouter.
- No Muse-Claw ports (18789/18790/18791), no Muse-Claw config dir, no
  Muse-Claw proxy, no Muse-Claw command files, no tunnel process.

Run: python3 make_direct.py <bridge.py> <page_openrouter.py> <ui.html>
Verifies every replacement; aborts loudly otherwise.
"""
import sys

def rep(src, old, new, count=1):
    n = src.count(old)
    assert n == count, f"REPLACE FAILED (found {n}, expected {count}): {old[:90]!r}"
    return src.replace(old, new)

# ================= bridge.py =================
bp = sys.argv[1]
s = open(bp, encoding="utf-8").read()

# 1. Docstring: direct, no tunnel, port 18803.
s = rep(s, "Listens on 127.0.0.1:18791 (loopback only — the tunnel is the only public\nentry point, and every request must carry the bridge token).",
        "Listens on 127.0.0.1:18803 (loopback only — the app connects DIRECTLY\nto the Hermes server on :8444, no tunnel, and every request must carry\nthe Hermes bridge token).")
s = rep(s, "Token-authenticated local service that exposes the OpenClaw server running on\nthis VM to the user's Android app through a tunnel. Standard library only.",
        "Token-authenticated local service that exposes the Hermes server running\nDIRECTLY on this VPS to the muse_Hermes Android app. Standard library only.")

# 2. Proxy log -> the Hermes proxy's own log.
s = rep(s, 'PROXY_LOG = HOME / ".openclaw" / "proxy.log"',
        'PROXY_LOG = BASE.parent / "proxy.log"  # Hermes OWN proxy log (hermes_proxy.py)')

# 3. Server-control command files -> Hermes' own (never Muse-Claw's).
s = rep(s, 'CMD_FILE = OPENCLAW / "server-command.txt"',
        'CMD_FILE = BASE.parent / "server-command.txt"')
s = rep(s, 'RESULT_FILE = OPENCLAW / "server-command-result.txt"',
        'RESULT_FILE = BASE.parent / "server-command-result.txt"')
s = rep(s, 'STOP_FLAG = OPENCLAW / "server-stopped"',
        'STOP_FLAG = BASE.parent / "server-stopped"')

# 4. WhatsApp QR -> Hermes' own QR PNG + relay state.
s = rep(s, 'QR_PNG = OPENCLAW / "whatsapp-qr.png"',
        'QR_PNG = BASE.parent / "whatsapp-qr.png"')
s = rep(s, 'RELAY_STATE = OPENCLAW / "whatsapp-relay-state.json"',
        'RELAY_STATE = BASE.parent / "whatsapp-relay-state.json"')

# 5. Gateway-token redaction path -> the Hermes config dir.
s = rep(s, 'for p in (Path.home() / ".openclaw" / ".gateway-token",',
        'for p in (Path.home() / ".openclaw-hermes" / ".gateway-token",')

# 6. /api/models/apply: NEVER write an OpenRouter model into the Hermes
#    gateway config (the gateway's model must stay the LOCAL hermes-local).
#    The OpenRouter line's model is set from the chat picker (orModel).
old_apply = '''        elif path == "/api/models/apply":
            payload = self._read_json()
            if not payload or not str(payload.get("primary", "")).strip():
                self._send_json({"ok": False, "error": "bad-request"}, status=400)
                return
            if payload.get("chain") is True:'''
new_apply = '''        elif path == "/api/models/apply":
            # Hermes: a no-op by design. The gateway's model is ALWAYS the
            # LOCAL model (hermes-local) -- writing an OpenRouter model here
            # would break the local line. The OpenRouter line's model is set
            # from the chat picker (orModel) and its fallback chain is built
            # into /api/chat-openrouter. Nothing is written anywhere.
            self._send_json({"ok": True, "note": "Hermes gateway stays on the local model; OpenRouter model comes from the chat picker."})
            return
            if False and payload.get("chain") is True:'''
s = rep(s, old_apply, new_apply)

# 7. WhatsApp creds path -> the Hermes config dir.
s = rep(s, 'creds = (HOME / ".openclaw" / "credentials" / "whatsapp" / "default" / "creds.json").exists()',
        'creds = (HOME / ".openclaw-hermes" / "credentials" / "whatsapp" / "default" / "creds.json").exists()')

# 8. Process list: Hermes-specific patterns (no cross-matching Muse-Claw).
s = rep(s, '        ("openclaw-gateway", "البوابة"),\n        ("openrouter_proxy.py", "الوسيط"),\n        ("bridge/bridge.py", "الجسر"),',
        '        ("--profile hermes", "البوابة"),\n        ("hermes_proxy.py", "الوسيط"),\n        ("hermes/bridge/bridge.py", "الجسر"),')
s = rep(s, '        ("80:127.0.0.1:18791", "النفق"),',
        '        ("nginx", "الخادم"),')

# 9. Health check: the "tunnel" is the DIRECT public URL (nginx :8444).
#    Light check = nginx alive; full check = the direct URL's /healthz.
s = rep(s, '''    """Probe all four server parts. `full` also fetches the public tunnel
    URL's /healthz (proves the public path end-to-end); the light check only
    verifies the tunnel ssh process is alive."""''',
        '''    """Probe all four server parts. `full` also fetches the DIRECT public
    URL's /healthz (proves the public path end-to-end); the light check only
    verifies nginx (the direct :8444 server) is alive. No tunnel anywhere."""''')
s = rep(s, '''    tunnel_proc = _proc_alive("80:127.0.0.1:18791")
    tunnel = tunnel_proc''',
        '''    tunnel_proc = _proc_alive("nginx")
    tunnel = tunnel_proc''')

# 10. Public URL: read it from the Hermes pointer JSON (not a tunnel txt).
s = rep(s, 'TUNNEL_URL_FILE = BASE.parent / "tunnel_url.txt"',
        'TUNNEL_URL_FILE = BASE.parent / "pointer" / "tunnel.json"  # {"url": "https://...:8444"}')
old_read = '''    try:
        public_url = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        public_url = ""'''
new_read = '''    try:
        _raw = TUNNEL_URL_FILE.read_text(encoding="utf-8").strip()
        public_url = json.loads(_raw).get("url", "") if _raw.startswith("{") else _raw
    except Exception:
        public_url = ""'''
s = rep(s, old_read, new_read)

open(bp, "w", encoding="utf-8").write(s)
print("OK - bridge.py is now DIRECT (no Muse-Claw dependency)")

# ================= page_openrouter.py =================
pp = sys.argv[2]
p = open(pp, encoding="utf-8").read()
p = rep(p, 'PROXY_MODELS = "http://127.0.0.1:18790/v1/models"',
        'PROXY_MODELS = "http://127.0.0.1:18793/v1/models"  # Hermes OWN proxy (never Muse-Claw\'s 18790)')
open(pp, "w", encoding="utf-8").write(p)
print("OK - page_openrouter.py uses the Hermes proxy (18793)")

# ================= ui.html =================
up = sys.argv[3]
u = open(up, encoding="utf-8").read()
# The auto-switch button: the OpenRouter line already auto-switches (its
# fallback chain is built into /api/chat-openrouter), so there is nothing
# to apply to a gateway config. Show that instead of calling /api/models/apply.
old_auto = '''async function activateAutoSwitch() {
  const free = [...freeList()].sort((a, b) => (counts[a.id]?.attempts || 0) - (counts[b.id]?.attempts || 0));
  if (!free.length) { toast("لا يوجد نماذج مجانية"); return; }
  const primary = free[0].id;'''
new_auto = '''async function activateAutoSwitch() {
  // Hermes: the OpenRouter line already auto-switches -- its fallback chain
  // (picked model, then the live catalog) is built into /api/chat-openrouter.
  // There is no gateway model plan to apply (the gateway stays local).
  toast("التبديل التلقائي شغال أصلاً في شات OpenRouter — بيبدأ بالموديل اللي تختاره ويبدّل لوحده");
  return;
  const free = [...freeList()].sort((a, b) => (counts[a.id]?.attempts || 0) - (counts[b.id]?.attempts || 0));
  if (!free.length) { toast("لا يوجد نماذج مجانية"); return; }
  const primary = free[0].id;'''
u = rep(u, old_auto, new_auto)
open(up, "w", encoding="utf-8").write(u)
print("OK - ui.html auto-switch explains the built-in chain")
print("DIRECT DONE")

# Skills tools for the Muse-Claw app agent (bridge /api/agent).
#
# READY-TO-APPLY — do NOT import blindly. The v1.2.0 coordinator owns bridge.py
# right now; apply this file only after bridge.py is stable:
#   1. `from skills_tools import SKILLS_TOOL_DEFS, SKILLS_HANDLERS`
#      (place the import next to the other bridge imports)
#   2. `AGENT_TOOL_DEFS.extend(SKILLS_TOOL_DEFS)`
#      (right after the AGENT_TOOL_DEFS list closes, ~line 3000)
#   3. `READONLY_HANDLERS.update(SKILLS_HANDLERS)`
#      (right after the READONLY_HANDLERS dict closes)
#   4. Restart the bridge and re-run the launch + e2e gates.
#
# Every tool here runs a binary that is ALREADY present on the VM
# (verified 2026-12-01). Tools for binaries installed by the skills
# audit batches (summarize, nano-pdf, blogwatcher, ...) are appended
# in section 2 below once the batch reports land.
#
# Safety: all handlers are read-only or generative. Nothing here writes
# outside the bridge data dir, touches credentials, or runs destructive
# commands. Long outputs are truncated like the rest of the bridge.

import json
import subprocess


def _fn(name, desc, props, required):
    """Same shape as bridge.py's _fn — duplicated here on purpose so this
    module has no import of bridge (no circular import)."""
    return {"type": "function",
            "function": {"name": name, "description": desc,
                         "parameters": {"type": "object", "properties": props,
                                        "required": required}}}


def _run(argv, timeout=60, cap=6000):
    """Run a CLI and return its stdout (truncated). Never raises."""
    try:
        p = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout)
    except FileNotFoundError:
        return {"ok": False, "error": "الأداة غير مثبتة على السيرفر."}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "انتهت المهلة."}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)[:200]}
    out = (p.stdout or "").strip()
    if p.returncode != 0:
        err = (p.stderr or "").strip()[:300]
        return {"ok": False, "error": err or f"exit {p.returncode}"}
    return {"ok": True, "output": out[:cap]}


# ------------------------------------------------------------- section 1 ----
# Tools backed by binaries already present before the skills audit.


def _tool_get_weather(args):
    """Current weather via wttr.in one-line format (no key, no binary).
    Mirrors the OpenClaw `weather` skill (web_fetch -> wttr.in fallback)."""
    city = str(args.get("city") or "Cairo").strip() or "Cairo"
    r = _run(["curl", "-s", "--max-time", "15",
              "https://wttr.in/" + city + "?format=%l:+%C+%t,+humidity+%h,+wind+%w"],
             timeout=20)
    if not r.get("ok") or not (r.get("output") or "").strip():
        return "تعذر جلب الطقس الآن."
    return r["output"].strip()


def _tool_github_read(args):
    """Read-only GitHub queries for PUBLIC repos via api.github.com
    (no token, no login; 60 req/hour unauthenticated). Mirrors the
    OpenClaw `github` skill, read side only. (The local `gh` CLI needs
    `gh auth login`, so the app tool uses the public API instead.)"""
    action = str(args.get("action") or "repo").strip()
    repo = str(args.get("repo") or "").strip()
    number = args.get("number")
    if "/" not in repo:
        return {"ok": False, "error": "حدد repo مثل owner/name."}
    if action == "issues":
        url = f"https://api.github.com/repos/{repo}/issues?per_page=10&state=open"
    elif action == "issue" and number:
        url = f"https://api.github.com/repos/{repo}/issues/{int(number)}"
    elif action == "prs":
        url = f"https://api.github.com/repos/{repo}/pulls?per_page=10&state=open"
    elif action == "repo":
        url = f"https://api.github.com/repos/{repo}"
    else:
        return {"ok": False,
                "error": "حدد action (issues/issue/prs/repo) و repo مثل owner/name."}
    r = _run(["curl", "-s", "--max-time", "20", "-H",
              "Accept: application/vnd.github+json", url], timeout=25, cap=30000)
    if not r.get("ok"):
        return r
    try:
        d = json.loads(r["output"])
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "رد غير متوقع من GitHub."}
    if isinstance(d, dict) and d.get("message"):
        return {"ok": False, "error": "GitHub: " + str(d["message"])[:200]}
    if isinstance(d, list):
        lines = []
        for it in d[:10]:
            lines.append(f"#{it.get('number')} {it.get('title')} "
                         f"({it.get('state')})")
        return {"ok": True, "output": "\n".join(lines) or "لا توجد نتائج."}
    return {"ok": True,
            "output": f"{d.get('full_name')}: {d.get('description') or ''} "
                      f"— ⭐ {d.get('stargazers_count')}، "
                      f"آخر تحديث {d.get('updated_at')}"}


SKILLS_TOOL_DEFS = [
    _fn("get_weather",
        "الطقس الحالي وتوقعاته لمدينة (بدون مفتاح).",
        {"city": {"type": "string", "description": "اسم المدينة"}}, []),
    _fn("github_read",
        "اقرأ من GitHub للقراءة فقط: مستودع أو قضايا أو طلبات سحب (عام).",
        {"action": {"type": "string",
                    "description": "issues أو issue أو prs أو repo"},
         "repo": {"type": "string", "description": "owner/name"},
         "number": {"type": "integer", "description": "رقم القضية إن وجد"}},
        ["action", "repo"]),
]

SKILLS_HANDLERS = {
    "get_weather": _tool_get_weather,
    "github_read": _tool_github_read,
}


# ------------------------------------------------------------- section 2 ----
# Tools backed by binaries installed in the 2026-12-01 skills audit.
# Verified live on this VM before being added here.
# NOTE: audio_spectrogram uses bridge-scope helpers (_upload_path /
# add_message / UPLOADS) when merged into bridge.py, and falls back to a
# local uploads scan when run standalone (see _resolve_upload).

import os as _os
from pathlib import Path as _Path


def _resolve_upload(file_id):
    """Standalone fallback for bridge._upload_path: scan the uploads dir
    for <file_id>_<name>. Returns a Path or None."""
    base = _Path.home() / "workspace" / "android-app" / "bridge" / "data" / "uploads"
    if not base.is_dir():
        return None
    for p in base.iterdir():
        if p.name.startswith(file_id + "_"):
            return p
    return None


def _tool_check_feeds(args):
    """افحص المدونات المتتبعة عن مقالات جديدة (blogwatcher)."""
    r = _run(["blogwatcher", "scan"], timeout=90)
    if not r.get("ok"):
        return "تعذر فحص المدونات: " + str(r.get("error", ""))[:200]
    arts = _run(["blogwatcher", "articles"], timeout=30)
    out = (r.get("output") or "") + "\n" + (arts.get("output") or "")
    return out.strip()[:4000] or "لا توجد مقالات جديدة."


def _tool_track_feed(args):
    """أضف مدونة/خلاصة RSS إلى المتابعة (blogwatcher add)."""
    url = str(args.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        return "أرسل رابطًا صحيحًا يبدأ بـ http."
    r = _run(["blogwatcher", "add", url], timeout=30)
    return (r.get("output") or r.get("error") or "").strip()[:1000]


def _tool_audio_spectrogram(args):
    """ولّد صورة طيفية (spectrogram) من ملف صوت مرفق — تظهر كملف قابل
    للتنزيل. (songsee، محلي بالكامل.)"""
    import secrets as _secrets
    file_id = str(args.get("file_id") or "")
    up = None
    _up = globals().get("_upload_path")
    if callable(_up):
        up, _meta = _up(file_id)
    if not up:
        up = _resolve_upload(file_id)
    if not up:
        return "الملف الصوتي غير موجود — أرسل الملف أولًا في الشات."
    out_id = _secrets.token_hex(8)
    uploads = globals().get("UPLOADS")
    if uploads is None:
        uploads = _Path.home() / "workspace" / "android-app" / "bridge" / "data" / "uploads"
    out_path = _Path(uploads) / f"{out_id}_spectrogram.jpg"
    r = _run(["songsee", str(up), "-o", str(out_path)], timeout=120)
    if not r.get("ok") or not out_path.exists():
        return "تعذر توليد الصورة الطيفية: " + str(r.get("error", ""))[:200]
    add = globals().get("add_message")
    if callable(add):
        add("assistant", "file",
            text="الصورة الطيفية للملف الصوتي",
            file_meta={"id": out_id, "name": "spectrogram.jpg",
                       "mime": "image/jpeg",
                       "size": out_path.stat().st_size,
                       "url": f"/api/file/{out_id}"})
    return f"تم توليد الصورة الطيفية ✅ — {out_path.stat().st_size} بايت: /api/file/{out_id}"


SKILLS_TOOL_DEFS += [
    _fn("check_feeds",
        "افحص المدونات المتتبعة عن مقالات جديدة.",
        {}, []),
    _fn("track_feed",
        "أضف مدونة أو خلاصة RSS إلى المتابعة.",
        {"url": {"type": "string", "description": "رابط المدونة أو الخلاصة"}},
        ["url"]),
    _fn("audio_spectrogram",
        "ولّد صورة طيفية من ملف صوت مرفق في الشات.",
        {"file_id": {"type": "string", "description": "معرف الملف المرفق"}},
        ["file_id"]),
]

SKILLS_HANDLERS.update({
    "check_feeds": _tool_check_feeds,
    "track_feed": _tool_track_feed,
    "audio_spectrogram": _tool_audio_spectrogram,
})


# Skills installed on the gateway that get NO bridge tool (deliberate):
# - summarize: needs a provider API key for the summary step (no key).
# - nano-pdf: needs a Gemini API key at use time (no key).
# - oracle: needs an API key or browser engine (no key).
# - openai-whisper: bridge already has transcribe_media (whisper.cpp);
#   the `whisper` binary is the gateway skill's second path.
# - codexbar (model-usage): no Codex/Claude usage logs exist on this VM.
# - himalaya / gog / trello / xurl / sag / gemini / 1password: need an
#   account / credentials / OAuth the user has not provided (or banned).
# - camsnap / sonos / blu / openhue / eightctl: need local hardware
#   (camera / speakers / Hue bridge / Eight Sleep pod) that is not here.
# - wacli: needs WhatsApp auth (session ended; user relinks).
# - sherpa-onnx-tts: English-only model (vits-piper-en_US-lessac-high);
#   the app's Arabic narration stays on ttsMP3 Achird/Charon.
# - obsidian / discord / goplaces / openai-whisper-api: install gaps
#   (see skills_report_2026-12-01.md).
# - macOS-only skills (apple-notes, apple-reminders, bear-notes,
#   peekaboo, things-mac): impossible on this Linux VM.

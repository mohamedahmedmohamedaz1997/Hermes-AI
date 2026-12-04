#!/usr/bin/env python3
"""Rebrand the Muse-Claw APK source into muse_Hermes (v1.0.0).

Package com.museclaw.app -> com.musehermes.app, app name Muse-Claw ->
muse_Hermes, bridge on the Hermes VPS port 8444, pointer from the Hermes-AI
repo, version 1 / 1.0.0, and a FRESH Hermes bridge token.

KEPT UNCHANGED (internal only): the JS interface names MuseClawClipboard,
MuseClawRecorder, MuseClawScroll -- the Hermes ui.html is a copy that calls
them, so renaming would break the WebView bridge.

Run: python3 rebrand_apk.py <hermes-app-dir>
Verifies every replacement; aborts loudly on a miss.
"""
import os
import secrets
import sys
from pathlib import Path

APP = Path(sys.argv[1])  # ~/workspace/Hermes-AI/app
HERMES = Path("/home/hatch/workspace/Hermes-AI")

def read(p):
    return Path(p).read_text(encoding="utf-8")

def write(p, s):
    Path(p).write_text(s, encoding="utf-8")

def rep_file(p, old, new, count=1):
    """Idempotent: if `old` is absent but `new` is already there, the step
    was done by an earlier partial run -- skip it."""
    s = read(p)
    n = s.count(old)
    if n == 0 and new in s:
        return
    assert n == count, f"{p}: REPLACE FAILED (found {n}, expected {count}): {old[:80]!r}"
    write(p, s.replace(old, new))

def rep_all(p, old, new):
    """Replace every occurrence in one file; returns the count."""
    s = read(p)
    n = s.count(old)
    if n:
        write(p, s.replace(old, new))
    return n

# ---- 0. Fresh Hermes bridge token (0600, never printed) --------------------
token_file = HERMES / "server" / "bridge" / "token.txt"
token_file.parent.mkdir(parents=True, exist_ok=True)
token = secrets.token_urlsafe(32)
token_file.write_text(token, encoding="utf-8")
token_file.chmod(0o600)
print(f"OK - fresh Hermes bridge token written ({len(token)} chars, value not shown)")

# ---- 1. Rename the package dir ---------------------------------------------
old_pkg_dir = APP / "app" / "src" / "main" / "java" / "com" / "museclaw" / "app"
new_pkg_dir = APP / "app" / "src" / "main" / "java" / "com" / "musehermes" / "app"
new_pkg_dir.mkdir(parents=True, exist_ok=True)
if old_pkg_dir.is_dir():
    for f in list(old_pkg_dir.iterdir()):
        os.rename(f, new_pkg_dir / f.name)
    old_pkg_dir.rmdir()
    (APP / "app" / "src" / "main" / "java" / "com" / "museclaw").rmdir()
    print("OK - package dir renamed to com/musehermes/app")
elif new_pkg_dir.is_dir():
    print("OK - package dir already renamed (earlier run)")
else:
    raise SystemExit("package dir missing in both places")

# ---- 2. Global replaces (order matters: hosts first, then the generic ones) -
# Files to process: all .kt, .xml, .kts, .py under the app tree.
targets = []
for root, _dirs, files in os.walk(APP):
    for fn in files:
        if fn.endswith((".kt", ".xml", ".kts", ".py")):
            targets.append(Path(root) / fn)
# Exclude the debug keystore and any build outputs (none should exist).
print(f"files to rebrand: {len(targets)}")

# Hosts first (so the generic lowercase replace doesn't mangle them).
for p in targets:
    rep_all(p, "museclaw.serveousercontent.com", "hermes.serveousercontent.com")
    rep_all(p, "museclaw-door.museclaw.workers.dev", "hermes-door.musehermes.workers.dev")
# Display name.
for p in targets:
    rep_all(p, "Muse-Claw", "muse_Hermes")
# Lock tags + theme (mixed-case MuseClaw, NOT the JS interfaces).
for p in targets:
    rep_all(p, "MuseClaw:perf", "MuseHermes:perf")
    rep_all(p, "Theme.MuseClaw", "Theme.MuseHermes")
# Generic lowercase: package, prefs name, notification channel.
for p in targets:
    rep_all(p, "museclaw", "musehermes")
print("OK - global replaces done")

# ---- 3. server_url_hint -> the direct Hermes VPS URL ------------------------
for p in [APP / "app" / "src" / "main" / "res" / "values" / "strings.xml",
          APP / "app" / "src" / "main" / "res" / "values-ar" / "strings.xml"]:
    rep_file(p, "<string name=\"server_url_hint\">https://hermes.serveousercontent.com</string>",
             "<string name=\"server_url_hint\">https://77-216-195-91.nip.io:8444</string>")
print("OK - server_url_hint -> https://77-216-195-91.nip.io:8444")

# ---- 4. build_manual.py ------------------------------------------------------
bm = APP / "build_manual.py"
rep_file(bm, "https://raw.githubusercontent.com/MohamedAhmedMohamedAa1997/Openclaw.ai-az/main/tunnel.json",
         "https://raw.githubusercontent.com/mohamedahmedmohamedaz1997/Hermes-AI/main/pointer/tunnel.json")
rep_file(bm, 'OUT_APK = "/home/hatch/workspace/android-app/muse_Hermes.apk"',
         'OUT_APK = "/home/hatch/workspace/Hermes-AI/muse_Hermes.apk"')
rep_file(bm, 'token = read_secret("/home/hatch/workspace/android-app/bridge/token.txt")',
         'token = read_secret("/home/hatch/workspace/Hermes-AI/server/bridge/token.txt")')
rep_file(bm, '"--version-code", "36"', '"--version-code", "1"')
rep_file(bm, '"--version-name", "1.3.14"', '"--version-name", "1.0.0"')
rep_file(bm, 'os.path.join(BUILD, "gen_src", "com", "musehermes", "app")',
         'os.path.join(BUILD, "gen_src", "com", "musehermes", "app")', count=1)
print("OK - build_manual.py rebranded")

# ---- 5. build.gradle.kts + settings.gradle.kts --------------------------------
bg = APP / "app" / "build.gradle.kts"
rep_file(bg, 'val tunnelFile = rootProject.file("../tunnel_url.txt")',
         'val tunnelFile = rootProject.file("../pointer/tunnel.json")')
rep_file(bg, 'val tokenFile = rootProject.file("../bridge/token.txt")',
         'val tokenFile = rootProject.file("../server/bridge/token.txt")')
rep_file(bg, "versionCode = 36", "versionCode = 1")
rep_file(bg, 'versionName = "1.3.14"', 'versionName = "1.0.0"')
sg = APP / "settings.gradle.kts"
assert 'rootProject.name = "muse_Hermes"' in read(sg), "rootProject.name not rebranded"
print("OK - gradle files rebranded")

# ---- 6. Verify: no Muse-Claw / museclaw left (except the JS interfaces) -----
bad = []
for p in targets:
    s = read(p)
    if "Muse-Claw" in s or "museclaw" in s:
        bad.append(str(p))
    # The JS interfaces must still be present (at least in MainActivity.kt).
assert not bad, f"leftover Muse-Claw/museclaw in: {bad}"
main = read(new_pkg_dir / "MainActivity.kt")
for iface in ("MuseClawClipboard", "MuseClawRecorder", "MuseClawScroll"):
    assert iface in main, f"JS interface {iface} MISSING from MainActivity.kt"
assert "com.musehermes.app" in main, "package not renamed in MainActivity.kt"
assert "muse_Hermes" in main, "app name not renamed in MainActivity.kt"
assert "https://77-216-195-91.nip.io:8444" in read(APP / "app" / "src" / "main" / "res" / "values" / "strings.xml"), "server_url_hint wrong"
print("OK - verification passed: no Muse-Claw/museclaw left, JS interfaces intact")
print("REBRAND DONE")

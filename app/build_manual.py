#!/usr/bin/env python3
"""Manual APK build (no Gradle).

Why: the sandbox's network gate blocks ALL TCP sockets opened by JVM
processes ("Other TCP connections is turned off"), so the Gradle daemon
(client JVM -> daemon JVM over loopback TCP) can never communicate here.
This script does exactly what AGP would do, with the SDK command-line
tools, all in-process (aapt2/kotlinc/d8/apksigner open no sockets):
  aapt2 compile/link resources -> kotlinc+javac -> d8 dex ->
  zipalign -> apksigner (debug keystore).

Secrets: BRIDGE_TOKEN (bridge/token.txt) is read at build time and baked
into generated BuildConfig.java only. The bridge URL is NOT baked: the app
resolves it at runtime from POINTER_URL (a public GitHub raw URL), because
the serveo tunnel URL rotates every ~12 min. The token value is NEVER
printed or logged by this script.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile

# v1.0.6: the app resolves the (rotating) bridge URL at runtime from this
# public pointer — NEVER bake a tunnel URL (it rots in ~12 min).
POINTER_URL = "https://raw.githubusercontent.com/mohamedahmedmohamedaz1997/Hermes-AI/main/pointer/tunnel.json"

APK_DIR = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(APK_DIR, "app", "src", "main")
SDK = "/home/hatch/Android"
BT = os.path.join(SDK, "build-tools", "34.0.0")
# d8 in build-tools 34.0.0 (R8 8.2.2-dev) NPE-crashes on anonymous $N
# classes (null inner name, no null check) — fixed in R8 8.6 (BT 35.0.0).
BT35 = os.path.join(SDK, "build-tools", "35.0.0")
ANDROID_JAR = os.path.join(SDK, "platforms", "android-34", "android.jar")
KOTLINC = "/home/hatch/kotlin/bin/kotlinc"
KOTLIN_STDLIB = "/home/hatch/kotlin/lib/kotlin-stdlib.jar"
BUILD = os.path.join(APK_DIR, "build_manual")
OUT_APK = "/home/hatch/workspace/Hermes-AI/muse_Hermes.apk"
KEYSTORE = os.path.join(APK_DIR, "debug.keystore")

ENV = dict(os.environ)
ENV["JAVA_HOME"] = "/home/hatch/jdk17"
ENV["ANDROID_HOME"] = SDK
ENV["ANDROID_SDK_ROOT"] = SDK
ENV["JAVA_TOOL_OPTIONS"] = "-Xmx768m -Dfile.encoding=UTF-8"


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    r = subprocess.run(cmd, env=ENV, **kw)
    if r.returncode != 0:
        raise SystemExit(f"FAILED ({r.returncode}): {cmd[0]}")
    return r


def read_secret(path):
    with open(path, encoding="utf-8") as f:
        return f.read().strip()


def java_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main():
    token = read_secret("/home/hatch/workspace/Hermes-AI/server/bridge/token.txt")
    assert token, "missing token"
    print(f"POINTER_URL={POINTER_URL}")
    print(f"(token length {len(token)} chars, value not shown)")

    shutil.rmtree(BUILD, ignore_errors=True)
    os.makedirs(f"{BUILD}/compiled", exist_ok=True)
    os.makedirs(f"{BUILD}/gen", exist_ok=True)
    os.makedirs(f"{BUILD}/classes", exist_ok=True)
    os.makedirs(f"{BUILD}/dex", exist_ok=True)

    # ---- 1. deps: extract AARs ----
    deps = json.load(open(os.path.join(APK_DIR, "manual_deps", "deps.json")))
    lib_jars, lib_packages, res_zips = [], [], []
    # kotlin-stdlib 1.9.22 (from kotlinc) already contains the jdk7/jdk8
    # extensions; the separate 1.6.21 jdk7/jdk8 jars duplicate 21 classes
    # and make d8 fail. Exclude them from dex inputs.
    SKIP_JARS = ("kotlin-stdlib-jdk7", "kotlin-stdlib-jdk8")
    aar_dir = os.path.join(BUILD, "aar")
    for coord, info in sorted(deps.items()):
        if info["type"] == "jar":
            if any(s in info["file"] for s in SKIP_JARS):
                print(f"skip duplicate-prone jar: {os.path.basename(info['file'])}")
                continue
            lib_jars.append(info["file"])
            continue
        name = os.path.basename(info["file"])[:-4]
        dest = os.path.join(aar_dir, name)
        with zipfile.ZipFile(info["file"]) as z:
            z.extractall(dest)
        lib_jars.append(os.path.join(dest, "classes.jar"))
        man = open(os.path.join(dest, "AndroidManifest.xml"),
                   encoding="utf-8", errors="ignore").read()
        pkg = re.search(r'package="([^"]+)"', man).group(1)
        lib_packages.append(pkg)
        res = os.path.join(dest, "res")
        if os.path.isdir(res) and os.listdir(res):
            out = os.path.join(BUILD, "compiled", name + ".zip")
            run([f"{BT}/aapt2", "compile", "--dir", res, "-o", out])
            res_zips.append(out)
    print(f"libs: {len(lib_jars)} jars, {len(lib_packages)} packages, "
          f"{len(res_zips)} res zips")

    # ---- 2. aapt2 compile app res ----
    app_res_zip = os.path.join(BUILD, "compiled", "app.zip")
    run([f"{BT}/aapt2", "compile", "--dir", os.path.join(APP, "res"),
         "-o", app_res_zip])

    # ---- 3. aapt2 link ----
    base_apk = os.path.join(BUILD, "app-base.apk")
    link = [f"{BT}/aapt2", "link",
            "-I", ANDROID_JAR,
            "--manifest", os.path.join(APP, "AndroidManifest.xml"),
            "--auto-add-overlay",
            "--min-sdk-version", "26",
            "--target-sdk-version", "34",
            "--version-code", "3",
            "--version-name", "1.0.2",
            "--java", os.path.join(BUILD, "gen"),
            "-o", base_apk]
    for pkg in sorted(set(lib_packages)):
        link += ["--extra-packages", pkg]
    for z in res_zips:
        link += ["-R", z]
    link += ["-R", app_res_zip]
    run(link)

    # ---- 4. BuildConfig.java (generated, contains the token) ----
    gen_pkg = os.path.join(BUILD, "gen_src", "com", "musehermes", "app")
    os.makedirs(gen_pkg, exist_ok=True)
    with open(os.path.join(gen_pkg, "BuildConfig.java"), "w") as f:
        f.write("package com.musehermes.app;\n"
                "public final class BuildConfig {\n"
                f"  public static final String POINTER_URL = {java_str(POINTER_URL)};\n"
                f"  public static final String BRIDGE_TOKEN = {java_str(token)};\n"
                "}\n")

    # ---- 5. javac: R.java + BuildConfig.java ----
    r_java = []
    for root, _, files in os.walk(os.path.join(BUILD, "gen")):
        r_java += [os.path.join(root, fn) for fn in files if fn.endswith(".java")]
    cp = ":".join([ANDROID_JAR] + lib_jars + [KOTLIN_STDLIB])
    run(["/home/hatch/jdk17/bin/javac",
         "-source", "17", "-target", "17", "-nowarn",
         "-cp", cp, "-d", os.path.join(BUILD, "classes")] +
        r_java + [os.path.join(gen_pkg, "BuildConfig.java")])

    # ---- 6. kotlinc: MainActivity.kt + MessageCheckReceiver.kt (v1.3.3)
    # + VoiceCallService.kt + CallActivity.kt (v1.3.9 live voice call) ----
    run([KOTLINC,
         os.path.join(APP, "java", "com", "musehermes", "app", "MainActivity.kt"),
         os.path.join(APP, "java", "com", "musehermes", "app", "MessageCheckReceiver.kt"),
         os.path.join(APP, "java", "com", "musehermes", "app", "VoiceCallService.kt"),
         os.path.join(APP, "java", "com", "musehermes", "app", "CallActivity.kt"),
         "-cp", cp + ":" + os.path.join(BUILD, "classes"),
         "-jvm-target", "17",
         "-d", os.path.join(BUILD, "classes")])

    # ---- 7. d8 dex (d8 needs a jar, not a raw classes dir) ----
    app_jar = os.path.join(BUILD, "app-classes.jar")
    run(["/home/hatch/jdk17/bin/jar", "cf", app_jar,
         "-C", os.path.join(BUILD, "classes"), "."])
    run([f"{BT35}/d8",
         "--min-api", "26",
         "--lib", ANDROID_JAR,
         "--output", os.path.join(BUILD, "dex"),
         app_jar] +
        lib_jars + [KOTLIN_STDLIB])

    # ---- 8. assemble APK: base + dex ----
    dex_files = sorted(f for f in os.listdir(os.path.join(BUILD, "dex"))
                       if f.endswith(".dex"))
    assert dex_files, "d8 produced no dex files"
    print("dex files:", dex_files)
    tmp_apk = os.path.join(BUILD, "app-unaligned.apk")
    shutil.copyfile(base_apk, tmp_apk)
    with zipfile.ZipFile(tmp_apk, "a", zipfile.ZIP_DEFLATED) as z:
        for d in dex_files:
            z.write(os.path.join(BUILD, "dex", d), d)

    # ---- 9. debug keystore (standard Android debug credentials) ----
    if not os.path.exists(KEYSTORE):
        run(["/home/hatch/jdk17/bin/keytool",
             "-genkeypair", "-keystore", KEYSTORE,
             "-storepass", "android", "-keypass", "android",
             "-alias", "androiddebugkey", "-keyalg", "RSA", "-keysize", "2048",
             "-validity", "10000",
             "-dname", "CN=Android Debug,O=Android,C=US"])

    aligned = os.path.join(BUILD, "app-aligned.apk")
    run([f"{BT35}/zipalign", "-f", "-p", "4", tmp_apk, aligned])
    run([f"{BT35}/apksigner", "sign",
         "--ks", KEYSTORE, "--ks-pass", "pass:android",
         "--key-pass", "pass:android", "--ks-key-alias", "androiddebugkey",
         "--out", OUT_APK, aligned])

    # ---- 10. verify ----
    run([f"{BT35}/apksigner", "verify", "--verbose", OUT_APK])
    badging = subprocess.run([f"{BT}/aapt", "dump", "badging", OUT_APK],
                             capture_output=True, text=True, env=ENV)
    print(badging.stdout)
    size = os.path.getsize(OUT_APK)
    sha = hashlib.sha256(open(OUT_APK, "rb").read()).hexdigest()
    print(f"APK size: {size} bytes ({size/1048576:.2f} MiB)")
    print(f"APK SHA-256: {sha}")
    # baked-value checks (booleans only — token value never printed)
    dex_bytes = b""
    with zipfile.ZipFile(OUT_APK) as z:
        for n in z.namelist():
            if n.endswith(".dex"):
                dex_bytes += z.read(n)
    print("dex contains POINTER_URL:", POINTER_URL.encode() in dex_bytes)
    # v1.3.3: the FIXED serveo domain is now baked ON PURPOSE as an
    # allowlist constant (FIXED_SERVEO_HOST) — it is the standing front
    # door, not a rotating tunnel URL. The rotating URL is still never
    # baked: it is resolved at runtime from POINTER_URL.
    print("dex contains fixed serveo host (expected True, allowlist):",
          b"serveousercontent.com" in dex_bytes)
    print("dex contains token bytes:", token.encode() in dex_bytes)
    # v1.3.3: no OpenRouter key material in the app — the bridge holds
    # the key server-side. ("openrouter" appears only in a source
    # comment, which never reaches dex; the check below proves it.)
    print("dex contains 'openrouter' (must be False):",
          b"openrouter" in dex_bytes)
    print("dex contains MessageCheckReceiver (must be True):",
          b"MessageCheckReceiver" in dex_bytes)
    print("dex contains POST_NOTIFICATIONS handling (must be True):",
          b"POST_NOTIFICATIONS" in dex_bytes)
    print("BUILD OK ->", OUT_APK)


if __name__ == "__main__":
    main()

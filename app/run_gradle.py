#!/usr/bin/env python3
"""Run Gradle for this project with the sandbox egress proxy + MITM truststore.

Parses the proxy live from $https_proxy at runtime (password rotates per
exec session — never hardcoded, never printed). Uses --no-daemon so the
JVM flags passed here apply to the actual build JVM.
Usage: run_gradle.py [gradle args...]
"""
import os
import subprocess
import sys
from urllib.parse import urlparse

PROJ = os.path.dirname(os.path.abspath(__file__))
GRADLE = os.path.expanduser("~/gradle/gradle-8.5/bin/gradle")

proxy = urlparse(os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY") or "")
host, port, user, pw = proxy.hostname, proxy.port, proxy.username, proxy.password
if not host:
    print("run_gradle: no https_proxy in environment", file=sys.stderr)
    sys.exit(2)

jvm = [
    "-Xmx1024m", "-XX:MaxMetaspaceSize=512m", "-Dfile.encoding=UTF-8",
    "-Djavax.net.ssl.trustStore=/home/hatch/Android/hatch-cacerts",
    "-Djavax.net.ssl.trustStorePassword=changeit",
    f"-Dhttp.proxyHost={host}", f"-Dhttp.proxyPort={port}",
    f"-Dhttps.proxyHost={host}", f"-Dhttps.proxyPort={port}",
    "-Dhttp.nonProxyHosts=localhost|127.0.0.1",
    "-Dhttps.nonProxyHosts=localhost|127.0.0.1",
    "-Djdk.http.auth.tunneling.disabledSchemes=",
]
if user:
    jvm += [f"-Dhttp.proxyUser={user}", f"-Dhttps.proxyUser={user}"]
if pw:
    jvm += [f"-Dhttp.proxyPassword={pw}", f"-Dhttps.proxyPassword={pw}"]

env = dict(os.environ)
env["JAVA_HOME"] = "/usr/lib/jvm/java-17-openjdk-amd64"
env["ANDROID_HOME"] = "/home/hatch/Android"
env["ANDROID_SDK_ROOT"] = "/home/hatch/Android"
env["GRADLE_OPTS"] = " ".join(jvm)
env["PATH"] = ("/home/hatch/Android/cmdline-tools/latest/bin:"
               "/home/hatch/Android/platform-tools:" + env.get("PATH", ""))
# Also pass proxy as Gradle systemProps so dependency downloads use them.
args = [GRADLE, "--no-daemon", "-p", PROJ]
for k, v in [
    ("systemProp.http.proxyHost", host), ("systemProp.http.proxyPort", str(port)),
    ("systemProp.https.proxyHost", host), ("systemProp.https.proxyPort", str(port)),
    ("systemProp.http.nonProxyHosts", "localhost|127.0.0.1"),
    ("systemProp.https.nonProxyHosts", "localhost|127.0.0.1"),
    ("systemProp.jdk.http.auth.tunneling.disabledSchemes", ""),
]:
    args.append(f"-D{k}={v}")
if user:
    args.append(f"-DsystemProp.http.proxyUser={user}")
    args.append(f"-DsystemProp.https.proxyUser={user}")
if pw:
    args.append(f"-DsystemProp.http.proxyPassword={pw}")
    args.append(f"-DsystemProp.https.proxyPassword={pw}")
args += sys.argv[1:]
# Never log the args (they contain the proxy password).
rc = subprocess.call(args, env=env)
sys.exit(rc)

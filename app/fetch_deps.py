#!/usr/bin/env python3
"""Minimal Maven POM resolver/downloader (curl-based, no Gradle needed).

Resolves the compile/runtime dependency closure of the given root artifacts
from Google Maven + Maven Central, downloads each .aar/.jar + .pom, and
writes deps.json. Skips optional/provided/test deps and kotlin-stdlib
(supplied by the kotlinc distribution).
"""
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "manual_deps")
os.makedirs(OUT, exist_ok=True)

GOOGLE = "https://dl.google.com/dl/android/maven2"
CENTRAL = "https://repo.maven.apache.org/maven2"

ROOTS = [
    ("androidx.core", "core-ktx", "1.13.1"),
    ("androidx.appcompat", "appcompat", "1.7.0"),
    ("androidx.swiperefreshlayout", "swiperefreshlayout", "1.1.0"),
    ("androidx.core", "core-splashscreen", "1.0.1"),
]

SKIP_COORDS = {
    ("org.jetbrains.kotlin", "kotlin-stdlib"),
    ("org.jetbrains.kotlin", "kotlin-stdlib-common"),
    ("org.jetbrains", "annotations"),
}


def repo_for(group):
    return GOOGLE if group.startswith("androidx.") else CENTRAL


def url(group, artifact, version, ext):
    base = repo_for(group)
    path = "/".join(group.split(".")) + f"/{artifact}/{version}/{artifact}-{version}.{ext}"
    return f"{base}/{path}"


def curl(url):
    r = subprocess.run(["curl", "-sL", "--max-time", "60", "-w", "\n%{http_code}",
                        url], capture_output=True)
    if b"\n" not in r.stdout:
        raise RuntimeError(f"empty response for {url}")
    body, code = r.stdout.rsplit(b"\n", 1)
    if code.decode() != "200":
        raise RuntimeError(f"HTTP {code.decode()} for {url}")
    return body


def fetch_text(group, artifact, version):
    return curl(url(group, artifact, version, "pom")).decode()


NS = "{http://maven.apache.org/POM/4.0.0}"


def text(el, tag):
    e = el.find(f"{NS}{tag}")
    return e.text.strip() if e is not None and e.text else None


def substitute(s, props):
    if s is None:
        return None
    for _ in range(10):
        m = re.search(r"\$\{([^}]+)\}", s)
        if not m:
            return s
        s = s.replace(m.group(0), props.get(m.group(1), m.group(0)))
    return s


def parse_pom(group, artifact, version):
    """Returns (properties dict, [(g,a,v,type,scope,optional)]) with parents resolved."""
    xml = fetch_text(group, artifact, version)
    root = ET.fromstring(xml)
    props = {}
    deps = []
    parent = root.find(f"{NS}parent")
    if parent is not None:
        pg, pa, pv = (text(parent, "groupId"), text(parent, "artifactId"),
                      text(parent, "version"))
        if pg and pa and pv:
            pprops, _ = parse_pom(pg, pa, pv)
            props.update(pprops)
    props_el = root.find(f"{NS}properties")
    if props_el is not None:
        for p in props_el:
            tag = p.tag.replace(NS, "")
            props[tag] = (p.text or "").strip()
    # dependencyManagement versions
    dm = {}
    dm_el = root.find(f"{NS}dependencyManagement/{NS}dependencies")
    if dm_el is not None:
        for d in dm_el.findall(f"{NS}dependency"):
            g, a, v = (substitute(text(d, "groupId"), props),
                       substitute(text(d, "artifactId"), props),
                       substitute(text(d, "version"), props))
            if g and a and v:
                dm[(g, a)] = v
    dep_el = root.find(f"{NS}dependencies")
    if dep_el is not None:
        for d in dep_el.findall(f"{NS}dependency"):
            g = substitute(text(d, "groupId"), props)
            a = substitute(text(d, "artifactId"), props)
            v = substitute(text(d, "version"), props) or dm.get((g, a))
            if v is not None:
                v = v.strip().strip("[]")  # version ranges like [1.7.0] -> exact
                v = v.split(",")[0].strip()
            typ = substitute(text(d, "type"), props) or "jar"
            scope = substitute(text(d, "scope"), props) or "compile"
            opt = text(d, "optional") == "true"
            if g and a and v:
                deps.append((g, a, v, typ, scope, opt))
    return props, deps


resolved = {}   # (g,a) -> (version, ext, local path)
queue = list(ROOTS)
seen_pom = set()

while queue:
    g, a, v = queue.pop(0)
    if (g, a) in SKIP_COORDS:
        continue
    if (g, a) in resolved:
        continue
    key = (g, a, v)
    if key in seen_pom:
        continue
    seen_pom.add(key)
    try:
        _, deps = parse_pom(g, a, v)
    except Exception as e:
        print(f"WARN: POM {g}:{a}:{v} failed: {e}", file=sys.stderr)
        continue
    # packaging: try aar first, then jar
    ext = None
    for cand in ("aar", "jar"):
        try:
            data = curl(url(g, a, v, cand))
            ext = cand
            break
        except Exception:
            continue
    if ext is None:
        print(f"WARN: no artifact for {g}:{a}:{v}", file=sys.stderr)
        continue
    fname = f"{g}__{a}__{v}.{ext}"
    path = os.path.join(OUT, fname)
    with open(path, "wb") as f:
        f.write(data)
    resolved[(g, a)] = (v, ext, path)
    print(f"OK {g}:{a}:{v} ({ext}, {len(data)} bytes)")
    for (dg, da, dv, typ, scope, opt) in deps:
        if opt or scope in ("provided", "test", "system"):
            continue
        if typ not in ("aar", "jar"):
            continue
        if (dg, da) in SKIP_COORDS:
            continue
        if (dg, da) not in resolved:
            queue.append((dg, da, dv))

manifest = {f"{g}:{a}": {"version": v, "type": e, "file": p}
            for (g, a), (v, e, p) in sorted(resolved.items())}
with open(os.path.join(OUT, "deps.json"), "w") as f:
    json.dump(manifest, f, indent=2)
print(f"TOTAL {len(manifest)} artifacts")

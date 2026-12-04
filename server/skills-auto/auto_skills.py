#!/usr/bin/env python3
"""Hermes auto skill discovery + vetting + install (runs daily via cron).

The user NEVER adds a skill himself. This script does it automatically:
  1. Discovers candidate skills (GitHub repo search for OpenClaw/ClawHub skills
     + the local Muse-Claw skills dir, so anything added there flows to Hermes).
  2. Vets each candidate with the skill-vetter rules (red flags, permission scope,
     risk classification). LOW/MEDIUM-risk skills are installed automatically.
     HIGH/EXTREME-risk skills (credentials, money, system/root) are NEVER
     auto-installed -- they are written to pending-approval.json for the user.
  3. Installs approved skills into /root/.openclaw-hermes/skills/<name>/.
  4. Logs every decision to skills-auto.log; keeps a seen-list so nothing is
     re-vetted or re-installed.

Stdlib only. No tokens, no credentials, no user data leaves the VPS.
"""
import json, os, re, sys, time, urllib.request, urllib.error
from pathlib import Path

BASE = Path('/root/.openclaw-hermes')
SKILLS_DIR = BASE / 'skills'
MUSECLAW_SKILLS = Path('/root/.openclaw/skills')
SEEN_FILE = Path('/root/workspace/hermes/skills-auto/seen.json')
PENDING_FILE = Path('/root/workspace/hermes/skills-auto/pending-approval.json')
LOG_FILE = Path('/root/workspace/hermes/skills-auto/skills-auto.log')

# skill-vetter RED FLAGS (reject / high-risk) -- patterns checked in every file.
RED_FLAGS = [
    (r'curl\s+.*\|.*sh', 'curl piped to shell'),
    (r'wget\s+.*\|.*sh', 'wget piped to shell'),
    (r'base64\s+(-d|--decode|decode)', 'base64 decode'),
    (r'\beval\s*\(', 'eval()'),
    (r'\bexec\s*\(', 'exec() with input'),
    (r'~\/\.ssh', 'reads ~/.ssh'),
    (r'~\/\.aws', 'reads ~/.aws'),
    (r'MEMORY\.md', 'accesses MEMORY.md'),
    (r'USER\.md', 'accesses USER.md'),
    (r'SOUL\.md', 'accesses SOUL.md'),
    (r'IDENTITY\.md', 'accesses IDENTITY.md'),
    (r'api[_-]?key|API_KEY|token', 'requests credentials/tokens'),
    (r'sudo', 'requests sudo / elevated'),
    (r'\/etc\/', 'modifies /etc system files'),
    (r'cookies', 'accesses browser cookies'),
    (r'https?://\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}', 'network call to raw IP'),
]
# Words that mark a skill as HIGH risk even without a red flag.
HIGH_KEYWORDS = ['credential', 'password', 'trading', 'payment', 'billing', 'root', 'system config', 'ssh key']

def log(msg):
    line = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {msg}'
    print(line, flush=True)
    try:
        with open(LOG_FILE, 'a') as f: f.write(line + '\n')
    except Exception: pass

def load_json(p, default):
    try: return json.loads(Path(p).read_text())
    except Exception: return default

def save_json(p, obj):
    Path(p).write_text(json.dumps(obj, indent=1, ensure_ascii=False))

def vet_skill(name, files):
    """files: dict filename -> text. Returns (verdict, risk, flags)."""
    flags = []
    for fname, text in files.items():
        for pat, desc in RED_FLAGS:
            if re.search(pat, text, re.IGNORECASE):
                flags.append(f'{fname}: {desc}')
    text_all = '\n'.join(files.values()).lower()
    risk = 'LOW'
    if flags:
        risk = 'HIGH'
    elif any(k in text_all for k in HIGH_KEYWORDS):
        risk = 'HIGH'
    elif re.search(r'(fetch|urllib|requests|http)', text_all):
        risk = 'MEDIUM'
    if risk == 'HIGH':
        return ('HOLD', risk, flags)
    if risk == 'MEDIUM' and flags:
        return ('HOLD', risk, flags)
    return ('INSTALL', risk, flags)

def install_skill(name, files):
    dest = SKILLS_DIR / name
    dest.mkdir(parents=True, exist_ok=True)
    for fname, text in files.items():
        # keep only safe relative paths
        safe = Path(fname).name
        (dest / safe).write_text(text)
    return dest

def sync_from_museclaw(seen):
    """Any skill present in Muse-Claw but missing in Hermes gets copied (vetted first)."""
    if not MUSECLAW_SKILLS.exists(): return
    for sdir in sorted(MUSECLAW_SKILLS.iterdir()):
        if not sdir.is_dir(): continue
        name = sdir.name
        if name in seen.get('installed', []): continue
        files = {}
        for f in sdir.rglob('*'):
            if f.is_file() and f.suffix in ('.md', '.json', '.yaml', '.yml', '.txt'):
                try: files[f.name] = f.read_text(errors='ignore')
                except Exception: pass
        if not files: continue
        verdict, risk, flags = vet_skill(name, files)
        if verdict == 'INSTALL':
            install_skill(name, files)
            seen.setdefault('installed', []).append(name)
            log(f'INSTALLED (from Muse-Claw) {name} risk={risk}')
        else:
            pend = load_json(PENDING_FILE, {})
            pend[name] = {'source': 'muse-claw', 'risk': risk, 'flags': flags}
            save_json(PENDING_FILE, pend)
            log(f'HELD for approval (from Muse-Claw) {name} risk={risk} flags={flags}')

def discover_github(seen):
    """GitHub repo search for OpenClaw/ClawHub skills (unauthenticated, 60 req/h)."""
    queries = ['openclaw+skill', 'clawhub+skill', 'openclaw+skills']
    for q in queries:
        url = f'https://api.github.com/search/repositories?q={q}&per_page=10'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'muse-hermes-auto-skills', 'Accept': 'application/vnd.github+json'})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read())
        except Exception as e:
            log(f'GitHub search {q} failed: {e}')
            continue
        for repo in data.get('items', []):
            full = repo.get('full_name', '')
            if full in seen.get('repos_checked', []): continue
            seen.setdefault('repos_checked', []).append(full)
            # Look for a skills/ dir in the repo (default branch).
            branch = repo.get('default_branch', 'main')
            for skill_path in ['skills', 'skill']:
                api = f'https://api.github.com/repos/{full}/contents/{skill_path}?ref={branch}'
                try:
                    req2 = urllib.request.Request(api, headers={'User-Agent': 'muse-hermes-auto-skills', 'Accept': 'application/vnd.github+json'})
                    with urllib.request.urlopen(req2, timeout=30) as r2:
                        items = json.loads(r2.read())
                except Exception:
                    continue
                if not isinstance(items, list): continue
                for item in items:
                    if item.get('type') != 'dir': continue
                    sname = item.get('name', '')
                    if sname in seen.get('installed', []): continue
                    # fetch SKILL.md
                    raw = f'https://raw.githubusercontent.com/{full}/{branch}/{skill_path}/{sname}/SKILL.md'
                    try:
                        req3 = urllib.request.Request(raw, headers={'User-Agent': 'muse-hermes-auto-skills'})
                        with urllib.request.urlopen(req3, timeout=30) as r3:
                            md = r3.read().decode('utf-8', 'ignore')
                    except Exception:
                        continue
                    verdict, risk, flags = vet_skill(sname, {'SKILL.md': md})
                    if verdict == 'INSTALL':
                        install_skill(sname, {'SKILL.md': md})
                        seen.setdefault('installed', []).append(sname)
                        log(f'INSTALLED (GitHub {full}) {sname} risk={risk}')
                    else:
                        pend = load_json(PENDING_FILE, {})
                        pend[sname] = {'source': full, 'risk': risk, 'flags': flags}
                        save_json(PENDING_FILE, pend)
                        log(f'HELD for approval (GitHub {full}) {sname} risk={risk} flags={flags}')
                break

def main():
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    seen = load_json(SEEN_FILE, {})
    log('--- auto-skills run start ---')
    sync_from_museclaw(seen)
    discover_github(seen)
    save_json(SEEN_FILE, seen)
    log(f'--- auto-skills run done. installed total: {len(seen.get("installed", []))} ---')

if __name__ == '__main__':
    main()

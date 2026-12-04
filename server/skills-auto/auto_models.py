#!/usr/bin/env python3
"""Hermes auto OpenRouter model watch (runs every 6 hours via cron).

The user NEVER updates the model list himself. This script does it automatically:
  1. Fetches the LIVE OpenRouter catalog (https://openrouter.ai/api/v1/models)
     -- the exact list on https://openrouter.ai/models, all of them.
  2. Compares it to the known list (known_models.json).
  3. DETECTS every new model (in the live list, not in the known list):
     logs it, records its first-seen date, and adds it to the known list.
  4. Writes new_models.json (models first seen in the last 30 days) so the
     app's OpenRouter picker can badge them as NEW.
  5. Also logs models that disappeared from the live list (removed/renamed).

The app's picker itself reads the LIVE catalog on every open
(/api/models/list fetches OpenRouter directly), so a new model is usable
in chat the moment it appears -- this script is the detection + record.
Stdlib only. No tokens, no credentials, no user data leaves the VPS.
"""
import json, time, urllib.request
from pathlib import Path

BASE = Path('/root/workspace/hermes/skills-auto')
KNOWN_FILE = BASE / 'known_models.json'
NEW_FILE = Path('/root/workspace/hermes/bridge/data/new_models.json')
LOG_FILE = BASE / 'models-auto.log'
OR_MODELS_URL = 'https://openrouter.ai/api/v1/models'
NEW_WINDOW_DAYS = 30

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
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, indent=1, ensure_ascii=False))

def main():
    log('--- auto-models run start ---')
    try:
        req = urllib.request.Request(OR_MODELS_URL, headers={'User-Agent': 'muse-hermes-auto-models'})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except Exception as e:
        log(f'FAILED to fetch live catalog: {e}')
        return
    live = data.get('data', [])
    live_ids = {m.get('id') for m in live if m.get('id')}
    log(f'live catalog: {len(live_ids)} models')
    known = load_json(KNOWN_FILE, {})
    now = time.strftime('%Y-%m-%d %H:%M:%S')
    today = time.strftime('%Y-%m-%d')
    new_models = []
    for m in live:
        mid = m.get('id')
        if not mid: continue
        if mid not in known:
            known[mid] = {'name': m.get('name', mid), 'first_seen': today,
                          'created': m.get('created'), 'context': m.get('context_length')}
            new_models.append(mid)
            log(f'NEW MODEL detected: {mid} ({m.get("name", "")})')
    removed = [mid for mid in known if mid not in live_ids]
    for mid in removed:
        log(f'REMOVED from live catalog: {mid} (kept in known list as historical)')
    save_json(KNOWN_FILE, known)
    # New-models file (last 30 days) for the app picker badge.
    cutoff = time.time() - NEW_WINDOW_DAYS * 86400
    recent = []
    for mid, info in known.items():
        try:
            ts = time.mktime(time.strptime(info.get('first_seen', '2000-01-01'), '%Y-%m-%d'))
        except Exception:
            continue
        if ts >= cutoff:
            recent.append({'id': mid, 'name': info.get('name', mid), 'first_seen': info.get('first_seen')})
    recent.sort(key=lambda x: x.get('first_seen', ''), reverse=True)
    save_json(NEW_FILE, {'updated': now, 'count': len(recent), 'models': recent})
    log(f'--- auto-models run done. new: {len(new_models)}, removed: {len(removed)}, total known: {len(known)} ---')

if __name__ == '__main__':
    main()

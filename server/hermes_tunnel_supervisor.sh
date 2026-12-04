#!/usr/bin/env bash
# Hermes serveo tunnel supervisor (VPS) — the Hermes counterpart of the
# Muse-Claw tunnel_supervisor.sh. Exposes the Hermes nginx (:8444) on a FIXED
# serveo subdomain: https://musehermes.serveousercontent.com/
# (the same fixed-link mechanism as the first app's museclaw.serveousercontent.com).
#
# Serveo expires the port forwarding ~10 min after ssh starts while the ssh
# session stays alive -- the URL goes dead but ssh never exits, so a plain
# `wait` never heals it. This supervisor health-checks the public URL every
# 60 s; 2 consecutive failures kill ssh so the loop restarts with a fresh
# forwarding (the subdomain stays "musehermes" because ssh -R requests it).
# Run as a systemd service (hermes-tunnel.service). Restart=no (no-auto-restart rule).
set -u
URL="https://musehermes.serveousercontent.com"
LOCAL_PORT=8444
SUBDOMAIN="musehermes"
LOG="/root/workspace/hermes/tunnel.log"
FAIL=0

stamp() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "$(stamp) $1" >> "$LOG"; }

mkdir -p /root/workspace/hermes
touch "$LOG"
log "hermes tunnel supervisor started (fixed link: $URL -> localhost:$LOCAL_PORT)"

while true; do
    # Start the serveo tunnel (requests the fixed subdomain).
    log "starting serveo tunnel ($SUBDOMAIN -> :$LOCAL_PORT)"
    setsid nohup ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=30 \
        -R "$SUBDOMAIN:443:localhost:$LOCAL_PORT" serveo.net \
        > /root/workspace/hermes/tunnel-ssh.log 2>&1 < /dev/null &
    SSH_PID=$!
    # Wait for the forwarding to come up (up to 60 s).
    UP=0
    for i in $(seq 1 12); do
        sleep 5
        code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null || echo 000)
        if [ "$code" = "200" ]; then UP=1; break; fi
    done
    if [ "$UP" = "1" ]; then
        log "tunnel UP: $URL (healthz 200)"
    else
        log "tunnel did NOT come up (healthz never 200); restarting"
        kill "$SSH_PID" 2>/dev/null || true
        sleep 5
        continue
    fi
    # Health-check loop: 2 consecutive failures -> kill ssh, restart.
    FAIL=0
    while kill -0 "$SSH_PID" 2>/dev/null; do
        sleep 60
        code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null || echo 000)
        if [ "$code" = "200" ]; then
            FAIL=0
        else
            FAIL=$((FAIL + 1))
            log "healthz $code (fail $FAIL/2)"
            if [ "$FAIL" -ge 2 ]; then
                log "tunnel dead (2 consecutive failures); killing ssh to restart"
                kill "$SSH_PID" 2>/dev/null || true
                sleep 3
                break
            fi
        fi
    done
    sleep 3
done

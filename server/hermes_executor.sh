#!/usr/bin/env bash
# Hermes server-control executor (VPS) — the Hermes counterpart of the
# Muse-Claw server_control_executor.sh. Reads commands the muse_Hermes app
# (via the Hermes bridge) writes to /root/workspace/hermes/server-command.txt
# and executes them against the HERMES services only (never Muse-Claw's).
#
# Commands: stop | start | restart | qr
#   restart-gateway | restart-bridge | restart-proxy | restart-llama
#   stop-gateway | start-gateway | stop-bridge | start-bridge
#   stop-proxy | start-proxy | stop-llama | start-llama
# - stop: create server-stopped flag, stop all four Hermes services.
# - start: remove flag, start all four Hermes services.
# - restart: stop all, remove flag, start all (llama first, then proxy,
#   gateway, bridge -- the gateway needs llama up to answer).
# - restart-*: restart just that one service.
# - qr: start the WhatsApp QR script (renders to the Hermes QR PNG).
# Run as a systemd service (hermes-executor.service) that polls every 3 s.
# Restart=no everywhere (the user's permanent no-auto-restart rule).
set -u
BASE=/root/workspace/hermes
CMD_FILE="$BASE/server-command.txt"
RESULT_FILE="$BASE/server-command-result.txt"
FLAG_FILE="$BASE/server-stopped"
LOG="$BASE/executor.log"
QR_SCRIPT="/root/workspace/custom-connectors/custom.openclaw/bin/whatsapp_qr.mjs"
QR_PNG="$BASE/whatsapp-qr.png"

stamp() { date '+%Y-%m-%d %H:%M:%S'; }
note() { echo "$(stamp) $1" >> "$LOG"; echo "$(stamp) $1" > "$RESULT_FILE"; }
log() { echo "$(stamp) $1" >> "$LOG"; }

start_one() { # $1 = unit
    systemctl start "$1" 2>>"$LOG" && log "started $1" || log "FAILED to start $1"
}
stop_one() { # $1 = unit
    systemctl stop "$1" 2>>"$LOG" && log "stopped $1" || log "FAILED to stop $1"
}
restart_one() { # $1 = unit
    systemctl restart "$1" 2>>"$LOG" && log "restarted $1" || log "FAILED to restart $1"
}

start_all() {
    rm -f "$FLAG_FILE"
    start_one hermes-llama.service
    start_one hermes-proxy.service
    start_one hermes-gateway.service
    start_one hermes-bridge.service
}
stop_all() {
    touch "$FLAG_FILE"
    stop_one hermes-bridge.service
    stop_one hermes-gateway.service
    stop_one hermes-proxy.service
    stop_one hermes-llama.service
}

do_qr() {
    # Hermes' OWN WhatsApp QR (separate creds dir + separate PNG).
    # Kill any stale QR run first, then start fresh (setsid so it survives).
    pkill -f "whatsapp_qr.mjs" 2>/dev/null || true
    sleep 1
    setsid nohup node "$QR_SCRIPT" --profile hermes --qr-png "$QR_PNG" \
        > /tmp/wa_qr_hermes.log 2>&1 < /dev/null &
    log "QR script started (Hermes, png=$QR_PNG)"
}

mkdir -p "$BASE"
touch "$LOG"
log "hermes executor started (polling $CMD_FILE)"

while true; do
    if [ -f "$CMD_FILE" ]; then
        cmd=$(head -n 1 "$CMD_FILE" | tr -d '\r' | xargs)
        rm -f "$CMD_FILE"
        log "command: $cmd"
        case "$cmd" in
            restart)
                stop_all
                sleep 2
                start_all
                note "restart done (Hermes services restarted)"
                ;;
            stop)
                stop_all
                note "stop done (Hermes services stopped)"
                ;;
            start)
                start_all
                note "start done (Hermes services started)"
                ;;
            restart-gateway) restart_one hermes-gateway.service; note "restart-gateway done" ;;
            restart-bridge)  restart_one hermes-bridge.service;  note "restart-bridge done" ;;
            restart-proxy)   restart_one hermes-proxy.service;   note "restart-proxy done" ;;
            restart-llama)   restart_one hermes-llama.service;   note "restart-llama done" ;;
            stop-gateway)    stop_one hermes-gateway.service;    note "stop-gateway done" ;;
            start-gateway)   start_one hermes-gateway.service;   note "start-gateway done" ;;
            stop-bridge)     stop_one hermes-bridge.service;     note "stop-bridge done" ;;
            start-bridge)    start_one hermes-bridge.service;    note "start-bridge done" ;;
            stop-proxy)      stop_one hermes-proxy.service;      note "stop-proxy done" ;;
            start-proxy)     start_one hermes-proxy.service;     note "start-proxy done" ;;
            stop-llama)      stop_one hermes-llama.service;      note "stop-llama done" ;;
            start-llama)     start_one hermes-llama.service;     note "start-llama done" ;;
            qr)              do_qr; note "qr started (Hermes QR rendering)" ;;
            *)
                log "unknown command: $cmd"
                note "unknown command: $cmd"
                ;;
        esac
    fi
    sleep 3
done

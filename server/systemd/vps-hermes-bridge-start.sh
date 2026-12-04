#!/bin/bash
set -u
export HOME=/root
export PATH="/root/.local/bin:/usr/local/bin:/usr/bin:/bin"
# The bridge's CLI calls (gateway team chat) authenticate to the Hermes
# gateway with this token. Read from the Hermes token file (0600); the CLI
# does not read the file on its own for the hermes profile, so the env var
# is how the bridge's children get it. Never print or log the value.
if [ -f /root/.openclaw-hermes/.gateway-token ]; then
  export OPENCLAW_GATEWAY_TOKEN="$(cat /root/.openclaw-hermes/.gateway-token)"
fi
exec /usr/bin/python3 /root/workspace/hermes/bridge/bridge.py

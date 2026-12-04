#!/bin/bash
export HOME=/root
export OPENCLAW_GATEWAY_TOKEN=GENERATE_A_TOKEN_AND_PUT_IT_HERE
export NODE_OPTIONS="--max-old-space-size=10200"
exec /usr/bin/openclaw --profile hermes gateway run

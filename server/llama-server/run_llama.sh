#!/bin/bash
# Hermes llama-server wrapper: serves ONE local Hermes model at a time under
# the fixed alias 'hermes-local' (so the gateway primary never changes and
# switching models is only a llama-server restart -- no gateway restart).
# Reads the current model from the bridge's current_local_model.json.
set -u
export HOME=/root
BIN=/root/workspace/hermes/llama.cpp/build/bin/llama-server
MODELS=/root/workspace/hermes/models
STATE=/root/workspace/hermes/bridge/data/current_local_model.json
TEMPLATES=/root/workspace/hermes/llama.cpp/models/templates
ID=$(python3 -c "import json; print(json.load(open('')).get('id','hermes-3-llama-3.2-3b'))" 2>/dev/null || echo hermes-3-llama-3.2-3b)
case "$ID" in
  hermes-3-llama-3.2-3b) GGUF=Hermes-3-Llama-3.2-3B.Q4_K_M.gguf; CTX=16384; TEMP=0.8; PAR=2; EXTRA="--batch-size 2048" ;;
  hermes-3-llama-3.1-8b) GGUF=Hermes-3-Llama-3.1-8B.Q4_K_M.gguf; CTX=16384; TEMP=0.8; PAR=1; EXTRA="--batch-size 1024" ;;
  hermes-2-pro-mistral-7b) GGUF=Hermes-2-Pro-Mistral-7B.Q4_K_M.gguf; CTX=8192; TEMP=0.8; PAR=1; EXTRA="--batch-size 1024" ;;
  hermes-4-14b) GGUF=Hermes-4-14B_Q4_k_m.gguf; CTX=32768; TEMP=0.6; PAR=1; EXTRA="--reasoning-format deepseek --top-p 0.95 --top-k 20 --batch-size 512" ;;
  deephermes-3-8b) GGUF=DeepHermes-3-Llama-3-8B-q6.gguf; CTX=16384; TEMP=0.8; PAR=1; EXTRA="--reasoning-format deepseek --batch-size 1024" ;;
  *) GGUF=Hermes-3-Llama-3.2-3B.Q4_K_M.gguf; CTX=16384; TEMP=0.8; PAR=2; EXTRA="--batch-size 2048" ;;
esac
# Tool-use chat template, when llama.cpp ships it (skip if absent).
TPL=""
case "$ID" in
  hermes-3-llama-3.1-8b) [ -f "$TEMPLATES/NousResearch-Hermes-3-Llama-3.1-8B-tool_use.jinja" ] && TPL="--chat-template-file $TEMPLATES/NousResearch-Hermes-3-Llama-3.1-8B-tool_use.jinja" ;;
  hermes-2-pro-mistral-7b) [ -f "$TEMPLATES/NousResearch-Hermes-2-Pro-Mistral-7B-tool_use.jinja" ] && TPL="--chat-template-file $TEMPLATES/NousResearch-Hermes-2-Pro-Mistral-7B-tool_use.jinja" ;;
esac
echo "llama-server: model=$ID gguf=$GGUF ctx=$CTX" >> /root/workspace/hermes/llama-server/llama.log
exec "$BIN" --host 127.0.0.1 --port 18801 --alias hermes-local -m "$MODELS/$GGUF" --jinja --ctx-size $CTX --parallel $PAR -ngl 0 -t 6 --temp $TEMP $TPL $EXTRA

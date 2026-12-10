#!/usr/bin/env bash
# Reasoning effort sweep on all 50 scenarios. Medium comes from run_all.sh (results/ergo-layer.jsonl).
set -euo pipefail
cd "$(dirname "$0")"
for e in low high xhigh max; do
  .venv/bin/python run_bedrock_eval.py --backend bedrock-chat --model us.amazon.ergo-1.0 --region "${REGION:-us-east-1}" \
    --run "ergo-layer-$e" --config layer --effort "$e"
done

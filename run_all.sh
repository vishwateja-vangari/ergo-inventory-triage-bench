#!/usr/bin/env bash
# Reruns everything behind the published tables: setups A and B at medium effort, then setup B
# at the other four effort levels. 300 triages, about $4.50 at US-profile prices. It overwrites
# the files in results/; git restores them.
#
# On 2026-12-10 the four sweep levels first ran as a 10-scenario pilot (--per-class 2, now in
# results/pilot-10/) and then on all 50 scenarios with run_sweep.sh.
set -euo pipefail
cd "$(dirname "$0")"
run() { .venv/bin/python run_bedrock_eval.py --backend bedrock-chat --model us.amazon.ergo-1.0 --region "${REGION:-us-east-1}" "$@"; }
run --run ergo-raw --config raw --effort medium
run --run ergo-layer --config layer --effort medium
./run_sweep.sh

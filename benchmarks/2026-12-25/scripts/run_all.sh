#!/usr/bin/env bash
# Master benchmark runner — phases run sequentially (server is parallel=1).
# Each phase logs to data/run.log; a failing phase does not stop the rest.
set -u
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1
mkdir -p data
PY=$(command -v python3)

run_phase() {
  local script="$1"
  echo "=== START $script $(date -Is) ===" | tee -a data/run.log
  "$PY" "scripts/$script" 2>&1 | tee -a data/run.log
  local code=${PIPESTATUS[0]}
  echo "=== EXIT $script code=$code $(date -Is) ===" | tee -a data/run.log
}

run_phase phase0_baseline.py
run_phase phase1_inference.py
run_phase phase2_sustained.py
run_phase phase3_longctx.py
run_phase phase4_reasoning.py
run_phase phase5_swe.py
"$PY" scripts/aggregate.py 2>&1 | tee -a data/run.log
echo "=== ALL DONE $(date -Is) ===" | tee -a data/run.log

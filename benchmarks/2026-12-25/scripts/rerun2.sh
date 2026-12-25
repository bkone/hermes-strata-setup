#!/usr/bin/env bash
# Final phase-1 re-run. The 180 s buffer guarantees the benchmarking agent's
# own turn (and its trailing inference) is fully finished before any request
# is measured — the parallelism-1 server serializes agent inference ahead of
# benchmark requests, which contaminated the previous two attempts' short
# profile (TTFT 9-21 s instead of ~1 s).
set -u
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1
PY=$(command -v python3)

echo "=== RERUN2: quiet buffer 180s $(date -Is) ===" | tee -a data/run.log
sleep 180
echo "--- phase1 (clean, isolated) ---" | tee -a data/run.log
"$PY" scripts/phase1_inference.py 2>&1 | tee -a data/run.log
"$PY" scripts/aggregate.py 2>&1 | tee -a data/run.log
echo "=== RERUN2 DONE $(date -Is) ===" | tee -a data/run.log

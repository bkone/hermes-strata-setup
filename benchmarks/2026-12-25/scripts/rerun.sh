#!/usr/bin/env bash
# Clean re-runs after the first full pass:
#  - phase1: first pass overlapped agent inference (contaminated TTFTs)
#  - phase4: scorer fixed (case-insensitive + first-line tier)
#  - phase5 offbyone: harness test expectations fixed (were impossible to pass)
set -u
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1
PY=$(command -v python3)

echo "=== RERUN START $(date -Is) ===" | tee -a data/run.log
echo "--- phase1 (clean) ---" | tee -a data/run.log
"$PY" scripts/phase1_inference.py 2>&1 | tee -a data/run.log
echo "--- phase4 (fixed scorer) ---" | tee -a data/run.log
"$PY" scripts/phase4_reasoning.py 2>&1 | tee -a data/run.log
echo "--- phase5 offbyone (fixed test) ---" | tee -a data/run.log
"$PY" scripts/phase5_swe.py --only offbyone 2>&1 | tee -a data/run.log
"$PY" scripts/aggregate.py 2>&1 | tee -a data/run.log
echo "=== RERUN DONE $(date -Is) ===" | tee -a data/run.log

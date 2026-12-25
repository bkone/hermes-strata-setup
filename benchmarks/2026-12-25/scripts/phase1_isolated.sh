#!/usr/bin/env bash
# Phase 1 with server-side isolation: waits until the Strata engine log has
# been quiet for QUIET_NEEDED seconds before measuring. This absorbs any
# concurrent workload (e.g. gateway/Conduit session processing of a large
# conversation) that would otherwise queue ahead of benchmark requests on the
# parallelism-1 server — the cause of the 16-100 s short-prompt TTFTs seen in
# earlier runs even while the benchmarking agent was idle.
set -u
cd "$(dirname "$0")/.."
export PYTHONUNBUFFERED=1
PY=$(command -v python3)
LOG=/home/bk/.local/state/strata/launch/qwen4-compact-1m.engine.log
QUIET_NEEDED=180
POLL=10
MAXWAIT=2700

last_size=$(stat -c %s "$LOG" 2>/dev/null || echo 0)
quiet=0
waited=0
echo "=== ISOLATED PHASE1: waiting for server quiet $(date -Is) ===" | tee -a data/run.log
while [ "$quiet" -lt "$QUIET_NEEDED" ] && [ "$waited" -lt "$MAXWAIT" ]; do
  sleep "$POLL"
  waited=$((waited + POLL))
  cur=$(stat -c %s "$LOG" 2>/dev/null || echo 0)
  if [ "$cur" != "$last_size" ]; then
    last_size=$cur
    quiet=0
    echo "=== engine log active (size $cur); quiet timer reset, waited ${waited}s $(date -Is) ===" | tee -a data/run.log
  else
    quiet=$((quiet + POLL))
  fi
done
echo "=== quiet for ${quiet}s after ${waited}s wait — starting phase 1 $(date -Is) ===" | tee -a data/run.log
"$PY" scripts/phase1_inference.py 2>&1 | tee -a data/run.log
"$PY" scripts/aggregate.py 2>&1 | tee -a data/run.log
echo "=== ISOLATED PHASE1 DONE $(date -Is) ===" | tee -a data/run.log

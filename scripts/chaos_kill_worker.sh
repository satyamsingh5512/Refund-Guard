#!/usr/bin/env bash
# Exactly-once crash test.
#
# Sends N refund tickets (half auto-approved, half approved by a human through the API), kills the worker
# at random moments while they run, restarts it, then checks that every ticket has exactly one refund and
# the ledger balances. The worker also runs with CHAOS_CRASH_AFTER_REFUND_RATE, so it sometimes exits
# right after the payments service committed a refund but before Temporal recorded the result: the most
# dangerous moment for a double refund.
#
# The worker must use the stub agent (LLM_PROVIDER=stub) so the test exercises the workflow and payments
# service, not model quality, and costs nothing.
#
# Docker Compose (default):
#   docker compose -f docker-compose.yml -f docker-compose.chaos.yml up -d --build
#   scripts/chaos_kill_worker.sh 100
# Anything else: set KILL_WORKER and START_WORKER to shell commands.
set -euo pipefail
cd "$(dirname "$0")/.."

N=${1:-100}
KILL_WORKER=${KILL_WORKER:-"docker compose kill -s SIGKILL worker"}
START_WORKER=${START_WORKER:-"docker compose -f docker-compose.yml -f docker-compose.chaos.yml up -d worker"}
TIMEOUT_S=${TIMEOUT_S:-900}
PY=${PY:-python3}
export APPROVER_USER=${APPROVER_USER:-asha} APPROVER_PASSWORD=${APPROVER_PASSWORD:?set APPROVER_PASSWORD}

echo "== setup: $N tickets"
$PY scripts/chaos_helper.py setup "$N"
$PY scripts/chaos_helper.py submit

kills=0
start=$(date +%s)
while true; do
  sleep "$(( RANDOM % 7 + 4 ))"
  echo "== kill worker (kill #$((kills + 1)))"
  eval "$KILL_WORKER" >/dev/null 2>&1 || true
  kills=$((kills + 1))
  sleep "$(( RANDOM % 3 + 1 ))"
  eval "$START_WORKER" >/dev/null 2>&1
  $PY scripts/chaos_helper.py approve || true
  if $PY scripts/chaos_helper.py status; then
    break
  fi
  if (( $(date +%s) - start > TIMEOUT_S )); then
    echo "timed out waiting for tickets to finish"
    break
  fi
done

# Make sure a worker is running at the end (it may have exited on a chaos crash).
eval "$START_WORKER" >/dev/null 2>&1 || true
echo "== worker kills: $kills"
echo "== verify"
$PY scripts/chaos_helper.py verify

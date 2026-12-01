#!/usr/bin/env bash
# Run the load-test scenarios headless and write CSVs to evals/results/load_raw/.
#
# Local (starts its own uvicorn on :8200 against apex_load, stops it afterwards):
#     evals/load/run_scenarios.sh
# Remote (no server started; e.g. the Render staging URL):
#     HOST=https://apex-api.onrender.com evals/load/run_scenarios.sh smoke load
#
# Scenarios (pass names to run a subset): smoke capacity load stress spike single
set -uo pipefail
cd "$(dirname "$0")/../.."
OUT=evals/results/load_raw
mkdir -p "$OUT"
SCEN=("$@")
[ ${#SCEN[@]} -eq 0 ] && SCEN=(smoke capacity load stress spike single)
WORKERS="${WORKERS:-4}"
PORT="${PORT:-8200}"
LOCUST=".venv/bin/locust -f evals/load/locustfile.py --headless --only-summary"

start_server() {  # $1 = worker count
  [ -n "${HOST:-}" ] && return
  . evals/load/env.sh
  .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "$PORT" --workers "$1" \
    --log-level warning > "$OUT/server_w$1.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/docs" && break; sleep 0.5; done
}
stop_server() {
  [ -n "${SERVER_PID:-}" ] && kill "$SERVER_PID" 2>/dev/null && wait "$SERVER_PID" 2>/dev/null
  SERVER_PID=""
}
trap stop_server EXIT
H="${HOST:-http://127.0.0.1:$PORT}"

run() {  # name users spawn_rate duration
  echo "== $1: $2 users, spawn $3/s, $4 against $H"
  $LOCUST --host "$H" -u "$2" -r "$3" -t "$4" --csv "$OUT/$1" --csv-full-history \
    --scenario "$1" > "$OUT/$1.log" 2>&1
  tail -4 "$OUT/$1.log" | head -2
}

needs_multi=0
for s in "${SCEN[@]}"; do [ "$s" != single ] && needs_multi=1; done
if [ $needs_multi -eq 1 ]; then
  start_server "$WORKERS"
  for s in "${SCEN[@]}"; do
    case $s in
      smoke) run smoke 5 5 1m ;;
      load) run load 50 5 5m ;;
      capacity)  # find the largest user count inside the SLO
        for u in 15 30; do run "cap_$u" "$u" 5 2m; done ;;
      stress)  # stepwise ramp; each step is a separate CSV so the breaking point is visible
        for u in 100 150 200 300; do run "stress_$u" "$u" 20 2m; done ;;
      spike) run spike 200 100 2m ;;  # 0 -> 200 users in 2 s
    esac
  done
  stop_server
fi
for s in "${SCEN[@]}"; do
  if [ "$s" = single ]; then  # same 50-user load on one worker process, for comparison
    start_server 1
    run single_w1_50 50 5 2m
    stop_server
  fi
done

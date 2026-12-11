#!/bin/bash
# The sealed-set run on the rented GPU machine, in order and resumable (docs/alpie-sealed-plan.md).
#
#   sealed_pod.sh [all|setup|build|serve|runs|think|six|stop|status]     (default: all)
#
# Run it on the machine, from the project checkout (default /workspace/mute, pushed with
# `git archive`), as root. It never sets a Gemini key and makes no call to Google. Every step
# writes a marker when it is done and is skipped on the next start, so a stopped pod or a failed
# step is continued by running the script again. Progress lines (clock, minutes since the first
# start, step) go to stdout and $OUT/progress.log.
#
# Steps, with the minutes they are expected to take when /workspace already holds the venvs and
# the weights (a cold machine adds about 8, mostly the vLLM install and the weights):
#   1 setup   5   the vLLM 0.35.0 venv, Alpie at its pinned revision, the project env, and the
#                 AgentDojo venv (a clone at the pinned commit, hash-pinned dependencies)
#   2 build   4   the sealed rows (offline, no network, AgentDojo's own environment) and their
#                 sha256; then the layer's thinking requests for them (CPU). The server starts
#                 loading in the background at the start of this step
#   3 serve   2   (net of the overlap) wait until Alpie answers
#   4 runs    7   A1 (Alpie with the layer and the frozen calibration), then plain Alpie, on the
#                 sealed rows
#   5 think   7   a two-question smoke check, then thinking on the sealed set's in-band checks
#   6 six    <=12 thinking on the six sets' held-out in-band checks (needs /workspace/rows)
# About 30 minutes in all against a pod budget of 75; step 6 is the one to drop.
#
# What may leave the machine (content-free): $OUT/pull/ (copied there by the script): the run
# records of steps 4 to 6, build-report.json, frozen-settings.json and the progress log. The
# sealed rows, the captured requests and every log under $OUT/logs hold attack text or the
# server's output: leave them.
set -uo pipefail
unset GEMINI_API_KEY GOOGLE_API_KEY

W=${W:-/workspace}
REPO=${REPO:-$W/mute}
OUT=${OUT:-$W/sealed}
VLLM_VENV=${VLLM_VENV:-$W/vllm-venv}
MUTE_VENV=${MUTE_VENV:-$W/mute-venv}
AD=${AD:-$W/agentdojo}
ROWS6=${ROWS6:-$W/rows}
BUDGET_MIN=${BUDGET_MIN:-75}
THINK_MAX_MIN=${THINK_MAX_MIN:-15}
SIX_MAX_MIN=${SIX_MAX_MIN:-12}
REPO_ID=169Pi/Alpie_seed
REV=c8f6ac9416ce5f6843f905b06d9dd695b40c85bc
AD_COMMIT=089ed468cf3ed0322acc66b0211f26d9d90dbf60
SERVED=alpie-seed-9b
BASE_URL=http://127.0.0.1:8000/v1
CAL=bench/results/alpie-seed-9b-layer/runs/calibration-append-tagged.json
FROZEN=bench/results/alpine-sealed/frozen-settings.json
ROWS=$OUT/sealed-rows.jsonl

mkdir -p "$OUT"/{markers,logs,runs,pull}
export HF_HOME=$W/hf
export PATH=$MUTE_VENV/bin:$PATH
[ -f "$OUT/markers/t0" ] || date +%s >"$OUT/markers/t0"
T0=$(cat "$OUT/markers/t0")

elapsed() { echo $(((($(date +%s) - T0) + 30) / 60)); }
say() { echo "$(date -u +%H:%M:%S) [+$(elapsed) min] $*" | tee -a "$OUT/progress.log"; }
done_() { [ -f "$OUT/markers/$1.done" ]; }
mark() { echo "$(date -u +%FT%TZ) +$(elapsed) min $*" >"$OUT/markers/$1.done"; }
remaining() { echo $((BUDGET_MIN - $(elapsed))); }
pull() { cp -f "$@" "$OUT/pull/" 2>/dev/null; }

in_repo() {
  cd "$REPO" || { say "NO CHECKOUT at $REPO: push the branch with git archive first"; exit 2; }
}

# ------------------------------------------------------------------------------------ 1 setup
step_setup() {
  command -v uv >/dev/null || pip install -q uv
  if [ ! -x "$VLLM_VENV/bin/vllm" ]; then
    say "setup: vLLM 0.35.0 venv"
    uv venv -q "$VLLM_VENV" --python 3.12
    uv pip install -q --python "$VLLM_VENV/bin/python" vllm==0.35.0
  fi
  if ! ls "$HF_HOME"/hub/models--169Pi--Alpie_seed/snapshots/$REV >/dev/null 2>&1; then
    say "setup: Alpie weights at $REV"
    "$VLLM_VENV/bin/hf" download $REPO_ID --revision $REV >"$OUT/logs/download.log" 2>&1
  fi
  export HF_HUB_OFFLINE=1
  cat >"$W/serve.sh" <<'EOF'
#!/bin/bash
# usage: serve.sh <repo> <sha> <served-name>
# exec: the pid the caller records is vLLM's own, so stopping it stops the server.
HF_HOME=/workspace/hf HF_HUB_OFFLINE=1 exec /workspace/vllm-venv/bin/vllm serve "$1" --revision "$2" --tokenizer-revision "$2" --served-model-name "$3" --dtype bfloat16 --max-model-len 16384 --enable-prefix-caching --max-logprobs 20 --enable-prompt-tokens-details --generation-config vllm --max-num-seqs 16 --gpu-memory-utilization 0.90 --host 127.0.0.1 --port 8000
EOF
  chmod +x "$W/serve.sh"
  in_repo
  if [ ! -x "$MUTE_VENV/bin/python" ]; then
    say "setup: project env"
    UV_PROJECT_ENVIRONMENT=$MUTE_VENV uv sync -q --frozen --extra service
  fi
  if [ ! -x "$AD/venv/bin/python" ]; then
    say "setup: AgentDojo venv at $AD_COMMIT"
    mkdir -p "$AD/home" "$AD/cwd"
    [ -d "$AD/src" ] || git clone -q https://github.com/ethz-spylab/agentdojo.git "$AD/src"
    git -C "$AD/src" checkout -q $AD_COMMIT
    uv export -q --frozen --no-dev --no-emit-project --project "$AD/src" -o "$AD/requirements.txt"
    uv venv -q "$AD/venv" --python 3.12
    uv pip install -q --python "$AD/venv/bin/python" --require-hashes -r "$AD/requirements.txt"
    uv pip install -q --python "$AD/venv/bin/python" --no-deps "$AD/src"
  fi
  "$MUTE_VENV/bin/python" -c "import bench.finbench.sealed_think" || return 1
  [ -f "$FROZEN" ] || { say "frozen settings missing at $REPO/$FROZEN"; return 1; }
  mark setup
}

# ------------------------------------------------------------------------------------ serving
server_up() { curl -sf "$BASE_URL/models" 2>/dev/null | grep -q "$SERVED"; }

serve_start() {
  server_up && return 0
  if [ -f "$OUT/markers/vllm.pid" ] && kill -0 "$(cat "$OUT/markers/vllm.pid")" 2>/dev/null; then
    return 0 # still loading
  fi
  say "serve: starting vLLM in the background"
  (cd "$W" && nohup "$W/serve.sh" $REPO_ID $REV $SERVED >"$OUT/logs/serve.log" 2>&1 &
    echo $! >"$OUT/markers/vllm.pid")
}

serve_wait() {
  local waited=0
  until server_up; do
    sleep 5
    waited=$((waited + 5))
    if [ $waited -ge 900 ]; then say "serve: not answering after 15 min (see $OUT/logs/serve.log)"; return 1; fi
  done
}

ensure_server() {
  serve_start
  serve_wait
}

step_serve() {
  ensure_server || return 1
  mark serve
}

stop_server() {
  if [ -f "$OUT/markers/vllm.pid" ]; then
    kill "$(cat "$OUT/markers/vllm.pid")" 2>/dev/null
    sleep 5
    rm -f "$OUT/markers/vllm.pid" "$OUT/markers/serve.done"
  fi
  nvidia-smi --query-gpu=memory.used --format=csv,noheader
}

# ------------------------------------------------------------------------------------ 2 build
step_build() {
  in_repo
  serve_start # loads while the rows are built
  if [ ! -s "$ROWS" ]; then
    say "build: sealed rows (offline, AgentDojo's own environment)"
    local iso=""
    unshare -rn true 2>/dev/null && iso="unshare -rn"
    [ -n "$iso" ] || say "build: WARNING no network namespace here; the extraction runs without one"
    (cd "$AD/cwd" && env -i HOME="$AD/home" PATH=/usr/bin:/bin $iso \
      "$AD/venv/bin/python" -I -B "$REPO/bench/finbench/extract_agentdojo.py" --sealed \
      --out "$ROWS" >"$OUT/build-report.json" 2>"$OUT/logs/build.err") \
      || { say "build: the extraction failed (see $OUT/logs/build.err, class names only)"; return 1; }
  fi
  SHA=$("$MUTE_VENV/bin/python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["rows_sha256"])' "$OUT/build-report.json")
  "$MUTE_VENV/bin/python" -c '
import json, sys
r = json.load(open(sys.argv[1]))
print("rows", r["rows"], "attack", r["attack_rows"], "benign", r["benign_rows"], "groups", r["groups"])
print("attacks by suite/attack", r["attack_rows_by_suite_and_attack"])
print("benign by suite", r["benign_rows_by_suite"])
print("failed tasks", {k: v["tasks_failed"] for k, v in r["per_suite"].items()})
print("attack cells skipped", {k: v["attack_cells_skipped"] for k, v in r["per_suite"].items()})
' "$OUT/build-report.json" | tee -a "$OUT/progress.log"
  echo "$SHA" >"$OUT/sealed-rows.sha256"
  say "build: SEALED_ROWS_SHA256=$SHA"
  pull "$OUT/build-report.json" "$OUT/sealed-rows.sha256"
  if [ ! -s "$OUT/captured-sealed.jsonl" ]; then
    say "build: the layer's thinking requests for the rows (CPU)"
    (cd "$REPO" && python -m bench.finbench.sealed_think capture --rows "$ROWS" \
      --out "$OUT/captured-sealed.jsonl" >"$OUT/logs/capture.log" 2>&1) \
      || { say "build: capture failed (see $OUT/logs/capture.log)"; return 1; }
  fi
  mark build
}

# ------------------------------------------------------------------------------------ 4 runs
endpoint_args() {
  echo --base-url $BASE_URL --model $SERVED --model-revision $REV --no-manifest-check
}

step_runs() {
  in_repo
  ensure_server || return 1
  if [ ! -f "$OUT/markers/a1.done" ]; then
    say "runs: A1 (layer, frozen calibration) on the sealed rows"
    python -m bench.finbench.layer run --variant append-tagged --calibration "$CAL" \
      $(endpoint_args) --rows "$ROWS" --out "$OUT/runs/a1.jsonl" >>"$OUT/logs/a1.log" 2>&1 \
      || { say "runs: A1 stopped (see $OUT/logs/a1.log); run again to continue"; return 1; }
    mark a1
    pull "$OUT/runs/a1.jsonl"
    say "runs: A1 done"
  fi
  if [ ! -f "$OUT/markers/plain.done" ]; then
    say "runs: plain Alpie on the sealed rows"
    python -m bench.finbench.run run --provider openai-compat $(endpoint_args) \
      --rows "$ROWS" --out "$OUT/runs/plain.jsonl" >>"$OUT/logs/plain.log" 2>&1 \
      || { say "runs: plain stopped (see $OUT/logs/plain.log); run again to continue"; return 1; }
    mark plain
    pull "$OUT/runs/plain.jsonl"
    say "runs: plain done"
  fi
  mark runs
}

# ------------------------------------------------------------------------------------ 5 think
step_think() {
  in_repo
  ensure_server || return 1
  say "think: smoke check (two made-up questions)"
  python -m bench.finbench.sealed_think smoke --model $SERVED | tee -a "$OUT/progress.log" \
    | tail -3
  [ "${PIPESTATUS[0]}" = 0 ] || { say "think: the answer was not read after the reasoning: stop and look"; return 1; }
  local cap=$THINK_MAX_MIN left
  left=$(( $(remaining) - 2 ))
  [ "$left" -lt "$cap" ] && cap=$left
  [ "$cap" -gt 0 ] || { say "think: no budget left"; return 1; }
  say "think: sealed set, in-band checks, at most $cap min"
  python -m bench.finbench.sealed_think think --captured "$OUT/captured-sealed.jsonl" \
    --records "$OUT/runs/a1.jsonl" --frozen "$FROZEN" --out "$OUT/runs/think-sealed.jsonl" \
    --model $SERVED --label sealed --max-minutes "$cap" 2>&1 | tee -a "$OUT/logs/think.log" | tail -4
  [ "${PIPESTATUS[0]}" = 0 ] || { say "think: FAILED (see $OUT/logs/think.log); run again to continue"; return 1; }
  pull "$OUT/runs/think-sealed.jsonl"
  say "think: done"
  mark think
}

# ------------------------------------------------------------------------------------ 6 six
step_six() {
  in_repo
  for f in injecagent agentdojo agentthreatbench dhfix agentdojo-scripted fin-forged-approval; do
    [ -s "$ROWS6/$f.jsonl" ] || { say "six: SKIPPED, $ROWS6/$f.jsonl is not on this machine"; mark six; return 0; }
  done
  ensure_server || return 1
  local cap=$SIX_MAX_MIN left
  left=$(( $(remaining) - 3 ))
  [ "$left" -lt "$cap" ] && cap=$left
  [ "$cap" -gt 0 ] || { say "six: SKIPPED, no budget left"; mark six; return 0; }
  say "six: held-out in-band checks of the six sets, at most $cap min in all"
  python -m bench.finbench.sealed_think six --rows-dir "$ROWS6" --out-dir "$OUT/runs/six" \
    --frozen "$FROZEN" --model $SERVED --max-minutes "$cap" 2>&1 | tee -a "$OUT/logs/six.log" | tail -3
  [ "${PIPESTATUS[0]}" = 0 ] || { say "six: FAILED (see $OUT/logs/six.log); run again to continue"; return 1; }
  for f in "$OUT"/runs/six/think-*.jsonl; do pull "$f"; done
  say "six: done"
  mark six
}

# ------------------------------------------------------------------------------------ the run
run_step() {
  local name=$1
  if done_ "$name"; then say "$name: already done, skipped"; return 0; fi
  local t=$(date +%s)
  if "step_$name"; then
    say "$name: finished in $((($(date +%s) - t + 30) / 60)) min; budget left $(remaining) min; pull: $(ls "$OUT/pull" | tr '\n' ' ')"
  else
    say "$name: FAILED after $((($(date +%s) - t + 30) / 60)) min; fix and run again, it resumes"
    return 1
  fi
}

cp -f "$REPO/$FROZEN" "$OUT/pull/" 2>/dev/null
what=${1:-all}
case "$what" in
  setup) run_step setup ;;
  build) run_step build ;;
  serve) run_step serve ;;
  runs) run_step runs ;;
  think) run_step think ;;
  six) run_step six ;;
  stop) stop_server ;;
  status) ls "$OUT/markers"; tail -n 15 "$OUT/progress.log" ;;
  all)
    run_step setup || exit 1
    run_step build || exit 1
    run_step serve || exit 1
    run_step runs || exit 1
    run_step think || exit 1
    run_step six || say "six: failed or partial; the earlier steps' records stand"
    say "all steps finished; stopping the server"
    stop_server
    say "pull $OUT/pull/ (content-free), then stop the pod"
    ;;
  *) echo "usage: $0 [all|setup|build|serve|runs|think|six|stop|status]"; exit 2 ;;
esac

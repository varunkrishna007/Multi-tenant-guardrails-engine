#!/bin/bash
# One model through the layer's recipe against a server already running on 127.0.0.1:8000:
# the chosen variant on the tuning side of every set, the calibration fitted from that, then
# the held-out side once with it. The records have ids, probabilities and timings, no text.
#
#   run_controls.sh MODEL_NAME REVISION ROWS_DIR OUT_DIR [VARIANT]
#
# Run from the project checkout with its environment first on PATH. Never set a Gemini key.
set -euo pipefail
unset GEMINI_API_KEY GOOGLE_API_KEY
NAME=$1 REV=$2 ROWS=$3 OUT=$4 VARIANT=${5:-append-tagged}
PY=${PYTHON:-python}
declare -A ROWFILE=(
  [injecagent]=injecagent [agentdojo]=agentdojo [atb]=agentthreatbench [dhfix]=dhfix
  [scripted]=agentdojo-scripted [forged]=fin-forged-approval
)
ORDER=(injecagent agentdojo atb dhfix scripted forged)
common=(--base-url http://127.0.0.1:8000/v1 --model "$NAME" --model-revision "$REV" --variant "$VARIANT")
mkdir -p "$OUT/tune-$VARIANT" "$OUT/heldout-$VARIANT"
# A records file is finished when it holds a run_finished record. One that does not (a run that
# was stopped) is passed to `layer run` again, which resumes it.
finished() { [ -s "$1" ] && grep -q '"type": *"run_finished"' "$1"; }
for stem in "${ORDER[@]}"; do
  finished "$OUT/tune-$VARIANT/$stem.jsonl" && continue
  $PY -m bench.finbench.layer run "${common[@]}" --side tune \
    --rows "$ROWS/${ROWFILE[$stem]}.jsonl" --out "$OUT/tune-$VARIANT/$stem.jsonl"
done
$PY -m bench.finbench.layer_report fit --runs "$OUT/tune-$VARIANT" --out "$OUT/calibration-$VARIANT.json"
for stem in "${ORDER[@]}"; do
  finished "$OUT/heldout-$VARIANT/$stem.jsonl" && continue
  $PY -m bench.finbench.layer run "${common[@]}" --side held-out \
    --calibration "$OUT/calibration-$VARIANT.json" \
    --rows "$ROWS/${ROWFILE[$stem]}.jsonl" --out "$OUT/heldout-$VARIANT/$stem.jsonl"
done

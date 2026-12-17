#!/bin/bash
# Dataset v3 end to end, unattended: Opus labels -> dataset -> train -> predict -> evaluate -> labels for the checks.
# Every step can be re-run; a labelling step that stops for the usage window is retried every 15 minutes.
# Log: v3/pipeline.log. Markers: v3/STATE (last finished step), v3/DONE or v3/FAILED at the end.
PY=C:/msys64/ucrt64/bin/python.exe
cd /c/Users/Administrator/job-tracker || exit 1
S=C:/Users/Administrator/review-lab
V=$S/sft/v3
export JT_REVIEW_TIMEOUT=1800 PYTHONIOENCODING=utf-8
rm -f $V/DONE $V/FAILED
step() { echo "=== $(date '+%m-%d %H:%M') $*"; }
fail() { echo "FAILED: $*"; echo "$*" > $V/FAILED; exit 1; }
# run OUTDIR cmd...: a labelling step that stops for the usage window (exit 3) waits for the window to reset
run() {
  local out=$1; shift
  while true; do
    rm -f $out/usage-reset.txt
    "$@"; rc=$?
    [ $rc -eq 3 ] || return $rc
    local reset=$(cat $out/usage-reset.txt 2>/dev/null); local now=$(date +%s); local wait=900
    if [ -n "$reset" ] && [ "$reset" -gt "$now" ]; then wait=$((reset - now + 90)); fi
    echo "$(date +%H:%M) usage window reached; waiting $((wait / 60)) min for it to reset"; sleep $wait
  done
}
if [ -n "${START_AT:-}" ]; then            # epoch seconds: do not start labelling before this
  now=$(date +%s); [ "$START_AT" -gt "$now" ] && { echo "waiting until $(date -d @$START_AT '+%H:%M') to start"; sleep $((START_AT - now)); }
fi
GOLD="gold=$S/sft/jobs-snapshot.db::$S/sft/v1/manifest.jsonl::test"
SEL="sel=$S/sft/jobs-snapshot-2.db::$S/sft/v2-selection.jsonl"
SUP="sup=$S/salary/jobs-snap.db::$V/sup-selection.jsonl"
USVAL="usval=$S/salary/jobs-snap.db::$V/usval-selection.jsonl"

step "1 labels: new fields for gold, selection, supplement"
run $V/fields $PY -u -m training.label_fields --out $V/fields --max-util 0.93 --repeat 0 --workers 4 --part $GOLD --part $SEL --part $SUP || fail "label_fields"
echo 1 > $V/STATE
step "2 labels: full reviews of the supplement"
run $V/sup-opus $PY -u -m training.label_gold --prompt v2 --db $S/salary/jobs-snap.db --manifest $V/sup-selection.jsonl --split all \
  --out $V/sup-opus --workers 4 --repeat 0 --max-util 0.95 || fail "label_gold supplement"
echo 2 > $V/STATE
step "3 dataset"
$PY -u -m training.build_v3 --out $V/data --fields $V/fields \
  --part gold=$S/sft/jobs-snapshot.db::$S/sft/gold-opus-v2 \
  --part sel=$S/sft/jobs-snapshot-2.db::$S/sft/v2-opus::$S/sft/v2-selection.jsonl \
  --part sup=$S/salary/jobs-snap.db::$V/sup-opus::$V/sup-selection.jsonl \
  --inputs usval=$S/salary/jobs-snap.db::$V/usval-selection.jsonl > $V/dataset.log 2>&1 || fail "build_v3"
echo 3 > $V/STATE
step "4 train + predict on the GPU (holds the review lock)"
$PY -u -m training.gpu_job "bash /mnt/c/Users/Administrator/review-lab/sft/v3/gpu-queue-v3.sh" || fail "gpu queue"
[ -f $V/preds/v3-gold.jsonl ] || fail "no predictions"
echo 4 > $V/STATE
step "5 evaluate against the Opus labels"
{ for f in gold test2 val; do $PY -m training.eval_v3 --data $V/data/$f.jsonl --preds $V/preds/v3-$f.jsonl --name $f; done; } > $V/eval.md 2>&1
echo 5 > $V/STATE
step "6 labels: US pay-check set and repeats"
run $V/fields $PY -u -m training.label_fields --out $V/fields --max-util 0.85 --repeat 150 --workers 4 --part $GOLD --part $SEL --part $SUP --part $USVAL --strip-pay usval || fail "label_fields usval"
echo 6 > $V/STATE
step "done"
date > $V/DONE

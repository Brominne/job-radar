#!/bin/bash
# Opus labels for dataset v3: (1) job_family / track / std_level for every posting of the v2 set, the
# supplement and the US pay-check set; (2) full v2-rule reviews for the supplement.
# A run that stops for the usage window (exit 3) is retried every 15 minutes.
cd /c/Users/Administrator/job-tracker
S=C:/Users/Administrator/review-lab
export JT_REVIEW_TIMEOUT=1800 PYTHONIOENCODING=utf-8
run() {
  while true; do
    "$@"; rc=$?
    [ $rc -eq 3 ] || return $rc
    echo "$(date +%H:%M) paused for the usage window; retry in 15 min"; sleep 900
  done
}
run python -u -m training.label_fields --out $S/sft/v3/fields --max-util 0.85 --repeat 150 --workers 4 \
  --part gold=$S/sft/jobs-snapshot.db::$S/sft/v1/manifest.jsonl::test \
  --part sel=$S/sft/jobs-snapshot-2.db::$S/sft/v2-selection.jsonl \
  --part sup=$S/salary/jobs-snap.db::$S/sft/v3/sup-selection.jsonl \
  --part usval=$S/salary/jobs-snap.db::$S/sft/v3/usval-selection.jsonl --strip-pay usval || exit $?
echo FIELDS_DONE
run python -u -m training.label_gold --prompt v2 --db $S/salary/jobs-snap.db --manifest $S/sft/v3/sup-selection.jsonl \
  --split all --out $S/sft/v3/sup-opus --workers 4 --repeat 0 --max-util 0.85 || exit $?
echo ALL_LABELS_DONE

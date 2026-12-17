#!/bin/bash
# Opus labels with the v2 rules: first the 205 gold jobs (+30 repeats), then the v2 selection.
cd /c/Users/Administrator/job-tracker
S=/c/Users/Administrator/review-lab/sft
export JT_REVIEW_TIMEOUT=1800 PYTHONIOENCODING=utf-8
python -u -m training.label_gold --prompt v2 --db $S/jobs-snapshot.db --manifest $S/v1/manifest.jsonl --split test \
  --out $S/gold-opus-v2 --workers 4 --repeat 30 || exit $?
python -u -m training.label_gold --prompt v2 --db $S/jobs-snapshot-2.db --manifest $S/v2-selection.jsonl --split all \
  --out $S/v2-opus --workers 4 --repeat 0

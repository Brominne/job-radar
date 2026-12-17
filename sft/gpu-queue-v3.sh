#!/bin/bash
# v3 on the GPU: train on ~/sft/data/v3 (2 epochs), then predict gold / test2 / val / usval. Logs in ~/sft/logs.
set -u
cd ~/sft && source .venv/bin/activate
W=/mnt/c/Users/Administrator/review-lab/sft/v3
mkdir -p data/v3 preds logs $W/preds
cp $W/data/*.jsonl data/v3/ || { echo COPY_FAILED; exit 1; }
if [ ! -d out/v3/adapter ]; then
  python train_sft.py --epochs 2 --data-dir ~/sft/data/v3 --output-dir ~/sft/out/v3 > logs/train-v3.log 2>&1 || { tail -5 logs/train-v3.log; echo TRAIN_FAILED; exit 1; }
fi
test -d out/v3/adapter || { echo NO_ADAPTER; exit 1; }
grep -E "\[data\]|train_runtime|eval_loss" logs/train-v3.log | tail -8 > $W/train-summary.txt
for f in gold test2 val usval; do
  [ -f data/v3/$f.jsonl ] || continue
  python predict.py --adapter ~/sft/out/v3/adapter --file ~/sft/data/v3/$f.jsonl --out ~/sft/preds/v3-$f.jsonl --batch 8 > logs/pred-v3-$f.log 2>&1
  cp preds/v3-$f.jsonl $W/preds/
done
echo GPU_QUEUE_DONE

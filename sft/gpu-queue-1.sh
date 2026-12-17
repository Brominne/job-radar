#!/bin/bash
# GPU queue: baseline (untrained) predictions on v1 test, then train v2-claude.
cd ~/sft && source .venv/bin/activate
python predict.py --adapter unsloth/Qwen3-4B-Instruct-2507 --file ~/sft/data/v1/test.jsonl --out ~/sft/preds/base-test.jsonl --batch 8 > logs/pred-base.log 2>&1
python train_sft.py --epochs 2 --data-dir ~/sft/data/v2-claude --output-dir ~/sft/out/v2-claude > logs/train-v2-claude.log 2>&1
echo QUEUE1_DONE >> logs/train-v2-claude.log

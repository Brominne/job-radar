#!/bin/bash
# wait for v2-claude training, then predict gold (205) and test2 (70)
cd ~/sft && source .venv/bin/activate
while pgrep -f "^python train_sft.py" >/dev/null; do sleep 20; done
test -d ~/sft/out/v2-claude/adapter || { echo "NO ADAPTER" > logs/queue2.done; exit 1; }
for f in gold test2; do
  python predict.py --adapter ~/sft/out/v2-claude/adapter --file ~/sft/data/v2-claude/$f.jsonl --out ~/sft/preds/v2claude-$f.jsonl --batch 8 > logs/pred-v2claude-$f.log 2>&1
done
echo DONE > logs/queue2.done

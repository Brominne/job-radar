#!/bin/bash
# v3 adapter -> merged 16-bit -> Q8_0 GGUF -> Ollama model "jr-v3-q8" (same steps as jr-v2c-q8).
set -euo pipefail
cd ~/sft
df -h ~ | tail -1
cat > merge_v3.py <<'PY'
"""Merge the v3 LoRA into the 16-bit base and save safetensors for the GGUF conversion."""
import os
from unsloth import FastLanguageModel
src = os.path.expanduser("~/sft/out/v3/adapter")
dst = os.path.expanduser("~/sft/export/v3-merged")
model, tok = FastLanguageModel.from_pretrained(model_name=src, max_seq_length=5120, load_in_4bit=False)
model.save_pretrained_merged(dst, tok, save_method="merged_16bit")
print("MERGED", dst, sorted(os.listdir(dst)))
PY
if [ ! -f export/v3-merged/config.json ]; then .venv/bin/python merge_v3.py > logs/merge-v3.log 2>&1 || { tail -5 logs/merge-v3.log; exit 1; }; fi
tail -1 logs/merge-v3.log | cut -c1-200
test -f llama.cpp/convert_hf_to_gguf.py || { echo "llama.cpp not downloaded"; exit 2; }
if [ ! -f export/jr-v3-q8_0.gguf ]; then .venv/bin/python llama.cpp/convert_hf_to_gguf.py export/v3-merged --outtype q8_0 --outfile export/jr-v3-q8_0.gguf > logs/gguf-v3.log 2>&1 || { tail -5 logs/gguf-v3.log; exit 1; }; fi
ls -la export/jr-v3-q8_0.gguf
cat > export/Modelfile.v3-q8 <<'MF'
FROM ./jr-v3-q8_0.gguf
TEMPLATE """{{- range .Messages }}<|im_start|>{{ .Role }}
{{ .Content }}<|im_end|>
{{ end }}<|im_start|>assistant
"""
PARAMETER stop "<|im_end|>"
PARAMETER stop "<|endoftext|>"
PARAMETER temperature 0
PARAMETER num_ctx 8192
PARAMETER num_predict 1500
MF
cd export && ollama create jr-v3-q8 -f Modelfile.v3-q8 2>&1 | tail -2
ollama list
echo MAKE_V3_DONE

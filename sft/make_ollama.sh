#!/bin/bash
# Merged v2-claude model -> Q8_0 GGUF -> Ollama model "jr-v2c-q8". Needs ~/sft/llama.cpp (converter) and gguf in the venv.
set -euo pipefail
cd ~/sft
test -f llama.cpp/convert_hf_to_gguf.py || { echo "llama.cpp not downloaded"; exit 2; }
.venv/bin/python llama.cpp/convert_hf_to_gguf.py export/v2c-merged --outtype q8_0 --outfile export/jr-v2c-q8_0.gguf
cat > export/Modelfile.q8 <<'MF'
FROM ./jr-v2c-q8_0.gguf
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
cd export && ollama create jr-v2c-q8 -f Modelfile.q8
ollama list

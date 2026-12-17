"""Merge the v2-claude LoRA into the 16-bit base and save safetensors for Ollama import."""
import os
from unsloth import FastLanguageModel
src = os.path.expanduser("~/sft/out/v2-claude/adapter")
dst = os.path.expanduser("~/sft/export/v2c-merged")
model, tok = FastLanguageModel.from_pretrained(model_name=src, max_seq_length=5120, load_in_4bit=False)
model.save_pretrained_merged(dst, tok, save_method="merged_16bit")
print("MERGED", dst, sorted(os.listdir(dst)))

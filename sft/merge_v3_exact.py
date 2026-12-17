"""Merge the v3 LoRA into the weights it was trained against.

The adapter was trained (and evaluated) on the 4-bit quantised base. Merging it into the original 16-bit base
gives a slightly different model (W + BA instead of dequant(W4) + BA), which showed as std_level one step low
on ~9 % of postings. Here every quantised layer is de-quantised first, the LoRA delta is added, and the result is
saved as an ordinary 16-bit model for the GGUF conversion.
"""
import os

from unsloth import FastLanguageModel
import bitsandbytes as bnb
import torch
from peft.tuners.lora import LoraLayer
from transformers import AutoModelForCausalLM

src = os.path.expanduser("~/sft/out/v3/adapter")
dst = os.path.expanduser("~/sft/export/v3-merged-exact")
model, tok = FastLanguageModel.from_pretrained(model_name=src, max_seq_length=5120, load_in_4bit=True)
model.eval()


def dequant(layer):
    w = layer.weight
    return bnb.functional.dequantize_4bit(w.data, w.quant_state).float()


state, n_lora, n_q, n_plain = {}, 0, 0, 0
PRE = "base_model.model."
for name, mod in model.named_modules():
    key = name[len(PRE):] if name.startswith(PRE) else name
    if isinstance(mod, LoraLayer):
        base = mod.base_layer
        W = dequant(base) if isinstance(base, bnb.nn.Linear4bit) else base.weight.data.float()
        for ad in mod.active_adapters:
            W = W + (mod.lora_B[ad].weight.float() @ mod.lora_A[ad].weight.float()) * mod.scaling[ad]
        state[key + ".weight"] = W.to(torch.float16).cpu()
        if getattr(base, "bias", None) is not None:
            state[key + ".bias"] = base.bias.data.to(torch.float16).cpu()
        n_lora += 1
    elif isinstance(mod, bnb.nn.Linear4bit) and not name.endswith(".base_layer"):
        state[key + ".weight"] = dequant(mod).to(torch.float16).cpu()
        if mod.bias is not None:
            state[key + ".bias"] = mod.bias.data.to(torch.float16).cpu()
        n_q += 1
for name, p in model.named_parameters():                       # everything that is neither quantised nor LoRA
    if "lora_" in name:
        continue
    key = (name[len(PRE):] if name.startswith(PRE) else name).replace(".base_layer", "")
    if key not in state:
        state[key] = p.data.to(torch.float16).cpu()
        n_plain += 1
print(f"layers: {n_lora} with LoRA, {n_q} quantised without, {n_plain} plain tensors", flush=True)

cfg = model.config
del model
torch.cuda.empty_cache()
cfg_d = cfg.to_dict()
cfg_d.pop("quantization_config", None)
plain_cfg = type(cfg).from_dict(cfg_d)
plain_cfg.torch_dtype = "float16"
out = AutoModelForCausalLM.from_config(plain_cfg).to(torch.float16)
missing, unexpected = out.load_state_dict(state, strict=False)
print("missing:", missing[:8], len(missing), "unexpected:", unexpected[:8], len(unexpected), flush=True)
assert not unexpected and all("lm_head" in k for k in missing), "state dict does not fit the plain model"
out.save_pretrained(dst, safe_serialization=True)
tok.save_pretrained(dst)
print("MERGED", dst, sorted(os.listdir(dst)))

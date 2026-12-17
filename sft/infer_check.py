#!/usr/bin/env python
"""Load a saved LoRA adapter, generate for N rows of a JSONL (greedy), check JSON parses.

  python ~/sft/infer_check.py --adapter ~/sft/out/smoke/adapter --file ~/sft/data/v1/val.jsonl --n 1
"""
import argparse
import json
import os
import time

from unsloth import FastLanguageModel
import torch


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--adapter", required=True)
    p.add_argument("--file", default=os.path.expanduser("~/sft/data/v1/val.jsonl"))
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--n", type=int, default=1)
    p.add_argument("--max-new-tokens", type=int, default=1500)
    p.add_argument("--max-seq-length", type=int, default=5120)
    a = p.parse_args()

    model, tok = FastLanguageModel.from_pretrained(
        model_name=a.adapter, max_seq_length=a.max_seq_length, load_in_4bit=True)
    FastLanguageModel.for_inference(model)

    rows = [json.loads(l) for l in open(a.file)][a.start:a.start + a.n]
    ok = 0
    for i, r in enumerate(rows):
        prompt_msgs = [m for m in r["messages"] if m["role"] != "assistant"]
        ids = tok.apply_chat_template(prompt_msgs, add_generation_prompt=True,
                                      return_tensors="pt", return_dict=True).to("cuda")
        t0 = time.time()
        with torch.no_grad():
            out = model.generate(**ids, max_new_tokens=a.max_new_tokens, do_sample=False,
                                 use_cache=True)
        gen = out[0][ids["input_ids"].shape[1]:]
        text = tok.decode(gen, skip_special_tokens=True).strip()
        dt = time.time() - t0
        try:
            obj = json.loads(text)
            parsed = True
            ok += 1
        except Exception as e:
            parsed = False
            obj = None
            err = str(e)
        # Lenient check (strip ``` fences) - informational only.
        lenient = parsed
        if not parsed:
            s = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            try:
                json.loads(s)
                lenient = True
            except Exception:
                pass
        print(f"=== row {a.start + i}: prompt_tokens={ids['input_ids'].shape[1]} gen_tokens={len(gen)} "
              f"sec={dt:.1f} tok/s={len(gen) / dt:.1f} parsed_json={parsed} parsed_after_fence_strip={lenient}")
        print(text[:3000])
        if not parsed:
            print("parse error:", err)
        else:
            gold = json.loads(r["messages"][-1]["content"])
            same_keys = set(obj) == set(gold) if isinstance(obj, dict) else False
            print(f"keys match gold: {same_keys}")
    print(f"[infer] parsed {ok}/{len(rows)}; peak_mem_allocated_GB={torch.cuda.max_memory_allocated() / 1e9:.2f}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""Generate predictions with a LoRA adapter (or the base model) for every row of a chat JSONL.
Runs inside the WSL training venv (~/sft/.venv).

  python predict.py --adapter ~/sft/out/run1/adapter --file ~/sft/data/v1/test.jsonl --out preds.jsonl

Output: one line per input row {row, text, parsed, json, prompt_tokens, gen_tokens, sec}.
Greedy decoding, left-padded batches sorted by prompt length.
"""
import argparse
import json
import os
import time

from unsloth import FastLanguageModel
import torch


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--adapter", required=True, help="adapter dir, or a base model id")
    p.add_argument("--file", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--batch", type=int, default=8)
    p.add_argument("--max-new-tokens", type=int, default=1200)
    p.add_argument("--max-seq-length", type=int, default=5120)
    p.add_argument("--batch-time", type=float, default=90, help="seconds per batch before generation is cut")
    p.add_argument("--retry-time", type=float, default=60, help="seconds for the single-row retry")
    a = p.parse_args()

    model, tok = FastLanguageModel.from_pretrained(model_name=a.adapter, max_seq_length=a.max_seq_length,
                                                   load_in_4bit=True)
    FastLanguageModel.for_inference(model)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    rows = [json.loads(l) for l in open(a.file, encoding="utf-8")]
    prompts = [tok.apply_chat_template([m for m in r["messages"] if m["role"] != "assistant"],
                                       add_generation_prompt=True, tokenize=False) for r in rows]
    order = sorted(range(len(rows)), key=lambda i: len(prompts[i]))
    done = {}
    if os.path.exists(a.out):
        for l in open(a.out, encoding="utf-8"):
            d = json.loads(l)
            done[d["row"]] = d
    todo = [i for i in order if i not in done]
    t_all = time.time()
    def run(idx, max_time):
        enc = tok([prompts[i] for i in idx], return_tensors="pt", padding=True, add_special_tokens=False).to("cuda")
        t0 = time.time()
        with torch.no_grad():
            out = model.generate(**enc, max_new_tokens=a.max_new_tokens, do_sample=False, use_cache=True,
                                 pad_token_id=tok.pad_token_id, max_time=max_time)
        dt = time.time() - t0
        res = {}
        for k, i in enumerate(idx):
            gen = out[k][enc["input_ids"].shape[1]:]
            text = tok.decode(gen, skip_special_tokens=True).strip()
            strict = True
            try:
                obj, parsed = json.loads(text), True
            except Exception:
                strict = False
                t2 = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                try:
                    obj, parsed = json.loads(t2), True     # lenient: code fences stripped
                except Exception:
                    obj, parsed = None, False
            res[i] = {"row": i, "text": text, "parsed": parsed, "strict_json": strict, "json": obj,
                      "prompt_tokens": int(enc["attention_mask"][k].sum()),
                      "gen_tokens": int((gen != tok.pad_token_id).sum()), "sec": round(dt / len(idx), 2)}
        return res, dt

    n_retry = n_fail = 0
    with open(a.out, "a", encoding="utf-8") as fo:
        for s in range(0, len(todo), a.batch):
            idx = todo[s:s + a.batch]
            res, dt = run(idx, a.batch_time)
            for i in [i for i in idx if not res[i]["parsed"]]:      # cut off or broken: one retry on its own
                n_retry += 1
                r2, dt2 = run([i], a.retry_time)
                r2[i]["retried"] = True
                if not r2[i]["parsed"]:
                    n_fail += 1
                res[i] = r2[i]
            for i in idx:
                fo.write(json.dumps(res[i], ensure_ascii=False) + "\n")
            fo.flush()
            print(f"{s + len(idx)}/{len(todo)} rows, batch {dt:.1f}s, retries {n_retry}, failed {n_fail}", flush=True)
    print(f"done in {time.time() - t_all:.0f}s; peak_mem_GB={torch.cuda.max_memory_allocated() / 1e9:.2f}", flush=True)


if __name__ == "__main__":
    main()

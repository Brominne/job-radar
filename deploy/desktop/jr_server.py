#!/usr/bin/env python
"""Local inference server for the fine-tuned review model (runs in WSL, in the training venv ~/sft/.venv).

    python jr_server.py --adapter ~/sft/serve/jr-v2c --port 8765 [--idle-exit-min 20]

Same model and settings that were evaluated (4-bit base + LoRA, greedy). Endpoints:
  GET  /health                      -> {"ok": true, "model": ...}
  POST /review_batch {"items": [[messages...], ...]}
       -> {"results": [{"ok", "content", "prompt_tokens", "gen_tokens", "error"}]}
Each output must parse as JSON and satisfy the review schema (jobtracker.review.local.OUTPUT_SCHEMA);
items that do not, or that run past --batch-time, are retried alone once (--retry-time), then reported
as failed. Cached VRAM is released after every request; the process exits by itself after
--idle-exit-min minutes without requests (the sweep also stops it when it ends), so the GPU is free between
sweeps; jobtracker.review.local starts it again on demand.
"""
import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO = os.environ.get("JT_REPO", "/mnt/c/Users/Administrator/job-tracker")
sys.path.insert(0, REPO)
from jobtracker.review.local import OUTPUT_SCHEMA, schema_errors  # noqa: E402

p = argparse.ArgumentParser()
p.add_argument("--adapter", default=os.path.expanduser("~/sft/serve/jr-v2c"))
p.add_argument("--port", type=int, default=8765)
p.add_argument("--batch", type=int, default=8)
p.add_argument("--max-new-tokens", type=int, default=1200)
p.add_argument("--batch-time", type=float, default=90)
p.add_argument("--retry-time", type=float, default=60)
p.add_argument("--idle-exit-min", type=float, default=10)
a = p.parse_args()

from unsloth import FastLanguageModel  # noqa: E402
import torch  # noqa: E402

model, tok = FastLanguageModel.from_pretrained(model_name=a.adapter, max_seq_length=5120, load_in_4bit=True)
FastLanguageModel.for_inference(model)
tok.padding_side = "left"
if tok.pad_token is None:
    tok.pad_token = tok.eos_token
MODEL_NAME = os.path.basename(a.adapter.rstrip("/"))
GPU = threading.Lock()
last_used = time.time()


def check(text):
    try:
        obj = json.loads(text)
    except ValueError:
        return None, "not JSON"
    errs = schema_errors(obj, OUTPUT_SCHEMA)
    return (obj, None) if not errs else (None, "schema: " + errs[0])


def generate(msg_lists, max_time):
    prompts = [tok.apply_chat_template(m, add_generation_prompt=True, tokenize=False) for m in msg_lists]
    enc = tok(prompts, return_tensors="pt", padding=True, add_special_tokens=False).to("cuda")
    with torch.no_grad():
        out = model.generate(**enc, max_new_tokens=a.max_new_tokens, do_sample=False, use_cache=True,
                             pad_token_id=tok.pad_token_id, max_time=max_time)
    res = []
    for k in range(len(msg_lists)):
        gen = out[k][enc["input_ids"].shape[1]:]
        res.append({"content": tok.decode(gen, skip_special_tokens=True).strip(),
                    "prompt_tokens": int(enc["attention_mask"][k].sum()),
                    "gen_tokens": int((gen != tok.pad_token_id).sum())})
    return res


def review_batch(items):
    results = [None] * len(items)
    order = sorted(range(len(items)), key=lambda i: len(json.dumps(items[i])))   # similar lengths together
    for s in range(0, len(order), a.batch):
        idx = order[s:s + a.batch]
        for i, r in zip(idx, generate([items[i] for i in idx], a.batch_time)):
            obj, err = check(r["content"])
            if err:                                   # cut off or invalid: once more on its own
                r = generate([items[i]], a.retry_time)[0]
                obj, err = check(r["content"])
            r.update(ok=err is None, error=err)
            results[i] = r
    return results


class H(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"ok": True, "model": MODEL_NAME})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        global last_used
        if self.path != "/review_batch":
            return self._send(404, {"error": "not found"})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            with GPU:
                last_used = time.time()
                try:
                    res = review_batch(req["items"])
                finally:
                    torch.cuda.empty_cache()         # give cached VRAM back between requests (~4 GB idle)
                last_used = time.time()
            self._send(200, {"model": MODEL_NAME, "results": res})
        except Exception as e:  # noqa: BLE001
            self._send(500, {"error": f"{type(e).__name__}: {e}"})


def idle_watch(server):
    while True:
        time.sleep(30)
        if not GPU.locked() and time.time() - last_used > a.idle_exit_min * 60:
            print("idle, exiting", flush=True)
            server.shutdown()
            return


srv = ThreadingHTTPServer(("127.0.0.1", a.port), H)     # loopback only (this WSL is also a tailnet node)
threading.Thread(target=idle_watch, args=(srv,), daemon=True).start()
print(f"serving {MODEL_NAME} on :{a.port}", flush=True)
srv.serve_forever()

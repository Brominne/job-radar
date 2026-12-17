"""Label the SFT gold set with Opus: production batch prompt, batches of 10, resumable.

    python -m training.label_gold --db SNAPSHOT.db --manifest v1/manifest.jsonl --out DIR [--effort high]

run 1  = every job of the held-out test split, in seeded mixed-company batches of 10;
run 2  = --repeat jobs again, re-grouped into different batches (self-consistency check).
Results go to DIR/results.jsonl (one line per job review) and DIR/calls.jsonl (one per call).
Nothing is written to any jobs database. Stops (exit 3) when the 5-hour usage window passes
--max-util, so interactive use keeps some headroom; just run it again later to resume.
"""
from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from jobtracker.review import core
from jobtracker.review.engines import call_agy, call_claude
from training import deepseek
from jobtracker.review.prompt import REVIEW_SCHEMA
from jobtracker.review.prompt import build_prompt as build_prompt_prod
from training.label_prompt import build_prompt as build_prompt_v2

MODEL = "claude-opus-5-5"


def load_jsonl(p: Path):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--split", default="test", help="split name, comma list, or all")
    ap.add_argument("--prompt", choices=["prod", "v2"], default="prod")
    ap.add_argument("--batch", type=int, default=10)
    ap.add_argument("--repeat", type=int, default=30)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--max-util", type=float, default=0.8)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--model", default=MODEL, help="claude model id, or a gemini-* id (run through agy)")
    a = ap.parse_args(argv)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    splits = None if a.split == "all" else set(a.split.split(","))
    ids = sorted(m["job_id"] for m in load_jsonl(Path(a.manifest)) if splits is None or m["split"] in splits)
    build_prompt = build_prompt_v2 if a.prompt == "v2" else build_prompt_prod
    rng = random.Random(a.seed)
    order = ids[:]
    rng.shuffle(order)
    plan = [(1, i // a.batch, order[i:i + a.batch]) for i in range(0, len(order), a.batch)]
    rep = rng.sample(ids, min(a.repeat, len(ids)))
    rng.shuffle(rep)
    plan += [(2, i // a.batch, rep[i:i + a.batch]) for i in range(0, len(rep), a.batch)]

    done = {(c["run"], c["batch"]) for c in load_jsonl(out / "calls.jsonl") if c.get("complete")}
    jobs = {r["id"]: r for r in conn.execute(
        "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
        f"WHERE j.id IN ({','.join('?' * len(ids))})", ids)}

    payloads = {j: core.payload(conn, jobs[j]) for j in ids}      # sqlite stays on this thread
    lock, stop = threading.Lock(), threading.Event()

    def do_batch(run, b, bids):
        for attempt in (1, 2):
            if stop.is_set():
                return
            prompt = build_prompt([payloads[j] for j in bids])
            if a.model.startswith("gemini"):
                r = call_agy(a.model, prompt)
            elif a.model.startswith("deepseek"):
                r = deepseek.call(a.model, prompt, effort=a.effort, schema=REVIEW_SCHEMA)
            else:
                r = call_claude(a.model, prompt, effort=a.effort)
            by_id, problems = core.check_batch(r.structured if r.ok else None, bids)
            complete = r.ok and not problems
            with lock:
                with (out / "calls.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"run": run, "batch": b, "attempt": attempt, "job_ids": bids, "ok": r.ok,
                                        "complete": complete, "problems": problems, "error": r.error,
                                        "duration_s": round(r.duration_s, 1), "input_tokens": r.input_tokens,
                                        "output_tokens": r.output_tokens, "thinking_tokens": r.thinking_tokens,
                                        "five_hour": r.five_hour, "seven_day": r.seven_day}) + "\n")
                if r.ok:
                    with (out / "results.jsonl").open("a", encoding="utf-8") as f:
                        for jid, rv in by_id.items():
                            f.write(json.dumps({"run": run, "batch": b, "attempt": attempt, "job_id": jid,
                                                "content_hash": jobs[jid]["content_hash"], "review": rv},
                                               ensure_ascii=False) + "\n")
                print(f"run {run} batch {b} attempt {attempt}: ok={r.ok} complete={complete} "
                      f"{round(r.duration_s)}s 5h={r.five_hour} {problems or ''} {r.error or ''}", flush=True)
                if r.exhausted or (r.five_hour is not None and r.five_hour >= a.max_util):
                    if not stop.is_set():
                        print(f"stopping: usage window at {r.five_hour} (resets {r.resets_at}); "
                              "run again to resume", flush=True)
                        (out / "usage-reset.txt").write_text(str(r.resets_at or ""), encoding="utf-8")
                    stop.set()
            if complete:
                return

    todo = [p for p in plan if (p[0], p[1]) not in done]
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for fut in [ex.submit(do_batch, *p) for p in todo]:
            fut.result()
    if stop.is_set():
        sys.exit(3)
    print("all batches done", flush=True)


if __name__ == "__main__":
    main()

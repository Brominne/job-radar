"""Label job_family / track / std_level with Opus (prompt label_prompt.FIELDS_V3), batches of 10, resumable.

    python -m training.label_fields --out DIR --part NAME=DB::IDS.jsonl[::SPLITS] [--part ...] \
        [--strip-pay NAME] [--repeat 150]

A part is a set of job ids (a manifest / selection .jsonl with "job_id" and optionally "split") read from one
database copy. Batches never mix parts. run 1 = every job once; run 2 = --repeat jobs again in other batches
(how often Opus agrees with itself). --strip-pay removes stated pay from that part's input (parsed.salary and
jd lines that mention pay), for postings whose pay is later used to check the level.
Results: DIR/results.jsonl (one line per job label), DIR/calls.jsonl (one per call). Nothing is written to any
jobs database. Stops (exit 3) when the usage window passes --max-util / --max-week; run again to resume.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from jobtracker.review import core
from jobtracker.review.engines import call_claude
from training.label_gold import MODEL, load_jsonl
from training.label_prompt import FIELDS_V3_SCHEMA, build_fields_prompt

PAY = re.compile(r"(salary|compensation|pay range|base pay|pay scale|\bSGD\b|\bUSD\b|S\$|\$\s?\d|\d{2,3},\d{3}|"
                 r"per (month|annum|year|hour)|remuneration|total rewards|\bOTE\b|on[- ]target earnings)", re.I)


def strip_pay(p: dict) -> dict:
    q = json.loads(json.dumps(p))
    q["parsed"]["salary"] = None
    q["jd"] = "\n".join(ln for ln in q["jd"].splitlines() if not PAY.search(ln))
    return q


def check(structured, ids):
    if not isinstance(structured, dict) or not isinstance(structured.get("labels"), list):
        return {}, ["no labels array"]
    by_id, problems = {}, []
    for lb in structured["labels"]:
        jid = lb.get("job_id") if isinstance(lb, dict) else None
        if jid not in ids:
            problems.append(f"unexpected job_id {jid}")
        elif jid in by_id:
            problems.append(f"duplicate job_id {jid}")
        else:
            by_id[jid] = {k: lb.get(k) for k in ("job_family", "track", "std_level", "level_basis")}
    missing = [j for j in ids if j not in by_id]
    if missing:
        problems.append(f"missing job_ids {missing}")
    return by_id, problems


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--part", action="append", required=True, help="NAME=DB::IDS.jsonl[::split,split]")
    ap.add_argument("--strip-pay", action="append", default=[])
    ap.add_argument("--batch", type=int, default=10)
    ap.add_argument("--repeat", type=int, default=150)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--max-util", type=float, default=0.8)
    ap.add_argument("--max-week", type=float, default=0.97)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0, help="only the first N batches (smoke test)")
    ap.add_argument("--model", default=MODEL)
    a = ap.parse_args(argv)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(a.seed)
    payloads, hashes, plan, pool = {}, {}, [], []
    for spec in a.part:
        name, rest = spec.split("=", 1)
        bits = rest.split("::")
        splits = set(bits[2].split(",")) if len(bits) > 2 else None
        ids = sorted({m["job_id"] for m in load_jsonl(Path(bits[1])) if splits is None or m.get("split") in splits})
        conn = sqlite3.connect(f"file:{Path(bits[0]).resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        jobs = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            jobs.update({r["id"]: r for r in conn.execute(
                "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
                f"WHERE j.id IN ({','.join('?' * len(chunk))})", chunk)})
        ids = [j for j in ids if j in jobs]
        for j in ids:
            p = core.payload(conn, jobs[j])
            payloads[(name, j)] = strip_pay(p) if name in a.strip_pay else p
            hashes[(name, j)] = jobs[j]["content_hash"]
        order = ids[:]
        rng.shuffle(order)
        plan += [(name, 1, i // a.batch, order[i:i + a.batch]) for i in range(0, len(order), a.batch)]
        pool += [(name, j) for j in ids]
        conn.close()
    rep = rng.sample(pool, min(a.repeat, len(pool)))
    by_part = {}
    for name, j in rep:
        by_part.setdefault(name, []).append(j)
    for name, js in by_part.items():
        rng.shuffle(js)
        plan += [(name, 2, i // a.batch, js[i:i + a.batch]) for i in range(0, len(js), a.batch)]
    if a.limit:
        plan = plan[:a.limit]

    done = {(c["part"], c["run"], c["batch"]) for c in load_jsonl(out / "calls.jsonl") if c.get("complete")}
    lock, stop = threading.Lock(), threading.Event()

    def do_batch(name, run, b, bids):
        for attempt in (1, 2):
            if stop.is_set():
                return
            r = call_claude(a.model, build_fields_prompt([payloads[(name, j)] for j in bids]), effort=a.effort,
                            schema=FIELDS_V3_SCHEMA)
            by_id, problems = check(r.structured if r.ok else None, bids)
            complete = r.ok and not problems
            with lock:
                with (out / "calls.jsonl").open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"part": name, "run": run, "batch": b, "attempt": attempt, "job_ids": bids,
                                        "ok": r.ok, "complete": complete, "problems": problems, "error": r.error,
                                        "duration_s": round(r.duration_s, 1), "input_tokens": r.input_tokens,
                                        "output_tokens": r.output_tokens, "thinking_tokens": r.thinking_tokens,
                                        "five_hour": r.five_hour, "seven_day": r.seven_day}) + "\n")
                if r.ok:
                    with (out / "results.jsonl").open("a", encoding="utf-8") as f:
                        for jid, lb in by_id.items():
                            f.write(json.dumps({"part": name, "run": run, "batch": b, "attempt": attempt, "job_id": jid,
                                                "content_hash": hashes[(name, jid)], "label": lb}, ensure_ascii=False) + "\n")
                print(f"{name} run {run} batch {b} attempt {attempt}: ok={r.ok} complete={complete} "
                      f"{round(r.duration_s)}s 5h={r.five_hour} 7d={r.seven_day} {problems or ''} {r.error or ''}", flush=True)
                over = (r.five_hour is not None and r.five_hour >= a.max_util) or \
                       (r.seven_day is not None and r.seven_day >= a.max_week)
                if r.exhausted or over:
                    if not stop.is_set():
                        print(f"stopping: usage at 5h={r.five_hour} 7d={r.seven_day} (resets {r.resets_at}); "
                              "run again to resume", flush=True)
                        (out / "usage-reset.txt").write_text(str(r.resets_at or ""), encoding="utf-8")
                    stop.set()
            if complete:
                return

    todo = [p for p in plan if (p[0], p[1], p[2]) not in done]
    print(f"{len(plan)} batches planned, {len(todo)} to do", flush=True)
    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        for fut in [ex.submit(do_batch, *p) for p in todo]:
            fut.result()
    if stop.is_set():
        sys.exit(3)
    print("all batches done", flush=True)


if __name__ == "__main__":
    main()

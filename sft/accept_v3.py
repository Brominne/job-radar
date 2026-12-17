"""Acceptance test of the v3 Ollama model through the production code path (jobtracker.review.local),
on the held-out postings: gold (205), test2 (70) and val (90). Compares with the Opus labels and with the
4-bit adapter's predictions the evaluation was made on.   python accept_v3.py [model]"""
import json
import sqlite3
import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import core, local  # noqa: E402
from training.gold_report import canon  # noqa: E402

S = r"C:\Users\Administrator\review-lab"
V = S + r"\sft\v3"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "jr-v3-q8"
OLD = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree", "posted_date"]
NEW = ["job_family", "track", "std_level"]
DB = {"gold": S + r"\sft\jobs-snapshot.db", "sel": S + r"\sft\jobs-snapshot-2.db", "sup": S + r"\salary\jobs-snap.db"}
man = [json.loads(x) for x in open(V + r"\data\manifest.jsonl", encoding="utf-8")]
summary = {}
for split in ("gold", "test2", "val"):
    rows_m = [m for m in man if m["split"] == split]
    rows = [json.loads(x) for x in open(V + rf"\data\{split}.jsonl", encoding="utf-8")]
    opus = {(m["part"], m["job_id"]): json.loads(r["messages"][2]["content"]) for m, r in zip(rows_m, rows)}
    adapter = {}
    for p in map(json.loads, open(V + rf"\preds\v3-{split}.jsonl", encoding="utf-8")):
        m = rows_m[p["row"]]
        adapter[(m["part"], m["job_id"])] = p.get("json") or {}
    payloads, keys = [], {}
    for part in sorted({m["part"] for m in rows_m}):
        c = sqlite3.connect(DB[part])
        c.row_factory = sqlite3.Row
        ids = [m["job_id"] for m in rows_m if m["part"] == part]
        for j in c.execute("select j.*, s.key source, s.name company from jobs j join sources s on s.id=j.source_id "
                           f"where j.id in ({','.join(map(str, ids))})"):
            pl = core.payload(c, j)
            keys[id(pl)] = (part, j["id"])
            payloads.append(pl)
    t0, got, errs = time.time(), [], []
    for i in range(0, len(payloads), 16):
        batch = payloads[i:i + 16]
        r = local.call_local(MODEL, batch, "ollama")
        by = {rv["job_id"]: rv for rv in (r.structured or {}).get("reviews") or []}
        for pl in batch:
            if pl["job_id"] in by:
                got.append((keys[id(pl)], by[pl["job_id"]]))
        if r.error:
            errs.append(r.error)
    dt = time.time() - t0
    n = len(got)
    vo = {f: 0 for f in OLD + NEW}
    va = {f: 0 for f in OLD + NEW}
    near = 0
    for k, rv in got:
        for f in OLD:
            vo[f] += canon(f, rv.get(f)) == canon(f, opus[k].get(f))
            va[f] += canon(f, rv.get(f)) == canon(f, (adapter.get(k) or {}).get(f))
        for f in NEW:
            vo[f] += rv.get(f) == opus[k].get(f)
            va[f] += rv.get(f) == (adapter.get(k) or {}).get(f)
        a, b = rv.get("std_level"), opus[k].get("std_level")
        near += isinstance(a, int) and isinstance(b, int) and abs(a - b) <= 1
    old_o = 100 * sum(vo[f] for f in OLD) / max(1, n * len(OLD))
    old_a = 100 * sum(va[f] for f in OLD) / max(1, n * len(OLD))
    summary[split] = {"n": n, "of": len(payloads), "errors": len(errs), "old_vs_opus": round(old_o, 1), "old_vs_adapter": round(old_a, 1),
                      **{f"{f}_vs_opus": round(100 * vo[f] / max(1, n), 1) for f in NEW},
                      **{f"{f}_vs_adapter": round(100 * va[f] / max(1, n), 1) for f in NEW},
                      "level_within_one": round(100 * near / max(1, n), 1), "sec_per_posting": round(dt / max(1, n), 2)}
    print(f"\n== {split}: {n}/{len(payloads)} reviewed in {dt:.0f}s ({dt / max(1, n):.2f} s/posting); errors: {errs[:2]}")
    print(f"   vs Opus:          old fields {old_o:.1f}%  " + " ".join(f"{f} {100 * vo[f] / max(1, n):.1f}" for f in OLD + NEW) + f"  level±1 {100 * near / max(1, n):.1f}")
    print(f"   vs 4-bit adapter: old fields {old_a:.1f}%  " + " ".join(f"{f} {100 * va[f] / max(1, n):.1f}" for f in OLD + NEW))
json.dump(summary, open(V + r"\acceptance.json", "w"), indent=1)
local.unload_ollama(MODEL)

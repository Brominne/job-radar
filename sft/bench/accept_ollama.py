"""Acceptance test of the Ollama model through the production code path, on all held-out postings:
gold (205) + test2 (70). Compares with Opus labels and with the original (jr server / 4-bit) predictions."""
import json
import sqlite3
import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import core, local  # noqa: E402
from training.gold_report import canon  # noqa: E402

S = r"C:\Users\Administrator\review-lab\sft"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "jr-v2c-q8"
F = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree", "posted_date"]
man = [json.loads(l) for l in open(S + r"\v2-claude\manifest.jsonl")]

for split, db, pred_file in (("gold", "jobs-snapshot.db", "v2claude-gold.jsonl"),
                             ("test2", "jobs-snapshot-2.db", "v2claude-test2.jsonl")):
    ids = [m["job_id"] for m in man if m["split"] == split]
    rows = [json.loads(l) for l in open(S + rf"\v2-claude\{split}.jsonl", encoding="utf-8")]
    opus = {j: json.loads(r["messages"][2]["content"]) for j, r in zip(ids, rows)}
    jr = {ids[p["row"]]: p["json"] for p in map(json.loads, open(S + rf"\preds\{pred_file}", encoding="utf-8"))}
    c = sqlite3.connect(S + "\\" + db)
    c.row_factory = sqlite3.Row
    jobs = c.execute("select j.*, s.key source, s.name company from jobs j join sources s on s.id=j.source_id "
                     f"where j.id in ({','.join(map(str, ids))})").fetchall()
    payloads = [core.payload(c, j) for j in jobs]
    t0, reviews, errs = time.time(), [], []
    for i in range(0, len(payloads), 16):
        r = local.call_local(MODEL, payloads[i:i + 16], "ollama")
        reviews += (r.structured or {}).get("reviews") or []
        if r.error:
            errs.append(r.error)
    dt = time.time() - t0
    n = len(reviews)
    vs_opus = {f: 0 for f in F}
    vs_jr = {f: 0 for f in F}
    for rv in reviews:
        for f in F:
            vs_opus[f] += canon(f, rv.get(f)) == canon(f, opus[rv["job_id"]].get(f))
            vs_jr[f] += canon(f, rv.get(f)) == canon(f, (jr.get(rv["job_id"]) or {}).get(f))
    tot = n * len(F)
    print(f"\n== {split}: {n}/{len(payloads)} reviewed in {dt:.0f}s ({dt / max(1, n):.2f} s/posting); errors: {errs[:2]}")
    print(f"   vs Opus: ALL {100 * sum(vs_opus.values()) / tot:.1f}%  " +
          " ".join(f"{f} {100 * v / n:.1f}" for f, v in vs_opus.items()))
    print(f"   vs original 4-bit model: ALL {100 * sum(vs_jr.values()) / tot:.1f}%  " +
          " ".join(f"{f} {100 * v / n:.1f}" for f, v in vs_jr.items()))

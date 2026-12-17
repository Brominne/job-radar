import json
import sqlite3
import sys
import time

sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import core, local  # noqa: E402
from training.gold_report import canon  # noqa: E402

S = r"C:\Users\Administrator\review-lab\sft"
man = [json.loads(l) for l in open(S + r"\v2-claude\manifest.jsonl") if json.loads(l)["split"] == "gold"]
gold = [json.loads(json.loads(l)["messages"][2]["content"]) for l in open(S + r"\v2-claude\gold.jsonl", encoding="utf-8")]
ref = {m["job_id"]: g for m, g in zip(man, gold)}
c = sqlite3.connect(S + r"\jobs-snapshot.db")
c.row_factory = sqlite3.Row
ids = [m["job_id"] for m in man][16:24]
jobs = c.execute("select j.*, s.key source, s.name company from jobs j join sources s on s.id=j.source_id "
                 f"where j.id in ({','.join(map(str, ids))})").fetchall()
payloads = [core.payload(c, j) for j in jobs]
t0 = time.time()
r = local.call_local("jr-v2c", payloads)
print("ok", r.ok, "| reviews", len(r.structured["reviews"]), "| error", r.error, "| sec", round(time.time() - t0, 1))
F = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree", "posted_date"]
agree = tot = 0
for rv in r.structured["reviews"]:
    g = ref[rv["job_id"]]
    for f in F:
        tot += 1
        agree += canon(f, rv.get(f)) == canon(f, g.get(f))
    v = core.assess(next(j for j in jobs if j["id"] == rv["job_id"]), rv)
    assert "salary" not in v["fields"], "salary must not be written"
print(f"agreement with Opus on {len(r.structured['reviews'])} postings: {agree}/{tot} = {100 * agree / tot:.1f}%")
print("sample:", json.dumps({k: r.structured["reviews"][0][k] for k in ("job_id", "level", "org")}, ensure_ascii=False)[:300])

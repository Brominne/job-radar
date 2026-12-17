import json, sqlite3, sys, time
sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import core, local
S = r"C:\Users\Administrator\review-lab\sft"
ids = [json.loads(l)["job_id"] for l in open(S + r"\v2-claude\manifest.jsonl") if json.loads(l)["split"] == "gold"][100:132]
c = sqlite3.connect(S + r"\jobs-snapshot.db"); c.row_factory = sqlite3.Row
jobs = c.execute(f"select j.*, s.key source, s.name company from jobs j join sources s on s.id=j.source_id where j.id in ({','.join(map(str, ids))})").fetchall()
p = [core.payload(c, j) for j in jobs]
local.call_local("jr-v2c-q8", p[:4], "ollama")          # warm-up (load)
t0 = time.time(); n = 0
for i in range(0, len(p), 16):
    r = local.call_local("jr-v2c-q8", p[i:i + 16], "ollama"); n += len(r.structured["reviews"])
print(f"{n}/{len(p)} in {time.time() - t0:.0f}s -> {(time.time() - t0) / n:.2f} s/posting with 4 in flight")

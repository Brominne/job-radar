"""Run the real Runner for 3 batches with every store / engine / progress step timed."""
import json, sys, time
sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import run, local
from jobtracker.review.store import RemoteStore
from jobtracker.review import engines

T0 = time.time()
def log(msg): print(f"{time.time() - T0:7.1f}s  {msg}", flush=True)

def timed(name, f):
    def w(*a, **k):
        s = time.time(); log(f"> {name}")
        try: return f(*a, **k)
        finally: log(f"< {name} {time.time() - s:.2f}s")
    return w

st = RemoteStore("lhsg")
for m in ("queue", "apply", "counts", "push_progress"):
    setattr(st, m, timed("store." + m, getattr(st, m)))
local.runtime_snapshot = timed("runtime_snapshot", local.runtime_snapshot)
e, mdl, caller = engines.ENGINES["ollama-v2c"]
engines.ENGINES["ollama-v2c"] = (e, mdl, timed("engine call", caller))
plan = json.load(open(r"C:\Users\Administrator\review-lab\plan.json", encoding="utf-8"))
r = run.Runner(plan, st)
r.write_progress = timed("write_progress", r.write_progress)
n = 0
orig = r.do_batch
def limited(key, items):
    global n
    n += 1
    if n > 3:
        run.STOP_FILE.touch(); r.pending = items + r.pending; return
    return timed("do_batch", orig)(key, items)
r.do_batch = limited
r.run()
run.STOP_FILE.unlink(missing_ok=True)

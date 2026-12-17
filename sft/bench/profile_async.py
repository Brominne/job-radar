"""Real runner + AsyncStore for N batches; prints per-batch timestamps and I/O stats."""
import json, sys, time
sys.path.insert(0, r"C:\Users\Administrator\job-tracker")
from jobtracker.review import run
from jobtracker.review.store import AsyncStore, RemoteStore
N = int(sys.argv[1]) if len(sys.argv) > 1 else 4
plan = json.load(open(r"C:\Users\Administrator\review-lab\plan.json", encoding="utf-8"))
st = AsyncStore(RemoteStore("lhsg"), rereview_unless=plan.get("rereview_unless_engine"))
r = run.Runner(plan, st)
T0 = time.time(); n = 0; orig = r.do_batch
def limited(key, items):
    global n
    n += 1
    if n > N:
        run.STOP_FILE.touch(); r.pending = items + r.pending; return
    s = time.time(); orig(key, items)
    print(f"{s - T0:6.1f}s batch {n}: {len(items)} postings, {time.time() - s:5.1f}s (engine {r.recent[-1]['sec']}s)", flush=True)
r.do_batch = limited
before = st.counts()["verified"]
r.run()
t_end = time.time()
st.close()
run.STOP_FILE.unlink(missing_ok=True)
print(f"run {t_end - T0:.1f}s, flush {time.time() - t_end:.1f}s | io {st.io_stats()}")
print("verified before", before, "after", RemoteStore('lhsg').counts()["verified"])

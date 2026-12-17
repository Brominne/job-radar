"""python -m jobtracker.review <command>

  smoke <engine> [job_id]        one trial review, printed (stored nowhere)
  bench [--engines a,b] [--sizes 10,5,1]   benchmark (stored with status 'test', never applied)
  run [--plan p] [--remote host] production run (desktop; --remote = primary over SSH)
  status                         progress of the last run
  export-queue [limit] [prefix]  (primary) JSON list of postings awaiting review; prefix (e.g. local:) also
                                 re-queues postings last reviewed by another engine
  import-results                 (primary) apply a results message from stdin (JSON)
  counts                         (primary) verified / invalid / open counts as JSON
"""
import json
import sys

from .. import db


def main(argv):
    cmd = argv[0] if argv else "status"
    if cmd == "smoke":
        from . import core
        from .engines import ENGINES
        from .prompt import build_prompt
        key = argv[1]
        conn = db.connect()
        db.init(conn)
        jobs = core.queue(conn, job_ids=[int(argv[2])], include_reviewed=True) if len(argv) > 2 else \
            [j for j in core.queue(conn, include_reviewed=True) if len(core.jd_text(j)) > 1500][:1]
        engine, model, caller = ENGINES[key]
        r = caller(build_prompt([core.payload(conn, j) for j in jobs]))
        print("ok", r.ok, "| err", r.error, "| in", r.input_tokens, "out", r.output_tokens, "think", r.thinking_tokens,
              "cache_r", r.cache_read_tokens, "cache_w", r.cache_write_tokens, "cost", r.cost_usd, "5h", r.five_hour,
              "dur", round(r.duration_s, 1))
        by_id, problems = core.check_batch(r.structured if r.ok else None, [j["id"] for j in jobs])
        print("problems", problems)
        for j in jobs:
            rv = by_id.get(j["id"])
            if not rv:
                print("no review; raw tail:", r.raw_tail[-600:])
                continue
            v = core.assess(j, rv)
            print(j["id"], j["source"], j["title"], "| evidence", v["evidence_ok"], "/", v["evidence_total"])
            for f, o in v["fields"].items():
                print(f"  {f:16} {str(o['status']):9} acc={o['accepted']} ver={o['verified']} "
                      f"val={json.dumps(o['value'], ensure_ascii=False)[:90]}")
    elif cmd == "bench":
        from . import bench
        engines = sizes = None
        if "--engines" in argv:
            engines = argv[argv.index("--engines") + 1].split(",")
        if "--sizes" in argv:
            sizes = tuple(int(x) for x in argv[argv.index("--sizes") + 1].split(","))
        bench.main(engines, sizes or (10, 5, 1))
    elif cmd == "run":
        from . import run
        run.main(argv[1:])
    elif cmd == "status":
        from . import run
        print(run.status_text())
    elif cmd == "put-progress":
        from . import store
        out = store.put_progress(json.loads(sys.stdin.buffer.read().decode("utf-8")))
        sys.stdout.buffer.write(json.dumps(out).encode("utf-8"))
    elif cmd in ("export-queue", "import-results", "counts"):
        from . import store
        conn = db.connect()
        db.init(conn)
        if cmd == "export-queue":
            out = store.export_queue(conn, int(argv[1]) if len(argv) > 1 else 200, argv[2] if len(argv) > 2 else None)
        elif cmd == "import-results":
            from .. import config
            if config.role() != "primary":
                print(json.dumps({"error": f"role is {config.role()}; results go to the primary"}))
                sys.exit(3)
            out = store.import_results(conn, json.loads(sys.stdin.buffer.read().decode("utf-8")))
        else:
            out = store.counts(conn)
        sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))
    else:
        print(__doc__)


main(sys.argv[1:])

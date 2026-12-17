"""Benchmark engines x batch sizes on the same jobs.

    python -m jobtracker.review bench [--engines a,b] [--sizes 10,5,1]

Every engine reviews the same 10 jobs three ways: one call of 10, two calls of 5,
ten calls of 1. Reviews are stored (not applied). The report compares, per engine
and batch size: valid output, evidence verification, agreement with the
cross-engine consensus, tokens and time per job (and Claude's list-price cost).
"""
from __future__ import annotations

import collections
import json
import random
import threading
from datetime import datetime

from .. import db
from . import core
from .engines import ENGINES, LAB
from .prompt import build_prompt

CLAUDE_STOP_AT = 0.90       # keep 10 % of the five-hour window
KEY_FIELDS = ["level", "min_years", "degree", "employment_type", "workplace_type", "requisition_id",
              "salary_stated", "salary_min", "salary_max"]


def pick_jobs(conn, n=10, seed=11):
    """One job per source with a real JD, preferring the bigger sources; deterministic."""
    rows = core.queue(conn, include_reviewed=True)
    by = collections.defaultdict(list)
    for r in rows:
        if len(core.jd_text(r)) > 400:
            by[r["source"]].append(r)
    rnd = random.Random(seed)
    order = sorted(by, key=lambda k: -len(by[k]))
    picked = [rnd.choice(by[k]) for k in order[:n]]
    return picked


def _key_values(rv):
    out = {}
    for f in ["level", "min_years", "degree", "employment_type", "workplace_type", "requisition_id"]:
        v = (rv.get(f) or {}).get("value")
        out[f] = str(v).strip().lower() if v not in (None, "", "unknown") else None
    s = rv.get("salary") or {}
    out["salary_stated"] = "yes" if s.get("basis") == "stated" else "no"
    out["salary_min"] = s.get("min") if s.get("basis") == "stated" else None
    out["salary_max"] = s.get("max") if s.get("basis") == "stated" else None
    return out


def run_engine(key, jobs, sizes, run_id, results, lock, status):
    engine, model, caller = ENGINES[key]
    conn = db.connect()
    ids = [j["id"] for j in jobs]
    for size in sizes:
        chunks = [jobs[i:i + size] for i in range(0, len(jobs), size)]
        for ci, chunk in enumerate(chunks):
            if engine == "claude" and status.get("claude_util", 0) >= CLAUDE_STOP_AT:
                with lock:
                    results.append({"key": key, "size": size, "chunk": ci, "skipped": "claude 5h guard"})
                continue
            prompt = build_prompt([core.payload(conn, j) for j in chunk])
            r = caller(prompt)
            bkey = f"bench:{key}:b{size}:{ci}"
            core.log_call(conn, run_id, bkey, engine, model, len(chunk), r)
            if r.five_hour is not None:
                status["claude_util"] = max(status.get("claude_util", 0), r.five_hour)
            by_id, problems = core.check_batch(r.structured if r.ok else None, [j["id"] for j in chunk])
            rec = {"key": key, "size": size, "chunk": ci, "ok": r.ok, "error": r.error, "problems": problems,
                   "in": r.input_tokens, "out": r.output_tokens, "think": r.thinking_tokens,
                   "cache_read": r.cache_read_tokens, "cache_write": r.cache_write_tokens, "cost": r.cost_usd,
                   "dur": r.duration_s, "five_hour": r.five_hour, "jobs": {}}
            for j in chunk:
                rv = by_id.get(j["id"])
                if rv is None:
                    continue
                verdict = core.assess(j, rv)
                core.store(conn, run_id, bkey, engine, model, j, rv, verdict, apply=False)
                rec["jobs"][j["id"]] = {"ev_ok": verdict["evidence_ok"], "ev_total": verdict["evidence_total"],
                                        "kv": _key_values(rv)}
            conn.commit()
            with lock:
                results.append(rec)
                print(f"[{datetime.now():%H:%M:%S}] {key} b{size}#{ci}: ok={r.ok} jobs={len(rec['jobs'])}/{len(chunk)} "
                      f"in={r.input_tokens} out={r.output_tokens}+{r.thinking_tokens} dur={r.duration_s:.0f}s"
                      + (f" 5h={r.five_hour}" if r.five_hour is not None else "")
                      + (f" ERR={r.error[:120]}" if r.error else "") + (f" PROB={problems}" if problems else ""),
                      flush=True)
    conn.close()


def report(results, jobs, path_md, path_json):
    ids = [j["id"] for j in jobs]
    # consensus per job/field across every valid review
    votes = collections.defaultdict(collections.Counter)
    for rec in results:
        for jid, jr in rec.get("jobs", {}).items():
            for f, v in jr["kv"].items():
                votes[(jid, f)][json.dumps(v)] += 1
    consensus = {}
    for (jid, f), c in votes.items():
        (top, n), *rest = c.most_common()
        if not rest or n > rest[0][1]:
            consensus[(jid, f)] = top
    rows = []
    groups = collections.defaultdict(list)
    for rec in results:
        groups[(rec["key"], rec["size"])].append(rec)
    for (key, size), recs in sorted(groups.items(), key=lambda x: (x[0][0], -x[0][1])):
        if any(r.get("skipped") for r in recs):
            rows.append({"engine": key, "batch": size, "skipped": True})
            continue
        njobs = sum(len(r["jobs"]) for r in recs)
        tok_in = sum(r["in"] + r["cache_read"] + r["cache_write"] for r in recs)
        tok_out = sum(r["out"] + r["think"] for r in recs)
        cost = sum(r["cost"] or 0 for r in recs)
        ev_ok = sum(j["ev_ok"] for r in recs for j in r["jobs"].values())
        ev_tot = sum(j["ev_total"] for r in recs for j in r["jobs"].values())
        agree = tot = 0
        for r in recs:
            for jid, jr in r["jobs"].items():
                for f, v in jr["kv"].items():
                    if (jid, f) in consensus:
                        tot += 1
                        agree += json.dumps(v) == consensus[(jid, f)]
        rows.append({
            "engine": key, "batch": size, "calls": len(recs), "calls_ok": sum(r["ok"] for r in recs),
            "jobs_valid": njobs, "jobs_total": len(ids),
            "in_per_job": round(tok_in / max(njobs, 1)), "out_per_job": round(tok_out / max(njobs, 1)),
            "uncached_in_per_job": round(sum(r["in"] for r in recs) / max(njobs, 1)),
            "cost_per_job": round(cost / max(njobs, 1), 5) if cost else None,
            "sec_per_job": round(sum(r["dur"] for r in recs) / max(njobs, 1), 1),
            "evidence": f"{ev_ok}/{ev_tot}", "evidence_rate": round(ev_ok / ev_tot, 3) if ev_tot else 1.0,
            "agreement": round(agree / tot, 3) if tot else None,
            "errors": [r["error"][:160] for r in recs if r.get("error")][:3],
            "problems": [p for r in recs for p in r["problems"]][:5],
        })
    # gates and recommendation
    def passes(r):
        return (not r.get("skipped") and r["jobs_valid"] == r["jobs_total"] and r["evidence_rate"] >= 0.9
                and (r["agreement"] or 0) >= 0.8)
    rec = {}
    for eng in ("agy", "claude"):
        cand = [r for r in rows if r["engine"].startswith(eng) and passes(r)]
        if eng == "agy":
            cand.sort(key=lambda r: (r["in_per_job"] + r["out_per_job"], r["sec_per_job"]))
        else:
            cand.sort(key=lambda r: (r["cost_per_job"] or 9e9, r["sec_per_job"]))
        rec[eng] = [{"engine": r["engine"], "batch": r["batch"]} for r in cand]
    json.dump({"rows": rows, "recommend": rec, "job_ids": ids}, open(path_json, "w", encoding="utf-8"), indent=1)
    lines = [f"# Review benchmark ({datetime.now():%Y-%m-%d %H:%M})", "",
             f"Jobs: {len(ids)} (one per source): {ids}", "",
             "| engine | batch | calls ok | jobs valid | input tok/job | output tok/job | uncached in/job | "
             "Claude $/job (list price) | s/job | evidence | agreement | pass |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r.get("skipped"):
            lines.append(f"| {r['engine']} | {r['batch']} | skipped (Claude 5h guard) |||||||||")
            continue
        lines.append(f"| {r['engine']} | {r['batch']} | {r['calls_ok']}/{r['calls']} | {r['jobs_valid']}/{r['jobs_total']} "
                     f"| {r['in_per_job']} | {r['out_per_job']} | {r['uncached_in_per_job']} | "
                     f"{r['cost_per_job'] if r['cost_per_job'] is not None else '-'} | {r['sec_per_job']} | "
                     f"{r['evidence']} | {r['agreement']} | {'yes' if passes(r) else 'no'} |")
    lines += ["", "Pass = all jobs returned valid, evidence verified >= 90 %, agreement with consensus >= 80 %.",
              "", "Recommended (cheapest passing first):", "```", json.dumps(rec, indent=1), "```"]
    for r in rows:
        if r.get("errors") or r.get("problems"):
            lines.append(f"- {r['engine']} b{r['batch']}: errors={r.get('errors')} problems={r.get('problems')}")
    open(path_md, "w", encoding="utf-8").write("\n".join(lines) + "\n")
    return rows, rec


def main(engines=None, sizes=(10, 5, 1)):
    conn = db.connect()
    db.init(conn)
    jobs = pick_jobs(conn)
    run_id = conn.execute("INSERT INTO review_runs(kind, started_at, status, config, total_jobs) VALUES "
                          "('bench', ?, 'running', ?, ?)",
                          (db.now_iso(), json.dumps({"engines": engines, "sizes": sizes}), len(jobs))).lastrowid
    conn.commit()
    print(f"bench run {run_id}: jobs {[ (j['id'], j['source']) for j in jobs]}", flush=True)
    results, lock, status = [], threading.Lock(), {}
    threads = [threading.Thread(target=run_engine, args=(k, jobs, list(sizes), run_id, results, lock, status))
               for k in (engines or list(ENGINES))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    LAB.mkdir(parents=True, exist_ok=True)
    rows, rec = report(results, jobs, LAB / "bench-report.md", LAB / "bench-report.json")
    conn.execute("UPDATE review_runs SET status='done', finished_at=? WHERE id=?", (db.now_iso(), run_id))
    conn.commit()
    print(open(LAB / "bench-report.md", encoding="utf-8").read())

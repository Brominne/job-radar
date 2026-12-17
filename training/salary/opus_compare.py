"""Our salary estimate next to Opus's web-researched reference salary, posting by posting.

    python -m training.salary.opus_compare --v3 <review-lab>/sft/v3 --lab <review-lab> [--out compare.csv]

Reads the reference labels (training/label_salary.py -> v3/salary/results.jsonl), rebuilds each posting from the
snapshot it was labelled on, and runs the production estimator (jobtracker.salary.estimate) with the fields the
local review model predicted for it (v3/preds). Standard library only.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import sqlite3
import statistics as st
from pathlib import Path

from jobtracker.salary import estimate as E
from jobtracker.salary import taxonomy as T


def load_jsonl(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def monthly_sgd(lo, hi, cur, per):
    if lo is None or hi is None or cur != "SGD" or per not in ("month", "year"):
        return None
    k = 12.0 if per == "year" else 1.0
    return lo / k, hi / k


def run(v3: str, lab: str) -> tuple[list, dict]:
    v3, lab = Path(v3), Path(lab)
    db = {"gold": lab / "sft" / "jobs-snapshot.db", "sel": lab / "sft" / "jobs-snapshot-2.db", "sup": lab / "salary" / "jobs-snap.db"}
    man = load_jsonl(v3 / "data" / "manifest.jsonl")
    pred = {}
    for split in ("gold", "test2", "val"):
        rows = [m for m in man if m["split"] == split]
        for p in load_jsonl(v3 / "preds" / f"v3-{split}.jsonl"):
            m = rows[p["row"]]
            pred[(m["part"], m["job_id"])] = (split, p.get("json") or {})
    conns = {}
    model = E.model()
    out = []
    val = lambda f: f.get("value") if isinstance(f, dict) else None        # noqa: E731
    for r in load_jsonl(v3 / "salary" / "results.jsonl"):
        part, jid, s = r["part"], r["job_id"], r["salary"]
        c = conns.setdefault(part, sqlite3.connect(f"file:{db[part].as_posix()}?mode=ro", uri=True))
        c.row_factory = sqlite3.Row
        j = c.execute("select j.*, s.key source from jobs j join sources s on s.id=j.source_id where j.id=?", (jid,)).fetchone()
        countries = sorted({x[0] for x in c.execute("select country from job_locations where job_id=?", (jid,)) if x[0]})
        if not countries and "singapore" in (j["locations_text"] or "").lower():
            countries = ["SG"]
        split, pj = pred.get((part, jid), ("?", {}))
        ai = {"job_family": pj.get("job_family"), "track": pj.get("track"), "std_level": pj.get("std_level"),
              "min_years": val(pj.get("min_years")), "level": val(pj.get("level")), "employment_type": val(pj.get("employment_type"))}
        job = {"source": j["source"], "title": j["title"], "min_years": j["min_years"], "level": j["level"],
               "employment_type": j["employment_type"], "countries": countries, "salary_max": None, "ai": ai}
        est, why = E.explain(job, model)                    # stated pay hidden: what would we have estimated?
        stated = monthly_sgd(j["salary_min"] if j["salary_min"] is not None else j["salary_max"], j["salary_max"],
                             j["salary_currency"], j["salary_period"]) if j["salary_max"] else None
        opus = monthly_sgd(s["min"], s["max"], s["currency"], s["period"]) if s["basis"] != "none" else None
        row = {"split": split, "company": j["source"], "title": j["title"], "sg": "SG" in countries,
               "family": ai["job_family"] or "", "std_level": ai["std_level"],
               "ours": (est["min"], est["max"]) if est else None, "ours_mid": est["mid"] if est else None,
               "tier": est["tier"] if est else "", "ours_why_not": why,
               "opus": opus, "opus_basis": s["basis"], "opus_conf": s["confidence"], "opus_level": s["level"] or "",
               "opus_raw": f"{s['min']}-{s['max']} {s['currency']}/{s['period']}",
               "stated": stated, "sources": s["sources"], "note": s["note"] or ""}
        if est and opus and s["basis"] != "stated":
            om = math.sqrt(opus[0] * opus[1])
            row["ratio"] = est["mid"] / om
            row["overlap"] = est["min"] <= opus[1] and est["max"] >= opus[0]
        out.append(row)

    def stats(rows):
        rs = [math.log(r["ratio"]) for r in rows]
        if not rs:
            return {"n": 0}
        a = [abs(x) for x in rs]
        return {"n": len(rs), "median_ratio": math.exp(st.median(rs)), "p25": math.exp(st.quantiles(rs, n=4)[0]) if len(rs) > 3 else None,
                "p75": math.exp(st.quantiles(rs, n=4)[2]) if len(rs) > 3 else None, "mean_abs": st.mean(a),
                "within20": sum(x <= math.log(1.2) for x in a) / len(a), "within30": sum(x <= math.log(1.3) for x in a) / len(a),
                "overlap": sum(r["overlap"] for r in rows) / len(rows)}

    sg = [r for r in out if r["sg"]]
    both = [r for r in sg if "ratio" in r]
    summary = {
        "postings": len(out), "sg": len(sg),
        "opus_basis_sg": dict(collections.Counter(r["opus_basis"] for r in sg)),
        "opus_with_sgd_number": sum(1 for r in sg if r["opus"]),
        "ours_with_estimate": sum(1 for r in sg if r["ours"]),
        "ours_why_not": dict(collections.Counter(r["ours_why_not"] for r in sg if not r["ours"])),
        "both": stats(both),
        "by_tier": {t: stats([r for r in both if r["tier"] == t]) for t in sorted({r["tier"] for r in both})},
        "by_opus_basis": {b: stats([r for r in both if r["opus_basis"] == b]) for b in sorted({r["opus_basis"] for r in both})},
        "by_company": {c: stats([r for r in both if r["company"] == c]) for c, n in collections.Counter(r["company"] for r in both).most_common() if n >= 5},
        "by_family": {f: stats([r for r in both if r["family"] == f]) for f, n in collections.Counter(r["family"] for r in both).most_common() if n >= 5},
        "in_scope_no_estimate_but_opus": sum(1 for r in sg if not r["ours"] and r["opus"] and r["family"] in T.ESTIMATE_FAMILIES),
    }
    truth = [r for r in out if r["stated"]]
    summary["stated_sgd"] = [{"company": r["company"], "title": r["title"][:50], "stated": [round(x) for x in r["stated"]],
                              "ours": r["ours"], "opus_basis": r["opus_basis"], "opus": [round(x) for x in r["opus"]] if r["opus"] else None}
                             for r in truth]
    return out, summary


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--v3", required=True)
    ap.add_argument("--lab", required=True)
    ap.add_argument("--out")
    a = ap.parse_args()
    rows, summary = run(a.v3, a.lab)
    out = Path(a.out) if a.out else Path(a.v3) / "salary" / "compare.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["split", "company", "title", "singapore", "family (model)", "std_level (model)", "ours_min", "ours_max", "ours_tier",
                    "ours_no_estimate_reason", "opus_basis", "opus_min_month_sgd", "opus_max_month_sgd", "opus_as_given", "opus_confidence",
                    "opus_level", "ours_mid / opus_mid", "ranges_overlap", "stated_min", "stated_max", "opus_note", "opus_sources"])
        for r in rows:
            w.writerow([r["split"], r["company"], r["title"], int(r["sg"]), r["family"], r["std_level"],
                        *(r["ours"] or ("", "")), r["tier"], r["ours_why_not"], r["opus_basis"],
                        *([round(x) for x in r["opus"]] if r["opus"] else ("", "")), r["opus_raw"], r["opus_conf"], r["opus_level"],
                        round(r["ratio"], 2) if "ratio" in r else "", r.get("overlap", ""),
                        *([round(x) for x in r["stated"]] if r["stated"] else ("", "")), r["note"],
                        " | ".join(f"{s['url']} ({s['figure']})" for s in r["sources"])])
    (out.with_suffix(".json")).write_text(json.dumps(summary, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=1, ensure_ascii=False))
    big = sorted([r for r in rows if "ratio" in r], key=lambda r: -abs(math.log(r["ratio"])))[:10]
    print("\nlargest gaps (ours / opus):")
    for r in big:
        print(f"  {r['company']:10} {r['title'][:46]:46} ours {r['ours'][0]}-{r['ours'][1]} t{r['tier']} L{r['std_level']} | opus {round(r['opus'][0])}-{round(r['opus'][1])} {r['opus_basis']} ({r['opus_level'][:36]}) | x{r['ratio']:.2f}")


if __name__ == "__main__":
    main()

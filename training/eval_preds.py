"""Score model predictions against reference labels, per field.

    python -m training.eval_preds --data v1/test.jsonl --preds preds.jsonl --ref gold-adjudicated.jsonl [--ref test.jsonl]

Rows are matched to references by the user message (the job payload). Org and salary are not scored.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from jobtracker.review import core
from training.gold_report import canon, tag_jaccard
from training.label_gold import load_jsonl

FIELDS = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree",
          "posted_date"]


def key(row):
    return hashlib.sha1(row["messages"][1]["content"].encode()).hexdigest()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--preds", required=True)
    ap.add_argument("--ref", action="append", required=True)
    ap.add_argument("--name", default="model")
    a = ap.parse_args(argv)
    data = load_jsonl(Path(a.data))
    preds = {p["row"]: p for p in load_jsonl(Path(a.preds))}
    n = len(data)
    ok_json = sum(1 for i in range(n) if preds.get(i, {}).get("parsed"))
    secs = [preds[i]["sec"] for i in preds]
    ev_ok = ev_tot = 0
    for i, row in enumerate(data):
        pj = (preds.get(i) or {}).get("json") or {}
        u = json.loads(row["messages"][1]["content"])
        hay = core._norm(" \n ".join([u["parsed"].get("title") or "", "; ".join(u["parsed"].get("locations") or []),
                                      u["jd"]]))
        for f in FIELDS:
            fv = pj.get(f) if isinstance(pj, dict) else None
            if isinstance(fv, dict) and fv.get("status") in ("corrected", "filled"):
                ev_tot += 1
                ev_ok += 1 if fv.get("evidence") and core.evidence_found(fv["evidence"], hay) else 0
    print(f"## {a.name}\n\nrows {n}, valid JSON {ok_json}/{n}, avg {sum(secs) / max(1, len(secs)):.2f} s/row, "
          f"evidence quotes found {ev_ok}/{ev_tot}\n")
    for ref_path in a.ref:
        refs = {key(r): json.loads(r["messages"][2]["content"]) for r in load_jsonl(Path(ref_path))}
        pairs = []
        for i, row in enumerate(data):
            r = refs.get(key(row))
            if r is None or i not in preds:          # rows not predicted yet are left out (see header)
                continue
            pj = (preds.get(i) or {}).get("json")
            pairs.append((pj if isinstance(pj, dict) else {}, r))
        print(f"vs {Path(ref_path).name} (n={len(pairs)})\n\n| field | agree | % |\n|---|---|---|")
        tot = 0
        for f in FIELDS:
            k = sum(1 for p, r in pairs if canon(f, p.get(f)) == canon(f, r.get(f)))
            tot += k
            print(f"| {f} | {k}/{len(pairs)} | {100 * k / max(1, len(pairs)):.1f}% |")
        tj = sum(tag_jaccard(p.get("tags"), r.get("tags")) for p, r in pairs) / max(1, len(pairs))
        print(f"| tags (mean Jaccard) | | {100 * tj:.0f}% |")
        print(f"| **all fields** | {tot}/{len(pairs) * len(FIELDS)} | {100 * tot / max(1, len(pairs) * len(FIELDS)):.1f}% |\n")


if __name__ == "__main__":
    main()

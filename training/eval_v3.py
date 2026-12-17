"""Score v3 predictions against the reference targets, per field (old fields as in eval_preds, plus the new ones).

    python -m training.eval_v3 --data v3/data/gold.jsonl --preds preds/v3-gold.jsonl [--name gold]

Rows are matched by position. Prints a markdown table.
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from jobtracker.review.local import SPECS, schema_errors
from training.eval_preds import FIELDS
from training.gold_report import canon, tag_jaccard
from training.label_gold import load_jsonl


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--preds", required=True)
    ap.add_argument("--name", default="")
    a = ap.parse_args(argv)
    data = load_jsonl(Path(a.data))
    preds = {p["row"]: p for p in load_jsonl(Path(a.preds))}
    pairs, bad = [], 0
    for i, row in enumerate(data):
        pj = (preds.get(i) or {}).get("json")
        if not isinstance(pj, dict) or schema_errors(pj, SPECS["v3"]["schema"]):
            bad += 1
            pj = pj if isinstance(pj, dict) else {}
        pairs.append((pj, json.loads(row["messages"][2]["content"])))
    n = len(pairs)
    print(f"## {a.name or Path(a.data).stem}\n\nrows {n}, outputs that break the schema {bad}\n\n| field | agree | % |\n|---|---|---|")
    tot = 0
    for f in FIELDS:
        k = sum(1 for p, r in pairs if canon(f, p.get(f)) == canon(f, r.get(f)))
        tot += k
        print(f"| {f} | {k}/{n} | {100 * k / max(1, n):.1f}% |")
    print(f"| tags (mean Jaccard) | | {100 * sum(tag_jaccard(p.get('tags'), r.get('tags')) for p, r in pairs) / max(1, n):.0f}% |")
    print(f"| **old fields together** | {tot}/{n * len(FIELDS)} | {100 * tot / max(1, n * len(FIELDS)):.1f}% |")
    for f in ("job_family", "track", "std_level"):
        k = sum(1 for p, r in pairs if p.get(f) == r.get(f))
        print(f"| {f} | {k}/{n} | {100 * k / max(1, n):.1f}% |")
    lv = [(p.get("std_level"), r.get("std_level")) for p, r in pairs if isinstance(r.get("std_level"), int)]
    near = sum(1 for p, r in lv if isinstance(p, int) and abs(p - r) <= 1)
    print(f"| std_level within one level | {near}/{len(lv)} | {100 * near / max(1, len(lv)):.1f}% |")
    conf = collections.Counter((r.get("job_family"), p.get("job_family")) for p, r in pairs if p.get("job_family") != r.get("job_family"))
    if conf:
        print("\nmost common family confusions (reference -> model): " + "; ".join(f"{a_} -> {b} x{c}" for (a_, b), c in conf.most_common(8)))
    off = collections.Counter((r, p) for p, r in lv if p != r)
    if off:
        print("\nmost common level misses (reference -> model): " + "; ".join(f"{a_} -> {b} x{c}" for (a_, b), c in off.most_common(8)))
    print()


if __name__ == "__main__":
    main()

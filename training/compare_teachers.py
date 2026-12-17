"""How close is each teacher's labelling to Opus (v2 rules) on the same jobs and fields?

    python -m training.compare_teachers --ref-gold gold-opus-v2 --ref-sel v2-opus \
        --teacher ds-high=gold-ds-high:v2-ds-high --teacher ds-medium=gold-ds-medium:v2-ds-medium \
        --teacher gemini-neon=:v2-gemini --selection v2-selection.jsonl \
        --db-gold jobs-snapshot.db --db-sel jobs-snapshot-2.db

Both sides are normalised exactly like training targets (status unknown -> value null, etc.).
Opus is the reference, not ground truth: in the blind adjudication Opus won 42 of 53 decided disputes.
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
from pathlib import Path

from training.build_sft_dataset import clean_target
from training.gold_report import canon, tag_jaccard
from training.label_gold import load_jsonl
from training.sft_prompt import output_schema

FIELDS = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree"]


def run1(d: Path) -> dict:
    out = {}
    for r in load_jsonl(d / "results.jsonl"):
        if r["run"] == 1:
            out[r["job_id"]] = r["review"]
    return out


def stats(d: Path) -> dict:
    calls = load_jsonl(d / "calls.jsonl")
    ok = [c for c in calls if c.get("complete")]
    return {"calls": len(calls), "failed_calls": sum(1 for c in calls if not c.get("ok")),
            "sec_per_batch": round(sum(c["duration_s"] for c in ok) / max(1, len(ok)), 1),
            "out_tokens_per_job": round(sum(c.get("output_tokens") or 0 for c in ok) /
                                        max(1, sum(len(c["job_ids"]) for c in ok)))}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref-gold", required=True)
    ap.add_argument("--ref-sel", required=True)
    ap.add_argument("--teacher", action="append", required=True, help="name=GOLD_DIR,SEL_DIR (either may be empty)")
    ap.add_argument("--selection", required=True)
    ap.add_argument("--db-gold", required=True)
    ap.add_argument("--db-sel", required=True)
    a = ap.parse_args(argv)
    schema = output_schema()
    split_of = {x["job_id"]: x["split"] for x in load_jsonl(Path(a.selection))}
    jobs = {}
    for part, db in (("gold", a.db_gold), ("sel", a.db_sel)):
        c = sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        jobs[part] = {r["id"]: r for r in c.execute(
            "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id")}

    def norm(part, jid, rv):
        tgt, why = clean_target(jobs[part][jid], rv, schema)
        if tgt is None:                       # keep the values, but remember the evidence failure
            tgt = {f: (rv.get(f) if isinstance(rv.get(f), dict) else {"value": rv.get(f)}) for f in FIELDS}
            tgt["tags"] = rv.get("tags") or []
        return tgt, why

    ref = {"gold": run1(Path(a.ref_gold)), "sel": run1(Path(a.ref_sel))}
    ref_n = {p: {j: norm(p, j, rv)[0] for j, rv in ref[p].items() if j in jobs[p]} for p in ref}

    for spec in a.teacher:
        name, dirs = spec.split("=", 1)
        gdir, sdir = dirs.split(",", 1)
        print(f"\n## {name}\n")
        for part, d in (("gold", gdir), ("sel", sdir)):
            if not d or not Path(d, "results.jsonl").exists():
                continue
            labs = run1(Path(d))
            groups = collections.defaultdict(list)
            rejects = collections.Counter()
            for jid, rv in labs.items():
                if jid not in ref_n[part]:
                    continue
                t, why = norm(part, jid, rv)
                if why:
                    rejects[why.split(":")[0]] += 1
                grp = "gold 205" if part == "gold" else ("test2 (unseen cos)" if split_of.get(jid) == "test2"
                                                         else "train+val range")
                groups[grp].append((t, ref_n[part][jid]))
            st = stats(Path(d))
            print(f"{part}: {st}; evidence/schema rejects: {dict(rejects) or 0}")
            for grp, pairs in groups.items():
                cells = []
                tot = 0
                for f in FIELDS:
                    k = sum(1 for t, r in pairs if canon(f, t.get(f)) == canon(f, r.get(f)))
                    tot += k
                    cells.append(f"{f} {100 * k / len(pairs):.1f}")
                tj = sum(tag_jaccard(t.get("tags"), r.get("tags")) for t, r in pairs) / len(pairs)
                print(f"- {grp} (n={len(pairs)}): ALL {100 * tot / (len(pairs) * len(FIELDS)):.1f}% | "
                      + " | ".join(cells) + f" | tags J {100 * tj:.0f}")


if __name__ == "__main__":
    main()

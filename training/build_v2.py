"""Build SFT dataset v2 from Opus (v2-rules) labels instead of the production reviews.

    python -m training.build_v2 --out v2 \
        --part gold=SNAP1.db:gold-opus-v2 --part sel=SNAP2.db:v2-opus:v2-selection.jsonl

gold part: every labelled job -> split "gold".
sel part : split taken from the selection file (train / val / test2).
Targets are cleaned with the same clean_target as v1 (org and salary are not trained on).
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import statistics
from pathlib import Path

from jobtracker.review import core
from training.build_sft_dataset import clean_target, example, pct
from training.label_gold import load_jsonl
from training.sft_prompt import SYSTEM_PROMPT, output_schema


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--part", action="append", required=True,
                    help="name=DB:RESULTS_DIR[:SELECTION.jsonl]")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    schema = output_schema()
    rows, rejects = [], collections.Counter()
    for spec in a.part:
        name, rest = spec.split("=", 1)
        parts = rest.split(":") if not rest[1:3] == ":/" else None
        # Windows drive letters contain ':' - split on '::' style is fragile, so accept 'C:/..' paths
        bits, cur = [], ""
        for tok in rest.split(":"):
            if len(tok) == 1 and tok.isalpha() and not cur:
                cur = tok + ":"
                continue
            bits.append(cur + tok)
            cur = ""
        db, res_dir = bits[0], Path(bits[1])
        sel = {x["job_id"]: x["split"] for x in load_jsonl(Path(bits[2]))} if len(bits) > 2 else None
        conn = sqlite3.connect(f"file:{Path(db).resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        labels = {}
        for r in load_jsonl(res_dir / "results.jsonl"):
            if r["run"] == 1:
                labels[r["job_id"]] = r
        ids = sorted(labels)
        jobs = {r["id"]: r for r in conn.execute(
            "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
            f"WHERE j.id IN ({','.join('?' * len(ids))})", ids)}
        for jid in ids:
            job, r = jobs.get(jid), labels[jid]
            if not job or job["content_hash"] != r["content_hash"]:
                rejects[f"{name}: posting changed"] += 1
                continue
            tgt, why = clean_target(job, r["review"], schema)
            if why:
                rejects[f"{name}: {why}"] += 1
                continue
            user = core.payload(conn, job)
            user.pop("job_id")
            split = "gold" if sel is None else sel[jid]
            rows.append((split, example(user, tgt), {"job_id": jid, "company": job["source"], "part": name}))

    files = {}
    with (out / "manifest.jsonl").open("w", encoding="utf-8", newline="\n") as man:
        for split, ex, meta in rows:
            if split not in files:
                files[split] = (out / f"{split}.jsonl").open("w", encoding="utf-8", newline="\n")
            files[split].write(json.dumps(ex, ensure_ascii=False) + "\n")
            man.write(json.dumps({"split": split, **meta}) + "\n")
    for f in files.values():
        f.close()
    (out / "system_prompt.txt").write_text(SYSTEM_PROMPT, encoding="utf-8")
    (out / "output_schema.json").write_text(json.dumps(schema, indent=1), encoding="utf-8")

    labels_dist = collections.defaultdict(collections.Counter)
    ulen, alen = [], []
    for split, ex, meta in rows:
        u, t = ex["messages"][1]["content"], ex["messages"][2]["content"]
        ulen.append(len(u))
        alen.append(len(t))
        if split == "train":
            tj = json.loads(t)
            for f in ("level", "employment_type", "workplace_type", "degree"):
                labels_dist[f][str(tj[f]["value"])] += 1
    stats = {"splits": dict(collections.Counter(s for s, _, _ in rows)), "rejected": dict(rejects),
             "companies_per_split": {s: len({m["company"] for sp, _, m in rows if sp == s})
                                     for s in {s for s, _, _ in rows}},
             "train_labels": {f: dict(c.most_common()) for f, c in labels_dist.items()},
             "chars": {"user_p50": statistics.median(ulen), "user_p95": pct(ulen, .95), "user_max": max(ulen),
                       "assistant_p50": statistics.median(alen), "assistant_max": max(alen)}}
    (out / "stats.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    main()

"""Build SFT dataset v3: the v2 targets (Opus, v2 rules) plus job_family / track / std_level (Opus, FIELDS_V3).

    python -m training.build_v3 --out DIR --fields FIELDS_DIR \
        --part gold=SNAP1.db::gold-opus-v2 --part sel=SNAP2.db::v2-opus::v2-selection.jsonl \
        --part sup=SNAP3.db::sup-opus::sup-selection.jsonl [--inputs usval=SNAP3.db::usval-selection.jsonl]

A part's name is the key the new-field labels were stored under (label_fields --part NAME=...).
gold part: every labelled job -> split "gold"; other parts take the split from their selection file.
--inputs writes prompts without a target (for predictions only); pay is stripped like in label_fields.
A posting without all three new labels, or whose text changed since it was labelled, is left out.
"""
from __future__ import annotations

import argparse
import collections
import json
import sqlite3
import statistics
from pathlib import Path

from jobtracker.review import core
from jobtracker.review.local import NEW_FIELDS_V3, SPECS, schema_errors
from training.build_sft_dataset import clean_target, pct
from training.label_fields import strip_pay
from training.label_gold import load_jsonl

V2, V3 = SPECS["v2"], SPECS["v3"]


def example(user: dict, target: dict | None) -> dict:
    msgs = [{"role": "system", "content": V3["system"]}, {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]
    if target is not None:
        msgs.append({"role": "assistant", "content": json.dumps(target, ensure_ascii=False, separators=(",", ":"))})
    return {"messages": msgs}


def _jobs(conn, ids):
    out = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        out.update({r["id"]: r for r in conn.execute(
            "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
            f"WHERE j.id IN ({','.join('?' * len(chunk))})", chunk)})
    return out


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--fields", required=True, help="label_fields output dir")
    ap.add_argument("--part", action="append", required=True, help="NAME=DB::RESULTS_DIR[::SELECTION.jsonl]")
    ap.add_argument("--inputs", action="append", default=[], help="NAME=DB::SELECTION.jsonl (prompts only)")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    new = {}
    for r in load_jsonl(Path(a.fields) / "results.jsonl"):
        if r["run"] == 1:
            new[(r["part"], r["job_id"])] = r
    rows, rejects = [], collections.Counter()
    for spec in a.part:
        name, rest = spec.split("=", 1)
        bits = rest.split("::")
        sel = {x["job_id"]: x["split"] for x in load_jsonl(Path(bits[2]))} if len(bits) > 2 else None
        conn = sqlite3.connect(f"file:{Path(bits[0]).resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        labels = {r["job_id"]: r for r in load_jsonl(Path(bits[1]) / "results.jsonl") if r["run"] == 1}
        ids = sorted(labels if sel is None else set(labels) | set(sel))
        jobs = _jobs(conn, ids)
        for jid in ids:
            job, r, nf = jobs.get(jid), labels.get(jid), new.get((name, jid))
            if r is None:
                rejects[f"{name}: no review label yet"] += 1
                continue
            if not job or job["content_hash"] != r["content_hash"]:
                rejects[f"{name}: posting changed"] += 1
                continue
            if nf is None or nf["content_hash"] != job["content_hash"]:
                rejects[f"{name}: no new-field label"] += 1
                continue
            tgt, why = clean_target(job, r["review"], V2["schema"])
            if why:
                rejects[f"{name}: {why}"] += 1
                continue
            tgt.update({k: nf["label"].get(k) for k in NEW_FIELDS_V3})
            tgt = {k: tgt[k] for k in V3["fields"]}
            errs = schema_errors(tgt, V3["schema"])
            if errs:
                rejects[f"{name}: schema {errs[0].split(':')[0]}"] += 1
                continue
            user = core.payload(conn, job)
            user.pop("job_id")
            split = "gold" if sel is None else sel[jid]
            rows.append((split, example(user, tgt), {"job_id": jid, "company": job["source"], "part": name}))
    for spec in a.inputs:
        name, rest = spec.split("=", 1)
        bits = rest.split("::")
        conn = sqlite3.connect(f"file:{Path(bits[0]).resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        ids = sorted(x["job_id"] for x in load_jsonl(Path(bits[1])))
        jobs = _jobs(conn, ids)
        for jid in ids:
            if jid not in jobs:
                continue
            user = strip_pay(core.payload(conn, jobs[jid]))
            user.pop("job_id")
            rows.append((name, example(user, None), {"job_id": jid, "company": jobs[jid]["source"], "part": name}))

    files = {}
    with (out / "manifest.jsonl").open("w", encoding="utf-8", newline="\n") as man:
        for split, ex, meta in rows:
            if split not in files:
                files[split] = (out / f"{split}.jsonl").open("w", encoding="utf-8", newline="\n")
            files[split].write(json.dumps(ex, ensure_ascii=False) + "\n")
            man.write(json.dumps({"split": split, **meta}) + "\n")
    for f in files.values():
        f.close()
    (out / "system_prompt.txt").write_text(V3["system"], encoding="utf-8")
    (out / "output_schema.json").write_text(json.dumps(V3["schema"], indent=1), encoding="utf-8")
    dist = collections.defaultdict(collections.Counter)
    ulen, alen = [], []
    for split, ex, meta in rows:
        ulen.append(len(ex["messages"][1]["content"]))
        if len(ex["messages"]) > 2:
            alen.append(len(ex["messages"][2]["content"]))
            if split == "train":
                tj = json.loads(ex["messages"][2]["content"])
                for f in NEW_FIELDS_V3:
                    dist[f][str(tj[f])] += 1
    stats = {"splits": dict(collections.Counter(s for s, _, _ in rows)), "rejected": dict(rejects),
             "train_companies": len({m["company"] for s, _, m in rows if s == "train"}),
             "train_labels": {f: dict(c.most_common()) for f, c in dist.items()},
             "chars": {"user_p50": statistics.median(ulen), "user_p95": pct(ulen, .95), "user_max": max(ulen),
                       "assistant_p50": statistics.median(alen) if alen else 0, "assistant_max": max(alen) if alen else 0}}
    (out / "stats.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    main()

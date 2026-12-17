"""Pick a diverse job set for dataset v2 (to be labelled by Opus with the updated rules).

    python -m training.select_v2 --db SNAPSHOT.db --gold-manifest v1/manifest.jsonl --out v2-selection.jsonl

- gold (already Opus-labelled, adjudicated): the v1 test jobs, kept as they are.
- test2: extra held-out companies among the new sources (unseen-company evaluation).
- train/val: every other company, capped per company; inside a capped company we sample
  round-robin across (job family, level, intern) buckets so one template cannot dominate,
  and always keep rare cases (director-level, contract/part-time/temporary, remote/hybrid).
- near-duplicates (same title + first 600 chars of the jd) are kept once.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import re
import sqlite3
from pathlib import Path

from jobtracker.review import core
from training.label_gold import load_jsonl

FAMILIES = [
    ("intern", r"\bintern(ship)?\b|\bgraduate\b|campus|new grad"),
    ("quant", r"quant|trader|trading|market mak"),
    ("data-ml", r"data scien|machine learning|\bml\b|\bai\b|research scien|analytics|data analyst|data engineer"),
    ("eng", r"engineer|developer|\bsre\b|devops|architect|programmer|security|infrastructure"),
    ("product", r"product manager|product owner|\bpm\b|program manager"),
    ("design", r"design|ux|ui\b|researcher"),
    ("sales", r"sales|account (executive|manager)|business development|partnership|commercial|key account"),
    ("marketing", r"marketing|growth|content|brand|communications|community|social media"),
    ("finance-legal-risk", r"finance|accounting|legal|counsel|compliance|risk|audit|tax|treasury|aml|kyc"),
    ("people", r"\bhr\b|talent|recruit|people|human resources"),
    ("ops-support", r"operations|\bops\b|support|customer|service|logistics|fleet|coordinator|assistant"),
]
RARE = [
    ("director", lambda j, t, jd: j["level"] == 4 or re.search(r"\b(head of|director|vp|vice president|chief)\b", t)),
    ("non-full-time", lambda j, t, jd: (j["employment_type"] or "") in ("contract", "temporary", "part_time")
     or re.search(r"contract|temporary|part[- ]time|fixed[- ]term", t)),
    ("remote-hybrid", lambda j, t, jd: re.search(r"\b(remote|hybrid)\b", jd[:4000])),
]


def family(title):
    t = (title or "").lower()
    for name, pat in FAMILIES:
        if re.search(pat, t):
            return name
    return "other"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--gold-manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--cap", type=int, default=200)
    ap.add_argument("--test2", default="cloudflare,hrt,xendit")
    ap.add_argument("--val-frac", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=3)
    a = ap.parse_args(argv)
    rng = random.Random(a.seed)
    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    gold_ids = {m["job_id"] for m in load_jsonl(Path(a.gold_manifest)) if m["split"] == "test"}
    gold_cos = {m["company"] for m in load_jsonl(Path(a.gold_manifest)) if m["split"] == "test"}
    test2 = {x for x in a.test2.split(",") if x}

    jobs = conn.execute("SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s "
                        "ON s.id = j.source_id WHERE j.fetched_at IS NOT NULL ORDER BY j.id").fetchall()
    seen, by_co, skipped = set(), collections.defaultdict(list), collections.Counter()
    for j in jobs:
        if j["id"] in gold_ids:
            continue
        if j["source"] in gold_cos:
            skipped["gold company (not in gold set)"] += 1
            continue
        jd = core.jd_text(j)
        if len(jd) < 200:
            skipped["jd < 200 chars"] += 1
            continue
        k = hashlib.sha1(core._norm((j["title"] or "") + "\n" + jd[:600]).encode()).hexdigest()
        if k in seen:
            skipped["near-duplicate"] += 1
            continue
        seen.add(k)
        t = (j["title"] or "").lower()
        rare = [name for name, f in RARE if f(j, t, jd.lower())]
        by_co[j["source"]].append({"job_id": j["id"], "company": j["source"], "family": family(j["title"]),
                                    "level": j["level"], "rare": rare})

    picked = []
    for co, items in sorted(by_co.items()):
        if co in test2:
            picked += [dict(x, split="test2") for x in items]
            continue
        if len(items) <= a.cap:
            chosen = items
        else:
            must = [x for x in items if x["rare"]]
            rest = [x for x in items if not x["rare"]]
            buckets = collections.defaultdict(list)
            for x in rest:
                buckets[(x["family"], x["level"])].append(x)
            for b in buckets.values():
                rng.shuffle(b)
            chosen = must[:a.cap]
            keys = list(buckets)
            rng.shuffle(keys)
            while len(chosen) < a.cap and any(buckets.values()):
                for kk in keys:
                    if buckets[kk] and len(chosen) < a.cap:
                        chosen.append(buckets[kk].pop())
        for x in chosen:
            picked.append(dict(x, split="val" if rng.random() < a.val_frac else "train"))

    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        for x in picked:
            f.write(json.dumps(x) + "\n")

    split = collections.Counter(x["split"] for x in picked)
    co = collections.Counter((x["split"] != "test2", x["company"]) for x in picked)
    fam = collections.Counter(x["family"] for x in picked if x["split"] != "test2")
    rare = collections.Counter(r for x in picked if x["split"] != "test2" for r in x["rare"])
    print(json.dumps({"splits": dict(split), "skipped": dict(skipped), "gold_kept": len(gold_ids),
                      "train_val_by_company": {c: n for (tv, c), n in sorted(co.items(), key=lambda z: -z[1]) if tv},
                      "test2_by_company": {c: n for (tv, c), n in co.items() if not tv},
                      "train_val_families": dict(fam.most_common()), "train_val_rare": dict(rare)}, indent=1))


if __name__ == "__main__":
    main()

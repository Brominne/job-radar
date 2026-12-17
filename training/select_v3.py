"""Selections for dataset v3 (the three new fields), from the current jobs snapshot.

    python -m training.select_v3 --db SNAPSHOT.db --have v2-selection.jsonl --have v1/manifest.jsonl \
        --salary-db salary.db --out DIR

Writes
  DIR/sup-selection.jsonl    postings from sources the v2 set never saw (banks, chip makers, other new sources)
                             plus US postings: full Opus labels + the new fields -> train / val
  DIR/usval-selection.jsonl  US postings that state pay and whose company has a Levels.fyi ladder for the
                             family: new fields only, pay removed from the input -> checks the level against pay
Held-out companies (gold: grab, stripe, nvidia, databricks; test2: cloudflare, hrt, xendit) never enter sup.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import sqlite3
from pathlib import Path

from jobtracker.review import core
from jobtracker.salary import taxonomy as T
from training.label_gold import load_jsonl

HELD_OUT = {"grab", "stripe", "nvidia", "databricks", "cloudflare", "hrt", "xendit"}
CAPS = {"micron": 36, "amd": 22, "broadcom": 12, "qualcomm": 12, "ocbc": 18, "uob": 14, "hsbc": 12, "visa": 12,
        "razer": 8, "hp": 8, "hpe": 8, "dell": 8, "cisco": 8, "paypal": 8}
DEFAULT_CAP = 5
US_CAP, US_TOTAL = 6, 60
TECH_SHARE = 0.6            # of each company's picks, the share taken from the families the estimate covers
TECH = set(T.ESTIMATE_FAMILIES) | {"software-engineering-manager"}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--have", action="append", default=[], help="selection / manifest files already labelled")
    ap.add_argument("--salary-db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--usval", type=int, default=400)
    ap.add_argument("--val-frac", type=float, default=0.06)
    ap.add_argument("--seed", type=int, default=5)
    a = ap.parse_args(argv)
    rng = random.Random(a.seed)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    have_ids, have_cos = set(), set()
    for f in a.have:
        for m in load_jsonl(Path(f)):
            have_ids.add(m["job_id"])
            have_cos.add(m.get("company"))
    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    countries = collections.defaultdict(set)
    for jid, c in conn.execute("select job_id,country from job_locations"):
        countries[jid].add(c)
    jobs = conn.execute("SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
                        "WHERE j.fetched_at IS NOT NULL AND j.status='open' ORDER BY j.id").fetchall()

    def bucket(j):
        g = T.company_group(j["source"])
        fam = T.family_of(j["title"], g)
        _lv, _tr, how = T.posting_level(j["title"], j["min_years"], j["level"], fam, g)
        return fam, how

    seen, sg_pool, us_pool = set(), collections.defaultdict(list), collections.defaultdict(list)
    for j in jobs:
        if j["id"] in have_ids or j["source"] in HELD_OUT:
            continue
        jd = core.jd_text(j)
        if len(jd) < 200:
            continue
        k = hashlib.sha1(core._norm((j["title"] or "") + "\n" + jd[:600]).encode()).hexdigest()
        if k in seen:
            continue
        seen.add(k)
        cs = countries[j["id"]]
        if "SG" in cs and j["source"] not in have_cos:
            sg_pool[j["source"]].append(j)
        elif "US" in cs and "SG" not in cs:
            us_pool[j["source"]].append(j)

    def _rr(rows, cap):
        by = collections.defaultdict(list)
        for j in rows:
            by[bucket(j)].append(j)
        for v in by.values():
            rng.shuffle(v)
        keys, picked = sorted(by), []
        while len(picked) < cap and any(by.values()):
            for k in keys:
                if by[k] and len(picked) < cap:
                    picked.append(by[k].pop())
        return picked

    def round_robin(rows, cap):
        """Round-robin over (family, how the level was found) buckets, technical families first."""
        tech = [j for j in rows if bucket(j)[0] in TECH]
        rest = [j for j in rows if bucket(j)[0] not in TECH]
        picked = _rr(tech, min(len(tech), -(-cap * 6 // 10)))
        picked += _rr(rest, cap - len(picked))
        if len(picked) < cap:
            left = [j for j in tech if j not in picked]
            picked += _rr(left, cap - len(picked))
        return picked

    sup = []
    for co, rows in sorted(sg_pool.items()):
        for j in round_robin(rows, CAPS.get(co, DEFAULT_CAP)):
            sup.append({"job_id": j["id"], "company": co, "family": bucket(j)[0], "where": "SG"})
    us = []
    for co, rows in sorted(us_pool.items()):
        for j in round_robin(rows, US_CAP):
            us.append({"job_id": j["id"], "company": co, "family": bucket(j)[0], "where": "US"})
    rng.shuffle(us)
    sup += us[:US_TOTAL]
    rng.shuffle(sup)
    n_val = max(1, round(len(sup) * a.val_frac))
    for i, m in enumerate(sup):
        m["split"] = "val" if i < n_val else "train"
    sup.sort(key=lambda m: m["job_id"])
    with (out / "sup-selection.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for m in sup:
            f.write(json.dumps(m) + "\n")
    sup_ids = {m["job_id"] for m in sup}

    # ---- US postings whose pay can check the level
    S = sqlite3.connect(f"file:{Path(a.salary_db).resolve().as_posix()}?mode=ro", uri=True)
    ladders = {(c, f) for c, f in S.execute("select distinct company,family from salary_samples "
                                            "where source='levels_aggregate' and country='US' and base>0")}
    pool = collections.defaultdict(list)
    for sid, co, fam, track, lv, flags in S.execute(
            "select source_id,company,family,track,std_level,coalesce(flags,'') from salary_samples "
            "where source='posting' and country='US'"):
        if fam not in TECH or (co, fam) not in ladders or "wide-band" in flags or "multi-country" in flags:
            continue
        if int(sid) in sup_ids or int(sid) in have_ids:
            continue
        pool[co].append({"job_id": int(sid), "company": co, "family": fam, "rule_level": lv, "split": "usval"})
    cap = 12
    usval = []
    while True:                                   # raise the per-company cap until the target is reached
        usval = []
        for co, rows in sorted(pool.items()):
            rows = sorted(rows, key=lambda m: (m["rule_level"] is not None, m["job_id"]))   # no-rule-level postings first
            keep = [m for m in rows if m["rule_level"] is None][:max(cap // 2, 6)]
            rest = [m for m in rows if m not in keep]
            rng2 = random.Random(a.seed + len(co))
            rng2.shuffle(rest)
            usval += keep + rest[:max(0, cap - len(keep))]
        if len(usval) >= a.usval or cap > 400:
            break
        cap += 6
    usval = sorted(usval, key=lambda m: m["job_id"])[:a.usval] if len(usval) > a.usval * 1.15 else sorted(usval, key=lambda m: m["job_id"])
    with (out / "usval-selection.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for m in usval:
            f.write(json.dumps(m) + "\n")
    stats = {"sup": {"n": len(sup), "by_where": dict(collections.Counter(m["where"] for m in sup)),
                     "splits": dict(collections.Counter(m["split"] for m in sup)),
                     "by_company": dict(collections.Counter(m["company"] for m in sup).most_common()),
                     "by_family": dict(collections.Counter(m["family"] for m in sup).most_common())},
             "usval": {"n": len(usval), "no_rule_level": sum(1 for m in usval if m["rule_level"] is None),
                       "by_company": dict(collections.Counter(m["company"] for m in usval).most_common()),
                       "by_family": dict(collections.Counter(m["family"] for m in usval).most_common())}}
    (out / "selection-stats.json").write_text(json.dumps(stats, indent=1), encoding="utf-8")
    print(json.dumps(stats, indent=1))


if __name__ == "__main__":
    main()

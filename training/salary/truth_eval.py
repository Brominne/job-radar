"""Estimates against the pay employers state: ours (made without that pay) and Opus's blind web research.

    python -m training.salary.truth_eval select  --live ITEMS.json --jobs SNAP.db --out DIR
    python -m training.salary.truth_eval compare --out DIR --jobs SNAP.db

select   builds DIR/truth.jsonl - every posting whose stated pay can serve as the truth, with our own estimate
         made without it - and DIR/selection.jsonl, the sample Opus prices blind (training.label_salary --blind).
compare  joins Opus's blind answers (DIR/opus/results.jsonl), writes DIR/compare.csv and DIR/summary.json.

Truth.  Singapore: postings located only in Singapore that state pay in SGD -> SGD per month.
        United States: postings located only in the US with a yearly USD range -> USD per year.
        Left out: a range that belongs to another location, hourly rates, amounts that are not pay (NOT_TRUTH).
Ours.   Singapore: the production estimator. United States: the same placement (family, track, level) read on
        the company's Levels.fyi US ladder - the part of the model Singapore estimates are scaled from. The
        posted-pay curve is not used for the US: it was fitted on these very postings.
ITEMS.json = live API items that state pay ({"items": [...]}; each with id, source, title, countries, salary_*,
min_years, level, employment_type and ai {job_family, track, std_level, ...}).
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import math
import random
import re
import sqlite3
import statistics as st
from pathlib import Path

from jobtracker.review import core
from jobtracker.salary import estimate as E
from jobtracker.salary import taxonomy as T

SALES_TYPE = ("sales", "solution-architect", "customer-success")      # the stated range is on-target earnings there
NOT_TRUTH = {2655: "not pay: clients \"who pay S$500,000 or more a year\""}
SG_MONTH, US_YEAR = (1500, 80000), (30000, 1500000)
# rarest family first: a company gives at most PER_FAMILY postings to one family and --per-company in all
US_TECH_QUOTA = {"product-designer": 15, "hardware-engineer": 20, "data-scientist": 25, "technical-program-manager": 20,
                 "product-manager": 25, "software-engineer": 50}
US_OTHER_QUOTA = {"support": 5, "policy-trust-safety": 5, "data-analyst": 6, "it": 6, "trading-investment": 6, "legal": 6,
                  "compliance-risk": 8, "marketing": 8, "people": 10, "finance": 10, "operations": 10}
PER_FAMILY = 5
LEVEL_BUCKET = ((1.5, "1 入门"), (2.5, "2 中级"), (3.5, "3 高级"), (4.5, "4 Staff/经理"), (99, "5+ 更高"))


def load_jsonl(p):
    p = Path(p)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.exists() else []


def truth_of(item: dict, jd: str):
    """-> ({"set", "lo", "hi", "note"}, "") or (None, why this stated pay is not a truth)."""
    cs = item.get("countries") or []
    cur, per = item.get("salary_currency"), item.get("salary_period")
    lo = item["salary_min"] if item.get("salary_min") is not None else item.get("salary_max")
    hi = item["salary_max"] if item.get("salary_max") is not None else item.get("salary_min")
    if lo is None or hi is None:
        return None, "no amount"
    if item["id"] in NOT_TRUTH:
        return None, NOT_TRUTH[item["id"]]
    if per not in ("year", "month"):
        return None, "hourly rate"
    note = ""
    if cs == ["SG"]:
        if cur == "USD" and re.search(re.escape(f"{int(lo):,}") + r".{0,40}?\bSGD\b", jd or ""):
            cur, note = "SGD", "stored as USD; the posting says SGD"      # "$72,700—$72,700 SGD"
        if cur != "SGD":
            return None, f"{cur} amount on a Singapore posting (pay of another location)"
        k = 1 / 12 if per == "year" else 1
        lo, hi = lo * k, hi * k
        if not SG_MONTH[0] <= lo <= hi <= SG_MONTH[1]:
            return None, "implausible amount"
        return {"set": "sg", "lo": lo, "hi": hi, "note": note}, ""
    if cs == ["US"]:
        if cur != "USD":
            return None, f"{cur} amount on a US posting"
        k = 12 if per == "month" else 1
        lo, hi = lo * k, hi * k
        if not US_YEAR[0] <= lo <= hi <= US_YEAR[1]:
            return None, "implausible amount"
        return {"set": "us", "lo": lo, "hi": hi, "note": note}, ""
    return None, "several countries: the range belongs to one of them"


def ours_us(item: dict, m: dict):
    """The US base (USD a year) the model holds for this posting's family, track and level -> (estimate, "") or (None, why)."""
    ai = item.get("ai") or {}
    p = E.place(item)
    emp = item.get("employment_type") or ai.get("employment_type")
    if emp in E.NO_ESTIMATE_EMPLOYMENT or p["level"] == 0:
        return None, "intern-contract"
    if p["family"] not in T.ESTIMATE_FAMILIES or E.NOT_ENGINEER.search(item.get("title") or ""):
        return None, "out-of-scope"
    if p["level"] is None:
        return None, "no-level"
    if p["level"] > E.MAX_LEVEL:
        return None, "out-of-range"
    company = item.get("source") or ""
    fam = T.pay_family(p["family"], p["track"])

    def at(f, s):
        c = m["ladders"].get(f"{company}|{f}|us")
        return E._at(c, s) if c else None

    used, shift, tier = fam, 0.0, "us1"
    v = at(fam, p["level"])
    if v is None and fam == "software-engineering-manager":
        used, v = "software-engineer", at("software-engineer", p["level"])
    if v is None and fam != "software-engineer" and fam in m["family"]:      # as the production tier 4
        used, shift, tier, v = "software-engineer", m["family"][fam], "us4", at("software-engineer", p["level"])
    if v is None:
        return None, "out-of-range" if any(k.startswith(company + "|") and k.endswith("|us") for k in m["ladders"]) else "no-data"
    err = m["error"]["1" if tier == "us1" else "4"] + m["level_error"].get(p["level_how"], 0.05)
    lo_v = hi_v = mid = math.exp(v + shift)
    if p["level_hi"] > p["level_lo"]:
        a, b = at(used, p["level_lo"]), at(used, p["level_hi"])
        if a is not None and b is not None:
            lo_v, hi_v = math.exp(a + shift), math.exp(b + shift)
    return {"min": lo_v / (1 + err), "max": hi_v * (1 + err), "mid": mid, "tier": tier, "family": fam, "level": p["level"],
            "level_how": p["level_how"]}, ""


def ours_sg(item: dict, m: dict):
    est, why = E.explain({**item, "salary_max": None, "salary_min": None}, m)
    return est, why


def bucket(level) -> str:
    if level is None:
        return "?"
    if level < 0.5:
        return "0 实习"
    for top, name in LEVEL_BUCKET:
        if level < top:
            return name
    return "?"


def select(a) -> None:
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    items = json.loads(Path(a.live).read_text(encoding="utf-8"))["items"]
    conn = sqlite3.connect(f"file:{Path(a.jobs).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    model = E.model()
    rows, skipped = [], collections.Counter()
    for i in items:
        j = conn.execute("SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id WHERE j.id = ?",
                         (i["id"],)).fetchone()
        if j is None or j["source"] != i["source"] or (j["title"] or "") != (i["title"] or ""):
            skipped["not in the snapshot (no text to show Opus)"] += 1
            continue
        t, why = truth_of(i, core.payload(conn, j)["jd"])
        if t is None:
            skipped[why.split(":")[0] if why.startswith("not pay") else why] += 1
            continue
        ai = i.get("ai") or {}
        if ai.get("job_family") not in T.AI_FAMILIES:
            skipped["no job family from the review"] += 1
            continue
        est, why = (ours_sg if t["set"] == "sg" else ours_us)(i, model)
        rows.append({"job_id": i["id"], "set": t["set"], "company": i["source"], "group": T.company_group(i["source"]), "title": i["title"],
                     "family": ai["job_family"], "track": ai.get("track"), "std_level": ai.get("std_level"),
                     "truth_lo": round(t["lo"], 1), "truth_hi": round(t["hi"], 1), "truth_note": t["note"],
                     "ours": ({"min": round(est["min"]), "max": round(est["max"]), "mid": round(est["mid"]), "tier": est["tier"],
                               "level": est["level"], "level_how": est["level_how"]} if est else None), "ours_why_not": why,
                     "item": {k: i.get(k) for k in ("source", "title", "min_years", "level", "employment_type", "countries", "ai")}})
    with (out / "truth.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"truth rows: {len(rows)}", dict(collections.Counter(r["set"] for r in rows)))
    print("stated pay not used as truth:", dict(skipped))

    # ---- the sample Opus prices blind: every Singapore truth; the US by family, spread over companies and levels
    rng = random.Random(a.seed)
    sel = [(r, "sg") for r in rows if r["set"] == "sg"]
    us = [r for r in rows if r["set"] == "us" and r["family"] not in SALES_TYPE and (r["std_level"] or 0) >= 1]
    per_company = collections.Counter()

    def take(pool, quota):
        by_co = collections.defaultdict(list)
        for r in pool:
            by_co[r["company"]].append(r)
        for rs in by_co.values():
            rng.shuffle(rs)
            rs.sort(key=lambda r: bucket(r["std_level"]))                   # then interleave the levels
            lv = collections.defaultdict(list)
            for r in rs:
                lv[bucket(r["std_level"])].append(r)
            rs[:] = [r for grp in zip(*[v + [None] * (len(rs) - len(v)) for v in lv.values()]) for r in grp if r]
        got, here, cos = [], collections.Counter(), sorted(by_co, key=lambda c: (-len(by_co[c]), c))
        while len(got) < quota and any(by_co[c] for c in cos):
            for c in cos:
                if len(got) >= quota:
                    break
                if by_co[c] and per_company[c] < a.per_company and here[c] < PER_FAMILY:
                    got.append(by_co[c].pop(0))
                    per_company[c] += 1
                    here[c] += 1
                elif by_co[c]:
                    by_co[c] = []
        return got

    for fam, quota in US_TECH_QUOTA.items():
        sel += [(r, "us-tech") for r in take([r for r in us if r["family"] == fam and r["ours"]], quota)]
    for fam, quota in US_OTHER_QUOTA.items():
        sel += [(r, "us-other") for r in take([r for r in us if r["family"] == fam], quota)]
    with (out / "selection.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for r, split in sel:
            f.write(json.dumps({"job_id": r["job_id"], "split": split, "company": r["company"], "family": r["family"]}) + "\n")
    calls = sum(math.ceil(n / a.per_call) for (_s, _c), n in
                collections.Counter(("sg" if s == "sg" else "us", r["company"]) for r, s in sel).items())
    print(f"blind sample: {len(sel)} postings", dict(collections.Counter(s for _r, s in sel)), f"-> about {calls} calls")
    print(" by family:", dict(collections.Counter(r["family"] for r, _s in sel).most_common()))
    print(" companies:", len({r["company"] for r, _s in sel}), dict(collections.Counter(r["company"] for r, _s in sel).most_common(12)))


def to_unit(sal: dict, set_: str):
    """Opus's answer in the unit of the truth (SGD a month / USD a year) -> (lo, hi) or None."""
    lo, hi = sal.get("min"), sal.get("max")
    if sal.get("basis") == "none" or (lo is None and hi is None):
        return None
    lo, hi = (lo if lo is not None else hi), (hi if hi is not None else lo)
    cur, per = (sal.get("currency") or "").upper(), sal.get("period")
    times = {"year": 1, "month": 12, "hour": 2080}.get(per)
    if not times or lo <= 0:
        return None
    lo, hi = lo * times, hi * times
    want = "SGD" if set_ == "sg" else "USD"
    if cur != want:
        fx = {("USD", "SGD"): T.FX_USD_SGD, ("SGD", "USD"): 1 / T.FX_USD_SGD}.get((cur, want))
        if not fx:
            return None
        lo, hi = lo * fx, hi * fx
    return (lo / 12, hi / 12) if set_ == "sg" else (lo, hi)


def stats(pairs) -> dict:
    """pairs: (estimate lo, hi, mid, truth lo, truth hi) -> how far the estimates sit from the stated pay."""
    pairs = list(pairs)
    if not pairs:
        return {"n": 0}
    d = [math.log(mid / math.sqrt(tl * th)) for _lo, _hi, mid, tl, th in pairs]
    a = [abs(x) for x in d]
    rng = [(mid, tl, th) for _lo, _hi, mid, tl, th in pairs if th > tl * 1.05]
    return {"n": len(d), "bias": math.exp(st.median(d)) - 1, "mean_abs": st.mean(a), "median_abs": st.median(a),
            "within20": sum(x <= math.log(1.2) for x in a) / len(a), "within30": sum(x <= math.log(1.3) for x in a) / len(a),
            "in_band": (sum(tl * 0.98 <= mid <= th * 1.02 for mid, tl, th in rng) / len(rng)) if rng else None,
            "overlap": sum(lo <= th and hi >= tl for lo, hi, _m, tl, th in pairs) / len(pairs)}


def leak(job, tools) -> str:
    """Did the research touch this very posting? (its URL or its external / requisition id in a query or a fetched URL)"""
    keys = [k for k in (job["external_id"], job["requisition_id"]) if k and len(str(k)) >= 6]
    urls = [u.rstrip("/") for u in (job["url"], job["apply_url"]) if u and len(u) > 30]      # whole URL: the path alone can be a search page
    for t in tools or []:
        text = json.dumps(t.get("input") or {}, ensure_ascii=False)
        if any(str(k) in text for k in keys) or any(u in text for u in urls):
            return "cited it" if t.get("tool") == "StructuredOutput" else "opened it"
    return ""


def compare(a) -> None:
    out = Path(a.out)
    truth = {r["job_id"]: r for r in load_jsonl(out / "truth.jsonl")}
    split = {r["job_id"]: r["split"] for r in load_jsonl(out / "selection.jsonl")}
    conn = sqlite3.connect(f"file:{Path(a.jobs).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    opus, tools = {}, {}
    for r in load_jsonl(out / "opus" / "results.jsonl"):
        opus[r["job_id"]] = r                                           # a later attempt replaces an earlier one
        tp = out / "opus" / "transcripts" / f"{r['part']}-{r['batch']}.json"
        if (r["part"], r["batch"]) not in tools and tp.exists():
            tools[(r["part"], r["batch"])] = json.loads(tp.read_text(encoding="utf-8")).get("tools") or []

    def pair_ours(r):
        o = r["ours"]
        return (o["min"], o["max"], o["mid"], r["truth_lo"], r["truth_hi"]) if o else None

    rows = []
    for jid, r in truth.items():
        row = dict(r, split=split.get(jid, ""), sample=jid in split, opus=None, opus_basis="", opus_conf=None, opus_leak="",
                   opus_same=False, opus_note="", opus_sources=[], opus_level="")
        o = opus.get(jid)
        if o:
            s = o["salary"]
            u = to_unit(s, r["set"])
            job = conn.execute("SELECT external_id, requisition_id, url, apply_url FROM jobs WHERE id = ?", (jid,)).fetchone()
            row.update(opus=u, opus_basis=s.get("basis") or "", opus_conf=s.get("confidence"), opus_note=s.get("note") or "",
                       opus_sources=s.get("sources") or [], opus_level=s.get("level") or "",
                       opus_leak=leak(job, tools.get((o["part"], o["batch"]))) if job else "")
            row["opus_same"] = bool(u and abs(u[0] / r["truth_lo"] - 1) < 0.01 and abs(u[1] / r["truth_hi"] - 1) < 0.01)
        rows.append(row)

    def pair_opus(r):
        u = r["opus"]
        return (u[0], u[1], math.sqrt(u[0] * u[1]), r["truth_lo"], r["truth_hi"]) if u else None

    def table(rs, key, pair, least=1):
        groups = collections.defaultdict(list)
        for r in rs:
            p = pair(r)
            if p:
                groups[key(r)].append(p)
        return {k: stats(v) for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1])) if len(v) >= least}

    tech = lambda r: r["family"] in T.ESTIMATE_FAMILIES                                   # noqa: E731
    DIMS = {"family": lambda r: r["family"], "level": lambda r: bucket(r["std_level"]), "group": lambda r: r["group"],
            "company": lambda r: r["company"], "scope": lambda r: "tech" if tech(r) else "other"}
    summary = {"truth_rows": dict(collections.Counter(r["set"] for r in rows)),
               "sample": dict(collections.Counter(r["split"] for r in rows if r["sample"])),
               "opus_answers": len(opus), "sets": {}}
    for set_ in ("sg", "us"):
        rs = [r for r in rows if r["set"] == set_]
        smp = [r for r in rs if r["sample"] and r["opus"]]
        clean = [r for r in smp if not r["opus_leak"]]
        both = [r for r in clean if r["ours"]]
        S = {"n_truth": len(rs), "n_tech": sum(tech(r) for r in rs), "ours_estimates": sum(1 for r in rs if r["ours"]),
             "ours_why_not_tech": dict(collections.Counter(r["ours_why_not"] for r in rs if tech(r) and not r["ours"])),
             "ours_all": {"total": stats(filter(None, map(pair_ours, rs))),
                          **{d: table(rs, k, pair_ours, 3) for d, k in DIMS.items()},
                          "tier": table(rs, lambda r: r["ours"]["tier"] if r["ours"] else "", pair_ours),
                          "level_how": table(rs, lambda r: r["ours"]["level_how"] if r["ours"] else "", pair_ours)},
             "opus_sampled": len([r for r in rs if r["sample"]]), "opus_priced": len(smp),
             "opus_basis": dict(collections.Counter(r["opus_basis"] for r in rs if r["sample"] and r["opus_basis"])),
             "opus_touched_posting": len(smp) - len(clean), "opus_same_range": sum(r["opus_same"] for r in clean),
             "ours_sample": {"total": stats(filter(None, map(pair_ours, [r for r in rs if r["sample"]]))),
                             **{d: table([r for r in rs if r["sample"]], k, pair_ours, 3) for d, k in DIMS.items()}},
             "opus_all": {"total": stats(map(pair_opus, clean)), "total_with_touched": stats(map(pair_opus, smp)),
                          "without_same_range": stats(map(pair_opus, [r for r in clean if not r["opus_same"]])),
                          **{d: table(clean, k, pair_opus, 3) for d, k in DIMS.items()},
                          "basis": table(clean, lambda r: r["opus_basis"], pair_opus),
                          "confidence": table(clean, lambda r: "high (>=0.7)" if (r["opus_conf"] or 0) >= 0.7 else
                                              ("mid (0.5-0.7)" if (r["opus_conf"] or 0) >= 0.5 else "low (<0.5)"), pair_opus)},
             "paired": {"n": len(both), "ours": stats(map(pair_ours, both)), "opus": stats(map(pair_opus, both)),
                        **{d: {k: {"ours": v, "opus": table(both, DIMS[d], pair_opus)[k]}
                               for k, v in table(both, DIMS[d], pair_ours, 3).items()} for d in DIMS},
                        "tier": {k: {"ours": v, "opus": table(both, lambda r: r["ours"]["tier"], pair_opus)[k]}
                                 for k, v in table(both, lambda r: r["ours"]["tier"], pair_ours).items()},
                        "basis": {k: {"opus": v, "ours": table(both, lambda r: r["opus_basis"], pair_ours)[k]}
                                  for k, v in table(both, lambda r: r["opus_basis"], pair_opus).items()},
                        "closer": dict(collections.Counter(
                            "ours" if abs(math.log(pair_ours(r)[2] / math.sqrt(r["truth_lo"] * r["truth_hi"]))) <
                            abs(math.log(pair_opus(r)[2] / math.sqrt(r["truth_lo"] * r["truth_hi"]))) else "opus" for r in both))}}
        summary["sets"][set_] = S
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    unit = {"sg": "SGD/month", "us": "USD/year"}
    with (out / "compare.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["set", "sample", "company", "title", "family", "track", "std_level", "unit", "truth_min", "truth_max", "ours_min", "ours_max",
                    "ours_tier", "ours_no_estimate_reason", "ours_mid / truth_mid", "opus_min", "opus_max", "opus_basis", "opus_confidence",
                    "opus_mid / truth_mid", "opus_touched_this_posting", "opus_level", "opus_note", "opus_sources", "truth_note"])
        for r in sorted(rows, key=lambda r: (r["set"], not r["sample"], r["company"], r["title"])):
            tm = math.sqrt(r["truth_lo"] * r["truth_hi"])
            o, u = r["ours"], r["opus"]
            w.writerow([r["set"], r["split"], r["company"], r["title"], r["family"], r["track"], r["std_level"], unit[r["set"]],
                        round(r["truth_lo"]), round(r["truth_hi"]), o["min"] if o else "", o["max"] if o else "", o["tier"] if o else "",
                        r["ours_why_not"], round(o["mid"] / tm, 2) if o else "", round(u[0]) if u else "", round(u[1]) if u else "",
                        r["opus_basis"], r["opus_conf"] if r["opus_conf"] is not None else "",
                        round(math.sqrt(u[0] * u[1]) / tm, 2) if u else "",
                        r["opus_leak"] or ("same range as stated" if r["opus_same"] else ""), r["opus_level"], r["opus_note"],
                        " | ".join(f"{s.get('figure', '')} [{s.get('what', '')}] {s.get('url', '')}" for s in r["opus_sources"]),
                        r["truth_note"]])
    print(f"{len(rows)} truth rows, {len(opus)} Opus answers -> {out / 'compare.csv'}, {out / 'summary.json'}")


def _cell(d) -> str:
    if not d or not d.get("n"):
        return "—"
    return f"{d['bias']:+.0%} / {d['mean_abs']:.0%} / {d['within20']:.0%}"


def report(a) -> None:
    """Markdown tables: for every group, ours and Opus as "bias / mean error / share within 20 %" with the sample size."""
    s = json.loads((Path(a.out) / "summary.json").read_text(encoding="utf-8"))
    zh = dict(T.FAMILY_ZH, tech="技术类合计", other="非技术类合计")
    names = {"sg": "新加坡（真实新元薪资）", "us": "美国（真实美元薪资）"}
    for set_, S in s["sets"].items():
        P, O, A = S["paired"], S["opus_all"], S["ours_all"]
        print(f"\n## {names[set_]}：真值 {S['n_truth']} 条，其中技术类 {S['n_tech']} 条；Opus 盲测 {S['opus_priced']}/{S['opus_sampled']} 条"
              f"（碰过原帖 {S['opus_touched_posting']}，与原帖区间完全相同 {S['opus_same_range']}），依据 {S['opus_basis']}")
        print(f"\n同一批职位（两边都有数，n={P['n']}）：本地 {_cell(P['ours'])}，Opus {_cell(P['opus'])}，更接近真值的次数 {P['closer']}")
        print(f"本地在全部真值上（n={A['total'].get('n', 0)}）：{_cell(A['total'])}；Opus 在全部盲测样本上（n={O['total'].get('n', 0)}）：{_cell(O['total'])}"
              f"；去掉区间完全相同的（n={O['without_same_range'].get('n', 0)}）：{_cell(O['without_same_range'])}")
        for dim, title in (("scope", "范围"), ("family", "岗位大类"), ("level", "职级"), ("group", "公司类型"), ("company", "公司")):
            keys = list(dict.fromkeys(list(O[dim]) + list(S["ours_sample"][dim]) + list(A[dim])))
            print(f"\n| {title} | 本地·全部真值 n | 本地·全部真值 | 本地·盲测样本 n | 本地·盲测样本 | Opus n | Opus |\n|---|---|---|---|---|---|---|")
            for k in keys[:16]:
                a_, o_, m_ = A[dim].get(k), O[dim].get(k), S["ours_sample"][dim].get(k)
                print(f"| {zh.get(k, k)} | {a_['n'] if a_ else 0} | {_cell(a_)} | {m_['n'] if m_ else 0} | {_cell(m_)} | {o_['n'] if o_ else 0} | {_cell(o_)} |")
        print("\n| 本地的估算来源 | n | 本地 | 同批 Opus |\n|---|---|---|---|")
        for k, v in P["tier"].items():
            print(f"| {k} | {v['ours']['n']} | {_cell(v['ours'])} | {_cell(v['opus'])} |")
        print("\n| Opus 的依据 | n | Opus | 把握 |\n|---|---|---|---|")
        for k, v in O["basis"].items():
            print(f"| {k} | {v['n']} | {_cell(v)} | |")
        for k, v in O["confidence"].items():
            print(f"| 把握 {k} | {v['n']} | {_cell(v)} | |")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--live", required=True)
    s.add_argument("--jobs", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--per-company", type=int, default=15)
    s.add_argument("--per-call", type=int, default=5)
    s.add_argument("--seed", type=int, default=17)
    c = sub.add_parser("compare")
    c.add_argument("--out", required=True)
    c.add_argument("--jobs", required=True)
    r = sub.add_parser("report")
    r.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    {"select": select, "compare": compare, "report": report}[a.cmd](a)


if __name__ == "__main__":
    main()

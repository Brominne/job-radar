"""Build jobtracker/salary/model.json (what the servers estimate with) from salary.db.

    python -m training.salary.export_model --db <out>/salary.db [--out jobtracker/salary/model.json]

Only what the estimate's scope needs is exported: ladders and coefficients of the technical families
(taxonomy.ESTIMATE_FAMILIES plus the engineering-manager ladder).
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os

import pandas as pd

from jobtracker.salary import taxonomy as T
from . import diagnose as D

PAY_FAMILIES = tuple(T.ESTIMATE_FAMILIES) + ("software-engineering-manager",)
MIN_POSTINGS = 8                 # a company's posted-pay curve needs at least this many US postings
# typical relative error by source of the estimate (docs/salary-diagnostics.md, section 8), plus what an
# uncertain level adds on top
TIER_ERROR = {"1": 0.10, "2a": 0.15, "2b": 0.20, "3": 0.25, "4": 0.20}
LEVEL_ERROR = {"title": 0.0, "title+years": 0.05, "ai": 0.05, "years": 0.07, "ai-scope": 0.07, "ai-level": 0.10}


def _coefs(c: dict, families=PAY_FAMILIES) -> dict:
    return {"intercept": c["intercept"], "slope_below_senior": c.get("level:slope_below_senior", 0.0),
            "extra_slope_above_senior": c.get("level:extra_slope_above_senior", 0.0),
            "family": {k[7:]: v for k, v in c.items() if k.startswith("family:") and k[7:] in families},
            "group": {k[6:]: v for k, v in c.items() if k.startswith("group:")},
            "company": {k[8:]: v for k, v in c.items() if k.startswith("company:")}}


def build(d: dict, ratio: dict, fam: dict) -> dict:
    lad = D.Ladders(d["agg"])
    ladders = {}
    for (company, family, metro), (s, iso, _raw, _names) in lad.curves.items():
        if family not in PAY_FAMILIES:
            continue
        where = {"singapore": "sg", "us-all": "us", "bay-area": "ba"}[metro]
        ladders[f"{company}|{family}|{where}"] = [[round(float(a), 2), round(float(b), 4)] for a, b in zip(s, iso)]
    for k in [k for k in ladders if k.endswith("|ba")]:            # no US-wide cut: the Bay Area one stands in
        ladders.setdefault(k[:-3] + "|us", ladders[k])
        del ladders[k]
    m_group, m_comp = ratio["_models"]
    pm = fam["_posting_model"].coefs()
    counts = fam["_posting_counts"]
    posting = _coefs(pm)
    posting["company"] = {c: v for c, v in posting["company"].items() if counts.get(c, 0) >= MIN_POSTINGS}
    posting.pop("group")                                            # the metro effect: not used (US-wide level)
    lev = fam["levels"]["all"]
    r4 = lambda x: round(float(x), 4)                               # noqa: E731

    def rnd(o):
        if isinstance(o, dict):
            return {k: rnd(v) for k, v in o.items()}
        return r4(o) if isinstance(o, float) else o

    return rnd({
        "version": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "data": {"jobs_snapshot": d["meta"].get("jobs_last_seen"), "levels_pulled": d["meta"].get("levels_pulled")},
        "fx_usd_sgd": float(d["meta"]["fx_usd_sgd"]),
        "families": list(PAY_FAMILIES),
        "ladders": ladders,
        "ratio": {"with_company": _coefs(m_comp.coefs()), "without_company": _coefs(m_group.coefs())},
        "posting": posting,
        "family": {f: lev[f]["coef"] for f in PAY_FAMILIES if f in lev and lev[f]["n_companies"] >= 3
                   and not math.isnan(lev[f]["coef"])},
        "groups": dict(zip(d["companies"].company, d["companies"].company_group)),
        "error": TIER_ERROR, "level_error": LEVEL_ERROR,
    })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", default=os.path.join(os.path.dirname(T.__file__), "model.json"))
    a = ap.parse_args()
    d = D.load(a.db)
    model = build(d, D.ratio_model(d, "y_base", boot=0), D.family_coefs(d, boot=40))
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(model, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{a.out}: {os.path.getsize(a.out) // 1024} KB, {len(model['ladders'])} ladders, "
          f"{len(model['ratio']['with_company']['company'])} companies with their own ratio, "
          f"{len(model['posting']['company'])} with a posted-pay curve")


if __name__ == "__main__":
    main()

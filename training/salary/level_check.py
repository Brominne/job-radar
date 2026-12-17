"""Does a better level make a better estimate? US postings that state pay, with the pay hidden from the labeller.

    python -m training.salary.level_check --db <out>/salary.db --v3 <review-lab>/sft/v3

For every posting of the usval selection that has a Levels.fyi US ladder for its (company, pay family):
the level the pay implies (where the band's midpoint sits on the ladder) is compared with the level from
  rules    title words / required years (jobtracker.salary.taxonomy)
  opus     the teacher's std_level (label_fields, pay stripped from the input)
  model    the fine-tuned local model's std_level (predictions on the same pay-stripped input)
and the ladder's base at each of those levels is compared with the employer's band.
Needs numpy and pandas.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from jobtracker.salary import taxonomy as T
from . import diagnose as D


def load_jsonl(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def run(db: str, v3: str) -> dict:
    d = D.load(db)
    lad = D.Ladders(d["agg"][d["agg"].country == "US"])
    post = d["post"]
    post = post[post.country == "US"].set_index(post[post.country == "US"].source_id.astype(int))
    v3 = Path(v3)
    opus = {r["job_id"]: r["label"] for r in load_jsonl(v3 / "fields" / "results.jsonl") if r["part"] == "usval" and r["run"] == 1}
    man = [m for m in load_jsonl(v3 / "data" / "manifest.jsonl") if m["split"] == "usval"]
    preds = {p["row"]: p for p in load_jsonl(v3 / "preds" / "v3-usval.jsonl")}
    model = {m["job_id"]: (preds.get(i) or {}).get("json") or {} for i, m in enumerate(man)}
    rows = []
    for sel in load_jsonl(v3 / "usval-selection.jsonl"):
        jid = sel["job_id"]
        if jid not in post.index:
            continue
        p = post.loc[jid]
        group = T.company_group(p.company)
        rf = T.family_of(p.title, group)
        rl, rt, rhow = T.posting_level(p.title, None if pd.isna(p.yoe) else p.yoe, None, rf, group)
        if rf == "software-engineering-manager":
            rf, rt = "software-engineer", "mgmt"
        src = {"rules": (rf, rt, rl)}
        for name, lab in (("opus", opus.get(jid)), ("model", model.get(jid))):
            if lab and lab.get("job_family"):
                lv = lab.get("std_level")
                src[name] = (lab["job_family"], "mgmt" if lab.get("track") == "management" else "ic",
                             float(lv) if isinstance(lv, int) else None)
        row = {"job_id": jid, "company": p.company, "title": p.title, "lo": p.base_min, "hi": p.base_max, "mid": p.base,
               "rules_how": rhow}
        for name, (fam, track, lv) in src.items():
            row[f"{name}_family"], row[f"{name}_level"] = fam, lv
            in_scope = fam in T.ESTIMATE_FAMILIES
            row[f"{name}_scope"] = in_scope
            if not in_scope or lv is None or lv < 1:
                continue
            curve, _m = lad.us(p.company, T.pay_family(fam, track), p.metro)
            if curve is None:
                continue
            lp = D.Ladders.at(curve, lv)
            row[f"{name}_implied"] = D.Ladders.level_of(curve, math.log(p.base))
            if lp is not None:
                row[f"{name}_pred"] = math.exp(lp)
        rows.append(row)
    f = pd.DataFrame(rows)
    out = {"n": int(len(f)), "sources": {}}

    def stats(g, name):
        pred = g[f"{name}_pred"]
        e = np.log(pred / g.mid)
        ins = (pred >= g.lo) & (pred <= g.hi)
        dl = (g[f"{name}_implied"] - g[f"{name}_level"]).dropna()
        return {"n": int(len(g)), "bias": float(np.median(e)), "mae": float(np.mean(np.abs(e))),
                "inside": float(ins.mean()), "within20": float((np.abs(e) <= math.log(1.2)).mean()),
                "level_within_half": float((dl.abs() <= 0.5).mean()) if len(dl) else float("nan"),
                "level_within_one": float((dl.abs() <= 1.0).mean()) if len(dl) else float("nan"), "n_level": int(len(dl))}

    names = [n for n in ("rules", "opus", "model") if f"{n}_pred" in f]
    for n in names:
        out["sources"][n] = {"estimable": int(f[f"{n}_pred"].notna().sum()), "all": stats(f[f[f"{n}_pred"].notna()], n)}
    common = f[np.logical_and.reduce([f[f"{n}_pred"].notna() for n in names])]
    out["common"] = {n: stats(common, n) for n in names}                     # the same postings for every source
    norule = f[f.rules_level.isna()]
    out["no_rule_level"] = {"n": int(len(norule)),
                            **{n: stats(norule[norule[f"{n}_pred"].notna()], n) for n in names if n != "rules" and norule[f"{n}_pred"].notna().any()}}
    if "opus_level" in f and "model_level" in f:
        both = f[f.opus_level.notna() & f.model_level.notna()]
        out["model_vs_opus"] = {"n": int(len(both)), "level_exact": float((both.opus_level == both.model_level).mean()),
                                "level_within_one": float(((both.opus_level - both.model_level).abs() <= 1).mean()),
                                "family": float((f.opus_family == f.model_family)[f.opus_family.notna() & f.model_family.notna()].mean())}
    if "opus_family" in f:
        has = f.opus_family.notna()
        out["rules_family_agree"] = float((f.rules_family == f.opus_family)[has].mean())
        out["rules_scope_wrong"] = float((f.rules_scope & ~f.opus_scope.fillna(False).astype(bool))[has].mean())
    out["_frame"] = f
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--v3", required=True)
    a = ap.parse_args()
    r = run(a.db, a.v3)
    f = r.pop("_frame")
    f.to_csv(Path(a.v3) / "level-check.csv", index=False)
    print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()

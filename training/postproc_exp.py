"""Inference-time engineering on existing predictions (no GPU):
  A) level computed by code from the model's min_years + the title (v2 rule) instead of the model's own level;
  B) a verifier (evidence quote found? level consistent with min_years? schema ok?) -> how many rows it flags,
     and how many of the flagged rows are actually wrong (precision) vs how many wrong rows it catches (recall).

    python -m training.postproc_exp --data v2-claude/gold.jsonl --preds preds/v2claude-gold.jsonl
"""
from __future__ import annotations

import argparse
import collections
import json
import re
from pathlib import Path

from jobtracker.review import core
from training.eval_preds import FIELDS
from training.gold_report import canon
from training.label_gold import load_jsonl

LEVELS = {0: "intern", 1: "early", 2: "mid", 3: "advanced", 4: "director"}


def level_rule(min_years, title):
    t = (title or "").lower()
    if re.search(r"\b(intern|internship|apprentice|student researcher)\b", t):
        return "intern"
    if isinstance(min_years, int):
        return "early" if min_years <= 2 else "mid" if min_years <= 7 else "advanced" if min_years <= 12 else "director"
    if re.search(r"\b(associate|junior|jr|graduate|entry|trainee)\b", t):
        return None
    if re.search(r"\b(head of|director|vice president|vp|chief)\b", t):
        return "director"
    if re.search(r"\b(senior|sr\.?|staff|lead|principal)\b", t):
        return "advanced"
    return None


def val(fv):
    return fv.get("value") if isinstance(fv, dict) else fv


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--preds", required=True)
    a = ap.parse_args(argv)
    data = load_jsonl(Path(a.data))
    preds = {p["row"]: p for p in load_jsonl(Path(a.preds))}
    n = len(data)
    lv_model = lv_code = 0
    flags, wrong_rows, caught = collections.Counter(), 0, 0
    flagged = 0
    for i, row in enumerate(data):
        ref = json.loads(row["messages"][2]["content"])
        u = json.loads(row["messages"][1]["content"])
        p = (preds.get(i) or {}).get("json") or {}
        title = val(p.get("title")) or u["parsed"]["title"]
        my = val(p.get("min_years"))
        code_level = level_rule(my, title)
        lv_model += canon("level", p.get("level")) == canon("level", ref.get("level"))
        lv_code += canon("level", {"value": code_level}) == canon("level", ref.get("level"))
        # verifier
        hay = core._norm(" \n ".join([u["parsed"].get("title") or "", "; ".join(u["parsed"].get("locations") or []),
                                      u["jd"]]))
        why = []
        for f in FIELDS:
            fv = p.get(f)
            if isinstance(fv, dict) and fv.get("status") in ("corrected", "filled") and not (
                    fv.get("evidence") and core.evidence_found(fv["evidence"], hay)):
                why.append(f"evidence:{f}")
        if val(p.get("level")) != code_level and code_level is not None:
            why.append("level!=rule")
        if not p:
            why.append("no json")
        wrong = any(canon(f, p.get(f)) != canon(f, ref.get(f)) for f in FIELDS)
        wrong_rows += wrong
        if why:
            flagged += 1
            caught += wrong
            for w in why:
                flags[w.split(":")[0]] += 1
    print(f"rows {n}\nA) level: model {100 * lv_model / n:.1f}%  ->  computed by code {100 * lv_code / n:.1f}%")
    print(f"B) rows with any wrong field: {wrong_rows}; verifier flags {flagged} rows ({dict(flags)}); "
          f"of those wrong: {caught} (precision {100 * caught / max(1, flagged):.0f}%, "
          f"recall {100 * caught / max(1, wrong_rows):.0f}%)")


if __name__ == "__main__":
    main()

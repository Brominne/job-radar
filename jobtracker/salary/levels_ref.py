"""Pay ladders straight from Levels.fyi data on the server (data/levels.db), for the estimate.

model.json holds the ladders fitted offline together with the Singapore/US ratios. Levels.fyi data that arrives
later (the top-up, jobtracker.salary.levels_pull) is used at once: the estimate builds ladders from levels.db the way
the offline tools do (jobtracker.salary.levelmap places each company level on the standard scale; base pay by level,
made non-decreasing) and adds the ones model.json does not have. A Singapore ladder prices as tier 1, a US ladder
times the Singapore/US ratio of similar companies as tier 2b, exactly like the ladders in model.json.
Standard library only.
"""
from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from pathlib import Path

from . import levelmap
from . import taxonomy as T

PAY_FAMILIES = tuple(T.ESTIMATE_FAMILIES) + ("software-engineering-manager",)
WHERE = {"singapore": "sg", "united-states": "us", "san-francisco-bay-area": "ba"}


def pava(ys: list) -> list:
    """Isotonic (non-decreasing) least-squares fit, equal weights."""
    blocks = []
    for y in ys:
        blocks.append([y, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0] + 1e-12:
            v2, n2 = blocks.pop()
            v1, n1 = blocks[-1]
            blocks[-1] = [(v1 * n1 + v2 * n2) / (n1 + n2), n1 + n2]
    out = []
    for v, n in blocks:
        out += [v] * n
    return out


def ladders(path) -> dict:
    """{"company|family|sg|us": [[standard level, ln base USD a year], ...]} from a levels.db; company = our source key."""
    conn = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True, timeout=15)
    try:
        rows, _info = levelmap.build(conn)
        std = {(r["company_slug"], r["family"], r["level_name"]): r["std_level"] for r in rows}
        keys = {slug: json.loads(k or "[]") for slug, k in conn.execute("SELECT company_slug, source_keys_json FROM levels_companies")}
        pts = defaultdict(list)
        for slug, fam, loc, name, base in conn.execute(
                "SELECT company_slug, job_family_slug, location_slug, level_name, avg_base FROM levels_salary_aggregates"):
            lv = std.get((slug, fam, name))
            if loc not in WHERE or fam not in PAY_FAMILIES or lv is None or not base or base <= 0:
                continue
            for key in keys.get(slug, []):
                pts[(key, fam, WHERE[loc])].append((lv, math.log(base)))
    finally:
        conn.close()
    out = {}
    for (key, fam, where), p in pts.items():
        p.sort(key=lambda x: x[0])
        out[f"{key}|{fam}|{where}"] = [[round(x, 2), round(y, 4)] for (x, _y), y in zip(p, pava([y for _x, y in p]))]
    for k in [k for k in out if k.endswith("|ba")]:                 # no US-wide cut: the Bay Area one stands in
        out.setdefault(k[:-3] + "|us", out[k])
        del out[k]
    return out

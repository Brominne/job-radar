"""Salary diagnostics: is the data good enough to estimate Singapore pay, and with which coefficients?

    python -m training.salary.diagnose --db <out>/salary.db --out <out> [--report docs/salary-diagnostics.md]

Sections (each returns plain dicts; render() turns them into the Chinese report):
  A  us_validation    Levels.fyi US base vs the pay ranges US employers state on their postings
  B  ratio_model      Singapore / US ratio as a function of company, level, family (and years via level)
  C  base_to_tc       total compensation / base by level, country and company group
  D  family_coefs     pay of each job family relative to software engineering
  E  coverage         which data each open Singapore posting could be estimated from
  F  sg_check         end-to-end estimate vs the Singapore postings that state pay in SGD

Needs numpy and pandas. Reads salary.db only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sqlite3
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from . import levelmap
from . import report
from . import taxonomy as T

RNG_SEED = 20261204
CLEAN_FLAGS = ("wide-band", "multi-country")      # postings left out of fits
LABEL_WORDS = [("Senior Staff", r"\b(senior|sr\.?) staff\b"), ("Staff", r"\bstaff\b"), ("Principal", r"\bprincipal\b"),
               ("Senior", r"\b(senior|sr\.?)\b")]


# ------------------------------------------------------------------------------------------------
# helpers
def load(db: str) -> dict:
    c = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
    d = {name: pd.read_sql_query(f"select * from {name}", c)
         for name in ("salary_samples", "level_map", "postings", "companies")}
    d["meta"] = dict(c.execute("select key,value from meta").fetchall())
    s = d["salary_samples"]
    s["flags"] = s["flags"].fillna("")
    d["agg"] = s[s.source == "levels_aggregate"].copy()
    d["raw"] = s[s.source == "levels_raw"].copy()
    d["post"] = s[s.source == "posting"].copy()
    return d


def pava(y: np.ndarray) -> np.ndarray:
    """Isotonic (non-decreasing) least-squares fit, equal weights."""
    y = list(map(float, y))
    blocks = [[v, 1] for v in y]
    i = 0
    while i < len(blocks) - 1:
        if blocks[i][0] > blocks[i + 1][0] + 1e-12:
            a, b = blocks[i], blocks[i + 1]
            blocks[i] = [(a[0] * a[1] + b[0] * b[1]) / (a[1] + b[1]), a[1] + b[1]]
            del blocks[i + 1]
            i = max(i - 1, 0)
        else:
            i += 1
    out = []
    for v, n in blocks:
        out += [v] * n
    return np.array(out)


class Ladders:
    """Levels.fyi pay by (company, family, metro) as a curve over the standard level."""

    def __init__(self, agg: pd.DataFrame, what: str = "base"):
        self.curves = {}
        self.pooled = 0
        for key, g in agg[agg[what].notna() & (agg[what] > 0)].groupby(["company", "family", "metro"]):
            g = g.sort_values("std_level")
            s = g.std_level.to_numpy(float)
            raw = np.log(g[what].to_numpy(float))
            iso = pava(raw)
            self.pooled += int(np.any(np.abs(iso - raw) > 1e-9))
            self.curves[key] = (s, iso, raw, g.company_level.tolist())

    def get(self, company, family, metro):
        return self.curves.get((company, family, metro))

    def us(self, company, family, metro="us-all"):
        """US curve for a posting in the given metro: Bay Area cut for Bay Area postings when it exists."""
        order = ("bay-area", "us-all") if metro == "bay-area" else ("us-all", "bay-area")
        for m in order:
            c = self.get(company, family, m)
            if c is not None:
                return c, m
        return None, None

    @staticmethod
    def at(curve, s: float, slack: float = 0.6):
        """log pay at standard level s; None when s is more than `slack` outside the ladder."""
        xs, ys = curve[0], curve[1]
        if s < xs[0] - slack or s > xs[-1] + slack:
            return None
        return float(np.interp(min(max(s, xs[0]), xs[-1]), xs, ys))

    @staticmethod
    def level_of(curve, logpay: float):
        """Standard level at which the ladder pays `logpay` (inverse of at); None outside the ladder's pay range."""
        xs, ys = curve[0], curve[1]
        if len(xs) < 2 or logpay < ys[0] - 0.08 or logpay > ys[-1] + 0.08:
            return None
        ys2 = ys + np.arange(len(ys)) * 1e-9          # strictly increasing for interp
        return float(np.interp(min(max(logpay, ys2[0]), ys2[-1]), ys2, xs))


def ridge(X: np.ndarray, y: np.ndarray, w: np.ndarray, pen: np.ndarray, huber: float | None = 0.25, iters: int = 8):
    """Weighted ridge with a per-column penalty; optional Huber reweighting (threshold in log units)."""
    w0 = np.asarray(w, float)
    rw = np.ones(len(y))
    b = np.zeros(X.shape[1])
    for _ in range(iters if huber else 1):
        ww = w0 * rw
        A = X.T @ (X * ww[:, None]) + np.diag(pen)
        b = np.linalg.solve(A, X.T @ (ww * y))
        if not huber:
            break
        r = np.abs(y - X @ b)
        rw = np.where(r <= huber, 1.0, huber / np.maximum(r, 1e-9))
    return b


def q(a, p):
    a = np.asarray(a, float)
    return float(np.quantile(a, p)) if len(a) else float("nan")


def pct(x):
    return f"{100 * x:.0f}%"


def err_stats(e: np.ndarray) -> dict:
    """e = log(predicted / actual)."""
    e = np.asarray(e, float)
    a = np.abs(e)
    return {"n": int(len(e)), "bias": float(np.median(e)) if len(e) else float("nan"),
            "mae": float(np.mean(a)) if len(e) else float("nan"), "med_abs": float(np.median(a)) if len(e) else float("nan"),
            "within10": float(np.mean(a <= math.log(1.10))) if len(e) else float("nan"),
            "within20": float(np.mean(a <= math.log(1.20))) if len(e) else float("nan"),
            "within30": float(np.mean(a <= math.log(1.30))) if len(e) else float("nan")}


def title_label(title: str) -> str | None:
    t = (title or "").lower()
    for lab, pat in LABEL_WORDS:
        if re.search(pat, t):
            return lab
    return None


# ------------------------------------------------------------------------------------------------
# A. Levels.fyi US base vs employer-stated US ranges
def us_validation(d: dict) -> dict:
    lad = Ladders(d["agg"][d["agg"].country == "US"])
    lm = d["level_map"]
    rung_label = {}
    for r in lm.itertuples():
        labs = [a[2] for a in (levelmap.name_anchor(r.level_name, r.family, False), levelmap.name_anchor(r.secondary_name or "", r.family, False)) if a]
        for lab in labs:
            rung_label.setdefault((r.company, r.family, lab), r.level_name)
    post = d["post"]
    post = post[(post.country == "US")].copy()
    rows, why = [], Counter()
    for r in post.itertuples():
        if r.family not in T.LEVELS_FAMILIES:
            why["岗位大类不在 Levels 的 10 类里"] += 1
            continue
        curve, metro = lad.us(r.company, r.family, r.metro)
        if curve is None:
            why["Levels 没有这家公司这个岗位的美国数据"] += 1
            continue
        if r.std_level is None or (isinstance(r.std_level, float) and math.isnan(r.std_level)):
            why["职位推不出职级（标题和年限都没有线索）"] += 1
            continue
        lp = lad.at(curve, r.std_level)
        if lp is None:
            why["职级超出 Levels 已有数据的范围"] += 1
            continue
        lo, hi, mid = r.base_min, r.base_max, r.base
        pred = math.exp(lp)
        named = None
        lab = title_label(r.title)
        if lab and (r.company, r.family, lab) in rung_label:
            name = rung_label[(r.company, r.family, lab)]
            if name in curve[3]:
                named = math.exp(curve[2][curve[3].index(name)])
        rows.append({"id": r.source_id, "company": r.company, "family": r.family, "metro": r.metro, "ladder_metro": metro,
                     "title": r.title, "std_level": r.std_level, "method": r.std_level_method, "yoe": r.yoe,
                     "lo": lo, "hi": hi, "mid": mid, "pred": pred, "named": named, "label": lab,
                     "implied": lad.level_of(curve, math.log(mid)), "flags": r.flags,
                     "variable": "variable-pay" in r.flags, "clean": not any(f in r.flags for f in CLEAN_FLAGS)})
    v = pd.DataFrame(rows)
    v["err"] = np.log(v.pred / v.mid)
    v["inside"] = (v.pred >= v.lo) & (v.pred <= v.hi)
    v["inside10"] = (v.pred >= v.lo * 0.9) & (v.pred <= v.hi * 1.1)
    v["delta"] = v.implied - v.std_level

    def summ(x: pd.DataFrame) -> dict:
        o = err_stats(x.err.to_numpy())
        o.update(inside=float(x.inside.mean()) if len(x) else float("nan"),
                 inside10=float(x.inside10.mean()) if len(x) else float("nan"),
                 companies=int(x.company.nunique()))
        return o

    core = v[~v.variable & v.clean]
    nm = core[core.named.notna()].copy()
    nm["err_named"] = np.log(nm.named / nm.mid)
    nm["inside_named"] = (nm.named >= nm.lo) & (nm.named <= nm.hi)
    out = {
        "n_us_postings": int(len(post)), "not_comparable": dict(why), "n_compared": int(len(v)),
        "pooled_ladders": lad.pooled, "n_ladders": len(lad.curves),
        "core": summ(core),
        "variable_pay": summ(v[v.variable & v.clean]),
        "by_method": {m: summ(g) for m, g in core.groupby("method")},
        "by_family": {f: summ(g) for f, g in core.groupby("family")},
        "by_company": {c: summ(g) for c, g in core.groupby("company")},
        "by_ladder_metro": {m: summ(g) for m, g in core.groupby("ladder_metro")},
        "named": {"n": int(len(nm)), "companies": int(nm.company.nunique()),
                  **{k: val for k, val in err_stats(nm.err_named.to_numpy()).items() if k != "n"},
                  "inside": float(nm.inside_named.mean()) if len(nm) else float("nan"),
                  "by_label": {lab: {**err_stats(g.err_named.to_numpy()), "inside": float(g.inside_named.mean())}
                               for lab, g in nm.groupby("label")}},
    }
    # how far the a-priori level is from the level the pay implies
    dl = core[core.delta.notna()]
    out["level_delta"] = {
        "all": {"n": int(len(dl)), "mean": float(dl.delta.mean()), "median": float(dl.delta.median()), "sd": float(dl.delta.std()),
                "within_half": float((dl.delta.abs() <= 0.5).mean()), "within_one": float((dl.delta.abs() <= 1.0).mean())},
        "by_method": {m: {"n": int(len(g)), "mean": float(g.delta.mean()), "median": float(g.delta.median()), "sd": float(g.delta.std())}
                      for m, g in dl.groupby("method")},
    }
    yrs = dl[(dl.method == "years") & dl.yoe.notna()].copy()
    yrs["bucket"] = pd.cut(yrs.yoe, [-1, 1, 3, 5, 7, 9, 12, 50], labels=["0-1", "2-3", "4-5", "6-7", "8-9", "10-12", "13+"])
    out["level_delta"]["by_years"] = {str(b): {"n": int(len(g)), "implied_mean": float(g.implied.mean()),
                                               "prior_mean": float(g.std_level.mean()), "delta": float(g.delta.mean())}
                                      for b, g in yrs.groupby("bucket", observed=True)}
    out["_frame"] = v
    return out


# ------------------------------------------------------------------------------------------------
# B. Singapore / US ratio as a function of company, level, family
def pairs_frame(d: dict) -> pd.DataFrame:
    """One row per (company, family, company level) that Levels.fyi reports both in Singapore and US-wide."""
    agg = d["agg"]
    keep = ["company", "company_group", "family", "track", "company_level", "std_level", "base", "tc", "stock", "bonus"]
    sg = agg[agg.country == "SG"][keep]
    us = agg[agg.metro == "us-all"][["company", "family", "company_level", "base", "tc", "stock", "bonus"]]
    m = sg.merge(us, on=["company", "family", "company_level"], suffixes=("_sg", "_us"))
    m = m[(m.base_sg > 0) & (m.base_us > 0)].copy()
    m["y_base"] = np.log(m.base_sg / m.base_us)
    m["y_tc"] = np.log(m.tc_sg / m.tc_us)
    m["x"] = m.std_level - 3.0
    return m.reset_index(drop=True)


class Additive:
    """y = a + level curve + family + group + company (+ company x level), ridge-shrunk block by block.
    spec: subset of {'level','family','group','company','cslope'}; lam: penalty per block."""

    def __init__(self, spec, lam, ref_family="software-engineer"):
        self.spec, self.lam, self.ref = tuple(spec), dict(lam), ref_family

    def _X(self, df, fit=False):
        cols, names, pen = [np.ones(len(df))], ["intercept"], [0.0]
        x = df["x"].to_numpy(float)
        if "level" in self.spec:
            cols += [x, np.maximum(x, 0.0)]
            names += ["level:slope_below_senior", "level:extra_slope_above_senior"]
            pen += [0.0, self.lam.get("knot", 0.5)]
        for block, col in (("family", "family"), ("group", "company_group"), ("company", "company")):
            if block not in self.spec:
                continue
            if fit:
                cats = sorted(c for c in df[col].unique() if not (block == "family" and c == self.ref))
                setattr(self, f"cats_{block}", cats)
            for c in getattr(self, f"cats_{block}"):
                cols.append((df[col] == c).to_numpy(float)); names.append(f"{block}:{c}"); pen.append(self.lam[block])
        if "cslope" in self.spec:
            for c in self.cats_company:
                cols.append((df["company"] == c).to_numpy(float) * x); names.append(f"cslope:{c}"); pen.append(self.lam["cslope"])
        return np.column_stack(cols), names, np.array(pen)

    def fit(self, df, ycol, weights=None, huber=0.25):
        X, self.names, pen = self._X(df, fit=True)
        w = np.ones(len(df)) if weights is None else np.asarray(weights, float)
        self.b = ridge(X, df[ycol].to_numpy(float), w, pen, huber=huber)
        return self

    def predict(self, df):
        X, _n, _p = self._X(df)
        return X @ self.b

    def coefs(self):
        return dict(zip(self.names, map(float, self.b)))


def company_weights(df):
    n = df.groupby("company")["company"].transform("size").to_numpy(float)
    return 1.0 / np.sqrt(n)                     # a company with 20 cells counts ~4.5x one with 1, not 20x


def cv_errors(df, ycol, spec, lam, scheme: str) -> np.ndarray:
    """log(predicted/actual) of the ratio (= log error of the Singapore estimate) under a hold-out scheme:
    'company' leave one company out; 'cell' leave one cell out; 'family' leave one company-family out."""
    err = np.full(len(df), np.nan)
    if scheme == "company":
        groups = df.groupby("company").indices
    elif scheme == "family":
        groups = df.groupby(["company", "family"]).indices
    else:
        groups = {i: np.array([i]) for i in range(len(df))}
    idx_all = np.arange(len(df))
    for _key, test in groups.items():
        train = np.setdiff1d(idx_all, test)
        tr, te = df.iloc[train], df.iloc[test]
        m = Additive(spec, lam).fit(tr, ycol, company_weights(tr))
        err[test] = m.predict(te) - te[ycol].to_numpy(float)
    return err


RATIO_SPECS = [
    ("常数（全行业一个比例）", ()),
    ("+ 职级曲线", ("level",)),
    ("+ 岗位大类", ("level", "family")),
    ("+ 公司类型", ("level", "family", "group")),
    ("+ 公司自己的系数", ("level", "family", "group", "company")),
    ("+ 公司自己的职级斜率", ("level", "family", "group", "company", "cslope")),
]
LAM_GRID = {"family": (1.0, 3.0, 10.0), "group": (0.3, 1.0, 3.0), "company": (0.3, 1.0, 3.0), "cslope": (3.0, 10.0, 30.0)}


def _best_lam(df, ycol, spec, scheme):
    lam = {"family": 3.0, "group": 1.0, "company": 1.0, "cslope": 10.0, "knot": 0.5}
    for block in ("family", "group", "company", "cslope"):
        if block not in spec:
            continue
        best = None
        for v in LAM_GRID[block]:
            trial = dict(lam, **{block: v})
            e = cv_errors(df, ycol, spec, trial, scheme)
            score = float(np.nanmean(np.abs(e)))
            if best is None or score < best[0] - 1e-6:
                best = (score, v)
        lam[block] = best[1]
    return lam


def ratio_model(d: dict, ycol: str = "y_base", boot: int = 600) -> dict:
    df = pairs_frame(d)
    out = {"n_pairs": int(len(df)), "n_companies": int(df.company.nunique()),
           "by_family_n": df.family.value_counts().to_dict(), "by_group_n": df.groupby("company_group").company.nunique().to_dict(),
           "raw_median_ratio": float(np.exp(df[ycol].median())),
           "raw_p10_p90": [float(np.exp(q(df[ycol], 0.1))), float(np.exp(q(df[ycol], 0.9)))]}
    table, lams = [], {}
    for label, spec in RATIO_SPECS:
        row = {"model": label}
        for scheme in ("company", "family", "cell"):
            if scheme == "company" and ("company" in spec):
                row[scheme] = None                  # a new company has no company coefficient: same as the row above
                continue
            lam = _best_lam(df, ycol, spec, scheme)
            lams[(label, scheme)] = lam
            row[scheme] = err_stats(cv_errors(df, ycol, spec, lam, scheme))
        table.append(row)
    out["cv"] = table
    # each factor on its own (leave one cell out), to rank them without the order they were added in
    lam0 = {"family": 1.0, "group": 1.0, "company": 1.0, "cslope": 10.0, "knot": 0.5}
    out["single"] = {name: err_stats(cv_errors(df, ycol, spec, lam0, "cell"))
                     for name, spec in (("不加任何因素", ()), ("只加职级", ("level",)), ("只加岗位大类", ("family",)),
                                        ("只加公司类型", ("group",)), ("只加公司自己的系数", ("company",)))}
    # the ratio by level inside companies with enough software-engineer cells
    out["company_level_ratios"] = {
        c: [(lvl, float(sl), float(math.exp(y))) for lvl, sl, y in zip(g.company_level, g.std_level, g[ycol])]
        for c, g in df[df.family == "software-engineer"].sort_values("std_level").groupby("company") if len(g) >= 4}
    sub = df[~df.family.isin(["sales", "solution-architect"])].reset_index(drop=True)
    ms = Additive(("level", "family", "group"), lam0).fit(sub, ycol, company_weights(sub)).coefs()
    out["slope_fixed_pay_only"] = {"below": ms["level:slope_below_senior"], "extra_above": ms["level:extra_slope_above_senior"], "n": int(len(sub))}
    # final fits: without company terms (for a company with no Singapore data) and with them
    lam_g = lams[(RATIO_SPECS[3][0], "company")]
    lam_c = lams[(RATIO_SPECS[4][0], "family")]
    w = company_weights(df)
    m_group = Additive(RATIO_SPECS[3][1], lam_g).fit(df, ycol, w)
    m_comp = Additive(RATIO_SPECS[4][1], lam_c).fit(df, ycol, w)
    out["lam_group"], out["lam_company"] = lam_g, lam_c
    out["coef_group_model"] = m_group.coefs()
    out["coef_company_model"] = m_comp.coefs()
    # bootstrap over companies for the group-level model
    rng = np.random.default_rng(RNG_SEED)
    comps = df.company.unique()
    idx = df.groupby("company").indices
    draws = defaultdict(list)
    for _ in range(boot):
        pick = rng.choice(comps, size=len(comps), replace=True)
        bs = pd.concat([df.iloc[idx[c]] for c in pick], ignore_index=True)
        try:
            mb = Additive(RATIO_SPECS[3][1], lam_g).fit(bs, ycol, company_weights(bs))
        except np.linalg.LinAlgError:
            continue
        for k, v in mb.coefs().items():
            draws[k].append(v)
        for lv in (1, 2, 3, 4, 5, 6):          # the curve itself for a typical software engineer
            x = lv - 3.0
            c = mb.coefs()
            draws[f"curve:{lv}"].append(c["intercept"] + c.get("level:slope_below_senior", 0) * x
                                        + c.get("level:extra_slope_above_senior", 0) * max(x, 0))
    out["boot_ci"] = {k: [float(np.quantile(v, 0.025)), float(np.quantile(v, 0.975))] for k, v in draws.items() if len(v) > boot / 2}
    out["boot_share_positive"] = {k: float(np.mean(np.array(v) > 0)) for k, v in draws.items() if k.startswith("level:")}
    c = m_group.coefs()
    out["curve"] = {lv: float(c["intercept"] + c.get("level:slope_below_senior", 0) * (lv - 3)
                              + c.get("level:extra_slope_above_senior", 0) * max(lv - 3, 0)) for lv in (1, 2, 3, 4, 5, 6)}
    df["fit_group"] = m_group.predict(df)
    df["fit_company"] = m_comp.predict(df)
    out["_frame"], out["_models"] = df, (m_group, m_comp)
    return out


# ------------------------------------------------------------------------------------------------
# C. total compensation / base
def base_to_tc(d: dict) -> dict:
    a = d["agg"].copy()
    a = a[(a.base > 0)].copy()
    a["mult"] = (a.base + a.stock.fillna(0) + a.bonus.fillna(0)) / a.base
    a["stock_share"] = a.stock.fillna(0) / (a.base + a.stock.fillna(0) + a.bonus.fillna(0))
    a["band"] = pd.cut(a.std_level, [0, 1.5, 2.5, 3.5, 4.5, 5.5, 10], labels=["1 入门", "2 中级", "3 高级", "4 Staff", "5 Senior Staff", "6+ Principal 以上"])
    a["where"] = np.where(a.country == "SG", "SG", np.where(a.metro == "us-all", "US", "Bay Area"))
    a = a[a["where"] != "Bay Area"]

    def cell(g):
        per_company = g.groupby("company").mult.median()          # one vote per company
        return {"n_cells": int(len(g)), "n_companies": int(len(per_company)), "median": float(per_company.median()),
                "p25": float(per_company.quantile(0.25)), "p75": float(per_company.quantile(0.75)),
                "stock_share": float(g.groupby("company").stock_share.median().median())}

    ic = a[a.track == "ic"]
    out = {"by_level": {f"{w}|{b}": cell(g) for (w, b), g in ic.groupby(["where", "band"], observed=True)},
           "by_group": {f"{w}|{grp}": cell(g) for (w, grp), g in ic[(ic.std_level >= 2.5) & (ic.std_level <= 4.5)].groupby(["where", "company_group"])},
           "mgmt": {w: cell(g) for w, g in a[a.track == "mgmt"].groupby("where")}}
    return out


# ------------------------------------------------------------------------------------------------
# D. job family relative to software engineering
def family_coefs(d: dict, boot: int = 400) -> dict:
    """(1) Levels.fyi: same company, same place, same standard level - family base / software-engineer base.
       (2) US postings: log(band midpoint) = company + family + level curve + metro; family effects for every family."""
    agg = d["agg"]
    lad = Ladders(agg)
    rows = []
    for r in agg[(agg.family != "software-engineer") & (agg.base > 0) & (agg.metro != "bay-area")].itertuples():
        swe = lad.get(r.company, "software-engineer", r.metro)
        if swe is None:
            continue
        ref = Ladders.at(swe, r.std_level, slack=0.3)
        if ref is None:
            continue
        rows.append({"company": r.company, "family": r.family, "country": r.country, "std_level": r.std_level,
                     "y": math.log(r.base) - ref, "track": r.track})
    f = pd.DataFrame(rows)
    rng = np.random.default_rng(RNG_SEED)

    def agg_one(g):
        per = g.groupby("company").y.median()
        if len(per) < 3:
            return {"n_cells": int(len(g)), "n_companies": int(len(per)), "coef": float(per.median()) if len(per) else float("nan"), "ci": None}
        vals = per.to_numpy()
        bs = [np.median(rng.choice(vals, len(vals))) for _ in range(boot)]
        return {"n_cells": int(len(g)), "n_companies": int(len(per)), "coef": float(per.median()),
                "ci": [float(np.quantile(bs, 0.025)), float(np.quantile(bs, 0.975))]}

    out = {"levels": {"all": {fam: agg_one(g) for fam, g in f.groupby("family")},
                      "US": {fam: agg_one(g) for fam, g in f[f.country == "US"].groupby("family")},
                      "SG": {fam: agg_one(g) for fam, g in f[f.country == "SG"].groupby("family")}}}
    # leave-one-company-out error of "this company's SWE ladder x family coefficient"
    errs = defaultdict(list)
    for fam, g in f.groupby("family"):
        per = g.groupby("company").y.median()
        for c, gc in g.groupby("company"):
            rest = per.drop(c)
            if len(rest) >= 3:
                errs[fam] += list(rest.median() - gc.y.to_numpy())
    out["levels_loco"] = {fam: err_stats(np.array(e)) for fam, e in errs.items()}
    allerr = np.concatenate([np.array(e) for e in errs.values()]) if errs else np.array([])
    out["levels_loco_all"] = err_stats(allerr)

    # (2) postings
    p = d["post"]
    p = p[(p.country == "US") & p.std_level.notna() & ~p["flags"].str.contains("wide-band|multi-country|single-value")].copy()
    p["y_base"] = np.log(p.base_usd)          # reuse Additive: y = a + level + family + company
    p["x"] = p.std_level - 3.0
    p["company_group"] = p.metro               # 'group' block = metro effect here
    lam = {"family": 0.3, "group": 0.3, "company": 0.3, "knot": 0.0}
    spec = ("level", "family", "group", "company")
    m = Additive(spec, lam).fit(p, "y_base", huber=0.3)
    c = m.coefs()
    comps = p.company.unique()
    idx = p.groupby("company").indices
    draws = defaultdict(list)
    for _ in range(max(boot // 4, 60)):
        pick = rng.choice(comps, size=len(comps), replace=True)
        bs = pd.concat([p.iloc[idx[k]] for k in pick], ignore_index=True)
        mb = Additive(spec, lam).fit(bs, "y_base", huber=0.3)
        for k, v in mb.coefs().items():
            if k.startswith("family:"):
                draws[k].append(v)
    counts = p.family.value_counts().to_dict()
    ncomp = p.groupby("family").company.nunique().to_dict()
    out["postings"] = {"n": int(len(p)), "companies": int(p.company.nunique()),
                       "level_slope_below": c.get("level:slope_below_senior"), "level_extra_above": c.get("level:extra_slope_above_senior"),
                       "metro": {k[6:]: v for k, v in c.items() if k.startswith("group:")},
                       "family": {k[7:]: {"coef": v, "n": int(counts.get(k[7:], 0)), "n_companies": int(ncomp.get(k[7:], 0)),
                                          "ci": ([float(np.quantile(draws[k], 0.025)), float(np.quantile(draws[k], 0.975))] if len(draws[k]) > 20 else None)}
                                  for k, v in c.items() if k.startswith("family:")},
                       "company": {k[8:]: v for k, v in c.items() if k.startswith("company:")},
                       "intercept": c["intercept"]}
    # hold out one company-family at a time: can the posting curve price a family the company has no postings for?
    err = np.full(len(p), np.nan)
    inside = np.zeros(len(p), bool)
    groups = p.groupby(["company", "family"]).indices
    allidx = np.arange(len(p))
    for _k, te in groups.items():
        tr = np.setdiff1d(allidx, te)
        if p.iloc[tr].company.isin(p.iloc[te].company.unique()).sum() < 5:
            continue
        mm = Additive(spec, lam).fit(p.iloc[tr], "y_base", huber=0.3)
        pred = mm.predict(p.iloc[te])
        err[te] = pred - p.iloc[te].y_base.to_numpy()
        inside[te] = (np.exp(pred) >= p.iloc[te].base_min.to_numpy()) & (np.exp(pred) <= p.iloc[te].base_max.to_numpy())
    ok = ~np.isnan(err)
    out["postings_cv"] = {**err_stats(err[ok]), "inside": float(inside[ok].mean())}
    nv = ok & ~p["flags"].str.contains("variable-pay").to_numpy()
    out["postings_cv_fixed_pay"] = {**err_stats(err[nv]), "inside": float(inside[nv].mean())}
    out["_posting_model"] = m
    out["_posting_counts"] = p.company.value_counts().to_dict()
    out["_levels_frame"] = f
    return out


# ------------------------------------------------------------------------------------------------
# Baseline for B: price Singapore from Singapore data of OTHER companies only (no US information)
def sg_only_baseline(d: dict) -> dict:
    df = pairs_frame(d)
    df["y_sg"] = np.log(df.base_sg)
    lam = {"family": 1.0, "group": 1.0, "knot": 0.0}
    e = cv_errors(df, "y_sg", ("level", "family", "group"), lam, "company")
    return err_stats(e)


# ------------------------------------------------------------------------------------------------
# The estimate itself is production code (jobtracker.salary.estimate) reading the exported model; the two
# sections below run exactly that code, so the report describes what the dashboard shows.
from jobtracker.salary import estimate as EST  # noqa: E402

TIERS = dict(report.T_NAME)
OUTCOME = {"out-of-scope": report.OUT_OF_SCOPE, "no-level": report.NO_LEVEL, "out-of-range": report.OUT_OF_RANGE,
           "no-data": report.NO_DATA}


def _job(r, hide_pay=False) -> dict:
    """A row of salary.db's postings / salary_samples in the shape the estimator reads API items in."""
    g = lambda k: getattr(r, k, None)                      # noqa: E731
    val = lambda v: None if v is None or (isinstance(v, float) and math.isnan(v)) else v   # noqa: E731
    return {"source": r.company, "title": r.title, "min_years": val(g("min_years") if g("min_years") is not None else g("yoe")),
            "level": val(g("ai_level")), "employment_type": val(g("employment_type")),
            "countries": g("countries") or "SG", "salary_max": None if hide_pay else (1 if g("has_stated_pay") == 1 else None),
            "ai": None}


# ------------------------------------------------------------------------------------------------
# E. coverage of the open Singapore postings
def coverage(d: dict, model: dict) -> dict:
    p = d["postings"]
    p = p[p.countries.fillna("").str.split(",").apply(lambda cs: "SG" in cs)].copy()
    n_all = len(p)
    res = [EST.explain(_job(r), model) for r in p.itertuples()]
    p["tier"] = [e["tier"] if e else None for e, _why in res]
    p["why"] = [why for _e, why in res]
    p["std_used"] = [e["level"] if e else None for e, _why in res]
    interns = p.why == "intern-contract"
    stated = p.why == "stated"
    todo = p[~interns & ~stated].copy()
    todo["outcome"] = [TIERS[t] if isinstance(t, str) else OUTCOME[w] for t, w in zip(todo.tier, todo.why)]
    todo["grounded"] = todo.tier.notna()
    counts = todo.outcome.value_counts().to_dict()
    scope = todo[todo.why != "out-of-scope"]
    out = {"n_sg_open": int(n_all), "n_interns": int(interns.sum()), "stated": int(stated.sum()),
           "n_todo": int(len(todo)), "n_grounded": int(todo.grounded.sum()),
           "n_out_of_scope": int((todo.why == "out-of-scope").sum()), "n_in_scope": int(len(scope)),
           "outcome": {k: int(counts.get(k, 0)) for k in report.T_ORDER},
           "level_method": scope.level_method.value_counts().to_dict(),
           "no_level_share": float((scope.why == "no-level").mean()) if len(scope) else float("nan"),
           "no_level_top": scope[scope.why == "no-level"].company.value_counts().head(3).index.tolist(),
           "by_family": {f: {"n": int(len(g)), "grounded": int(g.grounded.sum())} for f, g in todo.groupby("family")},
           "by_company": {c: {"n": int(len(g)), "in_scope": int((g.why != "out-of-scope").sum()), "grounded": int(g.grounded.sum()),
                              "no_level": int((g.why == "no-level").sum()),
                              "outcome": g.outcome.value_counts().to_dict()} for c, g in todo.groupby("company")}}
    out["_frame"] = todo
    return out


# ------------------------------------------------------------------------------------------------
# F. end-to-end check on Singapore postings that state pay in SGD
def sg_check(d: dict, model: dict) -> dict:
    p = d["post"]
    p = p[p.country == "SG"]
    rows = []
    for r in p.itertuples():
        e, why = EST.explain(_job(r, hide_pay=True), model)
        row = {"company": r.company, "title": r.title, "family": r.family, "lo": r.base_min, "hi": r.base_max,
               "flags": r.flags, "tier": e["tier"] if e else None, "why": why,
               "pred": e["mid"] * 12 if e else None, "pred_lo": e["min"] * 12 if e else None, "pred_hi": e["max"] * 12 if e else None,
               "std_level": e["level"] if e else None, "method": e["level_how"] if e else None}
        if e:
            row["err"] = math.log(row["pred"] / (r.base_min * r.base_max) ** 0.5)
            row["inside"] = r.base_min <= row["pred"] <= r.base_max
            row["inside15"] = r.base_min * 0.85 <= row["pred"] <= r.base_max * 1.15
            row["overlap"] = row["pred_lo"] <= r.base_max and row["pred_hi"] >= r.base_min    # shown range meets the band
        rows.append(row)
    f = pd.DataFrame(rows)
    ok = f[f.pred.notna()]

    def summ(g):
        return {**err_stats(g.err.to_numpy()), "inside": float(g.inside.mean()) if len(g) else float("nan"),
                "inside15": float(g.inside15.mean()) if len(g) else float("nan"),
                "overlap": float(g.overlap.mean()) if len(g) else float("nan")}

    return {"n": int(len(f)), "n_estimated": int(len(ok)), "fx": float(model["fx_usd_sgd"]),
            "why_not": f[f.pred.isna()].why.value_counts().to_dict(),
            "by_company_n": f.company.value_counts().to_dict(),
            "all": summ(ok), "by_tier": {t: summ(g) for t, g in ok.groupby("tier")},
            "by_company": {c: summ(g) for c, g in ok.groupby("company")},
            "rows": f.to_dict("records")}


# ------------------------------------------------------------------------------------------------
# Years of experience <-> standard level (Levels.fyi raw points, Singapore)
def yoe_levels(d: dict) -> dict:
    r = d["raw"]
    r = r[r.std_level.notna() & r.yoe.notna()].copy()
    r["band"] = pd.cut(r.std_level, [0, 1.5, 2.5, 3.5, 4.5, 10], labels=["1", "2", "3", "4", "5+"])
    out = {"n": int(len(r)), "n_all": int(len(d["raw"])),
           "by_level": {str(b): {"n": int(len(g)), "yoe_median": float(g.yoe.median()), "yoe_min": float(g.yoe.min()), "yoe_max": float(g.yoe.max())}
                        for b, g in r.groupby("band", observed=True)}}
    if len(r) >= 8:
        b = np.polyfit(r.yoe.to_numpy(float), r.std_level.to_numpy(float), 1)
        out["fit"] = {"level_per_year": float(b[0]), "level_at_0": float(b[1]),
                      "corr": float(np.corrcoef(r.yoe, r.std_level)[0, 1])}
    return out


# ------------------------------------------------------------------------------------------------
def _clean(o):
    """JSON-safe copy without the private '_' entries."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items() if not str(k).startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if (isinstance(o, float) and math.isnan(o)) or np.isnan(o) else round(float(o), 5)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


def run(db: str, out_dir: str, report_path: str | None, boot: int = 600, v3: str | None = None) -> dict:
    import datetime
    d = load(db)
    res = {"us": us_validation(d), "ratio": ratio_model(d, "y_base", boot), "ratio_tc": ratio_model(d, "y_tc", max(boot // 3, 100)),
           "tc": base_to_tc(d), "sg_only": sg_only_baseline(d), "yoe": yoe_levels(d)}
    res["family"] = family_coefs(d, boot=min(boot, 400))
    from . import export_model
    model = export_model.build(d, res["ratio"], res["family"])
    res["_model"] = model
    res["coverage"] = coverage(d, model)
    res["sg"] = sg_check(d, model)
    if v3 and os.path.exists(os.path.join(v3, "preds", "v3-usval.jsonl")):
        from . import level_check
        res["level_check"] = level_check.run(db, v3)
        res["level_check"].pop("_frame").to_csv(os.path.join(out_dir, "level_check.csv"), index=False)

    # ---- extras for the report
    agg, lm = d["agg"], d["level_map"]
    us = agg[agg.metro == "us-all"][["company", "family", "company_level", "base"]]
    ba = agg[agg.metro == "bay-area"][["company", "family", "company_level", "base"]]
    mm = us.merge(ba, on=["company", "family", "company_level"], suffixes=("_us", "_ba"))
    build_stats = json.loads(d["meta"].get("build_stats", "{}"))
    skip = build_stats.get("skip detail", {})
    method_zh = {"known": "手工设定的公开对照", "code": "沿用本公司其他岗位的同一职级代号", "name": "职级名称", "spacing": "总包涨幅", "prior": "无数据，按相邻一级推"}
    res["meta"] = {
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"), "fx": float(d["meta"]["fx_usd_sgd"]),
        "jobs_snapshot": d["meta"].get("jobs_last_seen", ""), "levels_pulled": d["meta"].get("levels_pulled", ""),
        "beta_global": d["meta"]["beta_global"], "boot": boot,
        "ba_us": float(np.exp(np.log(mm.base_ba / mm.base_us).median())) if len(mm) else float("nan"),
        "sg_usd_skipped": int(sum(v for k, v in skip.items() if k.startswith("currency USD") and "SG" in k)),
        "level_map": {"rows": int(len(lm)), "companies": int(lm.company_slug.nunique()),
                      "methods": {method_zh.get(k, k): int(v) for k, v in lm.method.value_counts().items()},
                      "known": json.loads(d["meta"].get("known_ladders", "[]"))},
    }
    s = d["salary_samples"]
    res["stats"] = {f"{src} {c}": int(n) for (src, c), n in s.groupby(["source", "country"]).size().items()}
    res["names"] = dict(zip(d["companies"].company, d["companies"].name))
    m_group, m_comp = res["ratio"]["_models"]
    pairs = res["ratio"]["_frame"]
    rows = []
    for c, g in pairs.groupby("company"):
        row = pd.DataFrame([{"company": c, "company_group": g.company_group.iloc[0], "family": "software-engineer", "x": 0.0}])
        rows.append((c, int(len(g)), float(np.exp(m_comp.predict(row)[0]))))
    res["company_ratio"] = sorted(rows, key=lambda r: -r[2])
    ex = pairs[(pairs.company == "tiktok") & (pairs.family == "software-engineer") & (pairs.company_level == "2-2")]
    if len(ex):
        e = ex.iloc[0]
        res["example"] = {"company": "TikTok（字节）", "level": "2-2", "family": e.family, "us": float(e.base_us),
                          "ratio": float(np.exp(e.fit_company)), "pred": float(e.base_us * np.exp(e.fit_company)), "actual": float(e.base_sg)}

    # ---- files
    os.makedirs(out_dir, exist_ok=True)
    lm.to_csv(os.path.join(out_dir, "level_map.csv"), index=False)
    pairs.assign(ratio=np.exp(pairs.y_base), ratio_fit_group=np.exp(pairs.fit_group), ratio_fit_company=np.exp(pairs.fit_company)) \
        .to_csv(os.path.join(out_dir, "sg_us_pairs.csv"), index=False)
    res["us"]["_frame"].to_csv(os.path.join(out_dir, "us_validation.csv"), index=False)
    pd.DataFrame(res["sg"]["rows"]).to_csv(os.path.join(out_dir, "sg_check.csv"), index=False)
    res["coverage"]["_frame"].to_csv(os.path.join(out_dir, "coverage_sg.csv"), index=False)
    pm = res["family"]["postings"]
    coef = {
        "generated_at": res["meta"]["generated_at"], "fx_usd_sgd": res["meta"]["fx"],
        "note": "All coefficients are natural logs unless the name says otherwise; multiply exp() of the sum.",
        "level_scale": {str(k): v[0] for k, v in T.STD_LEVELS.items()},
        "years_to_level": {"up_to_5_years": "1.0 + 0.44 * years", "beyond": "3.2 + 0.13 * (years - 5), capped at 5.0"},
        "sg_us_ratio_base": {"x": "standard level - 3", "without_company": res["ratio"]["coef_group_model"],
                             "with_company": res["ratio"]["coef_company_model"], "ci95_without_company": res["ratio"]["boot_ci"],
                             "cv": res["ratio"]["cv"]},
        "sg_us_ratio_tc": {"without_company": res["ratio_tc"]["coef_group_model"], "with_company": res["ratio_tc"]["coef_company_model"],
                           "cv": res["ratio_tc"]["cv"]},
        "base_to_tc_multiplier": res["tc"],
        "family_vs_software_engineer": {"levels": res["family"]["levels"], "us_postings": pm["family"]},
        "us_posting_curve": {"intercept": pm["intercept"], "level_slope_below_senior": pm["level_slope_below"],
                             "level_extra_slope_above_senior": pm["level_extra_above"], "metro": pm["metro"], "company": pm["company"]},
        "evidence": {"us_validation": {k: res["us"][k] for k in ("core", "named", "variable_pay", "by_method")},
                     "sg_check": {k: res["sg"][k] for k in ("n", "n_estimated", "all", "by_tier")},
                     "sg_only_baseline": res["sg_only"]},
    }
    with open(os.path.join(out_dir, "salary_coefficients.json"), "w", encoding="utf-8") as f:
        json.dump(_clean(coef), f, ensure_ascii=False, indent=1)
    with open(os.path.join(out_dir, "diagnostics.json"), "w", encoding="utf-8") as f:
        json.dump(_clean(res), f, ensure_ascii=False, indent=1)
    if report_path:
        text = report.render(res)
        with open(report_path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--report")
    ap.add_argument("--boot", type=int, default=600)
    ap.add_argument("--v3", help="review-lab/sft/v3: adds the level check (rules vs AI levels against pay)")
    a = ap.parse_args()
    res = run(a.db, a.out, a.report, a.boot, a.v3)
    print(f"pairs {res['ratio']['n_pairs']}  us compared {res['us']['n_compared']}  sg check {res['sg']['n_estimated']}/{res['sg']['n']}"
          + (f"  report -> {a.report}" if a.report else ""))


if __name__ == "__main__":
    main()

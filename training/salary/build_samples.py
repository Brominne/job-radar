"""Build salary.db: the level map and one table of salary samples from every source.

    python -m training.salary.build_samples --jobs <jobs.db copy> --levels <levels.db copy> --out <dir>

Reads both inputs read-only. Tables written:
  companies        Job Radar source key <-> Levels.fyi slug, company group
  level_map        company level -> standard level (training.salary.levelmap)
  salary_samples   one row per observation: Levels aggregate cell / Levels raw point / posting with stated pay
  postings         every open posting in SG or US placed on (family, standard level) by the temporary title rules
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from collections import Counter, defaultdict

from . import levelmap
from . import taxonomy as T

SCHEMA = """
CREATE TABLE companies (
  company TEXT PRIMARY KEY,          -- Job Radar source key
  name TEXT, levels_slugs TEXT,      -- JSON list
  company_group TEXT
);
CREATE TABLE level_map (
  company TEXT NOT NULL, company_slug TEXT NOT NULL, family TEXT NOT NULL,
  level_name TEXT NOT NULL, level_order INTEGER, secondary_name TEXT,
  std_level REAL NOT NULL, track TEXT NOT NULL,
  method TEXT,                       -- known | code | name | spacing | prior
  anchor TEXT, pay_loc TEXT, beta REAL,
  PRIMARY KEY (company_slug, family, level_name)
);
CREATE TABLE salary_samples (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,              -- levels_aggregate | levels_raw | posting
  source_id TEXT NOT NULL,
  observed_at TEXT,
  sample_type TEXT NOT NULL,         -- aggregate (many people) | point (one person) | range (employer's band)
  company TEXT NOT NULL, company_group TEXT,
  country TEXT NOT NULL,             -- SG | US
  metro TEXT,                        -- singapore | us-all | bay-area | nyc | seattle | us-remote | us-other
  family TEXT NOT NULL, track TEXT NOT NULL, focus TEXT,
  company_level TEXT, std_level REAL, std_level_method TEXT,
  yoe REAL, yoe_kind TEXT,           -- required (posting) | actual (person)
  currency TEXT NOT NULL,            -- currency of base/stock/bonus/tc as published by the source
  base_min REAL, base_max REAL, base REAL,   -- per year. range: min/max and their geometric mean in base
  stock REAL, bonus REAL,
  tc REAL, tc_avg REAL, tc_p10 REAL, tc_p90 REAL,
  base_usd REAL, tc_usd REAL,        -- converted at taxonomy.FX_USD_SGD when the source is in SGD
  title TEXT, flags TEXT
);
CREATE INDEX ix_samples ON salary_samples (source, country, company, family);
CREATE TABLE postings (
  job_id INTEGER PRIMARY KEY, company TEXT, company_group TEXT, title TEXT,
  countries TEXT, metro TEXT, status TEXT,
  family TEXT, track TEXT, std_level REAL, level_method TEXT,
  min_years REAL, ai_level INTEGER, employment_type TEXT, has_stated_pay INTEGER
);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""

LOC = {"singapore": ("SG", "singapore"), "united-states": ("US", "us-all"), "san-francisco-bay-area": ("US", "bay-area")}
VARIABLE_PAY = {"sales", "solution-architect", "customer-success"}


def ro(path):
    c = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    c.row_factory = sqlite3.Row
    return c


def build(jobs_path: str, levels_path: str, out_dir: str) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "salary.db")
    if os.path.exists(out_path):
        os.remove(out_path)
    J, L, S = ro(jobs_path), ro(levels_path), sqlite3.connect(out_path)
    S.executescript(SCHEMA)
    stats = Counter()

    # ---- companies ------------------------------------------------------------------------
    sources = {r["key"]: r for r in J.execute("select id,key,name from sources")}
    slug_key, key_slugs = {}, defaultdict(list)
    for slug, _name, keys in L.execute("select company_slug,name,source_keys_json from levels_companies"):
        for k in json.loads(keys or "[]"):
            if k in sources:
                slug_key[slug] = k
                key_slugs[k].append(slug)
    for key, r in sources.items():
        S.execute("insert into companies values (?,?,?,?)",
                  (key, r["name"], json.dumps(key_slugs.get(key, [])), T.company_group(key)))

    # ---- level map ------------------------------------------------------------------------
    rows, info = levelmap.build(L)
    std = {}
    for r in rows:
        key = slug_key.get(r["company_slug"], r["company_slug"])
        std[(r["company_slug"], r["family"], r["level_name"])] = (r["std_level"], r["track"], r["method"])
        S.execute("insert into level_map values (?,?,?,?,?,?,?,?,?,?,?,?)",
                  (key, r["company_slug"], r["family"], r["level_name"], r["level_order"], r["secondary_name"],
                   r["std_level"], r["track"], r["method"], r["anchor"], r["pay_loc"], r["beta"]))

    def add(**kw):
        cols = ",".join(kw)
        S.execute(f"insert into salary_samples ({cols}) values ({','.join('?' * len(kw))})", tuple(kw.values()))

    # ---- Levels.fyi aggregate cells ---------------------------------------------------------
    for r in L.execute("select * from levels_salary_aggregates"):
        slug, fam, name = r["company_slug"], r["job_family_slug"], r["level_name"]
        if r["location_slug"] not in LOC or slug not in slug_key:
            stats["agg skipped: location/company"] += 1
            continue
        country, metro = LOC[r["location_slug"]]
        lv, track, method = std.get((slug, fam, name), (None, "ic", None))
        flags = []
        base = r["avg_base"] if r["avg_base"] and r["avg_base"] > 0 else None
        if base is None:
            flags.append("no-base")
        parts = (r["avg_base"] or 0) + (r["avg_stock"] or 0) + (r["avg_bonus"] or 0)
        if r["avg_tc"] and parts and abs(parts / r["avg_tc"] - 1) > 0.08:
            flags.append("parts!=tc")
        key = slug_key[slug]
        add(source="levels_aggregate", source_id=f"{slug}/{fam}/{r['location_slug']}/{name}", observed_at=r["updated_at"][:10],
            sample_type="aggregate", company=key, company_group=T.company_group(key), country=country, metro=metro,
            family=fam, track=track, company_level=name, std_level=lv, std_level_method=method, currency=r["currency"] or "USD",
            base=base, stock=r["avg_stock"], bonus=r["avg_bonus"], tc=r["median_tc"], tc_avg=r["avg_tc"],
            tc_p10=r["p10_tc"], tc_p90=r["p90_tc"], base_usd=base, tc_usd=r["median_tc"],
            title=r["secondary_level_name"] or None, flags=",".join(flags) or None)
        stats[f"levels_aggregate {country}"] += 1

    # ---- Levels.fyi raw points --------------------------------------------------------------
    for r in L.execute("select * from levels_raw_points"):
        slug, fam = r["company_slug"], r["job_family_slug"]
        if slug not in slug_key:
            continue
        country = "SG" if "singapore" in (r["location_slug"] or "") or ", SG" in (r["location_text"] or "") else "US"
        lv, track, method = std.get((slug, fam, r["level"]), (None, "ic", None))
        key = slug_key[slug]
        add(source="levels_raw", source_id=r["uuid"], observed_at=r["offer_date"] or None, sample_type="point",
            company=key, company_group=T.company_group(key), country=country,
            metro="singapore" if country == "SG" else "us-all", family=fam, track=track, focus=r["focus_tag"] or None,
            company_level=r["level"] or None, std_level=lv, std_level_method=method, yoe=r["yoe"], yoe_kind="actual",
            currency=r["currency"] or "USD", base=r["base_salary"], tc=r["total_compensation"],
            base_usd=r["base_salary"], tc_usd=r["total_compensation"], title=r["title"] or None,
            flags=",".join(x for x in (r["comp_perspective"], "orig:" + (r["original_currency"] or "?")) if x))
        stats[f"levels_raw {country}"] += 1

    # ---- postings ---------------------------------------------------------------------------
    locs = defaultdict(list)
    for jid, label, country in J.execute("select job_id,label,country from job_locations"):
        locs[jid].append((label or "", country or ""))
    key_by_id = {r["id"]: k for k, r in sources.items()}
    for r in J.execute("select id,source_id,title,level,min_years,salary_min,salary_max,salary_currency,salary_period,"
                       "salary_basis,employment_type,status,posted_at,last_seen from jobs"):
        key = key_by_id[r["source_id"]]
        group = T.company_group(key)
        countries = sorted({c for _l, c in locs[r["id"]] if c})
        labels = " ; ".join(l for l, _c in locs[r["id"]])
        fam = T.family_of(r["title"], group)
        lv, track, method = T.posting_level(r["title"], r["min_years"], r["level"], fam, group)
        has_pay = r["salary_min"] is not None or r["salary_max"] is not None
        metro = "singapore" if countries == ["SG"] else (T.us_metro(labels) if "US" in countries else None)
        if r["status"] == "open" and ("SG" in countries or "US" in countries):
            S.execute("insert into postings values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (r["id"], key, group, r["title"], ",".join(countries), metro, r["status"], fam, track, lv, method,
                       r["min_years"], r["level"], r["employment_type"], int(has_pay)))
        if not has_pay:
            continue
        # ---- a posting with stated pay -> one range sample, when it is a clean annual base in the country's currency
        cur, period = r["salary_currency"], r["salary_period"]
        why = None
        if (r["salary_basis"] or "stated") != "stated":
            why = "not stated by the employer"
        elif period not in ("year", "month"):
            why = f"period {period}"
        elif cur == "USD" and "US" in countries:
            country = "US"
        elif cur == "SGD" and "SG" in countries:
            country = "SG"
        else:
            why = f"currency {cur} does not match location {'/'.join(countries) or '?'}"
        if not why and (lv == 0.0 or (r["employment_type"] or "") in ("intern", "contract", "part_time", "temporary")):
            why = "intern / contract / part-time"
        if why:
            stats[f"posting skipped: {why.split(' ')[0]} …"] += 1
            stats.setdefault("skip detail", Counter())
            stats["skip detail"][why] += 1
            continue
        mult = 12 if period == "month" else 1
        lo = (r["salary_min"] if r["salary_min"] is not None else r["salary_max"]) * mult
        hi = (r["salary_max"] if r["salary_max"] is not None else r["salary_min"]) * mult
        floor = 20000 if cur == "USD" else 12000
        if lo < floor or hi > 3_000_000 or hi < lo:
            stats["posting skipped: implausible amount"] += 1
            continue
        flags = []
        if period == "month":
            flags.append("monthly*12")
        if hi == lo:
            flags.append("single-value")
        if hi / lo > 2.5:
            flags.append("wide-band")
        if fam in VARIABLE_PAY:
            flags.append("variable-pay")       # the band may be on-target earnings, not base
        if len(countries) > 1:
            flags.append("multi-country")
        mid = (lo * hi) ** 0.5
        fx = 1.0 if cur == "USD" else 1.0 / T.FX_USD_SGD
        add(source="posting", source_id=str(r["id"]), observed_at=(r["last_seen"] or r["posted_at"] or "")[:10] or None,
            sample_type="range", company=key, company_group=group, country=country,
            metro=("singapore" if country == "SG" else T.us_metro(labels)), family=fam, track=track,
            std_level=lv, std_level_method=method, yoe=r["min_years"], yoe_kind="required" if r["min_years"] is not None else None,
            currency=cur, base_min=lo, base_max=hi, base=mid, base_usd=mid * fx, title=r["title"],
            flags=",".join(flags) or None)
        stats[f"posting {country}"] += 1

    S.execute("insert into meta values ('fx_usd_sgd', ?)", (str(T.FX_USD_SGD),))
    S.execute("insert into meta values ('beta_global', ?)", (str(round(info["beta_global"], 4)),))
    S.execute("insert into meta values ('beta_spans', ?)", (str(len(info["beta_obs"])),))
    S.execute("insert into meta values ('jobs_db', ?)", (os.path.basename(jobs_path),))
    S.execute("insert into meta values ('jobs_last_seen', ?)", ((J.execute("select max(last_seen) from jobs").fetchone()[0] or "")[:10],))
    S.execute("insert into meta values ('levels_pulled', ?)",
              ((L.execute("select max(updated_at) from levels_salary_aggregates").fetchone()[0] or "")[:10],))
    S.execute("insert into meta values ('build_stats', ?)",
              (json.dumps({k: (dict(v) if isinstance(v, Counter) else v) for k, v in stats.items()}, ensure_ascii=False),))
    S.execute("insert into meta values ('known_ladders', ?)", (json.dumps(sorted(levelmap.KNOWN_CODES)),))
    S.commit()
    out = {"db": out_path, "stats": {k: (dict(v) if isinstance(v, Counter) else v) for k, v in stats.items()},
           "level_map_rows": len(rows), "beta_global": info["beta_global"]}
    S.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", required=True)
    ap.add_argument("--levels", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    res = build(a.jobs, a.levels, a.out)
    print(json.dumps(res, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()

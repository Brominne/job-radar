"""Singapore base-pay estimate for a posting that states no pay for Singapore.

Scope: the job families in taxonomy.ESTIMATE_FAMILIES (fixed-pay technical and product roles;
engineering people managers through their own ladder). Sales-type and non-technical roles get no
estimate on purpose. Method and measured accuracy: docs/salary-diagnostics.md.

Levels.fyi data on the server (data/levels.db, see levels_ref) is read at once: its ladders replace or add to the ones
in model.json, so data pulled later (levels_pull) prices postings without an offline rebuild.
The numbers live in model.json next to this file (built offline by training.salary.export_model):
  ladders   "company|family|sg" / "company|family|us" -> [[standard level, ln(base USD per year)], ...]
  ratio     Singapore / US base ratio: intercept + level curve + family + company group (+ company)
  posting   US pay curve fitted on the ranges employers post (companies without Levels.fyi data)
  family    pay of a family relative to software engineering at the same level
An estimate comes from the best source that applies ("tier"):
  1   the company's own Singapore ladder for the family
  2a  its US ladder x the company's own Singapore/US ratio      2b  ... x the ratio of similar companies
  3   its US posted-pay curve x ratio
  4   its software-engineering ladder x the family coefficient
  5   a pay table for the company distilled from web research (web.json next to this file, built by
      training.distill_salary: public postings, MyCareersFuture, self-reported pay) - only where 1-4 have nothing
Where the posting sits (family, track, level) comes from the AI review when it has said, else from
the title rules in taxonomy. Standard library only.
"""
from __future__ import annotations

import json
import math
import re
import threading
from pathlib import Path

from .. import config
from ..sources.common import pay_country
from . import levels_ref
from . import taxonomy as T

MODEL_PATH = Path(__file__).with_name("model.json")
WEB_PATH = Path(__file__).with_name("web.json")
WEB_ERROR = 0.20                  # distilled tables against real Singapore ladders: 11 % mean error, 76 % within 20 %
SLACK = 0.6                       # how far outside a ladder's levels a posting may sit (in levels)
NO_ESTIMATE_EMPLOYMENT = {"intern", "contract", "part_time", "temporary"}
AI_LEVEL = {"intern": 0, "early": 1, "mid": 2, "advanced": 3, "director": 4}
TIER_ZH = {
    "1": "Levels.fyi 上这家公司新加坡同类岗位的 Base",
    "2a": "这家公司美国同岗位同职级的 Base × 它自己的新加坡/美国比例 {ratio}",
    "2b": "这家公司美国同岗位同职级的 Base × 同类公司的新加坡/美国比例 {ratio}",
    "3": "这家公司美国招聘贴写明的薪资 × 新加坡/美国比例 {ratio}",
    "4": "这家公司软件工程岗位的数据 × 岗位系数 {coef}",
    "5": "AI 联网检索公开薪资数据（招聘网站上的薪资区间、MyCareersFuture、薪资爆料等）整理出的这家公司新加坡薪资表（{web}）",
}
HOW_ZH = {"title": "来自标题", "title+years": "标题和年限折中", "years": "按要求年限推算", "ai": "AI 审核按年限和职责判断",
          "ai-scope": "标题和年限都没写，AI 审核按职责范围判断", "ai-level": "按粗分级推算"}
LEVEL_ZH = {1: "入门", 2: "中级", 3: "高级", 4: "Staff / 经理", 5: "Senior Staff / 高级经理", 6: "Principal / 总监",
            7: "Distinguished / 高级总监"}
POSTED_CURVE_LEVELS = (1.0, 6.0)   # the posted-pay curve is a straight line in the level: no use outside what it was fitted on
MAX_LEVEL = 7.0                   # vice presidents and above are not estimated
# Paid on another scale than the engineers whose ladders the estimate reads
NOT_ENGINEER = re.compile(r"\b(technician|operator|assembler|apprentice)s?\b", re.I)
# A contract the source lists as full time: "... (Contract)", "(2 Years Contract, Renewable)". Not "Smart Contract Engineer".
CONTRACT_TITLE = re.compile(r"\([^)]*\bcontract\b[^)]*\)|[-–—,]\s*contract\s*$|\bfixed[- ]term\b|\b\d+[- ](?:months?|years?) contract\b", re.I)
# Sources priced on another source's data: same company, same levels and pay (Levels.fyi files TikTok under ByteDance)
PAY_AS = {"bytedance": "tiktok"}
REASONS = ("no-model", "stated", "not-sg", "intern-contract", "out-of-scope", "no-level", "out-of-range", "no-data")

_lock = threading.Lock()
_cache: dict = {"path": None, "mtime": None, "model": None}


def with_web(m: dict, web: dict | None) -> dict:
    """The model with the distilled web tables added as ladders "company|family|web" (tier 5)."""
    if web and isinstance(web.get("ladders"), dict):
        m["ladders"].update({f"{k}|web": v for k, v in web["ladders"].items()})
        m["web_version"] = web.get("version") or ""
    m.setdefault("error", {}).setdefault("5", WEB_ERROR)
    return m


def with_levels(m: dict, lv: dict | None) -> dict:
    """The model with the ladders built from levels.db: the same key is replaced (the data on the server is the latest),
    a new one added. m["levels_db"]: how many ladders came from there and how many of them model.json lacked."""
    if lv:
        new = [k for k in lv if k not in m["ladders"]]
        m["ladders"].update(lv)
        m["levels_db"] = {"ladders": len(lv), "new": len(new)}
    return m


def _mtime(f: Path):
    try:
        return f.stat().st_mtime
    except OSError:
        return None


def model(path: str | Path | None = None) -> dict | None:
    """The model file, plus web.json next to it and the Levels.fyi data (data/levels.db; next to the model file when a
    path is given), reloaded when any of them changes. None when the model is missing or unreadable (then nothing is
    estimated); a missing or broken web.json / levels.db only leaves its part out."""
    p = Path(path) if path else MODEL_PATH
    w = p.with_name(WEB_PATH.name)
    ldb = p.with_name("levels.db") if path else config.DATA_DIR / "levels.db"
    mt = (_mtime(p), _mtime(w), _mtime(ldb), _mtime(ldb.with_name(ldb.name + "-wal")))
    if mt[0] is None:
        return None
    with _lock:
        if _cache["path"] != str(p) or _cache["mtime"] != mt:
            try:
                m = json.loads(p.read_text(encoding="utf-8"))
                try:
                    web = json.loads(w.read_text(encoding="utf-8")) if mt[1] is not None else None
                except (OSError, ValueError):
                    web = None                                # a broken web table must not take the model down
                try:
                    lv = levels_ref.ladders(ldb) if mt[2] is not None else None
                except Exception:  # noqa: BLE001 - nor a levels.db the top-up is half-way through
                    lv = None
                _cache.update(path=str(p), mtime=mt, model=with_levels(with_web(m, web), lv))
            except (OSError, ValueError):
                _cache.update(path=str(p), mtime=mt, model=None)
        return _cache["model"]


def signature():
    """Changes whenever the data the estimate rests on changes (model.json, web.json, levels.db): the list index
    rebuilds on it, so counts and the salary filter follow new data at once."""
    model()
    return _cache["mtime"]


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def place(job: dict) -> dict:
    """Family, track and standard level of a posting: the AI review's fields first, title rules otherwise."""
    ai = job.get("ai") or {}
    title = job.get("title") or ""
    group = T.company_group(job.get("source") or "")
    years = _num(job.get("min_years"))
    if years is None:
        years = _num(ai.get("min_years"))
    coarse = _num(job.get("level"))
    if coarse is None:
        coarse = AI_LEVEL.get(ai.get("level"))
    rule_family = T.family_of(title, group)
    rule_level, rule_track, how = T.posting_level(title, years, coarse, rule_family, group)
    family, family_how = (ai["job_family"], "ai") if ai.get("job_family") in T.AI_FAMILIES else (rule_family, "title")
    track = {"management": "mgmt", "ic": "ic"}.get(ai.get("track"))
    if family == "software-engineering-manager":            # the title rules' own name for it
        family, track = "software-engineer", track or "mgmt"
    track = track or rule_track
    # Level. A level word in the title is as good as anything (checked against US postings that state pay:
    # rules and AI agree on 96 % of those, and are equally right where they differ), so it stays with the
    # rules. Without one, the AI review's std_level is used when there is one: with stated years it replaces the
    # years formula; with neither a title word nor years it rests on the posting's scope alone, which ran half a
    # level to a level low on such US postings - so that estimate spans the level and the one above.
    std = ai.get("std_level")
    std = float(std) if isinstance(std, int) and not isinstance(std, bool) and 0 <= std <= 9 else None
    level = lo = hi = rule_level
    if how in ("title", "title+years"):
        m = T._SLASH.search(T._norm(title))                  # "Senior/Staff Engineer": the posting covers two levels
        if m and level is not None and level >= 1 and rule_track != "mgmt":   # (a manager's title is read on its own ladder)
            a, b = sorted(T._SLASH_LV[x.lower().rstrip(".")] for x in m.groups())
            if b > a:
                lo, hi, level = a, b, (a + b) / 2
    elif std is not None:
        if how == "years":
            level = lo = hi = std
            how = "ai"
        else:
            how = "ai-scope"
            level, lo, hi = (std + 0.5, std, std + 1) if std >= 1 else (std, std, std)
    return {"family": family, "family_how": family_how, "track": track, "level": level, "level_lo": lo, "level_hi": hi,
            "level_how": how}


def _at(curve: list, s: float) -> float | None:
    """ln(pay) at standard level s on a ladder [[level, ln pay], ...]; None when s is too far outside it."""
    if s < curve[0][0] - SLACK or s > curve[-1][0] + SLACK:
        return None
    s = min(max(s, curve[0][0]), curve[-1][0])
    for (x0, y0), (x1, y1) in zip(curve, curve[1:]):
        if s <= x1:
            return y0 if x1 == x0 else y0 + (y1 - y0) * (s - x0) / (x1 - x0)
    return curve[-1][1]


def _curve(c: dict, x: float) -> float:
    return c["intercept"] + c["slope_below_senior"] * x + c["extra_slope_above_senior"] * max(x, 0.0)


def ratio(m: dict, company: str, family: str, s: float) -> float:
    """ln(Singapore base / US base) for this company, family and level."""
    r = m["ratio"]
    c = r["with_company"] if company in r["with_company"]["company"] else r["without_company"]
    group = m.get("groups", {}).get(company) or T.company_group(company)
    return (_curve(c, s - 3.0) + c["family"].get(family, 0.0) + c["group"].get(group, 0.0)
            + c["company"].get(company, 0.0))


def _price(m: dict, company: str, family: str, s: float, allow_family_coef: bool = True):
    """-> (ln USD per year in Singapore, tier, detail) or None."""
    lad = m["ladders"]
    c = lad.get(f"{company}|{family}|sg")
    if c:
        v = _at(c, s)
        if v is not None:
            return v, "1", {}
    c = lad.get(f"{company}|{family}|us")
    if c:
        v = _at(c, s)
        if v is not None:
            r = ratio(m, company, family, s)
            own = company in m["ratio"]["with_company"]["company"]
            return v + r, "2a" if own else "2b", {"ratio": math.exp(r)}
    post = m["posting"]
    if (company in post["company"] and (family == "software-engineer" or family in post["family"])
            and POSTED_CURVE_LEVELS[0] <= s <= POSTED_CURVE_LEVELS[1]):
        v = _curve(post, s - 3.0) + post["company"][company] + post["family"].get(family, 0.0)
        r = ratio(m, company, family, s)
        return v + r, "3", {"ratio": math.exp(r)}
    if allow_family_coef and family != "software-engineer" and family in m["family"]:
        base = _price(m, company, "software-engineer", s, allow_family_coef=False)
        if base and base[1] in ("1", "2a", "2b"):
            return base[0] + m["family"][family], "4", {"coef": math.exp(m["family"][family])}
    c = lad.get(f"{company}|{family}|web")
    if c:
        v = _at(c, s)
        if v is not None:
            return v, "5", {}
    return None


def _has_company(m: dict, company: str) -> bool:
    return company in m["posting"]["company"] or any(k.startswith(company + "|") for k in m["ladders"])


def _round(v: float) -> int:
    return int(round(v / 100.0) * 100)


def stated_elsewhere(job: dict):
    """The country whose pay the posting states when that is not Singapore's (a USD range on a "Singapore; New York"
    opening) -> its ISO code, else None. Such a posting still gets a Singapore estimate."""
    if not job.get("salary_max"):
        return None
    return pay_country(job.get("countries") or [], job.get("salary_currency"))


def explain(job: dict, m: dict | None = None) -> tuple[dict | None, str]:
    """-> (estimate, "") or (None, reason) with reason in REASONS."""
    m = m if m is not None else model()
    if not m:
        return None, "no-model"
    if job.get("salary_max") and not stated_elsewhere(job):
        return None, "stated"
    countries = job.get("countries") or []
    if isinstance(countries, str):
        countries = [c for c in countries.split(",") if c]
    if "SG" not in countries:
        return None, "not-sg"
    ai = job.get("ai") or {}
    p = place(job)
    emp = job.get("employment_type") or ai.get("employment_type")
    if emp in NO_ESTIMATE_EMPLOYMENT or p["level"] == 0 or CONTRACT_TITLE.search(job.get("title") or ""):
        return None, "intern-contract"
    if p["family"] not in T.ESTIMATE_FAMILIES or NOT_ENGINEER.search(job.get("title") or ""):
        return None, "out-of-scope"
    if p["level"] is None:
        return None, "no-level"
    if p["level"] > MAX_LEVEL:
        return None, "out-of-range"
    company = job.get("source") or ""
    company = PAY_AS.get(company, company)
    fam = T.pay_family(p["family"], p["track"])
    got = _price(m, company, fam, p["level"])
    if got is None and fam == "software-engineering-manager":      # no manager ladder: price as the senior IC level it equals
        got = _price(m, company, "software-engineer", p["level"])
    if got is None:
        return None, "out-of-range" if _has_company(m, company) else "no-data"
    log_usd, tier, detail = got
    err = m["error"][tier] + m["level_error"].get(p["level_how"], 0.05)
    to_month = m["fx_usd_sgd"] / 12.0
    mid = math.exp(log_usd) * to_month
    lo_v = hi_v = mid
    if p["level_hi"] > p["level_lo"]:                               # a two-level posting: from the lower level to the upper
        a = _price(m, company, fam, p["level_lo"])
        b = _price(m, company, fam, p["level_hi"])
        if a and b and len({t == "5" for t in (a[1], b[1], tier)}) == 1:      # never half data, half web table
            lo_v, hi_v = math.exp(a[0]) * to_month, math.exp(b[0]) * to_month
    lv = p["level"]
    name = LEVEL_ZH.get(int(round(lv)), "")
    lv_txt = (f"{p['level_lo']:g}–{p['level_hi']:g}" if p["level_hi"] > p["level_lo"] else f"{lv:g}") + (f"（{name}）" if name else "")
    basis = TIER_ZH[tier].format(ratio=f"{detail.get('ratio', 0):.2f}", coef=f"{detail.get('coef', 0):.2f}",
                                 web=m.get("web_version") or "")
    why = (f"估算依据：{basis}；标准职级 {lv_txt}，{HOW_ZH.get(p['level_how'], p['level_how'])}；年 Base ÷ 12。"
           f"{'仅供参考，' if tier in ('3', '4', '5') else ''}这类估算的典型误差约 ±{round(100 * err)}%。")
    return {"min": _round(lo_v / (1 + err)), "max": _round(hi_v * (1 + err)), "mid": _round(mid), "cur": "SGD",
            "per": "month", "tier": tier, "family": fam, "level": lv, "level_how": p["level_how"],
            "family_how": p["family_how"], "err": round(err, 3), "why": why}, ""


def estimate(job: dict, m: dict | None = None) -> dict | None:
    return explain(job, m)[0]


def attach(items: list, m: dict | None = None) -> None:
    """Set item["est"] (the estimate or None) and item["pay_elsewhere"] (see stated_elsewhere) on API items; needs
    item["ai"] to be attached already."""
    m = m if m is not None else model()
    for i in items:
        i["est"] = explain(i, m)[0] if m else None
        i["pay_elsewhere"] = stated_elsewhere(i)

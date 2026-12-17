"""Job alerts: saved dashboard filters, matched against newly found postings, sent as a daily e-mail digest.

    python3 -m jobtracker.alerts send            # every alert that is due now (systemd timer, every 15 min)
    python3 -m jobtracker.alerts send --dry-run  # print what is due and would be sent; send and record nothing
    python3 -m jobtracker.alerts test            # send a test e-mail now (checks the SMTP settings)
    python3 -m jobtracker.alerts setup-email     # interactive: SMTP server, account, app password, recipient
    python3 -m jobtracker.alerts preview <id>    # matches of one alert over the last 7 days

An alert is a filter saved from the dashboard (the same query string the page keeps in its URL,
e.g. "source=okx,binance&level=2,3&q=backend"). Matching mirrors web/app.js (prep / compute /
Search) so an alert finds what the page shows for the same filters; the alerts page shows both
counts side by side so a difference would be visible.

Each alert has its own schedule (schedule column, Singapore time):
    daily@08:30            every day at 08:30 (several times: daily@08:30,18:00)
    every@6h               every 6 hours (00:00, 06:00, 12:00, 18:00)
    weekly@1@09:00         every Monday at 09:00 (1 = Monday ... 7 = Sunday)
What a push contains: the postings that entered the database since that alert's previous push and
pass its filters. A posting still waiting for its AI review (salary / level filters need it) moves
to the next push, but waits at most 24 h. Each posting is sent at most once per alert. Alerts that
are due at the same time share one e-mail. Only the primary sends.
"""
from __future__ import annotations

import html
import json
import re
import smtplib
import ssl
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from urllib.parse import quote

from . import config, db
from .salary.taxonomy import AI_FAMILIES
from .sources.common import pay_country

SMTP_FILE = config.DATA_DIR / "smtp.json"          # written by setup-email, mode 600, never in git
PUBLIC_URL = "https://lighthouse-sg.<tailnet>.ts.net/"
REVIEW_WAIT_H = 24
MAX_PER_ALERT = 40
DAY = 86400

# ------------------------------------------------------------------ filters (web/app.js decodeFilters)
DEF = {"q": "", "status": "open", "posted_days": "", "found_days": "", "tag_mode": "any", "sort": "", "group": ""}
ARR = ["source", "org", "country", "workplace", "level", "years", "employment", "family", "tag", "salary", "degree", "review", "stage"]
DEF_COUNTRY = ["SG"]     # no country in the filter = Singapore; "country=*" = every country (web/app.js DEF_COUNTRY)
YEARS = ["0-1", "2-3", "4-5", "6-8", "9+", "na"]
SALARY_KEYS = ["stated", "est", "none", "m5", "m8", "m12", "m20", "m20p"]
EMPLOYMENT = {"full_time", "intern", "contract", "temporary", "part_time", "none"}
WORKPLACE = {"onsite", "hybrid", "remote", "none"}
REVIEW = {"verified", "invalid", "none"}
FAMILY = set(AI_FAMILIES) | {"none"}                  # the AI review's job_family; "none" = not classified yet
STAGE_KEYS = ["none", "starred", "applying", "applied", "interview", "offer", "closed", "hidden"]
MARKED = ["starred", "applying", "applied", "interview", "offer", "closed"]
AI_LEVEL = {"intern": 0, "early": 1, "mid": 2, "advanced": 3, "director": 4}
AI_DEGREE = {"none": 0, "associate": 1, "bachelor": 2, "master": 3, "phd": 4}


def _dec(s):
    from urllib.parse import unquote
    try:
        return unquote(s.replace("+", " "))
    except Exception:  # noqa: BLE001
        return s


def decode_filters(query: str) -> dict:
    f = dict(DEF)
    for k in ARR:
        f[k] = []
    f["country"] = list(DEF_COUNTRY)
    for kv in str(query or "").lstrip("#").split("&"):
        if not kv:
            continue
        i = kv.find("=")
        k = _dec(kv if i < 0 else kv[:i])
        raw = "" if i < 0 else kv[i + 1:]
        if k in ARR:
            vals = []
            for v in raw.split(","):
                v = _dec(v)
                if v != "" and v not in vals:
                    vals.append(v)
            f[k] = [] if k == "country" and "*" in vals else vals
        elif k in DEF:
            f[k] = _dec(raw)
        elif k == "years_max" and raw.isdigit():
            f["years"] = [b for b in YEARS if b == "na" or int(re.match(r"\d+", b).group()) <= int(raw)]
        elif k == "remote" and raw == "1":
            f["workplace"] = ["remote"]
    if f["status"] not in ("open", "closed", "all"):
        f["status"] = "open"
    for k in ("posted_days", "found_days"):
        if not re.fullmatch(r"\d+(\.\d+)?", f[k] or ""):
            f[k] = ""
    f["tag_mode"] = "all" if f["tag_mode"] == "all" else "any"
    if "all" in f["stage"]:
        f["stage"] = list(STAGE_KEYS)
    elif "marked" in f["stage"]:
        f["stage"] = list(MARKED)
    f["stage"] = [s for s in f["stage"] if s in STAGE_KEYS]
    f["salary"] = [("stated" if s in ("1", "has") else s) for s in f["salary"]]
    f["salary"] = [s for n, s in enumerate(f["salary"]) if s in SALARY_KEYS and s not in f["salary"][:n]]
    f["employment"] = [v for v in f["employment"] if v in EMPLOYMENT]
    f["workplace"] = [v for v in f["workplace"] if v in WORKPLACE]
    f["review"] = [v for v in f["review"] if v in REVIEW]
    f["family"] = [v for v in f["family"] if v in FAMILY]
    return f


def encode_filters(f: dict) -> str:
    out = []
    for k, d in DEF.items():
        if f.get(k) not in (d, "", None):
            out.append(f"{k}={quote(str(f[k]), safe='')}")
    for k in ARR:
        if k == "country" and sorted(f.get(k) or []) == sorted(DEF_COUNTRY):
            continue
        if k == "country" and not f.get(k):
            out.append("country=*")
        elif f.get(k):
            out.append(k + "=" + ",".join(quote(v, safe="") for v in f[k]))
    return "&".join(out)


# ------------------------------------------------------------------ per-posting view (web/app.js prep)
def _ts(iso):
    if not iso:
        return None
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def short_co(name):
    return re.split(r"[（(/]", str(name or ""))[0].strip()


def years_bucket(y):
    if y is None:
        return "na"
    return "0-1" if y <= 1 else "2-3" if y <= 3 else "4-5" if y <= 5 else "6-8" if y <= 8 else "9+"


COUNTRY_ZH = {"US": "美国", "GB": "英国", "CA": "加拿大", "AU": "澳大利亚", "HK": "香港", "FR": "法国", "DE": "德国",
              "IE": "爱尔兰", "NL": "荷兰", "JP": "日本", "IN": "印度", "CN": "中国", "MY": "马来西亚", "CH": "瑞士"}


def eff_salary(j):
    """The pay to show for a posting (mirrors web/app.js effSalary): what it states for Singapore, else the model's
    estimate, else what it states for another of its locations ("where": that country)."""
    stated = None
    if j.get("salary_max"):
        stated = {"min": j.get("salary_min"), "max": j["salary_max"], "cur": j.get("salary_currency"),
                  "per": j.get("salary_period"), "basis": "stated", "ai": False}
        where = pay_country(j.get("countries") or [], j.get("salary_currency"))
        if not where:
            return stated
        stated["where"] = where
    s = (j.get("ai") or {}).get("salary")
    if not stated and isinstance(s, dict) and s.get("max") and s.get("basis") == "stated":     # pay the review read in the jd
        return {"min": s.get("min"), "max": s["max"], "cur": s.get("currency"), "per": s.get("period"),
                "basis": "stated", "ai": True, "conf": s.get("confidence")}
    e = j.get("est")                       # the salary model (jobtracker.salary); the review's own guesses are not shown
    if isinstance(e, dict) and e.get("max"):
        return {"min": e.get("min"), "max": e["max"], "cur": e.get("cur"), "per": e.get("per"), "basis": "est",
                "ai": False, "tier": e.get("tier"), "why": e.get("why")}
    return stated


def monthly(s):
    per, mx = s.get("per"), s["max"]
    if per == "year" or (not per and mx >= 30000):
        return mx / 12
    return mx * 173 if per == "hour" else mx


def salary_bucket(m):
    return "m5" if m < 5000 else "m8" if m < 8000 else "m12" if m < 12000 else "m20" if m < 20000 else "m20p"


def prep(j):
    j["tags"] = [t for t in (j.get("tags") or "").split("|") if t] if isinstance(j.get("tags"), str) else (j.get("tags") or [])
    j["countries"] = [c for c in (j.get("countries") or "").split(",") if c] if isinstance(j.get("countries"), str) \
        else (j.get("countries") or [])
    ai = j.get("ai") or {}

    def aiv(k):
        v = ai.get(k)
        return None if v in (None, "unknown", "") else v

    def fill(base, alt):
        return base if base not in (None, "") else alt

    j["_co"] = short_co(j.get("company") or j.get("source"))
    org_ai = aiv("org").strip() if isinstance(aiv("org"), str) else None
    j["_org"] = fill((j.get("org") or "").strip() or None, org_ai) or ""
    ai_locs = "; ".join(aiv("locations")) if isinstance(aiv("locations"), list) else None
    parts = [p.strip() for p in re.split(r";\s*", fill(j.get("locations_text") or None, ai_locs) or "") if p.strip()]
    j["_locs"] = [re.sub(r"^[A-Z]{2}\s+-\s+", "", p) for p in parts]
    num = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
    level = fill(j.get("level"), AI_LEVEL.get(aiv("level")))
    years = fill(j.get("min_years"), num(aiv("min_years")))
    degree = fill(j.get("degree"), AI_DEGREE.get(aiv("degree")))
    known = lambda allowed, v: v if isinstance(v, str) and v != "none" and v in allowed else None  # noqa: E731
    j["_emp"] = fill(known(EMPLOYMENT, j.get("employment_type")), known(EMPLOYMENT, aiv("employment_type")))
    j["_wp"] = fill(known(WORKPLACE, j.get("workplace_type")) or ("remote" if j.get("remote") else None),
                    known(WORKPLACE, aiv("workplace_type")))
    j["_lv"] = "none" if level is None else str(level)
    j["_yr"] = years_bucket(years)
    j["_dg"] = "none" if degree is None else str(degree)
    j["_salary"] = eff_salary(j)
    j["_salM"] = monthly(j["_salary"]) if j["_salary"] else 0
    j["_sal"] = [j["_salary"]["basis"], salary_bucket(j["_salM"])] if j["_salary"] else ["none"]
    j["_rv"] = j.get("review_status") if j.get("review_status") in ("verified", "invalid") else "none"
    j["_fam"] = aiv("job_family") if aiv("job_family") in AI_FAMILIES else "none"
    j["_aitags"] = [t for t in (aiv("tags") or []) if isinstance(t, str) and t not in j["tags"]] \
        if isinstance(aiv("tags"), list) else []
    j["_pt"], j["_ft"] = _ts(j.get("posted_at")), _ts(j.get("first_seen"))
    j["_st"] = j.get("stage") or "none"
    return j


# ------------------------------------------------------------------ search (web/app.js Search)
TOK = re.compile(r"[^\W_]+(?:[&'.][^\W_]+)*[+#]*", re.UNICODE)
STOP = {"and", "of", "the", "for", "to", "in", "at", "a", "an"}
ALIAS = {
    "swe": ["software engineer"], "sde": ["software development engineer", "software engineer"], "mle": ["machine learning engineer"],
    "pm": ["product manager", "program manager", "project manager"], "tpm": ["technical program manager"], "pmm": ["product marketing manager"],
    "ds": ["data scientist", "data science"], "da": ["data analyst"], "de": ["data engineer"], "ae": ["account executive"], "am": ["account manager"],
    "csm": ["customer success manager"], "tam": ["technical account manager"], "sa": ["solutions architect"], "se": ["solutions engineer", "software engineer"],
    "fe": ["frontend", "front end"], "be": ["backend", "back end"], "ml": ["machine learning"], "sr": ["senior"], "jr": ["junior"], "mgr": ["manager"],
    "bd": ["business development"], "hr": ["people", "human resources"], "gtm": ["go to market"], "fullstack": ["full stack"], "frontend": ["front end"], "backend": ["back end"],
    "实习": ["intern"], "实习生": ["intern"], "应届": ["graduate"], "校招": ["graduate", "campus"], "工程师": ["engineer"], "软件": ["software"], "开发": ["developer", "engineer"],
    "前端": ["frontend", "front end"], "后端": ["backend", "back end"], "全栈": ["fullstack", "full stack"], "算法": ["algorithm", "algo"], "数据": ["data"],
    "分析": ["analyst", "analytics"], "分析师": ["analyst"], "科学家": ["scientist"], "产品": ["product"], "产品经理": ["product manager"], "经理": ["manager"],
    "设计": ["design"], "设计师": ["designer"], "运营": ["operations"], "销售": ["sales"], "市场": ["marketing"], "营销": ["marketing"], "财务": ["finance"],
    "法务": ["legal"], "人力": ["people", "hr"], "研究": ["research"], "研究员": ["researcher", "research scientist"], "安全": ["security"], "测试": ["test", "qa"],
    "机器学习": ["machine learning", "ml"], "人工智能": ["ai"], "大模型": ["llm"], "推荐": ["recommendation"], "搜索": ["search"], "广告": ["ads"], "支付": ["payment"],
    "风控": ["risk"], "合规": ["compliance"], "客服": ["customer"], "客户": ["customer"], "解决方案": ["solution"], "架构师": ["architect"], "总监": ["director"],
    "负责人": ["lead", "head"], "高级": ["senior"], "资深": ["senior", "staff"], "初级": ["junior", "associate"], "新加坡": ["singapore"], "远程": ["remote"],
    "游戏": ["game"], "电商": ["commerce"], "云": ["cloud"], "谷歌": ["google"], "亚马逊": ["amazon"], "腾讯": ["tencent"], "英伟达": ["nvidia"], "字节": ["tiktok"],
    "抖音": ["tiktok"], "虾皮": ["shopee"], "冬海": ["sea"],
}
CJK = re.compile(r"[㐀-鿿]")
CJK_KEYS = sorted((k for k in ALIAS if CJK.search(k)), key=len, reverse=True)


def norm_tok(s):
    s = unicodedata.normalize("NFKC", s).lower()
    return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))


def toks(text):
    return [norm_tok(m.group()) for m in TOK.finditer(str(text or "").replace("’", "'").replace("‘", "'"))]


def seg_cjk(t):
    out, rest, lit = [], t, ""
    while rest:
        k = next((x for x in CJK_KEYS if rest.startswith(x)), None)
        if k:
            if lit:
                out.append(lit)
                lit = ""
            out.append(k)
            rest = rest[len(k):]
        else:
            lit += rest[0]
            rest = rest[1:]
    if lit:
        out.append(lit)
    return out


def parse_query(q):
    raw = toks(re.sub(r"([㐀-鿿]+)", r" \1 ", str(q or "")))
    terms = []
    for t in raw:
        for x in (seg_cjk(t) if CJK.search(t) else [t]):
            if x not in terms:
                terms.append(x)
    return terms[:8]


def osa(a, b, mx):
    n, m = len(a), len(b)
    if abs(n - m) > mx:
        return mx + 1
    p2, p1 = [0] * (m + 1), list(range(m + 1))
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        best = i
        for j in range(1, m + 1):
            v = min(p1[j] + 1, cur[j - 1] + 1, p1[j - 1] + (0 if a[i - 1] == b[j - 1] else 1))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, p2[j - 2] + 1)
            cur[j] = v
            best = min(best, v)
        if best > mx:
            return mx + 1
        p2, p1 = p1, cur
    return p1[m]


class Searcher:
    """The page's in-browser search over title / tags / org / company / location, ported 1:1."""

    def __init__(self, jobs):
        self.jobs = jobs
        self.vocab, self.words = {}, []
        for j in jobs:
            tt = toks(j.get("title"))
            fields = [tt, toks(" ".join(j["tags"] + j["_aitags"])), toks(j["_org"]),
                      toks(j["_co"] + " " + str(j.get("source") or "")), toks(" ".join(j["_locs"]))]
            j["_wordset"] = {self._wid(w) for f in fields for w in f}
            j["_titleids"] = [self.vocab[w] for w in tt]
            j["_init"] = "".join(w[0] for w in tt if re.match(r"[a-z]", w) and w not in STOP)
            j["_compact"] = "".join(tt)
        self.cache = {}

    def _wid(self, w):
        i = self.vocab.get(w)
        if i is None:
            i = self.vocab[w] = len(self.words)
            self.words.append(w)
        return i

    def direct(self, sub):
        """word id -> kind: x exact, p prefix, s substring."""
        if sub in self.cache:
            return self.cache[sub]
        n, r = len(sub), {}
        exact_only = n == 1 or (n == 2 and sub in self.vocab)
        for i, w in enumerate(self.words):
            if w == sub:
                r[i] = "x"
            elif exact_only:
                continue
            elif w.startswith(sub):
                r[i] = "p"
            elif n >= 4 and w.find(sub) > 0:
                r[i] = "s"
        self.cache[sub] = r
        return r

    def fuzzy(self, sub):
        n, k, r = len(sub), (2 if len(sub) >= 8 else 1), {}
        for i, w in enumerate(self.words):
            if n < 6 and w[0] != sub[0] and not (len(w) > 1 and w[0] == sub[1] and w[1] == sub[0]):
                continue
            if abs(len(w) - n) <= k and osa(sub, w, k) <= k:
                r[i] = "f"
                continue
            if n >= 5 and len(w) > n + 1 and min(osa(sub, w[:n], 1), osa(sub, w[:n + 1], 1), osa(sub, w[:n - 1], 1)) <= 1:
                r[i] = "f"
        return r

    def _merge_pairs(self, lst):
        out, i = [], 0
        while i < len(lst):
            a = lst[i]
            b = lst[i + 1] if i + 1 < len(lst) else None
            if b is not None and re.fullmatch(r"[a-z]+", a) and re.fullmatch(r"[a-z]+", b):
                joined, last = a + b, i + 2 == len(lst)
                if joined in self.vocab or (last and len(joined) >= 6 and b not in self.vocab
                                            and any(w.startswith(joined) for w in self.words)):
                    out.append((joined, [a, b]))
                    i += 2
                    continue
            out.append((a, None))
            i += 1
        return out

    def hits(self, q):
        """-> set of job ids matching every term in title/tags/org/company/location, or None for an empty query."""
        lst = parse_query(q)
        if not lst:
            return None
        terms = []
        for t, pair in self._merge_pairs(lst):
            alts = [[t]] + ([pair] if pair else []) + [a.split(" ") for a in ALIAS.get(t, [])]
            alts = [[self.direct(s) for s in subs] for subs in alts]
            alpha = bool(re.fullmatch(r"[a-z]+", t))
            acr = alpha and 3 <= len(t) <= 6 and t not in self.vocab
            any_hit = any(all(m for m in a) for a in alts)
            if not any_hit and acr:
                any_hit = any(t in j["_init"] for j in self.jobs)
            if not any_hit and len(t) >= 5:
                any_hit = any(t in j["_compact"] for j in self.jobs)
            fuzzy = False
            if not any_hit and len(t) >= 4 and not t.isdigit() and not CJK.search(t):
                m = self.fuzzy(t)
                if m:
                    alts[0] = [m]
                    fuzzy = True
            terms.append((t, alts, acr, fuzzy))
        out = set()
        for j in self.jobs:
            ok = True
            for t, alts, acr, fuzzy in terms:
                hit = False
                for a in alts:
                    if len(a) == 1:                         # one word: anywhere in title/tags/org/company/location
                        if any(w in a[0] for w in j["_wordset"]):
                            hit = True
                    else:                                   # phrase: consecutive title words, no substring matches
                        ti, n = j["_titleids"], len(a)
                        for p in range(len(ti) - n + 1):
                            if all(a[i].get(ti[p + i]) in ("x", "p") for i in range(n)):
                                hit = True
                                break
                    if hit:
                        break
                if not hit and not fuzzy and acr and t in j["_init"]:
                    hit = True
                if not hit and not fuzzy and len(t) >= 5 and t in j["_compact"]:
                    hit = True
                if not hit:
                    ok = False
                    break
            if ok:
                out.add(j["id"])
        return out


def body_hits(conn, q):
    """The page also counts full-text hits in the JD body (server FTS), when every term is plain ascii."""
    words = parse_query(q)
    if not words or not all(re.fullmatch(r"[a-z0-9]{2,}", w) for w in words):
        return set()
    from .server import fts_query
    fq = fts_query(q)
    if not fq:
        return set()
    return {r[0] for r in conn.execute("SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?", (fq,))}


def match(jobs, f, conn, now=None, searcher=None):
    """Postings passing filter dict f (web/app.js compute), as a list."""
    now = now or datetime.now(timezone.utc).timestamp()
    hits = body = None
    if f["q"].strip():
        hits = (searcher or Searcher(jobs)).hits(f["q"])
        body = body_hits(conn, f["q"]) if hits is not None else None
    sel = {k: (set(f[k]) if f[k] else None) for k in ARR}
    pd = now - float(f["posted_days"]) * DAY if f["posted_days"] else 0
    fd = now - float(f["found_days"]) * DAY if f["found_days"] else 0
    tag_all = f["tag_mode"] == "all" and sel["tag"]
    out = []
    for j in jobs:
        if hits is not None and j["id"] not in hits and not (body and j["id"] in body):
            continue
        if f["status"] != "all" and j.get("status") != f["status"]:
            continue
        if pd and not (j["_pt"] is not None and j["_pt"] >= pd):
            continue
        if fd and not (j.get("_fresh") and j["_ft"] >= fd):
            continue
        if sel["source"] and j.get("source") not in sel["source"]:
            continue
        if sel["org"] and j["_org"] not in sel["org"]:
            continue
        if sel["country"] and not any(c in sel["country"] for c in j["countries"]):
            continue
        if sel["level"] and j["_lv"] not in sel["level"]:
            continue
        if sel["years"] and j["_yr"] not in sel["years"]:
            continue
        if sel["tag"] and not (all(t in j["tags"] for t in f["tag"]) if tag_all else any(t in sel["tag"] for t in j["tags"])):
            continue
        if sel["salary"] and not any(s in sel["salary"] for s in j["_sal"]):
            continue
        if sel["workplace"] and (j["_wp"] or "none") not in sel["workplace"]:
            continue
        if sel["employment"] and (j["_emp"] or "none") not in sel["employment"]:
            continue
        if sel["family"] and j["_fam"] not in sel["family"]:
            continue
        if sel["review"] and j["_rv"] not in sel["review"]:
            continue
        if sel["degree"] and j["_dg"] not in sel["degree"]:
            continue
        if (j["_st"] not in sel["stage"]) if sel["stage"] else j["_st"] == "hidden":
            continue
        out.append(j)
    return out


def load_jobs(conn, status="open"):
    """Every posting in the same shape as the page's api/jobs items, prepared like web/app.js prep()."""
    from .server import FROM, LIST_COLS, attach_ai, row_dict
    where = "j.fetched_at IS NOT NULL" + (" AND j.status = 'open'" if status == "open" else "")
    items = [row_dict(r) for r in conn.execute(f"SELECT {LIST_COLS} {FROM} WHERE {where}")]
    attach_ai(conn, items)
    base = {r[0]: _ts(r[1]) for r in conn.execute("SELECT key, baseline_at FROM sources")}
    for j in items:
        prep(j)
        b = base.get(j.get("source"))
        j["_fresh"] = b is not None and j["_ft"] is not None and j["_ft"] > b
    return items


# ------------------------------------------------------------------ storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, filters TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT, last_sent_at TEXT);
CREATE TABLE IF NOT EXISTS alert_sends (
  alert_id INTEGER NOT NULL, job_id INTEGER NOT NULL, sent_at TEXT NOT NULL, PRIMARY KEY (alert_id, job_id));
CREATE TABLE IF NOT EXISTS alert_runs (
  id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, status TEXT, jobs INTEGER, alerts INTEGER, message TEXT);
"""


ALERT_COLUMNS = [("schedule", "TEXT"), ("last_run_at", "TEXT"), ("since", "TEXT")]
DEFAULT_SCHEDULE = "daily@08:30"


def init(conn):
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(alerts)")}
    for c, decl in ALERT_COLUMNS:          # since: lower bound for postings (creation / re-enable time)
        if c not in cols:
            conn.execute(f"ALTER TABLE alerts ADD COLUMN {c} {decl}")


# ------------------------------------------------------------------ schedules (Singapore time)
SGT = timezone(timedelta(hours=8))
_HHMM = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def parse_schedule(text):
    """'daily@08:30[,18:00]' | 'every@6h' | 'weekly@1@09:00' -> dict; raises ValueError."""
    t = str(text or "").strip().lower().replace(" ", "")
    m = re.fullmatch(r"daily@(.+)", t)
    if m:
        times = []
        for x in m.group(1).split(","):
            mm = _HHMM.fullmatch(x)
            if not mm:
                raise ValueError(f"bad time {x!r} (HH:MM)")
            times.append((int(mm.group(1)), int(mm.group(2))))
        if not times or len(times) > 6:
            raise ValueError("1 to 6 times a day")
        return {"kind": "daily", "times": sorted(set(times))}
    m = re.fullmatch(r"every@(\d{1,2})h", t)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 24:
            raise ValueError("every 1 to 24 hours")
        return {"kind": "every", "hours": n}
    m = re.fullmatch(r"weekly@([1-7])@(.+)", t)
    if m:
        mm = _HHMM.fullmatch(m.group(2))
        if not mm:
            raise ValueError("bad time (HH:MM)")
        return {"kind": "weekly", "day": int(m.group(1)), "times": [(int(mm.group(1)), int(mm.group(2)))]}
    raise ValueError("schedule must look like daily@08:30, every@6h or weekly@1@09:00")


def format_schedule(p):
    hm = lambda t: f"{t[0]:02d}:{t[1]:02d}"  # noqa: E731
    if p["kind"] == "daily":
        return "daily@" + ",".join(hm(t) for t in p["times"])
    if p["kind"] == "every":
        return f"every@{p['hours']}h"
    return f"weekly@{p['day']}@{hm(p['times'][0])}"


def _slots(p, now):
    """Scheduled times (epoch) from 8 days before to 8 days after now."""
    base = datetime.fromtimestamp(now, SGT).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for d in range(-8, 9):
        day = base + timedelta(days=d)
        if p["kind"] == "daily":
            out += [day.replace(hour=h, minute=m) for h, m in p["times"]]
        elif p["kind"] == "every":
            out += [day + timedelta(hours=h) for h in range(0, 24, p["hours"])]
        elif day.isoweekday() == p["day"]:
            out += [day.replace(hour=h, minute=m) for h, m in p["times"]]
    return sorted(x.timestamp() for x in out)


def last_slot(sched, now):
    xs = [x for x in _slots(parse_schedule(sched or DEFAULT_SCHEDULE), now) if x <= now]
    return xs[-1] if xs else None


def next_slot(sched, now):
    xs = [x for x in _slots(parse_schedule(sched or DEFAULT_SCHEDULE), now) if x > now]
    return xs[0] if xs else None


def iso_utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z") if ts else None


def list_alerts(conn):
    init(conn)
    out = []
    for r in conn.execute("SELECT * FROM alerts ORDER BY id"):
        d = dict(r)
        d["sent_total"] = conn.execute("SELECT COUNT(*) FROM alert_sends WHERE alert_id=?", (r["id"],)).fetchone()[0]
        d["schedule"] = d.get("schedule") or DEFAULT_SCHEDULE
        d["next_push"] = iso_utc(next_slot(d["schedule"], datetime.now(timezone.utc).timestamp()))
        out.append(d)
    return out


def _clean_name(name):
    name = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
    if not name:
        raise ValueError("name is required")
    return name


def create_alert(conn, name, filters, schedule=None):
    init(conn)
    f = decode_filters(filters)
    sched = format_schedule(parse_schedule(schedule or DEFAULT_SCHEDULE))
    now = db.now_iso()
    cur = conn.execute("INSERT INTO alerts(name, filters, enabled, created_at, updated_at, schedule, last_run_at, since)"
                       " VALUES (?,?,1,?,?,?,?,?)", (_clean_name(name), encode_filters(f), now, now, sched, now, now))
    conn.commit()
    return dict(conn.execute("SELECT * FROM alerts WHERE id=?", (cur.lastrowid,)).fetchone())


def update_alert(conn, aid, body):
    init(conn)
    row = conn.execute("SELECT * FROM alerts WHERE id=?", (aid,)).fetchone()
    if not row:
        return None
    if body.get("delete"):
        conn.execute("DELETE FROM alerts WHERE id=?", (aid,))
        conn.execute("DELETE FROM alert_sends WHERE alert_id=?", (aid,))
        conn.commit()
        return {"deleted": aid}
    sets, args = [], []
    if "name" in body:
        sets.append("name=?"); args.append(_clean_name(body["name"]))
    if "enabled" in body:
        sets.append("enabled=?"); args.append(1 if body["enabled"] else 0)
        if body["enabled"] and not row["enabled"]:       # re-enabled: start from now, not from the pause
            now = db.now_iso()
            sets += ["since=?", "last_run_at=?"]; args += [now, now]
    if "schedule" in body:
        sets.append("schedule=?"); args.append(format_schedule(parse_schedule(body["schedule"])))
    if "filters" in body:
        sets.append("filters=?"); args.append(encode_filters(decode_filters(body["filters"])))
    if sets:
        conn.execute(f"UPDATE alerts SET {', '.join(sets)}, updated_at=? WHERE id=?", args + [db.now_iso(), aid])
        conn.commit()
    return dict(conn.execute("SELECT * FROM alerts WHERE id=?", (aid,)).fetchone())


# ------------------------------------------------------------------ digest
def _ready(j, since, now):
    """A posting that entered the database after `since` (the alert's start) and may go out now. Postings already
    sent are excluded by alert_sends, so "since the previous push" plus "waiting for review" both fall out of this."""
    if j["_ft"] is None or j["_ft"] <= since:
        return False
    reviewed = j.get("review_status") in ("verified", "invalid")
    return reviewed or j["_ft"] <= now - REVIEW_WAIT_H * 3600


def collect(conn, now=None, only=None, days=None, due_only=False):
    """-> [(alert, [jobs])] of postings to send now (due_only: just the alerts whose scheduled time has come since
    their last run), or with days=N the alert's matches that entered the database in the last N days."""
    init(conn)
    now = now or datetime.now(timezone.utc).timestamp()
    jobs = load_jobs(conn)
    searcher = Searcher(jobs)
    out = []
    for a in conn.execute("SELECT * FROM alerts WHERE enabled=1" + (" AND id=?" if only else "") + " ORDER BY id",
                          ((only,) if only else ())):
        a = dict(a)
        if due_only:
            slot = last_slot(a.get("schedule"), now)
            if slot is None or (_ts(a.get("last_run_at")) or 0) >= slot:
                continue
        f = decode_filters(a["filters"])
        f["status"] = "open"
        matched = match(jobs, f, conn, now, searcher)
        if days is not None:
            sel = [j for j in matched if j["_ft"] and j["_ft"] >= now - days * DAY]
        else:
            sent = {r[0] for r in conn.execute("SELECT job_id FROM alert_sends WHERE alert_id=?", (a["id"],))}
            since = _ts(a.get("since") or a["created_at"]) or now
            sel = [j for j in matched if j["id"] not in sent and _ready(j, since, now)]
        sel.sort(key=lambda j: (-(j["_ft"] or 0), -j["id"]))
        out.append((a, sel))
    return out


CUR = {"USD": "$", "SGD": "S$", "GBP": "£", "EUR": "€", "INR": "₹", "JPY": "¥", "CNY": "¥", "AUD": "A$", "HKD": "HK$"}
PERIOD = {"month": "月", "year": "年", "hour": "时"}
LEVELS = {"0": "实习", "1": "初级", "2": "中级", "3": "高级", "4": "总监+"}


def salary_text(s):
    if not s:
        return ""
    sym = CUR.get(s.get("cur") or "", (s.get("cur") + " ") if s.get("cur") else "")

    def k(n):
        return str(round(n / 1000)) if n >= 10000 else str(round(n / 100) / 10).rstrip("0").rstrip(".")
    mn, mx = s.get("min"), s["max"]
    both = mn and mn != mx
    if mx >= 1000:
        num = ((k(mn) if mn >= 1000 else str(mn)) + "–" if both else "") + k(mx) + "k"
    else:
        num = (f"{mn}–" if both else "") + str(mx)
    return (sym + num + ("/" + PERIOD[s["per"]] if s.get("per") in PERIOD else "") + ("（估）" if s["basis"] == "est" else "")
            + (f"（{COUNTRY_ZH.get(s['where'], s['where'])}的薪资）" if s.get("where") else ""))


def render(groups, base_url=PUBLIC_URL):
    """-> (subject, plain text, html) of the digest."""
    total = sum(len(js) for _, js in groups)
    day = datetime.now(timezone(timedelta(hours=8))).strftime("%m-%d")
    names = "、".join(a["name"] for a, js in groups if js)[:60]
    subject = f"Job Radar · {day} · {total} 个新职位 · {names}"
    txt, parts = [], []
    for a, js in groups:
        if not js:
            continue
        link = f"{base_url}#jobs?{a['filters']}{'&' if a['filters'] else ''}sort=found"
        txt.append(f"【{a['name']}】{len(js)} 个  {link}")
        rows = []
        for j in js[:MAX_PER_ALERT]:
            bits = [j["_co"]] + ([j["_org"]] if j["_org"] and j["_org"].lower() != j["_co"].lower() else [])
            meta = [LEVELS.get(j["_lv"], "")] + [salary_text(j["_salary"])] + \
                   ([f"{int(j['min_years'])} 年+"] if isinstance(j.get("min_years"), (int, float)) else [])
            meta = " · ".join(m for m in meta if m)
            detail = f"{base_url}#job/{j['id']}"
            txt.append(f"  - {j['title']} | {' · '.join(bits)}{' | ' + meta if meta else ''}\n    {j.get('url') or detail}")
            rows.append(
                f'<tr><td style="padding:8px 0;border-bottom:1px solid #eee">'
                f'<a href="{html.escape(j.get("url") or detail)}" style="color:#1f4fd8;font-weight:600;text-decoration:none">{html.escape(j["title"] or "")}</a>'
                f'<div style="color:#555;font-size:13px;margin-top:2px">{html.escape(" · ".join(bits))}'
                f'{" · " + html.escape(meta) if meta else ""}</div>'
                f'<div style="font-size:12px;margin-top:2px"><a href="{html.escape(detail)}" style="color:#888">在看板里看详情</a></div></td></tr>')
        more = len(js) - MAX_PER_ALERT
        if more > 0:
            txt.append(f"  …还有 {more} 个，看板里查看全部")
            rows.append(f'<tr><td style="padding:8px 0;color:#666;font-size:13px">还有 {more} 个，'
                        f'<a href="{html.escape(link)}">在看板里查看全部</a></td></tr>')
        parts.append(f'<h3 style="margin:22px 0 4px;font-size:15px">{html.escape(a["name"])} '
                     f'<span style="color:#888;font-weight:400">{len(js)} 个</span> '
                     f'<a href="{html.escape(link)}" style="font-size:12px;font-weight:400">打开筛选</a></h3>'
                     f'<table style="width:100%;border-collapse:collapse">{"".join(rows)}</table>')
    foot = ("只包含这条提醒上次推送之后新入库的职位，每个职位每条提醒只发一次。薪资带“估”的是 AI 估算。"
            f"管理提醒：{base_url}#alerts")
    txt.append("\n" + foot)
    body = (f'<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;max-width:680px;color:#222">'
            f'<h2 style="font-size:18px;margin:0 0 4px">Job Radar · {total} 个新职位</h2>'
            f'{"".join(parts)}<p style="color:#888;font-size:12px;margin-top:24px">{html.escape(foot)}</p></div>')
    return subject, "\n".join(txt), body


def smtp_settings():
    if not SMTP_FILE.exists():
        return None
    try:
        s = json.loads(SMTP_FILE.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return s if all(s.get(k) for k in ("host", "port", "user", "password", "to")) else None


def email_status():
    s = smtp_settings()
    if not s:
        return {"configured": False}
    to = s["to"]
    masked = re.sub(r"^(.).*?(.)@", lambda m: m.group(1) + "***" + m.group(2) + "@", to)
    return {"configured": True, "to": masked, "host": s["host"]}


def send_mail(subject, text, html_body):
    s = smtp_settings()
    if not s:
        raise RuntimeError("e-mail is not set up: run `python3 -m jobtracker.alerts setup-email` on the primary")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("Job Radar", s["user"]))
    msg["To"] = s["to"]
    msg["Message-ID"] = make_msgid(domain="job-radar.local")
    msg.set_content(text)
    msg.add_alternative(html_body, subtype="html")
    ctx = ssl.create_default_context()
    port = int(s["port"])
    if port == 465:
        with smtplib.SMTP_SSL(s["host"], port, context=ctx, timeout=30) as m:
            m.login(s["user"], s["password"])
            m.send_message(msg)
    else:
        with smtplib.SMTP(s["host"], port, timeout=30) as m:
            m.starttls(context=ctx)
            m.login(s["user"], s["password"])
            m.send_message(msg)


def send_digest(dry_run=False):
    conn = db.connect()
    db.init(conn)
    init(conn)
    if config.role() != "primary":
        print(f"role is {config.role()!r}: only the primary sends alerts")
        return 0
    started = db.now_iso()
    due = collect(conn, due_only=True)
    if not due:
        return 0                                    # nothing scheduled now (the timer runs every 15 min)
    groups = [(a, js) for a, js in due if js]
    total = sum(len(js) for _, js in groups)
    if dry_run:
        print("due: " + ", ".join(a["name"] for a, _ in due))
        subject, text, _ = render(groups)
        print(subject if total else "nothing to send")
        print(text if total else "")
        return 0
    status, msg = "ok", None
    if total:
        try:
            send_mail(*render(groups))
        except Exception as e:  # noqa: BLE001 — record and retry next time (nothing is marked as sent)
            status, msg = "error", f"{type(e).__name__}: {e}"[:400]
        if status == "ok":
            now = db.now_iso()
            for a, js in groups:
                conn.executemany("INSERT OR IGNORE INTO alert_sends(alert_id, job_id, sent_at) VALUES (?,?,?)",
                                 [(a["id"], j["id"], now) for j in js])
                conn.execute("UPDATE alerts SET last_sent_at=? WHERE id=?", (now, a["id"]))
    else:
        status = "empty"
    if status != "error":                           # on an SMTP error the same alerts are retried in 15 min
        conn.executemany("UPDATE alerts SET last_run_at=? WHERE id=?", [(started, a["id"]) for a, _ in due])
    conn.execute("INSERT INTO alert_runs(started_at, status, jobs, alerts, message) VALUES (?,?,?,?,?)",
                 (started, status, total, len(due), msg))
    conn.commit()
    print(f"digest: {status}, {total} postings in {len(groups)} alerts" + (f" — {msg}" if msg else ""))
    return 0 if status != "error" else 1


def send_test():
    conn = db.connect()
    db.init(conn)
    init(conn)
    groups = collect(conn, days=3)
    groups = [(a, js[:5]) for a, js in groups if js] or [({"name": "（示例）", "filters": ""}, [])]
    subject, text, body = render(groups)
    send_mail("[测试] " + subject, "这是一封测试邮件，内容是各条提醒最近 3 天的前 5 个匹配。\n\n" + text,
              '<p style="color:#b45309">这是一封测试邮件，内容是各条提醒最近 3 天的前 5 个匹配。</p>' + body)
    print("test e-mail sent")


def last_run(conn):
    init(conn)
    r = conn.execute("SELECT * FROM alert_runs ORDER BY id DESC LIMIT 1").fetchone()
    return dict(r) if r else None


def setup_email():
    import getpass
    import os
    print("Job Radar e-mail digest setup. For Gmail: turn on 2-Step Verification, then create an app password at\n"
          "https://myaccount.google.com/apppasswords and paste it below (it is stored only on this machine).")
    host = input("SMTP server [smtp.gmail.com]: ").strip() or "smtp.gmail.com"
    port = input("Port [465]: ").strip() or "465"
    user = input("Account (your Gmail address): ").strip()
    pw = getpass.getpass("App password (input hidden): ").replace(" ", "")
    to = input(f"Send digests to [{user}]: ").strip() or user
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(SMTP_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"host": host, "port": int(port), "user": user, "password": pw, "to": to}, fh)
    os.chmod(SMTP_FILE, 0o600)
    print(f"saved to {SMTP_FILE} (mode 600). Sending a test e-mail…")
    send_test()


def main(argv):
    cmd = argv[0] if argv else "send"
    if cmd == "send":
        return send_digest(dry_run="--dry-run" in argv)
    if cmd == "test":
        send_test()
        return 0
    if cmd == "setup-email":
        setup_email()
        return 0
    if cmd == "preview":
        conn = db.connect()
        db.init(conn)
        for a, js in collect(conn, only=int(argv[1]), days=7):
            print(f"{a['name']}: {len(js)} in the last 7 days")
            for j in js[:20]:
                print(f"  {j['id']} {j['_co']} | {j['title']} | {salary_text(j['_salary'])}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

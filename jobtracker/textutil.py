"""Turning HTML job descriptions into text, summaries and filterable fields."""
from __future__ import annotations

import re
from html.parser import HTMLParser


class _TextParser(HTMLParser):
    BLOCK = {"p", "div", "br", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "tr", "section"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.out.append("\n• ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.BLOCK or tag == "li":
            self.out.append("\n")

    def handle_data(self, data):
        self.out.append(data)


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    p = _TextParser()
    p.feed(s)
    p.close()
    t = "".join(p.out).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in t.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def li_items(s: str | None) -> list:
    return [x for x in (html_to_text(m) for m in re.findall(r"<li[^>]*>(.*?)</li>", s or "", re.S | re.I)) if x]


def summarize(responsibilities_html: str | None, about_html: str | None, limit: int = 320) -> str:
    """Extractive summary: the first responsibilities, else the first sentences of 'about'."""
    items = li_items(responsibilities_html)
    if items:
        out = ""
        for it in items[:3]:
            nxt = (out + " · " if out else "") + it.rstrip(".")
            if len(nxt) > limit and out:
                break
            out = nxt
        return out[:limit]
    text = html_to_text(about_html)
    return (text[:limit] + "…") if len(text) > limit else text


# "5+ years", "4 - 8 years", "3 + years", "2 years+", "at least 3 years", "6 years of ... experience".
# The window after "years" stops before the next "N years" so two requirements in one sentence both count.
_YEARS = re.compile(
    r"(?:(?P<pre>at least|minimum(?: of)?|min\.?|over|more than)\s+)?"
    r"(?:(?P<lo>\d{1,2})\s*(?:-|–|—|to)\s*)?(?P<n>\d{1,2})\s*(?P<plus>\+)?\s*(?:years?|yrs?)['’]?\s*(?P<plus2>\+)?"
    r"(?P<gap>(?:(?!\d{1,2}\s*\+?\s*(?:years?|yrs?))[^.;\n•]){0,90})", re.I)
_YEARS_EDU = re.compile(r"universit|college|education|degree|school|stud(?:y|ies)|coursework|diploma", re.I)
_PREFERRED_HEAD = re.compile(r"(preferred qualifications?|preferred requirements|preferred skills|preferred experience|"
                             r"nice[- ]to[- ]haves?|bonus points|pluses|good to have|ways to stand out)\s*[:\n•]", re.I)


def min_years(min_quals_html: str | None):
    """Minimum years of work experience required, or None.

    Ranges count from their lower end ("4-8 years" -> 4); several requirements -> the highest
    ("3+ years managing and 8+ years engineering" -> 8); years of education are not experience;
    anything after a "Preferred qualifications:"-style heading is ignored. A bare "N years" needs
    the word "experience" nearby, so company blurbs ("for more than 25 years") do not count.
    Checked against 1,586 Opus-labelled postings (2026-12-01): 94.5 % agreement, was 82.2 %."""
    t = html_to_text(min_quals_html)
    head = _PREFERRED_HEAD.search(t)
    if head and head.start() > 0:
        t = t[:head.start()]
    found = []
    for m in _YEARS.finditer(t):
        gap, pre = m.group("gap") or "", (m.group("pre") or "").lower()
        has_exp = re.search(r"\bexperience\b", gap, re.I)
        strong = m.group("plus") or m.group("plus2") or m.group("lo") or pre in ("at least", "minimum", "minimum of",
                                                                                   "min", "min.")
        if not (strong or has_exp) or (pre in ("over", "more than") and not has_exp):
            continue
        if re.match(r"\s*(old|ago|in business|of age)\b", gap, re.I) or _YEARS_EDU.search(gap.split("experience")[0]):
            continue
        v = int(m.group("lo") or m.group("n"))
        if v <= 25:
            found.append(v)
    return max(found) if found else None


def infer_level(title: str, years):
    """0 intern, 1 early, 2 mid, 3 advanced, 4 director+ (calibrated on Google's own labels)."""
    t = (title or "").lower()
    if re.search(r"\b(intern|internship|apprentice|student researcher)\b", t):
        return 0
    if years is None:
        # no stated years: the title decides (same rule as the AI review, 2026-12-01);
        # "Associate / Senior Associate"-style ranges stay undecided
        if re.search(r"\b(associate|junior|jr|graduate|entry|trainee|apprentice)\b", t):
            return None
        if re.search(r"\b(head of|director|vice president|vp|chief)\b", t):
            return 4
        if re.search(r"\b(senior|sr\.?|staff|lead|principal)\b", t):
            return 3
        return None
    if years <= 2:
        return 1
    if years <= 7:
        return 2
    if years <= 12:
        return 3
    return 4


_CUR = {"$": "USD", "£": "GBP", "€": "EUR", "₹": "INR", "¥": "JPY"}
_SALARY = re.compile(
    r"salary range[^.]{0,120}?(?P<c1>[$£€₹¥]|[A-Z]{3}\s?)\s?(?P<a>\d[\d,\.]*)\s*(?P<k1>[kK])?"
    r"\s*(?:-|–|to)\s*(?P<c2>[$£€₹¥]|[A-Z]{3}\s?)?\s?(?P<b>\d[\d,\.]*)\s*(?P<k2>[kK])?",
    re.S,
)


def _num(s: str, k: bool) -> int:
    v = float(s.replace(",", ""))
    return int(v * 1000) if k else int(v)


# Google: "US: $138000 - $200000 (USD) + 100% bonus target + equity + benefits"
_SALARY_CODE = re.compile(
    r"\b[A-Z]{2}[^:\n]{0,30}:\s*[$£€₹¥]?\s?(?P<a>\d[\d,\.]*)\s*(?:-|–|to)\s*[$£€₹¥]?\s?(?P<b>\d[\d,\.]*)"
    r"\s*\((?P<cur>[A-Z]{3})\)")


def parse_salary(text: str):
    """(min, max, currency) of the pay a JD states, else (None, None, None). See parse_pay."""
    p = parse_pay(text)
    return (p[0], p[1], p[2]) if p else (None, None, None)


# Currency written next to an amount -> ISO code. Longer tokens first.
_CUR_TOKENS = [
    ("S$", "SGD"), ("SGD", "SGD"), ("US$", "USD"), ("USD", "USD"), ("HK$", "HKD"), ("HKD", "HKD"),
    ("A$", "AUD"), ("AUD", "AUD"), ("NT$", "TWD"), ("TWD", "TWD"), ("RM", "MYR"), ("MYR", "MYR"),
    ("RMB", "CNY"), ("CNY", "CNY"), ("JPY", "JPY"), ("¥", "JPY"), ("£", "GBP"), ("GBP", "GBP"),
    ("€", "EUR"), ("EUR", "EUR"), ("₹", "INR"), ("INR", "INR"), ("Rp", "IDR"), ("IDR", "IDR"),
    ("THB", "THB"), ("฿", "THB"), ("PHP", "PHP"), ("₱", "PHP"), ("KRW", "KRW"), ("₩", "KRW"),
    ("VND", "VND"), ("CAD", "CAD"), ("CHF", "CHF"), ("$", "USD"),
]
_CUR_MAP = dict(_CUR_TOKENS)
_CUR_RE = "|".join(re.escape(t) for t, _ in _CUR_TOKENS)
_NUM_RE = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_NOT_PAY = r"(?!\s*(?:million|billion|bn\b|mn\b|m\b|b\b|%|\+?\s*(?:years?|yrs?|employees|people|countries|users)))"
_DASH = r"-|\u2010|\u2011|\u2012|\u2013|\u2014|\u2015|\u2212|~|to"          # hyphen, the Unicode dashes, minus
_PER_UNIT = r"(?:\s?/\s?(?:h|hr|hour|mo|month|yr|year)\b)?"                   # "$30/h-$40/h"
_PAY_RANGE = re.compile(
    rf"(?<![A-Za-z])(?P<btw>between\s+)?(?P<c1>{_CUR_RE})?\s?(?P<a>{_NUM_RE})\s?(?P<k1>[kK](?![a-zA-Z]))?{_NOT_PAY}{_PER_UNIT}"
    rf"\s*(?P<c1s>[A-Z]{{3}}(?![A-Za-z]))?"
    rf"\s*(?:{_DASH}|(?(btw)and|(?!)))\s*(?P<c2>{_CUR_RE})?\s?(?P<b>{_NUM_RE})\s?(?P<k2>[kK](?![a-zA-Z]))?{_NOT_PAY}"
    rf"(?:\s*\(?(?P<c3>[A-Z]{{3}})\)?(?![A-Za-z]))?")
_PAY_ONE = re.compile(
    rf"(?<![A-Za-z])(?P<c1>{_CUR_RE})\s?(?P<a>{_NUM_RE})\s?(?P<k1>[kK](?![a-zA-Z]))?{_NOT_PAY}")
_PAY_WORD = re.compile(r"salary|\bpay\b|compensation|remuneration|\bwages?\b|stipend|\bOTE\b", re.I)
_NOT_PAY_WORD = re.compile(r"prize|revenue|funding|raised|budget|fees?\b|price|valuation|spend|credits?\b|grants?\b", re.I)
# "clients who pay S$500,000 or more a year": somebody else is paying, it is not what the job pays
_PAYER = re.compile(r"\b(?:who|that|which|they|customers?|clients?|users?|merchants?|members?|individuals|businesses|companies)\s+"
                    r"(?:\w+\s+){0,2}pay\b", re.I)
_PER_HOUR = re.compile(r"per hour|/\s?h(?:ou)?r\b|hourly|an hour", re.I)
_PER_MONTH = re.compile(r"per month|/\s?mo(?:nth)?\b|monthly|a month|per mth|p\.?m\.?\b", re.I)
_PER_YEAR = re.compile(r"per (?:year|annum)|annual|annually|/\s?y(?:ea)?r\b|yearly|a year|p\.?a\.?\b|base salary range", re.I)


def _period(before: str, after: str, hi: float) -> str:
    for t in (after, before):          # the words right after the amount win, then the words before
        if _PER_HOUR.search(t):
            return "hour"
        if _PER_MONTH.search(t):
            return "month"
        if _PER_YEAR.search(t):
            return "year"
    return "hour" if hi < 300 else ("year" if hi >= 30000 else "month")


def _cur(*tokens):
    for t in tokens:
        if t and t.strip() in _CUR_MAP:
            return _CUR_MAP[t.strip()]
        if t and re.fullmatch(r"[A-Z]{3}", t.strip()) and t.strip() in _CUR_MAP.values():
            return t.strip()
    return None


def _range_currency(m):
    """(ISO code, bare) of a matched range. A written code or a specific symbol beats a bare "$":
    "$72,700—$72,700 SGD" is SGD. bare: nothing but "$" says which dollar it is."""
    c1, c2 = (m.group("c1") or "").strip(), (m.group("c2") or "").strip()
    code = _cur(m.group("c1s"), m.group("c3"))
    sym = _cur(*[c for c in (c1, c2) if c and c != "$"]) or _cur(c1, c2)
    bare = bool(sym) and all(c in ("", "$") for c in (c1, c2))
    if code and (bare or not sym):
        return code, False
    return sym, bare


def _clauses(text: str, start: int, end: int):
    """The sentence an amount sits in -> (words leading up to it, words after it). An amount that opens a line
    takes the line above as its lead ("Salary Ranges:" / "The range for candidates in X is between:")."""
    lead = text[max(0, start - 240):start]
    cut = max(lead.rfind("\n"), lead.rfind(". "))
    own = lead[cut + 1:]
    if not own.strip() and cut >= 0:
        head = lead[:cut].rstrip()
        own = head[max(head.rfind("\n"), head.rfind(". ")) + 1:] + "\n"
    tail = text[end:end + 240]
    stops = [i for i in (tail.find("\n"), tail.find(". ")) if i >= 0]
    return own, (tail[:min(stops)] if stops else tail)


def pay_mentions(text: str):
    """Every pay statement in a JD, in the order parse_pay prefers them: dicts with min, max, currency, period,
    bare (the currency is only a "$" sign) and context (the sentence around the amount: who or where it is for).

    Any currency (S$ / SGD / RM / HK$ / ¥ / $ ...), "k" thousands, ranges ("5,000 - 7,000", "8k–10k",
    "171K to 345K", "between $144,000 and $211,200") or a single amount next to a pay word ("salary of S$4,500").
    Needs a currency and a pay word (salary, pay, compensation, ...) or a period word next to it."""
    text = text or ""
    m = _SALARY_CODE.search(text)          # Google: "US: $138000 - $200000 (USD)"
    if m:
        try:
            lo, hi = _num(m.group("a"), False), _num(m.group("b"), False)
            if 1000 <= lo <= hi:
                yield {"min": lo, "max": hi, "currency": m.group("cur"), "period": "year", "bare": False,
                       "context": text[max(0, m.start() - 40):m.end()]}
        except ValueError:
            pass
    for m in _PAY_RANGE.finditer(text):
        cur, bare = _range_currency(m)
        if not cur:
            continue
        try:
            k1, k2 = bool(m.group("k1")), bool(m.group("k2"))
            lo, hi = float(m.group("a").replace(",", "")), float(m.group("b").replace(",", ""))
        except ValueError:
            continue
        if k2 and not k1 and lo < 1000:    # "S$8–10k"
            k1 = True
        lo, hi = lo * (1000 if k1 else 1), hi * (1000 if k2 else 1)
        before, after = text[max(0, m.start() - 80):m.start()], text[m.end():m.end() + 40]
        per = _period(before, after, hi)
        if hi < lo or (per != "hour" and lo < 500) or lo <= 0 or hi < 5:      # "SGD 1 - 1" is a placeholder
            continue
        lead, tail = _clauses(text, m.start(), m.end())
        if _NOT_PAY_WORD.search(lead[-80:] + " " + tail[:40]):               # in the amount's own sentence only
            continue
        near = before[-60:] + " " + after
        if _PAY_WORD.search(near) or _PER_HOUR.search(after) or _PER_MONTH.search(after) or _PER_YEAR.search(after):
            yield {"min": int(lo), "max": int(hi), "currency": cur, "period": per, "bare": bare,
                   "context": lead + m.group(0) + tail}
    for m in _PAY_ONE.finditer(text):
        cur = _cur(m.group("c1"))
        before, after = text[max(0, m.start() - 60):m.start()], text[m.end():m.end() + 30]
        if not cur or not (_PAY_WORD.search(_PAYER.sub(" ", before)) or _PER_HOUR.search(after) or _PER_MONTH.search(after)
                           or _PER_YEAR.search(after)):
            continue
        lead, tail = _clauses(text, m.start(), m.end())
        if _NOT_PAY_WORD.search(lead[-80:]) or _PAYER.search(lead[-80:]):
            continue
        try:
            v = float(m.group("a").replace(",", "")) * (1000 if m.group("k1") else 1)
        except ValueError:
            continue
        per = _period(before, after, v)
        if v >= 5 and (per == "hour" or v >= 500):
            yield {"min": int(v), "max": int(v), "currency": cur, "period": per, "bare": m.group("c1").strip() == "$",
                   "context": lead + m.group(0) + tail}


def parse_pay(text: str):
    """Pay a JD states -> (min, max, currency, period) or None: the first of pay_mentions. Whether that statement
    is about this posting's location is decided by sources.common.stated_pay."""
    for m in pay_mentions(text):
        return m["min"], m["max"], m["currency"], m["period"]
    return None


# Skill / topic tags. Pattern -> tag. Matched on title + qualifications.
TAGS = [
    (r"\bpython\b", "python"), (r"\bjava\b(?!script)", "java"), (r"\bc\+\+", "c++"),
    (r"\bgolang\b|\b(?:python|java|c\+\+|rust),\s(?:or\s)?go\b|\bgo,\s?(?:python|java|c\+\+)", "go"),
    (r"\brust\b", "rust"), (r"\bkotlin\b", "kotlin"),
    (r"\bjavascript\b|\btypescript\b", "js/ts"), (r"\bsql\b", "sql"),
    (r"\bmachine learning\b|\bML\b|deep learning", "ml"),
    (r"\bLLMs?\b|large language model|generative ai|\bgenai\b|\bgemini\b", "llm/genai"),
    (r"\bkubernetes\b|\bk8s\b", "kubernetes"), (r"\bdistributed systems?\b", "distributed"),
    (r"\bcloud\b", "cloud"), (r"\bsecurity\b|\bcybersecurity\b", "security"),
    (r"\bandroid\b", "android"), (r"\bios\b|\bswift\b", "ios"),
    (r"\bfront[- ]?end\b|\breact\b|\bangular\b", "frontend"),
    (r"\bdata scien|\bstatistic", "data-science"), (r"\banalytics?\b", "analytics"),
    (r"\bASIC\b|\bRTL\b|silicon|\bSoC\b|\bFPGA\b|hardware", "hardware"),
    (r"\bproduct manage", "product"), (r"\bprogram manage", "program-mgmt"),
    (r"\bUX\b|\buser experience\b|interaction design", "ux"),
    (r"\bsales\b|account manag", "sales"), (r"\bmarketing\b", "marketing"),
    (r"\bfinance\b|\baccounting\b|\btax\b", "finance"), 
    (r"\b(legal|product|commercial|employment|privacy|corporate) counsel\b|\battorney\b|\bJ\.?D\.? degree"
     r"|\blaw degree|\bbar admission|\badmitted to (the|practice)|\blegal (team|department|role)", "legal"),
    (r"\bresearch (scientist|engineer)|\bresearchers?\b|\bpublications?\b|\bpublished\b", "research"), (r"\bSRE\b|site reliability", "sre"),
    (r"\bnetwork(ing)?\b", "networking"), (r"\bdata cent(er|re)\b", "datacenter"),
    (r"\bmandarin\b|\bchinese\b", "mandarin"), (r"\bjapanese\b", "japanese"),
]
_TAGS = [(re.compile(p, re.I), t) for p, t in TAGS]


def extract_tags(*texts: str) -> list:
    """Every tag whose pattern appears anywhere in the texts (used for short, focused texts)."""
    blob = "\n".join(t for t in texts if t)
    found = []
    for rx, tag in _TAGS:
        if tag not in found and rx.search(blob):
            found.append(tag)
    return found


def extract_tags_jd(title: str, body: str) -> list:
    """For full job descriptions, which carry company boilerplate: a tag counts if it is
    in the title, or mentioned at least twice in the body."""
    found = []
    for rx, tag in _TAGS:
        if tag in found:
            continue
        if rx.search(title or "") or len(rx.findall(body or "")) >= 2:
            found.append(tag)
    return found


def salary_period(text: str, amount) -> str:
    """month | year | hour for a stated salary, from wording, else from magnitude."""
    t = (text or "").lower()
    if re.search(r"per hour|/\s?h(ou)?r\b|hourly", t):
        return "hour"
    if re.search(r"per month|/\s?mo(nth)?\b|monthly", t):
        return "month"
    if re.search(r"per (year|annum)|annual|/\s?y(ea)?r\b|yearly|\(usd\)|base salary range", t):
        return "year"
    return "year" if (amount or 0) >= 30000 else "month"

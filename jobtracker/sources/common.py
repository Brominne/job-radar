"""Shared helpers for adapters: building records, locations, dates."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from .. import textutil

SCOPE_COUNTRY = "SG"
WIDE_REGIONS = ["SG", "US"]   # sources whose public API lists every country in one request (US pay data)
SCOPE_NAMES = ("singapore",)

# Enough country names to label multi-location postings sensibly.
COUNTRIES = {
    "singapore": "SG", "malaysia": "MY", "indonesia": "ID", "thailand": "TH", "vietnam": "VN",
    "viet nam": "VN", "philippines": "PH", "hong kong": "HK", "taiwan": "TW", "china": "CN",
    "japan": "JP", "korea": "KR", "south korea": "KR", "india": "IN", "australia": "AU",
    "new zealand": "NZ", "united states": "US", "usa": "US", "u.s.": "US", "united kingdom": "GB",
    "uk": "GB", "england": "GB", "ireland": "IE", "germany": "DE", "france": "FR", "netherlands": "NL",
    "canada": "CA", "brazil": "BR", "mexico": "MX", "united arab emirates": "AE", "uae": "AE",
    "israel": "IL", "poland": "PL", "spain": "ES", "italy": "IT", "switzerland": "CH", "sweden": "SE",
}


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def iso(dt: datetime | None):
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_date(v):
    """ISO strings, 'YYYY-MM-DD', epoch seconds or milliseconds -> ISO 8601 UTC (or None)."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        secs = v / 1000 if v > 10_000_000_000 else v
        return iso(datetime.fromtimestamp(secs, tz=timezone.utc))
    s = str(v).strip()
    if re.fullmatch(r"\d{10,13}", s):
        return parse_date(int(s))
    s2 = s.replace("Z", "+00:00")
    s2 = re.sub(r"\.(\d{6})\d+", r".\1", s2)          # trim nanoseconds
    for fmt in (None, "%Y-%m-%d", "%Y/%m/%d", "%d %b %Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            dt = datetime.fromisoformat(s2) if fmt is None else datetime.strptime(s, fmt)
            return iso(dt)
        except ValueError:
            continue
    return None


def relative_date(text: str | None):
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago' -> ISO."""
    if not text:
        return None
    t = text.lower()
    now = datetime.now(timezone.utc)
    if "today" in t:
        return iso(now.replace(hour=0, minute=0, second=0))
    if "yesterday" in t:
        return iso((now - timedelta(days=1)).replace(hour=0, minute=0, second=0))
    m = re.search(r"(\d+)\+?\s*day", t)
    if m:
        return iso((now - timedelta(days=int(m.group(1)))).replace(hour=0, minute=0, second=0))
    return None


US_STATES = {
    "AL": "alabama", "AK": "alaska", "AZ": "arizona", "AR": "arkansas", "CA": "california", "CO": "colorado",
    "CT": "connecticut", "DE": "delaware", "DC": "district of columbia", "FL": "florida", "GA": "georgia",
    "HI": "hawaii", "ID": "idaho", "IL": "illinois", "IN": "indiana", "IA": "iowa", "KS": "kansas",
    "KY": "kentucky", "LA": "louisiana", "ME": "maine", "MD": "maryland", "MA": "massachusetts", "MI": "michigan",
    "MN": "minnesota", "MS": "mississippi", "MO": "missouri", "MT": "montana", "NE": "nebraska", "NV": "nevada",
    "NH": "new hampshire", "NJ": "new jersey", "NM": "new mexico", "NY": "new york", "NC": "north carolina",
    "ND": "north dakota", "OH": "ohio", "OK": "oklahoma", "OR": "oregon", "PA": "pennsylvania",
    "RI": "rhode island", "SC": "south carolina", "SD": "south dakota", "TN": "tennessee", "TX": "texas",
    "UT": "utah", "VT": "vermont", "VA": "virginia", "WA": "washington", "WV": "west virginia",
    "WI": "wisconsin", "WY": "wyoming",
}
# state names that are also something else elsewhere are left out of the name match (Georgia, Washington, ...)
_US_STATE_NAMES = sorted(set(US_STATES.values()) - {"georgia", "washington", "new york", "indiana"}, key=len,
                         reverse=True)
_US_CITIES = ("san francisco", "new york city", "nyc", "seattle", "mountain view", "sunnyvale", "palo alto",
              "menlo park", "redmond", "bellevue", "austin", "boston", "chicago", "los angeles", "denver", "atlanta",
              "santa clara", "san jose", "san mateo", "san diego", "pittsburgh", "philadelphia", "salt lake city",
              "washington, dc", "washington dc", "washington, d.c.", "washington d.c.", "kirkland", "boulder", "raleigh", "durham",
              "nashville", "miami", "dallas", "houston", "phoenix", "portland, or", "cambridge, ma", "south san francisco",
              "foster city", "redwood city", "cupertino", "santa monica", "irvine", "new york", "brooklyn",
              "jersey city", "hoboken", "reston", "san ramon", "pleasanton", "plano", "charlotte", "minneapolis",
              "detroit", "baltimore", "princeton", "stamford", "greenwich, ct", "ann arbor", "madison, wi")
_US_REMOTE = re.compile(r"\b(remote[\s,(/-]*(us|usa|u\.s\.|united states)|(us|usa|u\.s\.)[\s,)/-]*remote|"
                        r"united states|americas? - us)\b", re.I)
_US_TOKEN = re.compile(r"(^|[^A-Za-z])(US|USA|U\.S\.A?\.?)($|[^A-Za-z])")   # case-sensitive: "US-Remote", "in the US"


def us_location(text: str | None) -> bool:
    """'San Francisco, CA', 'Austin, Texas', 'New York City', 'Remote - US', 'US-Remote' ... -> True."""
    s = text or ""
    t = s.lower()
    m = re.search(r",\s*([A-Z]{2})(\b|$)", s)
    # IN / ID / DE / IL are also India / Indonesia / Germany / Israel: only with a known US city
    if m and m.group(1) in US_STATES and (m.group(1) not in ("IN", "ID", "DE", "IL")
                                           or any(c in t for c in _US_CITIES)):
        return True
    if _US_REMOTE.search(t) or _US_TOKEN.search(s):
        return True
    if any(re.search(r"(^|[^a-z])" + re.escape(c) + r"($|[^a-z])", t) for c in _US_CITIES):
        return True
    return any(re.search(r"(^|[^a-z])" + re.escape(n) + r"($|[^a-z])", t) for n in _US_STATE_NAMES)


def country_of(text: str | None):
    m = re.match(r"^\s*([A-Z]{2})\s*-\s*\S", text or "")
    if m and m.group(1) in set(COUNTRIES.values()):
        return m.group(1)
    t = (text or "").lower()
    for name, code in COUNTRIES.items():
        if re.search(r"(^|[^a-z])" + re.escape(name) + r"($|[^a-z])", t):
            return code
    if us_location(text):
        return "US"
    return None


def loc(label: str, city=None, region=None, country=None):
    label = (label or "").strip()
    if not country:
        country = country_of(label) or country_of(city) or country_of(region)
    if not city and label:
        city = label.split(",")[0].strip()
    return {"label": label, "city": city, "region": region, "country": country}


REGION_NAMES = {"SG": ("singapore",)}       # label fallback when a location has no country


def in_scope(locations, regions=None) -> bool:
    """Does the posting have a location in one of the regions (ISO codes; default: Singapore only)?"""
    regions = list(regions or [SCOPE_COUNTRY])
    if any(l.get("country") in regions for l in locations):
        return True
    names = [n for r in regions for n in REGION_NAMES.get(r, ())]
    # US labels already get country "US" from loc(); no label fallback, so scope = the stored country (prune, filters)
    return any(n in (l.get("label") or "").lower() for l in locations for n in names)


CURRENCY_OF = {"SG": "SGD", "US": "USD", "GB": "GBP", "IE": "EUR", "DE": "EUR", "FR": "EUR", "NL": "EUR",
               "ES": "EUR", "IT": "EUR", "CA": "CAD", "AU": "AUD", "JP": "JPY", "IN": "INR", "HK": "HKD",
               "CH": "CHF", "IL": "ILS", "PL": "PLN", "SE": "SEK", "MY": "MYR", "CN": "CNY"}


def pick_salary(ranges, locations):
    """Of several published pay ranges [(min, max, currency, period)], the one in the currency of the posting's
    location (Singapore first, then the other locations in order), else the first."""
    if not ranges:
        return None
    countries = [l.get("country") for l in locations if l.get("country")]
    for c in sorted(countries, key=lambda c: c != SCOPE_COUNTRY):
        cur = CURRENCY_OF.get(c)
        hit = next((r for r in ranges if r[2] == cur), None)
        if hit:
            return hit
    return ranges[0]


# Places a JD may quote pay for, beyond COUNTRIES (which labels locations): only used to tell whose pay a sentence is
_PAY_PLACES = {"portugal": "PT", "luxembourg": "LU", "denmark": "DK", "belgium": "BE", "austria": "AT", "norway": "NO",
               "finland": "FI", "czech": "CZ", "romania": "RO", "hungary": "HU", "greece": "GR", "turkey": "TR",
               "ukraine": "UA", "argentina": "AR", "colombia": "CO", "chile": "CL", "costa rica": "CR",
               "south africa": "ZA", "saudi arabia": "SA", "qatar": "QA", "egypt": "EG", "nigeria": "NG", "kenya": "KE"}
DOLLAR_OF = {"SG": "SGD", "US": "USD", "CA": "CAD", "AU": "AUD", "HK": "HKD", "NZ": "NZD", "TW": "TWD"}


def countries_in(text) -> set:
    """Every country a piece of text names: by name, the US also by state, city or "US"."""
    t = (text or "").lower()
    found = {code for names in (COUNTRIES, _PAY_PLACES) for name, code in names.items()
             if re.search(r"(^|[^a-z])" + re.escape(name) + r"($|[^a-z])", t)}
    if us_location(text):
        found.add("US")
    return found


def stated_pay(text, locations):
    """The pay the JD text states for THIS posting -> (min, max, currency, period) or None.

    A JD may quote pay for places the posting is not in ("$100,000 if located in New York" on a Singapore opening,
    "For Portugal based hires: €66,000 - €91,000" on a US one). A statement whose sentence names only places outside
    the posting's countries is skipped, unless it is in the currency of one of the posting's own countries.
    A bare "$" in a sentence that names exactly one of the posting's countries is that country's dollar
    ("For Canada based roles ... between $144,000 and $211,200")."""
    countries = {l.get("country") for l in locations if l.get("country")}
    home = {CURRENCY_OF.get(c) for c in countries} - {None}
    for m in textutil.pay_mentions(text):
        cur = m["currency"]
        places = countries_in(m["context"]) if countries else set()
        if m["bare"] and len(places) == 1 and places <= countries:
            cur = DOLLAR_OF.get(next(iter(places)), cur)
        if places and not places & countries and cur not in home:
            continue
        return m["min"], m["max"], cur, m["period"]
    return None


def pay_country(countries, currency):
    """Whose pay does a posting state when it lists Singapore next to other countries? Pay in the currency of one of
    the other countries (a USD range on a "Singapore; New York" opening) is that country's pay -> its code ("US").
    None: the stated pay is Singapore's as well (SGD, a Singapore-only posting, or a currency none of them owns)."""
    if isinstance(countries, str):
        countries = [c for c in countries.split(",") if c]
    countries = list(countries or [])
    if SCOPE_COUNTRY not in countries or not currency or currency == CURRENCY_OF[SCOPE_COUNTRY]:
        return None
    return next((c for c in countries if c != SCOPE_COUNTRY and CURRENCY_OF.get(c) == currency), None)


PARSER_VERSION = "6"   # 6: stated pay (currency code beats "$", other locations' pay, "between X and Y", clients' payments)

_EMPLOYMENT = [
    (r"\bintern(ship)?\b|\bstudent\b|\bgraduate program", "intern"),
    (r"\bpart[- ]?time\b", "part_time"),
    (r"\bcontract(or)?\b|\bfixed[- ]term\b|third[- ]party|\bvendor\b|\bagency\b", "contract"),
    (r"\btemp(orary)?\b|\bseasonal\b", "temporary"),
    (r"\bfull[- ]?time\b|\bregular\b|\bpermanent\b|\bexperienced\b|\bentry level\b", "full_time"),
]


def norm_employment(text):
    """Source-provided employment type text -> full_time|part_time|contract|intern|temporary|None."""
    t = re.sub(r"[_]", " ", str(text or "")).lower()
    for pat, val in _EMPLOYMENT:
        if re.search(pat, t):
            return val
    return None


def norm_workplace(text):
    t = str(text or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    if not t:
        return None
    if "hybrid" in t or "flexible" in t:
        return "hybrid"
    if "remote" in t:
        return "remote"
    if "onsite" in t or "office" in t:
        return "onsite"
    return None


_WORKPLACE_ONLY = re.compile(r"^\s*(hybrid|remote|in[- ]?office|on[- ]?site|office[- ]based|flexible)\s*$", re.I)
_INTERN_TITLE = re.compile(r"\bintern(ship)?s?\b", re.I)
# Greenhouse returns "See Opening ID" when a post has several openings; other boards use similar fillers
_REQ_PLACEHOLDER = re.compile(r"^\s*(see opening id|see openings?|n/?a|none|null|tbd|tba|-+|0+)\s*$", re.I)


def clean_title(title):
    """Collapse whitespace; drop a repeated last ", segment" (Amazon: "Architect, APJC Security, APJC Security")."""
    if title is None:
        return None
    t = re.sub(r"\s+", " ", str(title)).strip()
    t = re.sub(r"([（(])\s+", r"\1", t)
    t = re.sub(r"\s+([）)])", r"\1", t)
    parts = t.split(", ")
    while len(parts) >= 3 and parts[-1].lower() == parts[-2].lower():
        parts.pop()
    return ", ".join(parts)


def clean_requisition(req):
    if req is None:
        return None
    req = str(req).strip()
    return None if not req or _REQ_PLACEHOLDER.match(req) else req


def dedup_key(company, title, locations):
    city = ((locations[0].get("city") or locations[0].get("label")) if locations else "") or ""
    n = lambda s: re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()  # noqa: E731
    return f"{n(company)}|{n(title)}|{n(city)}"


def make_record(*, title, url, locations, description_html=None, posted_at=None, updated_at=None,
                org=None, apply_url=None, raw=None, responsibilities=None, min_quals=None,
                pref_quals=None, notes_html=None, level=None, degree=None, remote=None, summary=None,
                requisition_id=None, employment_type=None, workplace_type=None, posted_at_basis=None,
                salary=None):
    """Normalize an adapter's fields into the jobs-table shape (schema v2).

    salary: (min, max, currency, period) when the source gives pay as structured data; otherwise
    it is read from the JD text."""
    title = clean_title(title)
    requisition_id = clean_requisition(requisition_id)
    # Dedupe locations by label; a label that is only a work arrangement ("Hybrid", "In-Office",
    # Cloudflare's Greenhouse location) is not a place: it sets workplace_type instead.
    seen, locs = set(), []
    for l in locations:
        k = (l.get("label") or "").lower()
        if _WORKPLACE_ONLY.match(k):
            workplace_type = workplace_type or norm_workplace(k)
            continue
        if k and k not in seen:
            seen.add(k)
            locs.append(l)
    loc_text = "; ".join(l["label"] for l in locs)
    all_html = [x for x in (responsibilities, min_quals, pref_quals, description_html, notes_html) if x]
    plain = "\n".join(textutil.html_to_text(x) for x in all_html)
    years = textutil.min_years(min_quals) if min_quals else textutil.min_years(plain)
    if level is None:
        level = textutil.infer_level(title, years)
    if salary and salary[1] and salary[1] >= 5:              # (a published "1 - 1" or "0.01" is a placeholder)
        smin, smax, scur, speriod = salary
        if speriod == "year" and smax < 1000:                # not a yearly amount as it stands
            if smax < 100 or textutil._PER_HOUR.search(textutil.html_to_text(notes_html or "")):
                speriod = "hour"                             # Greenhouse gives no period: "SF Bay Area Hourly Rate $54 - $60"
            else:                                            # typed in thousands: "$200 - $330", "$170.40 - $255.60"
                smin, smax = (round(smin * 1000) if smin else smin), round(smax * 1000)
    else:
        smin, smax, scur, speriod = stated_pay(plain, locs) or (None, None, None, None)
    if workplace_type is None and re.search(r"\bremote\b", loc_text, re.I):
        workplace_type = "remote"
    if remote is None:
        remote = int(workplace_type == "remote")
    if org:
        org = re.sub(r"^\d+\s+", "", str(org)).strip() or None   # "1195 Account Executives" -> "Account Executives"
    if summary is None:
        summary = textutil.summarize(responsibilities or _first_list(description_html), description_html)
    # an intern title wins over a source's "Full time" / "Temporary" (Workday timeType, Amazon schedule,
    # moomoo: an internship is still an internship)
    if level == 0 and employment_type != "intern" and (employment_type is None or _INTERN_TITLE.search(title or "")):
        employment_type = "intern"
    return {
        "title": title, "org": org, "apply_url": apply_url, "url": url,
        "locations": locs, "locations_text": loc_text, "remote": remote,
        "level": level, "min_years": years, "degree": degree,
        "salary_min": smin, "salary_max": smax, "salary_currency": scur,
        "salary_period": speriod,
        "salary_basis": "stated" if smax else None,
        "summary": summary, "responsibilities": responsibilities, "min_quals": min_quals,
        "pref_quals": pref_quals, "about": description_html, "notes_html": notes_html,
        "posted_at": posted_at, "updated_at": updated_at or posted_at,
        "posted_at_basis": posted_at_basis or ("source" if posted_at else None),
        "requisition_id": (str(requisition_id).strip() or None) if requisition_id else None,
        "employment_type": employment_type, "workplace_type": workplace_type,
        "dedup_key": None,   # filled by the crawler, which knows the company name
        "parser_version": PARSER_VERSION,
        "tags": textutil.extract_tags_jd(title, plain[:30000]),
        "body_text": plain,
        "raw": raw if isinstance(raw, str) or raw is None else json.dumps(raw, ensure_ascii=False),
    }


def pay_html(lines):
    """Pay published as structured data by the source -> a small JD section, so the stated pay is
    part of the posting text everywhere (detail view, search, AI review evidence)."""
    lines = [l for l in lines if l]
    if not lines:
        return None
    esc = lambda x: x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    return "<p><b>Compensation (published by the company)</b></p><ul>" + "".join(
        f"<li>{esc(l)}</li>" for l in lines) + "</ul>"


def _first_list(html):
    """The first <ul> of a JD is usually the responsibilities."""
    m = re.search(r"<ul[^>]*>.*?</ul>", html or "", re.S | re.I)
    return m.group(0) if m else None


def text_to_html(text: str | None):
    """Plain-text JD -> minimal HTML (paragraphs and bullet lists)."""
    if not text:
        return None
    out, items = [], []
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")  # noqa: E731
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^([-•·*●▪]|\d+[.)、])\s*(.+)", s)
        if m:
            items.append(f"<li>{esc(m.group(2))}</li>")
            continue
        if items:
            out.append("<ul>" + "".join(items) + "</ul>")
            items = []
        out.append(f"<p>{esc(s)}</p>")
    if items:
        out.append("<ul>" + "".join(items) + "</ul>")
    return "".join(out)


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:80] or "job"

"""Adapters for public ATS (applicant tracking system) job-board APIs.

These are the easy, intended routes: the vendors publish them so that
companies' job boards can be embedded and aggregated. One request usually
returns a company's whole board, description included.

Every adapter exposes parse_raw(raw, url) -> record, a pure function over the
source's own JSON, so stored raw data can be re-parsed offline (--reparse) and
checked by the regression tests in tests/.
"""
from __future__ import annotations

import html as htmllib
import json
import re
from urllib.parse import urlencode

from . import Listing, ListingResult, ParseError
from .common import (WIDE_REGIONS, in_scope, loc, make_record, norm_employment, norm_workplace, parse_date,
                     pay_html, pick_salary, relative_date, us_location, _WORKPLACE_ONLY)

COUNTRY_LABEL = {"US": "United States", "SG": "Singapore"}


class _Base:
    kind = "ats"
    requests_per_run = "1"
    id_pattern = r".+"

    def __init__(self, key, name, coverage=None, org=None):
        self.key, self.name, self.org = key, name, org
        if coverage:
            self.coverage = coverage

    def _result(self, records, total=None, note=None):
        listings = [Listing(r["_id"], r["url"], title_hint=r["title"], record=r)
                    for r in records if in_scope(r["locations"], getattr(self, "regions", None))]
        return ListingResult(listings, complete=True, scope_total=total if total is not None else len(listings),
                             note=note)


class Greenhouse(_Base):
    regions = WIDE_REGIONS
    """boards-api.greenhouse.io — public, documented, no auth.

    The plain list (no ?content=true) is small; it has id, title, location and
    first_published. The JD is fetched once per new Singapore posting.
    """
    method = "Greenhouse 公开 Job Board API：1 个请求取全公司列表（不含 JD，体积小），本地筛新加坡，新职位再取 1 次详情"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1 +（新职位数）"
    id_pattern = r"\d+"

    def __init__(self, key, name, board, by_office=False, **kw):
        super().__init__(key, name, **kw)
        self.board, self.by_office = board, by_office
        self.api = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs"
        if by_office:       # e.g. Cloudflare: location says "Hybrid", only the office says Singapore
            self.method = self.method.replace("1 个请求取全公司列表", "1 个请求取全公司办公室列表（按新加坡办公室筛选）")

    def _singapore_jobs(self, client):
        if not self.by_office:
            jobs = client.get_json(self.api).get("jobs", [])
            if not jobs:
                raise ParseError("Greenhouse board returned no jobs")
            return [j for j in jobs if self._wanted((j.get("location") or {}).get("name") or "")]
        offices = client.get_json(self.api.rsplit("/", 1)[0] + "/offices").get("offices", [])
        if not offices:
            raise ParseError("Greenhouse board returned no offices")
        found = {}

        def collect(node):            # office -> departments -> (child departments) -> jobs
            for j in node.get("jobs") or []:
                found[str(j["id"])] = j
            for d in (node.get("departments") or []) + (node.get("children") or []):
                collect(d)

        for o in offices:
            if self._wanted(f"{o.get('name') or ''}, {o.get('location') or ''}"):
                collect(o)
        return list(found.values())

    def _wanted(self, name):
        """Pre-filter on the list's location text; the parsed record is checked again with in_scope."""
        t = name.lower()
        return "singapore" in t or ("US" in self.regions and (us_location(name) or "united states" in t))

    def list_postings(self, client, state):
        jobs = self._singapore_jobs(client)
        full = {}
        if state.get("_first_run") and len(jobs) > 3:
            # first crawl: one ?content=true request instead of one detail request per posting
            full = {str(j["id"]): j for j in client.get_json(self.api + "?content=true").get("jobs", [])}
        listings = []
        for j in jobs:
            jid = str(j["id"])
            url = j.get("absolute_url") or f"https://job-boards.greenhouse.io/{self.board}/jobs/{jid}"
            rec = self.parse_raw(full[jid], url) if jid in full else None
            listings.append(Listing(jid, url, title_hint=j.get("title"), record=rec))
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        r = client.get(f"{self.api}/{listing.external_id}?pay_transparency=true", {"Accept": "application/json"})
        if r.status == 404:
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        return self.parse_raw(json.loads(r.body), listing.url)

    def parse_raw(self, j, url=None):
        # "Seoul, South Korea; Singapore; Tokyo, Japan" -> one location each
        name = (j.get("location") or {}).get("name") or ""
        parts = [p.strip() for p in name.split(";") if p.strip()]
        if len(parts) == 1 and name.count(",") >= 2 and not any(c in name for c in ("South Korea", "Japan")):
            parts = [p.strip() for p in name.split(",") if p.strip()]   # "Seattle, San Francisco, NYC"
        locs = [loc(p) for p in parts]
        for m in j.get("metadata") or []:      # Cloudflare: location "Hybrid", real places in this field
            if (m.get("name") or "").lower() == "job posting location" and isinstance(m.get("value"), list):
                locs += [loc(str(v)) for v in m["value"] if v and str(v).lower() not in (p.lower() for p in parts)]
        for o in j.get("offices") or []:
            label = o.get("location") or o.get("name") or ""
            if "singapore" in label.lower() and not any(l["country"] == "SG" for l in locs):
                locs.append(loc(label, country="SG"))
        pay_notes, salary = greenhouse_pay(j, locs)
        return make_record(
            title=j["title"], url=j.get("absolute_url") or url, locations=locs,
            description_html=htmllib.unescape(j.get("content") or ""),
            posted_at=parse_date(j.get("first_published")), updated_at=parse_date(j.get("updated_at")),
            raw=j, org=self.org or ", ".join(d["name"] for d in (j.get("departments") or [])[:1]) or None,
            requisition_id=j.get("requisition_id"), notes_html=pay_notes, salary=salary)


def greenhouse_pay(j, locations=()):
    """pay_input_ranges (?pay_transparency=true): [{min_cents, max_cents, currency_type, title, blurb}].
    Greenhouse gives no period; published ranges are annual base salary."""
    lines, ranges = [], []
    for p in j.get("pay_input_ranges") or []:
        lo, hi, cur = p.get("min_cents"), p.get("max_cents"), p.get("currency_type")
        if not hi:
            continue
        lo, hi = (lo / 100 if lo else None), hi / 100
        txt = f"{cur or ''} {lo:,.0f} - {hi:,.0f}".strip() if lo else f"{cur or ''} up to {hi:,.0f}".strip()
        lines.append(f"{p['title']}: {txt}" if p.get("title") else txt)
        ranges.append((lo, hi, cur, "year"))
    salary = pick_salary(ranges, locations)
    return pay_html(lines), salary


class Ashby(_Base):
    """api.ashbyhq.com posting API — public, documented, no auth."""
    regions = WIDE_REGIONS
    method = "Ashby 公开 Posting API（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"[0-9a-f-]{36}"

    def __init__(self, key, name, org_slug, **kw):
        super().__init__(key, name, **kw)
        self.slug = org_slug

    def list_postings(self, client, state):
        data = client.get_json(f"https://api.ashbyhq.com/posting-api/job-board/{self.slug}?includeCompensation=true")
        out = []
        for j in data.get("jobs", []):
            if j.get("isListed") is False:
                continue
            r = self.parse_raw(j)
            r["_id"] = str(j["id"])
            out.append(r)
        return self._result(out)

    def parse_raw(self, j, url=None):
        addr = ((j.get("address") or {}).get("postalAddress") or {})
        locs = [loc(j.get("location") or addr.get("addressLocality") or "",
                    city=addr.get("addressLocality"), region=addr.get("addressRegion"),
                    country=loc(addr.get("addressCountry") or "")["country"])]
        for sl in j.get("secondaryLocations") or []:
            a = ((sl.get("address") or {}).get("postalAddress") or {})
            ctry = loc(a.get("addressCountry") or "")["country"]
            locs.append(loc(sl.get("location") or "", city=a.get("addressLocality"), country=ctry))
        wt = norm_workplace(j.get("workplaceType")) or ("remote" if j.get("isRemote") else None)
        pay_notes, salary = ashby_pay(j, locs)
        return make_record(
            title=j["title"], url=j.get("jobUrl") or url, apply_url=j.get("applyUrl"),
            locations=[l for l in locs if l["label"]], description_html=j.get("descriptionHtml"),
            posted_at=parse_date(j.get("publishedAt")), raw=j,
            org=self.org or j.get("department") or j.get("team"),
            employment_type=norm_employment(j.get("employmentType")), workplace_type=wt,
            notes_html=pay_notes, salary=salary)


_ASHBY_PERIOD = {"1 YEAR": "year", "1 MONTH": "month", "1 HOUR": "hour"}


def ashby_pay(j, locations=()):
    """Pay the posting publishes in Ashby's structured compensation (includeCompensation=true).

    Returns (notes_html, salary). notes_html lists every tier as published, so it becomes part
    of the JD text (shown in the detail view, seen and quotable by the AI review). salary is the
    base-salary range for the structured fields: the tier in the location's currency, else the first.
    """
    comp = j.get("compensation") or {}
    tiers = comp.get("compensationTiers") or []
    lines, ranges = [], []
    for t in tiers:
        summary = (t.get("tierSummary") or "").strip()
        if summary:
            lines.append(f"{t.get('title')}: {summary}" if t.get("title") else summary)
        for c in t.get("components") or []:
            per = _ASHBY_PERIOD.get(c.get("interval"))
            if c.get("compensationType") == "Salary" and c.get("maxValue") and per:
                ranges.append((c.get("minValue"), c["maxValue"], c.get("currencyCode"), per))
    if not lines and comp.get("compensationTierSummary"):
        lines.append(comp["compensationTierSummary"].strip())
    salary = pick_salary(ranges, locations)
    return pay_html(lines), salary


class Lever(_Base):
    """api.lever.co postings API — public, documented, no auth."""
    regions = WIDE_REGIONS
    method = "Lever 公开 Postings API（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"

    def __init__(self, key, name, slug, location="Singapore", eu=False, **kw):
        super().__init__(key, name, **kw)
        self.slug, self.location = slug, location
        self.base = "https://api.eu.lever.co" if eu else "https://api.lever.co"

    def list_postings(self, client, state):
        data = client.get_json(f"{self.base}/v0/postings/{self.slug}?mode=json")
        out = []
        for j in data:
            r = self.parse_raw(j)
            r["_id"] = str(j["id"])
            out.append(r)
        return self._result(out)

    def parse_raw(self, j, url=None):
        cat = j.get("categories") or {}
        labels = cat.get("allLocations") or [cat.get("location") or ""]
        locs = [loc(x) for x in labels if x]
        ctry = (j.get("country") or "").upper()       # ISO code of the posting's primary location
        if ctry == "SG" and not any(l["country"] == "SG" for l in locs):
            locs.append(loc(labels[0] if labels and labels[0] else "Singapore", country="SG"))   # "Alexandra Road"
        elif ctry and not any(l["country"] for l in locs):     # "Remote", "Bay Area": the code says the country
            name = COUNTRY_LABEL.get(ctry, ctry)
            locs = [loc(f"{l['label']} - {name}" if _WORKPLACE_ONLY.match(l["label"]) else l["label"], country=ctry)
                    for l in locs] or [loc(name, country=ctry)]
        pay_notes, salary = lever_pay(j)
        desc = j.get("description") or ""
        for lst in j.get("lists") or []:
            desc += f"<h3>{htmllib.escape(lst.get('text', ''))}</h3><ul>{lst.get('content', '')}</ul>"
        desc += j.get("additional") or ""
        return make_record(
            title=j["text"], url=j.get("hostedUrl") or url, apply_url=j.get("applyUrl"),
            locations=locs, description_html=desc,
            posted_at=parse_date(j.get("createdAt")), raw=j, org=self.org or cat.get("team"),
            employment_type=norm_employment(cat.get("commitment")),
            workplace_type=norm_workplace(j.get("workplaceType")), notes_html=pay_notes, salary=salary)


_LEVER_PERIOD = {"per-year-salary": "year", "per-month-salary": "month", "per-hour-wage": "hour"}


def lever_pay(j):
    """salaryRange {min, max, currency, interval} (pay-transparency postings) and the free-text salaryDescription."""
    sr = j.get("salaryRange") or {}
    per = _LEVER_PERIOD.get(sr.get("interval"))
    salary = (sr.get("min"), sr["max"], sr.get("currency"), per) if sr.get("max") and per else None
    lines = []
    if salary:
        lo = f"{salary[0]:,.0f} - " if salary[0] else "up to "
        lines.append(f"{salary[2] or ''} {lo}{salary[1]:,.0f} per {per}".strip())
    desc = re.sub(r"<[^>]+>", " ", j.get("salaryDescriptionPlain") or j.get("salaryDescription") or "").strip()
    if desc:
        lines.append(re.sub(r"\s+", " ", desc)[:600])
    return pay_html(lines), salary


class SmartRecruiters(_Base):
    """api.smartrecruiters.com posting API — public, documented, no auth."""
    method = "SmartRecruiters 公开 Posting API（服务端按国家筛选，新职位再取 1 次详情）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1–2 +（新职位数）"

    def __init__(self, key, name, company_id, **kw):
        super().__init__(key, name, **kw)
        self.cid = company_id

    def list_postings(self, client, state):
        listings, offset, total = [], 0, None
        while True:
            data = client.get_json(f"https://api.smartrecruiters.com/v1/companies/{self.cid}/postings?"
                                   + urlencode({"country": "sg", "limit": 100, "offset": offset}))
            total = data.get("totalFound", 0)
            for j in data.get("content", []):
                listings.append(Listing(str(j["id"]), f"https://jobs.smartrecruiters.com/{self.cid}/{j['id']}",
                                        lastmod=j.get("releasedDate"), title_hint=j.get("name")))
            offset += 100
            if offset >= total or not data.get("content"):
                break
        return ListingResult(listings, complete=True, scope_total=total)

    def fetch_detail(self, client, listing):
        j = client.get_json(f"https://api.smartrecruiters.com/v1/companies/{self.cid}/postings/{listing.external_id}")
        return self.parse_raw(j, listing.url)

    def parse_raw(self, j, url=None):
        l = j.get("location") or {}
        secs = (j.get("jobAd") or {}).get("sections") or {}
        desc = "".join(f"<h3>{htmllib.escape(s.get('title') or '')}</h3>{s.get('text') or ''}"
                       for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                       for s in [secs.get(k) or {}] if s.get("text"))
        return make_record(
            title=j.get("name"), url=j.get("postingUrl") or url, apply_url=j.get("applyUrl"),
            locations=[loc(", ".join(x for x in (l.get("city"), l.get("country", "").upper()) if x),
                           city=l.get("city"), country=(l.get("country") or "").upper() or None)],
            description_html=desc, posted_at=parse_date(j.get("releasedDate")), raw=j,
            org=self.org or (j.get("department") or {}).get("label"),
            employment_type=norm_employment((j.get("typeOfEmployment") or {}).get("label")),
            workplace_type="remote" if l.get("remote") else None, requisition_id=j.get("refNumber"))


# Workday paths end in "<Title-Slug>_<REQ>[-n]", e.g. "/job/Singapore/AI-Compute-Intern_R108149",
# "..._JR2022227-1" or (GXS) "..._R-2026-11-102028". The trailing token is stable when the title is
# edited; one requisition can carry several postings (-1, -2 ...), so that suffix stays part of the id.
WORKDAY_ID = re.compile(r"_([A-Za-z]*-?\d[A-Za-z0-9-]*)$")
POSTING_SUFFIX = re.compile(r"-\d{1,2}$")      # "-1", "-2": a requisition's n-th posting (not "-102028")


def workday_ids(path: str):
    """-> (external_id, requisition_id) from a Workday externalPath / job URL."""
    tail = path.rstrip("/").rsplit("/", 1)[-1]
    m = WORKDAY_ID.search(tail)
    ext = m.group(1) if m else tail
    return ext, POSTING_SUFFIX.sub("", ext)


class Workday(_Base):
    """A Workday career site's own JSON endpoints (/wday/cxs/...), the ones its page calls.

    Not a documented public API, but unauthenticated and the standard way every
    Workday career site loads. Server-side country filter; detail only for new postings.
    """
    kind = "workday"
    method = "Workday 招聘站自带的 JSON 接口（服务端筛新加坡，每页 20 条；只对新职位取详情）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/20⌉ +（新职位数）"
    id_pattern = r"[A-Za-z]*-?\d[A-Za-z0-9-]*"

    def __init__(self, key, name, host, tenant, site, facets, **kw):
        super().__init__(key, name, **kw)
        self.host, self.tenant, self.site, self.facets = host, tenant, site, facets
        self.api = f"https://{host}/wday/cxs/{tenant}/{site}"

    def list_postings(self, client, state):
        listings, offset, total = [], 0, None
        while True:
            data = client.post_json(f"{self.api}/jobs", {
                "appliedFacets": self.facets, "limit": 20, "offset": offset, "searchText": ""})
            if total is None:
                total = data.get("total", 0)
            posts = data.get("jobPostings") or []
            for p in posts:
                path = p.get("externalPath")
                if not path:
                    continue
                ext, _ = workday_ids(path)
                listings.append(Listing(ext, f"https://{self.host}/en-US/{self.site}{path}",
                                        title_hint=p.get("title")))
            offset += 20
            if not posts or offset >= total or offset >= 2000:
                break
        if total and len(listings) < total * 0.9:
            raise ParseError(f"Workday list incomplete: {len(listings)} of {total}")
        return ListingResult(listings, complete=True, scope_total=total)

    def fetch_detail(self, client, listing):
        path = listing.url.split(f"/{self.site}", 1)[1]
        r = client.get(f"{self.api}{path}", {"Accept": "application/json"})
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        j = (json.loads(r.body) or {}).get("jobPostingInfo") or {}
        if not j:
            return None
        return self.parse_raw(j, listing.url)

    def parse_raw(self, j, url=None):
        labels = [j.get("location") or ""] + list(j.get("additionalLocations") or [])
        country = ((j.get("country") or {}).get("descriptor") or "")
        locs = [loc(x) for x in labels if x]
        if locs and not locs[0]["country"] and country:
            locs[0] = loc(locs[0]["label"], country=loc(country)["country"])
        req = j.get("jobReqId")
        if not req:
            _, req = workday_ids(j.get("externalUrl") or url or "")
        return make_record(
            title=j.get("title"), url=j.get("externalUrl") or url, locations=locs,
            description_html=j.get("jobDescription"),
            posted_at=parse_date(j.get("startDate")) or relative_date(j.get("postedOn")), raw=j,
            org=self.org, requisition_id=req, employment_type=norm_employment(j.get("timeType")),
            workplace_type=norm_workplace(j.get("remoteType")))

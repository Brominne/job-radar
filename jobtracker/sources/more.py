"""Adapters added 2026-12 (research: docs/candidates-2026-12.md).

Eightfold (two API generations), Oracle Recruiting Cloud (HCM Candidate Experience REST),
Jibe (AMD), Workable job widget, Recruitee and Jane Street's own JSON. Each one uses the
JSON the company's own careers page loads, unauthenticated, robots.txt-allowed, and every
adapter exposes parse_raw(raw, url) so stored raw data can be re-parsed offline.
"""
from __future__ import annotations

import re
from urllib.parse import quote, urlencode

from . import Listing, ListingResult, ParseError
from .ats import _Base
from .common import WIDE_REGIONS, in_scope, loc, make_record, norm_employment, norm_workplace, parse_date, pay_html

MAX_PAGES = 60          # hard stop for any paginated list (a runaway loop is a bug, not a big employer)


def _first(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


class EightfoldApply(_Base):
    """Eightfold career site, /api/apply/v2 generation (HSBC, Millennium)."""
    kind = "eightfold"
    method = "Eightfold 招聘站自带的 JSON 接口（/api/apply/v2，服务端按新加坡筛选，每页 10 条；只对新职位或更新过的职位取详情）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/10⌉ +（新职位数）"
    id_pattern = r"\d+"

    def __init__(self, key, name, host, domain, **kw):
        super().__init__(key, name, **kw)
        self.host, self.domain = host, domain

    def list_postings(self, client, state):
        listings, start, total = [], 0, None
        for _ in range(MAX_PAGES):
            data = client.get_json(f"https://{self.host}/api/apply/v2/jobs?" + urlencode(
                {"domain": self.domain, "location": "Singapore", "start": start, "num": 10, "sort_by": "timestamp"}))
            if total is None:
                total = data.get("count") or 0
            pos = data.get("positions") or []
            for p in pos:
                if not in_scope([loc(x) for x in (p.get("locations") or [p.get("location") or ""])]):
                    continue            # location=Singapore is a radius search: drop Johor etc.
                listings.append(Listing(str(p["id"]), p.get("canonicalPositionUrl")
                                        or f"https://{self.host}/careers/job/{p['id']}",
                                        lastmod=str(p.get("t_update") or ""), title_hint=p.get("name")))
            start += 10
            if not pos or start >= total:
                break
        return ListingResult(listings, complete=True, scope_total=total)

    def fetch_detail(self, client, listing):
        r = client.get(f"https://{self.host}/api/apply/v2/jobs/{listing.external_id}?domain={self.domain}",
                       {"Accept": "application/json"})
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        import json
        return self.parse_raw(json.loads(r.body), listing.url)

    def parse_raw(self, j, url=None):
        fields = ((j.get("custom_JD") or {}).get("data_fields") or {})
        lo, hi = _first(fields.get("minSalFormatted")), _first(fields.get("maxSalFormatted"))
        pay = pay_html([f"Salary: {lo} - {hi}"] if lo and hi else [])
        return make_record(
            title=j.get("posting_name") or j.get("name"), url=j.get("canonicalPositionUrl") or url,
            locations=[loc(x) for x in (j.get("locations") or [j.get("location") or ""]) if x],
            description_html=j.get("job_description"), notes_html=pay,
            posted_at=parse_date(j.get("t_create")), updated_at=parse_date(j.get("t_update")), raw=j,
            org=self.org or j.get("business_unit") or j.get("department"),
            requisition_id=j.get("display_job_id"), employment_type=norm_employment(_first(fields.get("jobType"))),
            workplace_type=norm_workplace(j.get("work_location_option")))


class EightfoldPcsx(_Base):
    """Eightfold career site, /api/pcsx generation (Qualcomm, Autodesk)."""
    kind = "eightfold"
    method = "Eightfold 招聘站自带的 JSON 接口（/api/pcsx，服务端按新加坡筛选，每页 10 条；只对新职位取详情）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/10⌉ +（新职位数）"
    id_pattern = r"\d+"

    def __init__(self, key, name, host, domain, **kw):
        super().__init__(key, name, **kw)
        self.host, self.domain = host, domain

    def list_postings(self, client, state):
        listings, start, total = [], 0, None
        for _ in range(MAX_PAGES):
            data = (client.get_json(f"https://{self.host}/api/pcsx/search?" + urlencode(
                {"domain": self.domain, "query": "", "location": "Singapore", "start": start,
                 "sort_by": "timestamp"})).get("data") or {})
            if total is None:
                total = data.get("count") or 0
            pos = data.get("positions") or []
            for p in pos:
                labels = (p.get("standardizedLocations") or []) + (p.get("locations") or [])
                if not in_scope([loc(x) for x in labels]):
                    continue
                listings.append(Listing(str(p["id"]), f"https://{self.host}{p.get('positionUrl') or '/careers/job/' + str(p['id'])}",
                                        lastmod=str(p.get("postedTs") or ""), title_hint=p.get("name")))
            start += len(pos) or 10
            if not pos or start >= total:
                break
        return ListingResult(listings, complete=True, scope_total=total)

    def fetch_detail(self, client, listing):
        r = client.get(f"https://{self.host}/api/pcsx/position_details?" + urlencode(
            {"position_id": listing.external_id, "domain": self.domain, "hl": "en"}), {"Accept": "application/json"})
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        import json
        d = (json.loads(r.body) or {}).get("data")
        return self.parse_raw(d, listing.url) if d else None

    def parse_raw(self, j, url=None):
        labels = list(j.get("locations") or [])
        if not in_scope([loc(x) for x in labels]):
            labels += [x for x in (j.get("standardizedLocations") or []) if "singapore" in x.lower()]
        return make_record(
            title=j.get("name"), url=j.get("publicUrl") or url,
            locations=[loc(x) for x in labels if x], description_html=j.get("jobDescription"),
            posted_at=parse_date(j.get("postedTs") or j.get("creationTs")), raw=j,
            org=self.org or j.get("department"), requisition_id=j.get("displayJobId"),
            workplace_type=norm_workplace(j.get("workLocationOption")))


_ORA_WORKPLACE = {"ORA_REMOTE": "remote", "ORA_HYBRID": "hybrid", "ORA_ON_SITE": "onsite", "ORA_ONSITE": "onsite"}


class OracleHCM(_Base):
    """Oracle Recruiting Cloud: the Candidate Experience page's documented hcmRestApi resources (Dell)."""
    kind = "oracle"
    method = "Oracle Recruiting Cloud 招聘页使用的公开 REST 接口（服务端按新加坡地点筛选，每页 25 条；只对新职位取详情）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/25⌉ +（新职位数）"
    id_pattern = r"[A-Za-z]*\d+"

    def __init__(self, key, name, host, site_number, site_path, location_id, **kw):
        super().__init__(key, name, **kw)
        self.host, self.site, self.site_path, self.location_id = host, site_number, site_path, location_id
        self.base = f"https://{host}/hcmRestApi/resources/latest"

    def _job_url(self, rid):
        return f"https://{self.host}/hcmUI/CandidateExperience/en/sites/{self.site_path}/job/{rid}"

    def list_postings(self, client, state):
        listings, offset, total = [], 0, None
        for _ in range(MAX_PAGES):
            finder = (f"findReqs;siteNumber={self.site},limit=25,offset={offset},"
                      f"locationId={self.location_id},sortBy=POSTING_DATES_DESC")
            data = client.get_json(f"{self.base}/recruitingCEJobRequisitions?onlyData=true"
                                   f"&expand=requisitionList.secondaryLocations&finder={finder}")
            item = (data.get("items") or [{}])[0]
            if total is None:
                total = item.get("TotalJobsCount") or 0
            reqs = item.get("requisitionList") or []
            for q in reqs:
                listings.append(Listing(str(q["Id"]), self._job_url(q["Id"]), lastmod=q.get("PostedDate"),
                                        title_hint=q.get("Title")))
            offset += 25
            if not reqs or offset >= total:
                break
        return ListingResult(listings, complete=True, scope_total=total)

    def fetch_detail(self, client, listing):
        finder = quote(f'ById;Id="{listing.external_id}",siteNumber={self.site}', safe=";=,")
        data = client.get_json(f"{self.base}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
                               f"&finder={finder}")
        items = data.get("items") or []
        return self.parse_raw(items[0], listing.url) if items else None

    def parse_raw(self, j, url=None):
        locs = [loc(j.get("PrimaryLocation") or "", country=j.get("PrimaryLocationCountry"))]
        for s in j.get("secondaryLocations") or []:
            locs.append(loc(s.get("Name") or "", country=s.get("CountryCode")))
        desc = "".join(x for x in (j.get("ExternalDescriptionStr"), j.get("ExternalResponsibilitiesStr"),
                                   j.get("ExternalQualificationsStr")) if x)
        return make_record(
            title=j.get("Title"), url=url or self._job_url(j.get("Id")), locations=[l for l in locs if l["label"]],
            description_html=desc, notes_html=j.get("CorporateDescriptionStr"),
            posted_at=parse_date(j.get("ExternalPostedStartDate")), raw=j, org=self.org,
            requisition_id=j.get("Id"), employment_type=norm_employment(j.get("JobSchedule")),
            workplace_type=_ORA_WORKPLACE.get(j.get("WorkplaceTypeCode") or "")
            or norm_workplace(j.get("WorkplaceType")))


_JIBE_PAY = re.compile(r"^\s*([A-Z]{3})\s*\$?\s*([\d,]+(?:\.\d+)?)\s*/\s*(Yr|Mo|Hr)", re.I)
_PER = {"yr": "year", "mo": "month", "hr": "hour"}


class Jibe(_Base):
    """Jibe careers site JSON (/api/jobs), iCIMS behind it (AMD). The list carries the full JD."""
    kind = "jibe"
    method = "Jibe 招聘站自带的 JSON 接口（服务端按国家筛选，每页 100 条，含 JD）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/100⌉"
    id_pattern = r"[\w-]+"

    def __init__(self, key, name, host, country="Singapore", salary_tags=None, **kw):
        super().__init__(key, name, **kw)
        self.host, self.country, self.salary_tags = host, country, salary_tags

    def list_postings(self, client, state):
        out, page, total = [], 1, None
        for _ in range(MAX_PAGES):
            data = client.get_json(f"https://{self.host}/api/jobs?" + urlencode(
                {"country": self.country, "page": page, "limit": 100, "sortBy": "posted_date",
                 "descending": "true", "internal": "false"}))
            if total is None:
                total = data.get("totalCount") or 0
            jobs = data.get("jobs") or []
            for j in jobs:
                d = j.get("data") or {}
                r = self.parse_raw(d)
                r["_id"] = str(d.get("req_id") or d.get("slug"))
                out.append(r)
            page += 1
            if not jobs or len(out) >= total:
                break
        return self._result(out, total)

    def _salary(self, d):
        if not self.salary_tags:
            return None, None
        vals = []
        for t in self.salary_tags:
            m = _JIBE_PAY.match(str(_first(d.get(t)) or ""))
            if not m:
                return None, None
            vals.append((m.group(1).upper(), float(m.group(2).replace(",", "")), _PER[m.group(3).lower()]))
        (c1, lo, p1), (c2, hi, p2) = vals
        if c1 != c2 or p1 != p2 or hi <= 0 or lo > hi:
            return None, None
        line = f"Salary range: {c1} {lo:,.0f} - {hi:,.0f} per {p1}"
        return (int(lo) if lo else None, int(hi), c1, p1), pay_html([line])

    def parse_raw(self, d, url=None):
        salary, pay = self._salary(d)
        desc = "".join(x for x in (d.get("description"), d.get("responsibilities"), d.get("qualifications")) if x)
        cat = (d.get("categories") or [{}])[0].get("name") if d.get("categories") else None
        return make_record(
            title=d.get("title"), url=((d.get("meta_data") or {}).get("canonical_url")
                                       or f"https://{self.host}/jobs/{d.get('slug')}"),
            apply_url=d.get("apply_url"),
            locations=[loc(d.get("full_location") or d.get("location_name") or "", city=d.get("city"),
                           country=d.get("country_code"))],
            description_html=desc, notes_html=pay, salary=salary,
            posted_at=parse_date(d.get("posted_date")), updated_at=parse_date(d.get("update_date")), raw=d,
            org=self.org or d.get("department") or cat, requisition_id=d.get("req_id"),
            employment_type=norm_employment(d.get("employment_type")))


class Workable(_Base):
    """Workable's public job-widget feed (apply.workable.com/api/v1/widget/accounts/{account})."""
    regions = WIDE_REGIONS
    kind = "workable"
    method = "Workable 公开职位小部件接口（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"[A-Za-z0-9]+"

    def __init__(self, key, name, account, **kw):
        super().__init__(key, name, **kw)
        self.account = account

    def list_postings(self, client, state):
        data = client.get_json(f"https://apply.workable.com/api/v1/widget/accounts/{self.account}?details=true")
        out = []
        for j in data.get("jobs") or []:
            r = self.parse_raw(j)
            r["_id"] = str(j["shortcode"])
            out.append(r)
        return self._result(out)

    def parse_raw(self, j, url=None):
        locs = [loc(", ".join(x for x in (l.get("city"), l.get("country")) if x), city=l.get("city"),
                    region=l.get("region"), country=l.get("countryCode"))
                for l in (j.get("locations") or []) if not l.get("hidden")]
        if not locs:
            locs = [loc(", ".join(x for x in (j.get("city"), j.get("country")) if x), city=j.get("city"))]
        return make_record(
            title=j.get("title"), url=j.get("url") or url, apply_url=j.get("application_url"),
            locations=[l for l in locs if l["label"]], description_html=j.get("description"),
            posted_at=parse_date(j.get("published_on") or j.get("created_at")), raw=j,
            org=self.org or j.get("department"), employment_type=norm_employment(j.get("employment_type")),
            workplace_type="remote" if j.get("telecommuting") else None)


_RECRUITEE_EMP = {"fulltime": "full_time", "fulltime_permanent": "full_time", "fulltime_fixed_term": "contract",
                  "parttime": "part_time", "parttime_permanent": "part_time", "parttime_fixed_term": "contract",
                  "internship": "intern", "freelance": "contract", "temporary": "temporary", "traineeship": "intern"}


class Recruitee(_Base):
    """Recruitee's public careers-site API ({site}/api/offers/)."""
    regions = WIDE_REGIONS
    kind = "recruitee"
    method = "Recruitee 公开招聘站接口（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"\d+"

    def __init__(self, key, name, site, **kw):
        super().__init__(key, name, **kw)
        self.site = site.rstrip("/")

    def list_postings(self, client, state):
        data = client.get_json(f"{self.site}/api/offers/")
        out = []
        for j in data.get("offers") or []:
            if j.get("status") not in (None, "published"):
                continue
            r = self.parse_raw(j)
            r["_id"] = str(j["id"])
            out.append(r)
        return self._result(out)

    def parse_raw(self, j, url=None):
        locs = [loc(", ".join(x for x in (l.get("city"), l.get("country")) if x), city=l.get("city"),
                    region=l.get("state"), country=l.get("country_code")) for l in (j.get("locations") or [])]
        if not locs:
            locs = [loc(j.get("location") or "", city=j.get("city"), country=j.get("country_code"))]
        sal = j.get("salary") or {}
        salary, pay = None, None
        if sal.get("max"):
            try:
                lo, hi = float(sal.get("min") or 0) or None, float(sal["max"])
                per = {"year": "year", "month": "month", "hour": "hour"}.get(sal.get("period"))
                salary = (int(lo) if lo else None, int(hi), sal.get("currency"), per)
                pay = pay_html([f"Salary: {sal.get('currency') or ''} {sal.get('min') or ''} - {sal['max']}"
                                + (f" per {per}" if per else "")])
            except (TypeError, ValueError):
                pass
        wt = "remote" if j.get("remote") else "hybrid" if j.get("hybrid") else "onsite" if j.get("on_site") else None
        return make_record(
            title=j.get("title"), url=j.get("careers_url") or url, apply_url=j.get("careers_apply_url"),
            locations=[l for l in locs if l["label"]],
            description_html="".join(x for x in (j.get("description"), j.get("requirements")) if x),
            notes_html=pay, salary=salary if salary and salary[3] else None,
            posted_at=parse_date((j.get("published_at") or j.get("created_at") or "").replace(" UTC", "")),
            raw=j, org=self.org or j.get("department"),
            employment_type=_RECRUITEE_EMP.get(j.get("employment_type_code") or "")
            or norm_employment(j.get("employment_type_code")), workplace_type=wt)


_JS_CITY = {"SGP": "Singapore", "HKG": "Hong Kong", "LDN": "London", "NYC": "New York", "AMS": "Amsterdam"}
_JS_COUNTRY = {"SGP": "SG", "NYC": "US"}     # offices in the crawled regions


class JaneStreet(_Base):
    """Jane Street's own careers data file (www.janestreet.com/jobs/main.json, every role with its JD)."""
    kind = "site"
    method = "招聘页自用的静态 JSON（1 个请求取全部职位和 JD，按城市代码 SGP 筛选；没有发布时间，用首次发现时间）"
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"\d+"
    regions = WIDE_REGIONS

    def list_postings(self, client, state):
        data = client.get_json("https://www.janestreet.com/jobs/main.json")
        if not isinstance(data, list) or not data:
            raise ParseError("Jane Street jobs file is empty or changed shape")
        out = []
        for j in data:
            if j.get("city") not in _JS_COUNTRY:
                continue           # match the code, not text: HKG roles mention Singapore
            r = self.parse_raw(j)
            r["_id"] = str(j["id"])
            out.append(r)
        return self._result(out)

    def parse_raw(self, j, url=None):
        city = _JS_CITY.get(j.get("city"), j.get("city") or "")
        lo, hi = j.get("min_salary"), j.get("max_salary")
        pay = pay_html([f"Salary: {lo} - {hi}"] if lo and hi else [])
        avail = j.get("availability") or ""
        return make_record(
            title=j.get("position"), url=f"https://www.janestreet.com/join-jane-street/position/{j['id']}/",
            locations=[loc(city, country=_JS_COUNTRY.get(j.get("city")))],
            description_html=j.get("overview"), notes_html=pay, raw=j,
            org=self.org or j.get("team") or j.get("category"),
            employment_type=norm_employment(avail) or ("intern" if "intern" in avail.lower() else None),
            posted_at_basis="first_seen")

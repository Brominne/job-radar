"""Adapters for companies with their own (non-ATS-standard) career systems.

Each one uses only a plain, unauthenticated JSON source that the company's own
careers page uses, and that robots.txt allows. Research notes: docs/sources.md.
"""
from __future__ import annotations

import json
import re

from . import Listing, ListingResult, ParseError
from .common import in_scope, loc, make_record, norm_employment, norm_workplace, parse_date, text_to_html


def _br_html(s: str | None):
    """Amazon-style '<br/>'-separated text (with '- ' bullets) -> HTML."""
    if not s:
        return None
    return text_to_html(re.sub(r"<br\s*/?>", "\n", s))


class Amazon:
    """amazon.jobs search.json — the endpoint the amazon.jobs search page itself uses.

    Server-side Singapore filter; 100 per page, full JD in the list.
    """
    key, name, kind = "amazon", "Amazon / AWS", "amazon-jobs"
    method = "amazon.jobs 搜索页自用的 search.json（服务端筛新加坡，每页 100 条，含完整 JD）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈新加坡职位数/100⌉（约 2 个）"
    API = "https://www.amazon.jobs/en/search.json?normalized_country_code%5B%5D=SGP&result_limit=100&sort=recent&offset={}"

    def list_postings(self, client, state):
        listings, offset, hits = [], 0, None
        while True:
            data = client.get_json(self.API.format(offset))
            if hits is None:
                hits = data.get("hits", 0)
            jobs = data.get("jobs") or []
            for j in jobs:
                rec = self.parse(j)
                listings.append(Listing(rec["_id"], rec["url"], title_hint=rec["title"], record=rec))
            offset += 100
            if not jobs or offset >= hits or offset >= 1000:
                break
        if hits and len(listings) < hits * 0.9:
            raise ParseError(f"amazon list incomplete: {len(listings)} of {hits}")
        return ListingResult(listings, complete=True, scope_total=hits)

    id_pattern = r"\d+"

    def parse_raw(self, raw, url=None):
        return self.parse(raw)

    @staticmethod
    def parse(j):
        locs, wtypes = [], []
        for raw in j.get("locations") or []:
            try:
                d = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                continue
            wtypes.append(d.get("type"))
            city = d.get("city") or ""
            iso3 = d.get("normalizedCountryCode") or d.get("countryIso3a") or ""
            country = {"SGP": "SG"}.get(iso3) or loc(d.get("countryName") or iso3)["country"]
            cname = d.get("countryName") or ("Singapore" if iso3 == "SGP" else iso3)
            label = cname if (city or "").lower() == cname.lower() else ", ".join(x for x in (city, cname) if x)
            locs.append(loc(label, city=city, country=country))
        if not locs:
            locs = [loc(j.get("location") or "", country="SG" if j.get("country_code") == "SGP" else None)]
        bc = (j.get("business_category") or "").lower()
        rec = make_record(
            title=j.get("title"), url="https://www.amazon.jobs" + (j.get("job_path") or ""),
            apply_url=j.get("url_next_step"), locations=locs,
            description_html=_br_html(j.get("description")),
            min_quals=_br_html(j.get("basic_qualifications")),
            pref_quals=_br_html(j.get("preferred_qualifications")),
            posted_at=parse_date(j.get("posted_date")), raw=j,
            org="AWS" if bc == "aws" else (j.get("company_name") or j.get("job_category")),
            requisition_id=j.get("id_icims"),
            employment_type=norm_employment(j.get("job_schedule_type")),
            workplace_type=norm_workplace(next((w for w in wtypes if w), None)))
        rec["_id"] = str(j.get("id_icims") or j.get("id"))
        return rec


class Salesforce:
    """Static JSON exports of Salesforce's Workday job report, served from their CDN
    and loaded by salesforce.com/company/careers/jobs/.

    jobs_1.json: every job, JD only on the newest 20 (~190 KB gzipped, ETag).
    jobs_2.json: every job with JD (~2.5 MB gzipped) — fetched only when a new
    Singapore job arrives without a JD.
    """
    key, name, kind = "salesforce", "Salesforce", "salesforce-feed"
    method = "salesforce.com 招聘页自用的 CDN 静态 JSON（jobs_1 带 ETag；有新职位缺 JD 时才取 jobs_2）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1（无变化时返回 304）；有新职位时 2"
    FEED1 = "https://a.sfdcstatic.com/digital/xsf/careers/prod/jobs_1.json"
    FEED2 = "https://a.sfdcstatic.com/digital/xsf/careers/prod/jobs_2.json"

    def list_postings(self, client, state):
        headers = {"If-None-Match": state["etag"]} if state.get("etag") else {}
        r = client.get(self.FEED1, {"Accept": "application/json", **headers})
        if r.status == 304:
            return None
        if r.status != 200:
            raise ParseError(f"jobs_1 HTTP {r.status}")
        entries = (json.loads(r.body) or {}).get("Report_Entry") or []
        if len(entries) < 100:
            raise ParseError(f"jobs_1 suspiciously small ({len(entries)})")
        sg = [e for e in entries if any("singapore" in (c or "").lower() for c in e.get("Countries") or [])]
        have = set(state.get("have_desc", []))
        missing = [e for e in sg if not e.get("Job_Description") and e["Job_Requisition_Ref_ID"] not in have]
        if missing:
            r2 = client.get(self.FEED2, {"Accept": "application/json"})
            if r2.status == 200:
                full = {e.get("Job_Requisition_Ref_ID"): e for e in (json.loads(r2.body) or {}).get("Report_Entry") or []}
                sg = [full.get(e["Job_Requisition_Ref_ID"], e) for e in sg]
        listings = []
        for e in sg:
            jid = e["Job_Requisition_Ref_ID"]
            url = e.get("External_Job_Posting_Site") or ""
            if e.get("Job_Description"):
                rec = self.parse(e)
                listings.append(Listing(jid, url, title_hint=e.get("Job_Posting_Title"), record=rec))
                have.add(jid)
            else:
                # Known job, JD already stored: just confirm it is still listed.
                listings.append(Listing(jid, url, title_hint=e.get("Job_Posting_Title")))
        state["etag"] = r.headers.get("Etag")
        state["have_desc"] = sorted(have & {e["Job_Requisition_Ref_ID"] for e in sg})
        return ListingResult(listings, complete=True, scope_total=len(sg))

    id_pattern = r"JR\d+"

    def parse_raw(self, raw, url=None):
        return self.parse(raw)

    @staticmethod
    def parse(e):
        labels = list(e.get("Locations") or []) or [e.get("Job_Requisition_Primary_Location") or ""]
        locs = [loc(x) for x in labels if x]
        if not any(l["country"] == "SG" for l in locs):
            locs.append(loc("Singapore"))
        emp = norm_employment(e.get("Employee_Type")) if "intern" in str(e.get("Employee_Type") or "").lower() \
            else norm_employment(e.get("Time_Type") or e.get("Employee_Type"))
        return make_record(
            title=e.get("Job_Posting_Title"), url=e.get("External_Job_Posting_Site"), locations=locs,
            description_html=e.get("Job_Description"), posted_at=parse_date(e.get("External_Job_Posting_Start_Date")),
            raw=e, org=e.get("Job_Family_Group"), requisition_id=e.get("Job_Requisition_Ref_ID"),
            employment_type=emp)

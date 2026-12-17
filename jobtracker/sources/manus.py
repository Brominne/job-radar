"""Manus (careers.manus.im): the careers app's own public query, plain GET, no login or token.

GET /api/trpc/applications.publicJobs?input={"json":{"locale":"en"}} returns every posting
with the full JD (HTML). robots.txt allows it. There is no posted date (first-seen stands in).
Postings list their cities as plain names ("Singapore", "Beijing"); keep the Singapore ones.
"""
from __future__ import annotations

import json
from urllib.parse import quote

from . import Listing, ListingResult, ParseError
from .common import in_scope, loc, make_record, norm_employment

_TYPES = {"全职": "full_time", "实习": "intern", "兼职": "part_time"}


class Manus:
    key, name, kind = "manus", "Manus", "manus-api"
    method = "careers.manus.im 招聘页自用的公开接口（applications.publicJobs，1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）；接口没有发布时间，用首次发现时间代替"
    requests_per_run = "1"
    id_pattern = r"[0-9a-f-]{36}"
    API = "https://careers.manus.im/api/trpc/applications.publicJobs?input=" + quote(json.dumps({"json": {"locale": "en"}}))

    def list_postings(self, client, state):
        data = client.get_json(self.API)
        jobs = ((data.get("result") or {}).get("data") or {}).get("json")
        if not isinstance(jobs, list) or not jobs:
            raise ParseError(f"manus: unexpected response {str(data)[:200]}")
        listings = []
        for j in jobs:
            rec = self.parse_raw(j)
            if in_scope(rec["locations"]):
                listings.append(Listing(str(j["id"]), rec["url"], title_hint=rec["title"], record=rec))
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def parse_raw(self, j, url=None):
        jid = str(j["id"])
        rtype = str(j.get("type") or "")
        emp = _TYPES.get(rtype) or norm_employment(rtype)
        return make_record(
            title=(j.get("title") or "").strip(), url=url or f"https://careers.manus.im/en/job/{jid}",
            apply_url=f"https://careers.manus.im/en/apply/{jid}",
            locations=[loc(x) for x in (j.get("locations") or []) if x], description_html=j.get("descriptionHtml"),
            summary=j.get("summary") or None, raw=j, org=j.get("category") or None,
            level=0 if emp == "intern" else None, employment_type=emp)

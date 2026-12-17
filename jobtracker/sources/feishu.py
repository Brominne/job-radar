"""Feishu Hire (飞书招聘) hosted career sites: https://<tenant>.jobs.feishu.cn/<portal>.

Feishu Hire is ByteDance's ATS. Its hosted career sites run the same job-post search API as
lifeattiktok.com (same fields, same city codes: Singapore = CT_163), and the list carries the
full JD and a real publish time, so one search call per portal is enough.

Unlike TikTok's public endpoint, a Feishu site wants the anti-CSRF token it hands to every
visitor: POST /api/v1/csrf/token returns it in the body (no login, no captcha, no signature),
and the search call sends it back as the x-csrf-token header and the atsx-csrf-token cookie.
Nothing is kept between runs. Using this visitor token was a deliberate choice (2026-12-01,
docs/sources.md). The sites have no robots.txt (404).

The career pages themselves are not served to a non-browser User-Agent (404 "no available
cache"), so posting links follow the sites' URL pattern /<portal>/position/<id>/detail.
Some companies serve the same site on their own domain (EcoFlow: jobs.ecoflow.com); pass domain=.
"""
from __future__ import annotations

from urllib.parse import quote

from . import Listing, ListingResult, ParseError
from .common import in_scope, loc, make_record, norm_employment, parse_date, text_to_html

SINGAPORE = "CT_163"


class FeishuHire:
    kind = "feishu"
    method = ("飞书招聘托管招聘站自用的 JSON 接口：先领访客 CSRF 令牌（不登录），再按新加坡（CT_163）在服务端筛选；"
              "列表里就有完整 JD 和发布时间")
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"\d{15,20}"
    PAGE = 100

    def __init__(self, key, name, tenant=None, portals=("global",), org=None, coverage=None, domain=None):
        """tenant: <tenant>.jobs.feishu.cn; domain: a company's own domain for the same site (e.g. jobs.ecoflow.com)."""
        self.key, self.name, self.org = key, name, org
        self.host = f"https://{domain}" if domain else f"https://{tenant}.jobs.feishu.cn"
        self.portals = tuple(portals)
        self.requests_per_run = f"{1 + len(self.portals)}（令牌 1 个 + {len(self.portals)} 个招聘入口各 1 页）"
        if coverage:
            self.coverage = coverage

    def _headers(self, portal, token=None):
        h = {"website-path": portal, "portal-channel": "saas-career", "portal-platform": "pc"}
        if token:
            h["x-csrf-token"] = token
            h["Cookie"] = "atsx-csrf-token=" + quote(token, safe="")
        return h

    def list_postings(self, client, state):
        data = client.post_json(self.host + "/api/v1/csrf/token", {"portal_entrance": 1},
                                self._headers(self.portals[0]))
        token = (data.get("data") or {}).get("token")
        if not token:
            raise ParseError(f"{self.key}: no csrf token in {str(data)[:200]}")

        listings, seen, notes = [], set(), []
        for portal in self.portals:
            offset, count, got = 0, None, 0
            while True:
                d = client.post_json(
                    self.host + "/api/v1/search/job/posts?portal_type=6&portal_entrance=1",
                    {"keyword": "", "limit": self.PAGE, "offset": offset, "location_code_list": [SINGAPORE],
                     "job_category_id_list": [], "tag_id_list": [], "subject_id_list": [], "recruitment_id_list": [],
                     "job_function_id_list": [], "storefront_id_list": [], "portal_type": 6, "portal_entrance": 1},
                    self._headers(portal, token))
                if d.get("code") not in (0, None):
                    raise ParseError(f"{self.key}/{portal} api code {d.get('code')}: {d.get('message')}")
                dd = d.get("data") or {}
                if count is None:
                    count = dd.get("count") or 0
                posts = dd.get("job_post_list") or []
                got += len(posts)
                for j in posts:
                    jid = str(j["id"])
                    if jid in seen:             # the same posting can be listed under several portals
                        continue
                    seen.add(jid)
                    rec = self.parse_raw(dict(j, _portal=portal))
                    if in_scope(rec["locations"]):   # the server filters too; never keep a non-Singapore posting
                        listings.append(Listing(jid, rec["url"], title_hint=rec["title"], record=rec))
                offset += self.PAGE
                if not posts or offset >= count or offset >= 2000:
                    break
            if count and got < count * 0.9:
                raise ParseError(f"{self.key}/{portal} list incomplete: {got} of {count}")
            notes.append(f"{portal} {count}")
        return ListingResult(listings, complete=True, scope_total=len(listings), note="，".join(notes))

    def parse_raw(self, j, url=None):
        jid = str(j["id"])
        portal = j.get("_portal") or self.portals[0]
        cities = j.get("city_list") or ([j["city_info"]] if j.get("city_info") else [])
        locs = [loc(c.get("en_name") or c.get("name") or "", country="SG" if c.get("code") == SINGAPORE else None)
                for c in cities]
        cat = j.get("job_category") or {}
        rt = j.get("recruit_type") or {}
        rtype = rt.get("en_name") or rt.get("name") or ""
        return make_record(
            title=(j.get("title") or "").strip(), url=url or f"{self.host}/{portal}/position/{jid}/detail",
            locations=[l for l in locs if l["label"]],
            description_html=text_to_html(j.get("description")), min_quals=text_to_html(j.get("requirement")),
            posted_at=parse_date(j.get("publish_time")), raw=j,
            org=self.org or (cat.get("parent") or {}).get("en_name") or cat.get("en_name") or cat.get("name"),
            level=0 if "intern" in rtype.lower() or "实习" in rtype else None,
            requisition_id=j.get("code"), employment_type=norm_employment(rtype))

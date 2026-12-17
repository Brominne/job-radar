"""Adapters for Asian tech companies' own career systems (TikTok, Sea, Grab, Garena).

Each one uses only a plain, unauthenticated source that the company's own
careers page uses, and that robots.txt allows. Research notes: docs/sources.md.
"""
from __future__ import annotations

import json
import re
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

from . import Listing, ListingResult, ParseError
from .common import iso, loc, make_record, norm_employment, norm_workplace, parse_date, text_to_html


class TikTok:
    """lifeattiktok.com's own search API (api.lifeattiktok.com), plain POST, no tokens.

    Server-side Singapore filter (CT_163), 100 per page, full JD (plain text) in the list.
    The API has no posted date: a job id's upper 32 bits are its creation time
    (inferred from the id format), used as an approximate date.
    """
    key, name, kind = "tiktok", "TikTok", "tiktok-api"
    method = "lifeattiktok.com 搜索页自用的 JSON 接口（服务端筛新加坡，每页 100 条，含完整 JD）"
    coverage = "全部新加坡职位（完整）；发布时间由职位 ID 推算（近似）"
    requests_per_run = "⌈新加坡职位数/100⌉（约 8 个）"
    API = "https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts"

    def list_postings(self, client, state):
        listings, offset, total = [], 0, None
        while True:
            data = client.post_json(self.API, {
                "recruitment_id_list": [], "job_category_id_list": [], "subject_id_list": [],
                "location_code_list": ["CT_163"], "keyword": "", "limit": 100, "offset": offset,
            }, {"website-path": "tiktok"})
            if data.get("code") not in (0, None):
                raise ParseError(f"tiktok api code {data.get('code')}: {data.get('message')}")
            d = data.get("data") or {}
            if total is None:
                total = d.get("count", 0)
            posts = d.get("job_post_list") or []
            for j in posts:
                rec = self.parse(j)
                listings.append(Listing(rec["_id"], rec["url"], title_hint=rec["title"], record=rec))
            offset += 100
            if not posts or offset >= total or offset >= 3000:
                break
        if total and len(listings) < total * 0.9:
            raise ParseError(f"tiktok list incomplete: {len(listings)} of {total}")
        return ListingResult(listings, complete=True, scope_total=total)

    id_pattern = r"\d{15,20}"

    def parse_raw(self, raw, url=None):
        return self.parse(raw)

    @staticmethod
    def parse(j):
        jid = str(j["id"])
        city = j.get("city_info") or {}
        country = "SG" if city.get("code") == "CT_163" else None
        try:
            posted = parse_date(int(jid) >> 32)
        except ValueError:
            posted = None
        cat = j.get("job_category") or {}
        org = (cat.get("parent") or {}).get("en_name") or cat.get("en_name")
        rtype = ((j.get("recruit_type") or {}).get("en_name") or "").lower()
        rec = make_record(
            title=j.get("title") or "", url=f"https://lifeattiktok.com/search/{jid}",
            locations=[loc(city.get("en_name") or "", country=country)],
            description_html=text_to_html(j.get("description")), min_quals=text_to_html(j.get("requirement")),
            posted_at=posted, raw=j, org=org, level=0 if rtype == "intern" else None,
            posted_at_basis="derived_id" if posted else None, requisition_id=j.get("code"),
            employment_type=norm_employment(rtype))
        rec["_id"] = jid
        return rec


class Sea:
    """career.sea.com's own job-list API (Shopee, Monee, SPX, Sea), plain GET, no tokens.

    Server-side Singapore filter (city_ids=25), one request, full JD in the list.
    No posted date in the API (first-seen time stands in).
    """
    key, name, kind = "sea", "Sea（Shopee / Monee / SPX）", "sea-api"
    method = "career.sea.com 招聘页自用的 JSON 接口（服务端筛新加坡，1 个请求，含完整 JD）"
    coverage = "全部新加坡职位（完整）；接口不给发布时间，用首次发现时间代替；Garena 单独一个来源"
    requests_per_run = "1"
    API = "https://career.sea.com/api/user/job/list?externalEntityId=3&limit=1000&offset=0&postType=1&city_ids=25"
    BRANDS = {1: "Shopee", 2: "Monee", 3: "Sea", 5: "SPX Express"}

    def list_postings(self, client, state):
        data = client.get_json(self.API)
        d = data.get("data") or {}
        jobs, total = d.get("job_list") or [], d.get("total_count")
        if total is None:
            raise ParseError(f"sea api unexpected response: {str(data)[:200]}")
        if total and len(jobs) < total * 0.9:
            raise ParseError(f"sea list incomplete: {len(jobs)} of {total}")
        listings = []
        for j in jobs:
            rec = self.parse_raw(j)
            listings.append(Listing(str(j["id"]), rec["url"], title_hint=rec["title"], record=rec))
        return ListingResult(listings, complete=True, scope_total=total)

    id_pattern = r"\d+"

    def parse_raw(self, j, url=None):
        code = j.get("job_id") or str(j["id"])
        desc = "".join(f"<h3>{h}</h3>{j[k]}" for k, h in (
            ("job_description", "Job Description"), ("requirements", "Requirements"),
            ("sub_team_description", "About the Team")) if j.get(k))
        return make_record(
            title=j.get("job_name"), url=f"https://career.sea.com/position/{code}",
            locations=[loc("Singapore", country="SG")] if j.get("city_id") == 25 else [],
            description_html=desc, raw=j, org=self.BRANDS.get(j.get("external_entity_id")),
            requisition_id=j.get("job_id"))


class Grab:
    """grab.careers' public XML job feed (the site's 'Subscribe to RSS' link).

    One request returns every Grab job with full JD; filter to Singapore locally.
    (SmartRecruiters' API would be cleaner, but its robots.txt disallows it.)
    """
    key, name, kind = "grab", "Grab", "grab-feed"
    method = "grab.careers 官网公开的 XML 职位订阅源（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1（约 2.7 MB）"
    FEED = "https://www.grab.careers/en/jobs/xml/?rss=true"

    def list_postings(self, client, state):
        r = client.get(self.FEED, {"Accept": "application/xml"})
        if r.status != 200:
            raise ParseError(f"grab feed HTTP {r.status}")
        jobs = ET.fromstring(r.body).findall("job")
        if len(jobs) < 50:
            raise ParseError(f"grab feed suspiciously small ({len(jobs)})")

        listings = []
        for e in jobs:
            raw = {c.tag: (c.text or "").strip() for c in e}    # full element, description included
            if raw.get("country", "").lower() != "singapore":
                continue
            jid = raw.get("apijobid") or raw.get("referencenumber")
            rec = self.parse_raw(raw)
            listings.append(Listing(jid, rec["url"], title_hint=rec["title"], record=rec))
        return ListingResult(listings, complete=True, scope_total=len(listings))

    id_pattern = r"\d+|REF\w+"

    def parse_raw(self, raw, url=None):
        def d(s):
            try:
                return iso(parsedate_to_datetime(s)) if s else None
            except (TypeError, ValueError):
                return None

        city = raw.get("city") or ""
        label = "Singapore" if city.lower() in ("", "singapore") else f"{city}, Singapore"
        return make_record(
            title=raw.get("title"), url=raw.get("url") or url,
            locations=[loc(label, city=city or None, country="SG")],
            description_html=raw.get("description"), posted_at=d(raw.get("date")),
            updated_at=d(raw.get("lastactivitydate")), org=raw.get("category") or None,
            workplace_type=norm_workplace(raw.get("remotetype")), raw=raw,
            employment_type=norm_employment(raw.get("jobtype")),
            requisition_id=raw.get("referencenumber") or raw.get("requisitionid"))


_TOK = r'(?:"(?:[^"\\]|\\.)*"|[A-Za-z_$][\w$]*)'
_GARENA_JOB = re.compile(
    r'\{id:"(J\d+)",title:(' + _TOK + r'),tags:\{location:\[([^\]]*)\],jobCategory:\[([^\]]*)\],'
    r'jobType:\[([^\]]*)\]\}')


class Garena:
    """careers.garena.com: the server-rendered page embeds the whole job list in
    window.__NUXT__ (an IIFE whose arguments hold repeated values). One request.

    The list carries title, location, category and type only; the JD stays on
    the posting's own page (link).
    """
    key, name, kind = "garena", "Garena", "garena-page"
    method = "careers.garena.com 服务端渲染页面里内嵌的职位数据（1 个请求，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）；只有标题/类别/类型，没有 JD 正文（点链接看原文）"
    requests_per_run = "1"
    PAGE = "https://careers.garena.com/global/careers"

    def list_postings(self, client, state):
        r = client.get(self.PAGE)
        if r.status != 200:
            raise ParseError(f"garena HTTP {r.status}")
        m = re.search(r"window\.__NUXT__=\(function\(([^)]*)\)\{(.*)\}\((.*)\)\);?\s*</script>", r.text(), re.S)
        if not m:
            raise ParseError("garena: __NUXT__ blob not found (page format changed?)")
        env = dict(zip([p.strip() for p in m.group(1).split(",")], self._parse_args(m.group(3))))

        def val(tok):
            tok = tok.strip()
            if tok.startswith('"'):
                return json.loads(tok)
            return env.get(tok)

        def values(s):
            return [v for v in (val(x) for x in re.findall(_TOK, s)) if v]

        listings, seen = [], set()
        for jm in _GARENA_JOB.finditer(m.group(2)):
            jid = jm.group(1)
            if jid in seen:
                continue
            seen.add(jid)
            locs, cats, types = values(jm.group(3)), values(jm.group(4)), values(jm.group(5))
            if not any("singapore" in str(x).lower() for x in locs):
                continue
            title = val(jm.group(2)) or ""
            rec = self.parse_raw({"id": jid, "title": title, "location": locs, "jobCategory": cats,
                                  "jobType": types})
            listings.append(Listing(jid, rec["url"], title_hint=title, record=rec))
        if not seen:
            raise ParseError("garena: no jobs parsed from __NUXT__ (format changed?)")
        return ListingResult(listings, complete=True, scope_total=len(listings))

    id_pattern = r"J\d+"

    def parse_raw(self, raw, url=None):
        jid, types, cats = raw["id"], raw.get("jobType") or [], raw.get("jobCategory") or []
        return make_record(
            title=raw.get("title") or "", url=f"https://careers.garena.com/global/careers/{jid}",
            locations=[loc(str(x)) for x in raw.get("location") or []], org=", ".join(map(str, cats)) or None,
            level=0 if any("intern" in str(x).lower() for x in types) else None, raw=raw,
            summary=" · ".join(map(str, cats + types)) or None, requisition_id=jid,
            employment_type=next((e for e in (norm_employment(x) for x in types) if e), None))

    @staticmethod
    def _parse_args(s: str):
        """The IIFE arguments are JS literals; turn them into JSON and parse."""
        js = re.sub(r"\bvoid 0\b", "null", s)
        js = re.sub(r"(?<![\w\"])!0\b", "true", js)
        js = re.sub(r"(?<![\w\"])!1\b", "false", js)
        try:
            return json.loads("[" + js + "]")
        except ValueError as e:
            raise ParseError(f"garena: cannot parse __NUXT__ arguments: {e}")

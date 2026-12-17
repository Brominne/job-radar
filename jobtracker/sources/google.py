"""Google Careers — Singapore.

google.com/robots.txt disallows paging through search results
(/about/careers/applications/jobs/results?page=...). What is allowed and used:

  * /about/careers/applications/jobs/sitemap.xml — every open posting's id and
    lastmod (conditional request; 304 when unchanged). Used to notice postings
    that were taken down or edited.
  * the FIRST results page with a Singapore filter, newest first:
    /about/careers/applications/jobs/results/?location=Singapore&sort_by=date
    It embeds the 20 newest Singapore postings as full records (ds:1) plus the
    total count. Singapore gets far fewer than 20 new postings a day, so two
    runs a day see every new one.
  * a posting's detail page (ds:0) — only when its lastmod changed.

What this does not see: Singapore postings older than the newest 20 at the
time tracking started. Getting those needs a one-time pass over the sitemap
and detail pages (not done here).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from .. import textutil
from . import Listing, ListingResult, ParseError
from .common import PARSER_VERSION, slugify

SITEMAP = "https://www.google.com/about/careers/applications/jobs/sitemap.xml"
RESULTS_SG = "https://www.google.com/about/careers/applications/jobs/results/?location=Singapore&sort_by=date"
DETAIL = "https://www.google.com/about/careers/applications/jobs/results/{id}-{slug}/"
_LOC = re.compile(r"/jobs/results/(\d+)-([^/?#]+)")
_DS = re.compile(r"AF_initDataCallback\(\{key: '(ds:\d+)'.*?data:(.*?), sideChannel", re.S)


def _ts(v):
    """[seconds, nanos] -> ISO 8601 UTC."""
    if isinstance(v, list) and v and isinstance(v[0], int):
        return datetime.fromtimestamp(v[0], tz=timezone.utc).replace(microsecond=0) \
            .isoformat().replace("+00:00", "Z")
    return None


def _html(v):
    return v[1] if isinstance(v, list) and len(v) > 1 and isinstance(v[1], str) else None


def _get(rec, i):
    return rec[i] if len(rec) > i else None


def _blocks(html: str) -> dict:
    return {k: v for k, v in _DS.findall(html)}


class GoogleCareers:
    key = "google"
    name = "Google"
    kind = "google-careers"
    method = "sitemap（判断下架/更新，带 ETag）+ 新加坡筛选的搜索结果第一页（按时间倒序，20 条完整记录）；不翻页"
    coverage = "新发布的新加坡职位全部能看到（每次读最新 20 个）；开始跟踪之前就存在的老职位只覆盖一部分，补全需要一次性全量抓取"
    requests_per_run = "2 个 +（有更新的已跟踪职位数）"
    id_pattern = r"\d{10,20}"

    def list_postings(self, client, state: dict):
        # 1) sitemap: which postings still exist, and their lastmod
        alive, urls = None, {}
        headers = {}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("last_modified"):
            headers["If-Modified-Since"] = state["last_modified"]
        r = client.get(SITEMAP, headers)
        if r.status == 200:
            root = ET.fromstring(r.body)
            ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
            alive = {}
            for u in root.findall("s:url", ns):
                m = _LOC.search(u.findtext("s:loc", default="", namespaces=ns) or "")
                if m:
                    alive[m.group(1)] = u.findtext("s:lastmod", default=None, namespaces=ns)
                    urls[m.group(1)] = DETAIL.format(id=m.group(1), slug=m.group(2))
            if len(alive) < 100:
                raise ParseError(f"sitemap suspiciously small ({len(alive)} postings)")
            state["etag"] = r.headers.get("ETag")
            state["last_modified"] = r.headers.get("Last-Modified")
        elif r.status != 304:
            raise ParseError(f"sitemap HTTP {r.status}")

        # 2) newest Singapore postings, full records
        r = client.get(RESULTS_SG)
        if r.status != 200:
            raise ParseError(f"results HTTP {r.status}")
        b = _blocks(r.text())
        if "ds:1" not in b:
            raise ParseError("no ds:1 block on results page (format changed?)")
        data = json.loads(b["ds:1"])
        recs, total = (data[0] or []), (data[2] if len(data) > 2 else None)
        listings = []
        for rec in recs:
            jid = str(rec[0])
            url = urls.get(jid) or DETAIL.format(id=jid, slug=slugify(rec[1].split(",")[0]))
            listings.append(Listing(jid, url, lastmod=(alive or {}).get(jid), title_hint=rec[1],
                                    record=self.parse_record(rec, url)))
        res = ListingResult(listings, complete=False, alive=alive, scope_total=total)
        known_before = state.get("seen_ids", [])
        if known_before and recs and not any(str(x[0]) in known_before for x in recs):
            res.warnings.append("最新 20 个全是新职位，两次运行之间可能有遗漏")
        state["seen_ids"] = [str(x[0]) for x in recs]
        return res

    def fetch_detail(self, client, listing: Listing):
        r = client.get(listing.url)
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        b = _blocks(r.text())
        if "ds:0" not in b:
            raise ParseError("no ds:0 block (page format changed?)")
        data = json.loads(b["ds:0"])
        if not data:
            return None  # posting no longer exists
        rec = data[0]
        if not isinstance(rec, list) or str(rec[0]) != listing.external_id:
            raise ParseError("ds:0 record does not match the requested job")
        return self.parse_record(rec, listing.url)

    @staticmethod
    def parse_record(rec: list, url: str) -> dict:
        title = rec[1]
        quals = _html(_get(rec, 4)) or ""
        parts = re.split(r"<h3>\s*Preferred qualifications:?\s*</h3>", quals, maxsplit=1, flags=re.I)
        min_q = re.sub(r"<h3>\s*Minimum qualifications:?\s*</h3>", "", parts[0], flags=re.I).strip() or None
        pref_q = parts[1].strip() if len(parts) > 1 else None
        if not min_q:
            min_q = _html(_get(rec, 19))
        resp = _html(_get(rec, 3))
        about = _html(_get(rec, 10))
        notes = "".join(x for x in (_html(_get(rec, 18)), _html(_get(rec, 15))) if x) or None

        locations = []
        for loc in _get(rec, 9) or []:
            if isinstance(loc, list) and loc:
                locations.append({"label": loc[0], "city": _get(loc, 2), "region": _get(loc, 4),
                                  "country": _get(loc, 5)})
        loc_text = "; ".join(l["label"] for l in locations if l["label"])

        years = textutil.min_years(min_q)
        level = _get(rec, 20)
        if not isinstance(level, int):
            level = textutil.infer_level(title, years)
        elif textutil.infer_level(title, None) == 0:
            level = 0
        degrees = [d for d in (_get(rec, 11) or []) if isinstance(d, int)]

        plain_about = textutil.html_to_text(about)
        plain_all = "\n".join(textutil.html_to_text(x) for x in (resp, min_q, pref_q, about, notes) if x)
        smin, smax, scur, speriod = (textutil.parse_pay(plain_about + "\n" + textutil.html_to_text(notes))
                                     or (None, None, None, None))
        remote = int(bool(re.search(r"\bremote\b", loc_text, re.I))
                     or bool(re.search(r"remote (eligible|position|role)|eligible for remote", plain_all, re.I)))
        return {
            "title": title, "org": _get(rec, 7), "apply_url": _get(rec, 2), "url": url,
            "locations": locations, "locations_text": loc_text, "remote": remote,
            "level": level, "min_years": years, "degree": min(degrees) if degrees else None,
            "salary_min": smin, "salary_max": smax, "salary_currency": scur,
            "summary": textutil.summarize(resp, about),
            "responsibilities": resp, "min_quals": min_q, "pref_quals": pref_q, "about": about,
            "notes_html": notes,
            "posted_at": _ts(_get(rec, 12)), "updated_at": _ts(_get(rec, 14)) or _ts(_get(rec, 13)),
            "posted_at_basis": "source" if _ts(_get(rec, 12)) else None,
            "salary_period": speriod,
            "salary_basis": "stated" if smax else None,
            "requisition_id": None, "workplace_type": "remote" if remote else None,
            "employment_type": "intern" if level == 0 else None,
            "dedup_key": None, "parser_version": PARSER_VERSION,
            "tags": textutil.extract_tags(title, textutil.html_to_text(min_q), textutil.html_to_text(pref_q)),
            "body_text": plain_all,
            "raw": json.dumps(rec, ensure_ascii=False),
        }

    def parse_raw(self, raw, url=None):
        return self.parse_record(raw, url)

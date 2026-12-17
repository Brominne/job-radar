"""Adapters for the ATS products smaller companies use: Breezy HR, Teamtailor, BambooHR.

All three publish a company's job list without login, as a feature for embedding the
careers page (probe 2026-12-13, docs/sources.md):

    Breezy      {company}.breezy.hr/json            list (no JD) + job page /p/{friendly_id} for the JD
    Teamtailor  {careers site}/jobs.rss              one request, full JD and locations
    BambooHR    {company}.bamboohr.com/careers/list  list (no JD) + /careers/{id}/detail JSON

parse_raw() is a pure function over the stored raw dict (re-parse offline, tests/).
"""
from __future__ import annotations

import html as htmllib
import json
import re
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from . import Listing, ListingResult, ParseError
from .ats import _Base
from .common import WIDE_REGIONS, in_scope, iso, loc, make_record, norm_employment, parse_date


def _place(city=None, region=None, country=None, label=None):
    parts = [x.strip() for x in (city, region, country) if x and str(x).strip()]
    seen, uniq = set(), []
    for p in parts:                       # "Singapore, Singapore, Singapore" -> "Singapore"
        if p.lower() not in seen:
            seen.add(p.lower())
            uniq.append(p)
    return loc(label or ", ".join(uniq), city=(city or "").strip() or None, region=region)


class _InnerHTML(HTMLParser):
    """Inner HTML of the first element whose class list contains `cls`."""
    VOID = {"br", "img", "hr", "input", "meta", "link", "area", "base", "col", "source", "wbr"}

    def __init__(self, cls):
        super().__init__(convert_charrefs=False)
        self.cls, self.depth, self.out, self.done = cls, 0, [], False

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if self.depth:
            self.out.append(self.get_starttag_text())
            if tag not in self.VOID:
                self.depth += 1
        elif self.cls in (dict(attrs).get("class") or "").split():
            self.depth = 1

    def handle_endtag(self, tag):
        if self.done or not self.depth or tag in self.VOID:
            return
        self.depth -= 1
        if self.depth == 0:
            self.done = True
        else:
            self.out.append(f"</{tag}>")

    def handle_data(self, data):
        if self.depth and not self.done:
            self.out.append(data)

    def handle_entityref(self, name):
        self.handle_data(f"&{name};")

    def handle_charref(self, name):
        self.handle_data(f"&#{name};")


def inner_html(page: str, cls: str) -> str | None:
    p = _InnerHTML(cls)
    p.feed(page)
    return "".join(p.out).strip() or None


class Breezy(_Base):
    """Breezy HR public careers feed ({company}.breezy.hr/json); the JD is on each job page."""
    regions = WIDE_REGIONS
    kind = "breezy"
    method = "Breezy HR 公开职位列表 JSON（1 个请求）+ 新职位取 1 次职位页拿 JD"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1 +（新职位数）"
    id_pattern = r"[0-9a-f]{8,16}"

    def __init__(self, key, name, company, **kw):
        super().__init__(key, name, **kw)
        self.company = company
        self.base = f"https://{company}.breezy.hr"

    def _locs(self, j):
        out = []
        for l in (j.get("locations") or []) or [j.get("location") or {}]:
            if not l:
                continue
            c = l.get("country") or {}
            out.append(loc(l.get("name") or "", city=l.get("city"),
                           country=(c.get("id") or "").upper() or None))
        return out

    def list_postings(self, client, state):
        data = client.get_json(f"{self.base}/json")
        if not isinstance(data, list):
            raise ParseError("Breezy feed is not a list")
        self._items = {str(j["id"]): j for j in data}     # merged into raw by fetch_detail
        listings = [Listing(str(j["id"]), j.get("url") or f"{self.base}/p/{j['friendly_id']}",
                            lastmod=j.get("published_date"), title_hint=j.get("name"))
                    for j in data if in_scope(self._locs(j), self.regions)]
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        r = client.get(listing.url)
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        desc = inner_html(r.text(), "description")
        if not desc:
            raise ParseError("Breezy job page has no description block")
        items = getattr(self, "_items", None)
        if items is None or listing.external_id not in items:
            # backlog run (the crawler rebuilds listings from the database): one feed request per run
            data = client.get_json(f"{self.base}/json")
            self._items = items = {str(j["id"]): j for j in data} if isinstance(data, list) else {}
        if listing.external_id not in items:
            return None                                   # no longer in the feed: gone
        raw = dict(items[listing.external_id])
        raw["description_html"] = desc
        return self.parse_raw(raw, listing.url)

    def parse_raw(self, j, url=None):
        typ = (j.get("type") or {}).get("name") if isinstance(j.get("type"), dict) else j.get("type")
        remote = any((l or {}).get("is_remote") for l in (j.get("locations") or [j.get("location") or {}]))
        return make_record(
            title=j.get("name"), url=j.get("url") or url, locations=self._locs(j),
            description_html=j.get("description_html"), posted_at=parse_date(j.get("published_date")), raw=j,
            org=self.org or (j.get("department") if isinstance(j.get("department"), str) else None),
            employment_type=norm_employment(typ), workplace_type="remote" if remote else None)


_TT_ITEM = re.compile(r"<item>(.*?)</item>", re.S)


def _tag(block, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", block, re.S)
    if not m:
        return None
    v = m.group(1).strip()
    if v.startswith("<![CDATA[") and v.endswith("]]>"):
        return v[9:-3]
    return htmllib.unescape(v)


class Teamtailor(_Base):
    """Teamtailor careers-site RSS ({site}/jobs.rss): every published job with its JD and locations."""
    regions = WIDE_REGIONS
    kind = "teamtailor"
    method = "Teamtailor 招聘站 RSS（1 个请求取全部职位和 JD，本地筛新加坡）"
    coverage = "全部新加坡职位（完整）"
    id_pattern = r"\d+"

    def __init__(self, key, name, site, **kw):
        super().__init__(key, name, **kw)
        self.site = site.rstrip("/")

    def list_postings(self, client, state):
        r = client.get(f"{self.site}/jobs.rss", {"Accept": "application/rss+xml, application/xml"})
        if r.status != 200:
            raise ParseError(f"RSS HTTP {r.status}")
        text = r.text()
        if "<rss" not in text[:500]:
            raise ParseError("not an RSS feed")
        out = []
        for block in _TT_ITEM.findall(text):
            raw = {"title": _tag(block, "title"), "link": _tag(block, "link"), "guid": _tag(block, "guid"),
                   "pubDate": _tag(block, "pubDate"), "remoteStatus": _tag(block, "remoteStatus"),
                   "department": _tag(block, "tt:department"), "role": _tag(block, "tt:role"),
                   "description": _tag(block, "description"),
                   "locations": [{k: _tag(lb, "tt:" + k) for k in ("name", "city", "country", "zip", "address")}
                                 for lb in re.findall(r"<tt:location>(.*?)</tt:location>", block, re.S)]}
            m = re.search(r"/jobs/(\d+)", raw["link"] or "")
            if not m:
                continue
            rec = self.parse_raw(raw)
            rec["_id"] = m.group(1)
            out.append(rec)
        return self._result(out)

    def parse_raw(self, j, url=None):
        locs = [_place(l.get("city"), None, l.get("country")) for l in j.get("locations") or []]
        posted = None
        if j.get("pubDate"):
            try:
                posted = iso(parsedate_to_datetime(j["pubDate"]))
            except (TypeError, ValueError):
                posted = None
        wp = {"fully": "remote", "hybrid": "hybrid", "none": "onsite"}.get((j.get("remoteStatus") or "").lower())
        return make_record(
            title=j.get("title"), url=j.get("link") or url, locations=[l for l in locs if l["label"]],
            description_html=j.get("description"), posted_at=posted, raw=j,
            org=self.org or j.get("department"), workplace_type=wp)


class BambooHR(_Base):
    """BambooHR careers page ({company}.bamboohr.com/careers/list + /careers/{id}/detail)."""
    regions = WIDE_REGIONS
    kind = "bamboohr"
    method = "BambooHR 招聘页公开接口：列表 1 个请求 + 新职位取 1 次详情"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1 +（新职位数）"
    id_pattern = r"\d+"

    def __init__(self, key, name, company, **kw):
        super().__init__(key, name, **kw)
        self.base = f"https://{company}.bamboohr.com/careers"

    @staticmethod
    def _locs(j):
        out = []
        for l in (j.get("location") or {}, j.get("atsLocation") or {}):
            if any(l.get(k) for k in ("city", "state", "country", "addressCountry")):
                out.append(_place(l.get("city"), l.get("state") or l.get("province"),
                                  l.get("addressCountry") or l.get("country")))
        return out

    def list_postings(self, client, state):
        data = client.get_json(f"{self.base}/list")
        listings = []
        for j in data.get("result") or []:
            if in_scope(self._locs(j), self.regions):
                listings.append(Listing(str(j["id"]), f"{self.base}/{j['id']}", title_hint=j.get("jobOpeningName")))
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        r = client.get(f"{self.base}/{listing.external_id}/detail", {"Accept": "application/json"})
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        jo = ((json.loads(r.body) or {}).get("result") or {}).get("jobOpening")
        if not jo:
            return None
        if (jo.get("jobOpeningStatus") or "Open") != "Open":
            return None
        jo = {k: v for k, v in jo.items()}
        jo["id"] = listing.external_id
        return self.parse_raw(jo, listing.url)

    def parse_raw(self, j, url=None):
        comp = j.get("compensation")
        return make_record(
            title=j.get("jobOpeningName"), url=j.get("jobOpeningShareUrl") or url, locations=self._locs(j),
            description_html=j.get("description"),
            notes_html=f"<p>Compensation: {htmllib.escape(comp)}</p>" if comp else None,
            posted_at=parse_date(j.get("datePosted")), raw=j,
            org=self.org or j.get("departmentLabel"), employment_type=norm_employment(j.get("employmentStatusLabel")),
            workplace_type="remote" if j.get("isRemote") else None)


_MANATAL_CARD = re.compile(r'<a\b[^>]*class="job-title-link[^"]*"[^>]*>', re.S)


def _attr(tag, name):
    m = re.search(rf'{name}="([^"]*)"', tag)
    return htmllib.unescape(m.group(1)).strip() if m else None


class Manatal(_Base):
    """Manatal career page ({company}.careers-page.com): paged HTML list + schema.org JobPosting per job."""
    regions = WIDE_REGIONS
    kind = "manatal"
    method = "Manatal 招聘页：列表页（每页 10 个）+ 新职位取 1 次详情页里的 schema.org JobPosting"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "⌈职位总数/10⌉ +（新职位数）"
    id_pattern = r"[0-9a-f-]{36}"
    max_pages = 30

    def __init__(self, key, name, company, **kw):
        super().__init__(key, name, **kw)
        self.base = f"https://{company}.careers-page.com"

    def list_postings(self, client, state):
        seen, listings = set(), []
        for page in range(1, self.max_pages + 1):
            r = client.get(f"{self.base}/?page={page}")
            if r.status != 200:
                raise ParseError(f"list page {page} HTTP {r.status}")
            new = 0
            for tag in _MANATAL_CARD.findall(r.text()):
                jid = _attr(tag, "data-job-id")
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                new += 1
                place = _place(_attr(tag, "data-job-city"), None, _attr(tag, "data-job-country"))
                if in_scope([place], self.regions):
                    listings.append(Listing(jid, f"{self.base}/jobs/{jid}", title_hint=_attr(tag, "data-job-title")))
            if not new:
                break
        else:
            raise ParseError(f"more than {self.max_pages} list pages")
        if not seen:
            raise ParseError("no job cards found (page layout changed?)")
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        r = client.get(listing.url)
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        j = _jobposting_in(r.text())
        if not j:
            raise ParseError("no JobPosting on the job page")
        j["_id"], j["_url"] = listing.external_id, listing.url
        return self.parse_raw(j, listing.url)

    def parse_raw(self, j, url=None):
        return jobposting_record(j, url, self.org)


def _jobposting_in(page: str):
    for block in re.findall(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', page, re.S):
        try:
            j = json.loads(block.strip())
        except ValueError:
            continue
        for x in (j if isinstance(j, list) else [j]):
            if isinstance(x, dict) and x.get("@type") == "JobPosting":
                return x
    return None


def jobposting_record(j, url=None, org=None):
    """schema.org JobPosting (as embedded in job pages) -> record."""
    places = j.get("jobLocation") or []
    if isinstance(places, dict):
        places = [places]
    locs = []
    for p in places:
        a = (p or {}).get("address") or {}
        country = a.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name")
        locs.append(_place(a.get("addressLocality"), a.get("addressRegion"), country))
    salary = None
    bs = j.get("baseSalary") or {}
    v = bs.get("value") if isinstance(bs, dict) else None
    if isinstance(v, dict) and (v.get("value") or v.get("maxValue")):
        unit = {"MONTH": "month", "YEAR": "year", "HOUR": "hour"}.get((v.get("unitText") or "").upper())
        lo, hi = v.get("minValue") or v.get("value"), v.get("maxValue") or v.get("value")
        if unit:
            salary = (lo, hi, bs.get("currency"), unit)
    emp = {"FULL_TIME": "full_time", "PART_TIME": "part_time", "CONTRACTOR": "contract", "TEMPORARY": "temporary",
           "INTERN": "intern"}.get(str(j.get("employmentType") or "").upper())
    return make_record(
        title=htmllib.unescape(j.get("title") or ""), url=j.get("_url") or url,
        locations=[l for l in locs if l["label"]],
        description_html=htmllib.unescape(j.get("description") or "") if "&lt;" in (j.get("description") or "")
        else j.get("description"), posted_at=parse_date(j.get("datePosted")), raw=j,
        org=org, employment_type=emp, salary=salary,
        workplace_type="remote" if j.get("jobLocationType") == "TELECOMMUTE" else None)


class CardPage(_Base):
    """A company's own careers page that lists job cards (title, location, link); each job page has
    the JD in a rich-text block and usually a schema.org JobPosting (often hand-made: broken JSON,
    empty description or address). Card patterns and the JD block's class are set per company."""
    regions = WIDE_REGIONS
    kind = "cardpage"
    method = "公司招聘页的职位卡片（1 个请求，卡片上有地点）+ 新职位取 1 次职位页（JD 正文 + JobPosting 里的发布日期）"
    coverage = "全部新加坡职位（完整）"
    requests_per_run = "1 +（新职位数）"
    id_pattern = r"[\w.-]+"

    def __init__(self, key, name, list_url, card_split, title_re, location_re, link_re, desc_class="w-richtext",
                 base=None, **kw):
        super().__init__(key, name, **kw)
        self.list_url, self.card_split, self.desc_class = list_url, card_split, desc_class
        self.title_re = re.compile(title_re, re.S)
        self.location_re = re.compile(location_re, re.S)
        self.link_re = re.compile(link_re, re.S)
        self.base = base or re.match(r"https?://[^/]+", list_url).group(0)

    def _cards_from(self, page):
        cards = {}
        for card in page.split(self.card_split)[1:]:
            link, title, where = self.link_re.search(card), self.title_re.search(card), self.location_re.search(card)
            if not link:
                continue
            href = htmllib.unescape(link.group(1))
            jid = href.rstrip("/").rsplit("/", 1)[-1]
            if jid not in cards:
                cards[jid] = {"url": href if href.startswith("http") else self.base + "/" + href.lstrip("/"),
                              "title": htmllib.unescape(re.sub(r"<[^>]+>", "", title.group(1))).strip() if title else None,
                              "location": htmllib.unescape(re.sub(r"<[^>]+>", "", where.group(1))).strip() if where else ""}
        return cards

    def list_postings(self, client, state):
        r = client.get(self.list_url)
        if r.status != 200:
            raise ParseError(f"list HTTP {r.status}")
        self._cards = self._cards_from(r.text())
        if not self._cards:
            raise ParseError("no job cards found (page layout changed?)")
        listings = [Listing(jid, c["url"], title_hint=c["title"]) for jid, c in self._cards.items()
                    if in_scope([loc(c["location"])], self.regions)]
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        cards = getattr(self, "_cards", None)
        if cards is None or listing.external_id not in cards:
            # backlog run (listings rebuilt from the database): one list request per run for the card's location
            r = client.get(self.list_url)
            if r.status != 200:
                raise ParseError(f"list HTTP {r.status}")
            self._cards = cards = self._cards_from(r.text())
        if listing.external_id not in cards:
            return None                                   # no longer listed: gone
        r = client.get(listing.url)
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        page, card = r.text(), cards[listing.external_id]
        j = _jobposting_in(page) or {}
        ld = re.search(r'<script[^>]*ld\+json[^>]*>(.*?)</script>', page, re.S)
        ld = ld.group(1) if ld else ""
        def field(name):                                  # also when the JSON-LD is not valid JSON
            if j.get(name):
                return j[name]
            m = re.search(rf'"{name}"\s*:\s*"((?:[^"\\]|\\.)*)"', ld)
            return m.group(1) if m else None
        desc = field("description") or inner_html(page, self.desc_class)
        if not desc:
            raise ParseError("no JD on the job page")
        raw = {"@type": "JobPosting", "title": field("title") or card["title"], "description": desc,
               "datePosted": field("datePosted"), "employmentType": field("employmentType"),
               "jobLocation": {"address": {"addressLocality": card["location"]}},
               "_id": listing.external_id, "_url": listing.url}
        return self.parse_raw(raw, listing.url)

    def parse_raw(self, j, url=None):
        return jobposting_record(j, url, self.org)

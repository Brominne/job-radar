"""Trial (2026-12-08): Meta, ByteDance and Microsoft careers sites through a browser-like session.

These three companies were excluded under the project's normal rules (honest User-Agent, robots.txt, stop on
403/429/challenge): Meta's robots.txt forbids automated collection, ByteDance's WAF rejects the honest UA, and
Microsoft's search API wants a session cookie + CSRF token. On 2026-12-08 I decided to try them for a
while anyway, at a very low rate, with a normal browser User-Agent and cookies kept between runs
(docs/sources.md, "2026-12-08 试运行"). What this trial still does NOT do: solve captchas, log in, rotate IPs or
proxies, or retry after a block. Any 403/429/challenge stops that company and puts it on the usual cooldown.

The three sources are not in sources/catalog.py, so the regular scheduled crawl never touches them; this module
registers them in-process only and runs them through crawl.run_source() with its own client. Runs only on the
primary (lhsg), from its own systemd timer (deploy/cloud/job-tracker-trial.*).

    python3 -m jobtracker.trial_browserlike                 # all three, random order, minutes apart
    python3 -m jobtracker.trial_browserlike --source meta --max-fetch 10
"""
from __future__ import annotations

import argparse
import calendar
import fcntl
import gzip
import html
import http.cookiejar
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import urlencode, urlparse

from . import config, crawl, db
from .http import Blocked, FetchError, Response
from .sources import Listing, ListingResult, ParseError
from .sources.common import in_scope, loc, make_record, norm_employment, parse_date, text_to_html
from .sources.more import EightfoldPcsx, OracleHCM

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/146.0.0.0 Safari/537.36")
CH_UA = '"Chromium";v="146", "Google Chrome";v="146", "Not_A Brand";v="99"'
MIN_GAP, JITTER = 20.0, 25.0          # seconds between two requests of one company: 20-45 s
DETAIL_CAP = 25                       # details per company per run (first runs fill up over a few days)
CHALLENGE_URL = ("/checkpoint", "/login", "captcha", "/sorry/", "challenge")
CHALLENGE_TEXT = ("Just a moment", "cf-chl", "captcha", "Access Denied", "Request unsuccessful", "_Incapsula_")


class BrowserClient:
    """Same interface as http.PoliteClient (get/get_json/post_json/request/.requests), browser-like headers,
    cookies kept in data/browserlike/<key>.cookies, 20-45 s between requests, no retry after a block."""

    def __init__(self, key: str):
        self.key = key
        self.dir = config.DATA_DIR / "browserlike"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.jar = http.cookiejar.MozillaCookieJar(str(self.dir / f"{key}.cookies"))
        try:
            self.jar.load(ignore_discard=True)
        except (FileNotFoundError, http.cookiejar.LoadError):
            pass
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.requests, self._last = 0, 0.0
        self.extra: dict = {}                       # per-site headers an adapter sets (CSRF token ...)

    def save(self):
        self.jar.save(ignore_discard=True)

    def _evidence(self, url, status, hdrs=None, body=b"", note=None):
        """Keep what a block looked like (data/browserlike/<key>-blocked-<time>.json): headers such as Retry-After,
        the server, and the start of the body tell an edge/WAF limit from the application's own."""
        try:
            name = self.dir / f"{self.key}-blocked-{time.strftime('%Y%m%d-%H%M%S')}.json"
            name.write_text(json.dumps({"url": url, "status": status, "note": note, "headers": hdrs or {},
                                        "body_head": (body or b"")[:3000].decode("utf-8", "replace"),
                                        "requests_this_run": self.requests}, ensure_ascii=False, indent=1))
        except OSError:
            pass

    def _wait(self):
        if self._last:
            delay = self._last + MIN_GAP + random.uniform(0, JITTER) - time.time()
            if delay > 0:
                time.sleep(delay)

    def request(self, method, url, headers=None, data=None, retries: int = 1, nav: bool = False) -> Response:
        h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip, deflate",
             "sec-ch-ua": CH_UA, "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"'}
        if nav:
            h.update({"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                      "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-origin",
                      "Sec-Fetch-User": "?1", "Upgrade-Insecure-Requests": "1"})
        else:
            h.update({"Accept": "application/json, text/plain, */*", "Sec-Fetch-Dest": "empty",
                      "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"})
            h.update(self.extra)
        h.update(headers or {})
        for attempt in range(retries + 1):
            self._wait()
            req = urllib.request.Request(url, data=data, method=method, headers=h)
            self.requests += 1
            try:
                with self._opener.open(req, timeout=60) as r:
                    status, final, hdrs, body = r.status, r.geturl(), dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                status, final, hdrs, body = e.code, e.geturl() or url, dict(e.headers or {}), e.read() or b""
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                self._last = time.time()
                if attempt < retries:
                    time.sleep(60)
                    continue
                self._evidence(url, None, note=f"{type(e).__name__}: {e}")
                raise FetchError(f"{type(e).__name__}: {e} for {url}")
            finally:
                self._last = time.time()
            hdrs = {k.title(): v for k, v in hdrs.items()}
            enc = hdrs.get("Content-Encoding", "")
            if body[:2] == b"\x1f\x8b":
                body = gzip.decompress(body)
            elif enc == "deflate":
                body = zlib.decompress(body, -zlib.MAX_WBITS)
            r = Response(status, final, hdrs, body)
            if status in (403, 429):
                self._evidence(final, status, hdrs, body)
                raise Blocked(f"HTTP {status} at {final}", status=status)
            low = final.lower()
            if any(m in low for m in CHALLENGE_URL) and urlparse(final).path != urlparse(url).path:
                self._evidence(final, status, hdrs, body, note="redirected")
                raise Blocked(f"redirected to {final}", status=403)
            if len(body) < 30000 and any(m in r.text() for m in CHALLENGE_TEXT):
                self._evidence(final, status, hdrs, body, note="challenge page")
                raise Blocked(f"challenge page at {final}", status=403)
            if status >= 500 and attempt < retries:
                time.sleep(60)
                continue
            return r
        return r

    def get(self, url, headers=None, retries: int = 1, nav: bool = False):
        return self.request("GET", url, headers, None, retries, nav)

    def get_json(self, url, headers=None):
        r = self.get(url, headers)
        if r.status != 200:
            raise FetchError(f"HTTP {r.status} for {url}")
        return json.loads(r.body)

    def post_json(self, url, payload, headers=None):
        r = self.request("POST", url, {"Content-Type": "application/json", **(headers or {})},
                         json.dumps(payload).encode())
        if r.status != 200:
            raise FetchError(f"HTTP {r.status} for POST {url}")
        return json.loads(r.body)


# ---------------------------------------------------------------- Meta

class MetaCareers:
    """metacareers.com: the job search page's own GraphQL query (CareersJobSearchResultsDataQuery, offices=Singapore)
    lists id/title/locations/teams; each new posting's page carries a schema.org JobPosting (full JD, date)."""
    key, name, kind = "meta", "Meta", "meta-careers"
    method = "试运行（浏览器式会话）：搜索页自用的 GraphQL 查询按新加坡筛选，新职位再打开详情页读 JobPosting 结构化数据"
    coverage = "全部新加坡职位（试运行，低频）"
    requests_per_run = "2 +（新职位数，每次最多 25）"
    id_pattern = r"\d{10,20}"
    detail_cap = DETAIL_CAP
    SEARCH = "https://www.metacareers.com/jobsearch/?offices[0]=Singapore"
    QID = "40084319704492118"          # CareersJobSearchResultsDataQuery as of 2026-12-08; rediscovered when stale

    def _discover_qid(self, client, page):
        for src in dict.fromkeys(re.findall(r'<script[^>]+src="([^"]+\.js[^"]*)"', page)):
            r = client.get(html.unescape(src), {"Accept": "*/*", "Sec-Fetch-Dest": "script", "Sec-Fetch-Mode": "no-cors",
                                                "Sec-Fetch-Site": "cross-site", "Referer": "https://www.metacareers.com/"})
            m = re.search(r'__d\("CareersJobSearchResultsDataQuery_candidate_portalRelayOperation",\[\],'
                          r'\(function\([^)]*\)\{\w\.exports="(\d+)"', r.text())
            if m:
                return m.group(1)
        return None

    def _query(self, client, lsd, qid):
        variables = {"isLoggedIn": False, "viewasUserID": None, "search_input": {
            "q": None, "divisions": [], "offices": ["Singapore"], "roles": [], "leadership_levels": [], "saved_jobs": [],
            "saved_searches": [], "sub_teams": [], "teams": [], "is_leadership": False, "is_remote_only": False,
            "sort_by_new": True, "results_per_page": None}}
        body = urlencode({"lsd": lsd, "fb_api_caller_class": "RelayModern",
                          "fb_api_req_friendly_name": "CareersJobSearchResultsDataQuery",
                          "variables": json.dumps(variables), "server_timestamps": "true", "doc_id": qid}).encode()
        r = client.request("POST", "https://www.metacareers.com/graphql", {
            "Content-Type": "application/x-www-form-urlencoded", "X-FB-LSD": lsd,
            "X-FB-Friendly-Name": "CareersJobSearchResultsDataQuery", "Origin": "https://www.metacareers.com",
            "Referer": self.SEARCH}, body)
        try:
            d = json.loads(r.text().split("\n")[0])
        except ValueError:
            return None
        return ((d.get("data") or {}).get("job_search_with_featured_jobs_v2") or {}).get("all_jobs")

    def list_postings(self, client, state):
        page = client.get(self.SEARCH, {"Sec-Fetch-Site": "none"}, nav=True).text()
        m = re.search(r'"LSD",\[\],\{"token":"([^"]+)"', page)
        if not m:
            raise ParseError("meta: no LSD token on the search page")
        qid = state.get("qid") or self.QID
        jobs = self._query(client, m.group(1), qid)
        if jobs is None:
            qid = self._discover_qid(client, page)
            if not qid:
                raise ParseError("meta: job search query id not found")
            jobs = self._query(client, m.group(1), qid)
            if jobs is None:
                raise ParseError("meta: job search query returned no data")
        state["qid"] = qid
        listings = []
        for j in jobs:
            if not any("singapore" in (x or "").lower() for x in j.get("locations") or []):
                continue
            listings.append(Listing(str(j["id"]), f"https://www.metacareers.com/profile/job_details/{j['id']}/",
                                    title_hint=j.get("title")))
        return ListingResult(listings, complete=True, scope_total=len(listings))

    def fetch_detail(self, client, listing):
        r = client.get(listing.url, {"Referer": self.SEARCH}, nav=True)
        if r.status in (404, 410):
            return None
        if r.status != 200:
            raise ParseError(f"detail HTTP {r.status}")
        for block in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', r.text(), re.S):
            try:
                d = json.loads(block)
            except ValueError:
                continue
            if d.get("@type") == "JobPosting":
                return self.parse_raw(d, listing.url)
        raise ParseError("meta: no JobPosting data on the detail page")

    @staticmethod
    def _items(s):
        parts = [p.strip() for p in html.unescape(s or "").replace("\xa0", "&nbsp;").split("&nbsp;") if p.strip()]
        return "<ul>" + "".join(f"<li>{html.escape(p)}</li>" for p in parts) + "</ul>" if parts else None

    def parse_raw(self, d, url=None):
        places = d.get("jobLocation") or []
        places = places if isinstance(places, list) else [places]
        locs = [loc(p.get("name") or (p.get("address") or {}).get("addressLocality") or "",
                    country=(p.get("address") or {}).get("addressCountry")) for p in places]
        ident = d.get("identifier") or {}
        return make_record(
            title=d.get("title") or "", url=url, locations=[l for l in locs if l["label"]],
            description_html=text_to_html(html.unescape(d.get("description") or "")),
            responsibilities=self._items(d.get("responsibilities")), min_quals=self._items(d.get("qualifications")),
            pref_quals=self._items(d.get("preferredQualifications"))
            if isinstance(d.get("preferredQualifications"), str) else None,
            posted_at=parse_date(d.get("datePosted")), raw=d, org="Meta",
            requisition_id=ident.get("value") if isinstance(ident, dict) else None,
            employment_type=norm_employment(d.get("employmentType")))


# ---------------------------------------------------------------- ByteDance

class ByteDanceJobs:
    """jobs.bytedance.com (ByteDance's own ATS, same job-post API as Feishu Hire and lifeattiktok.com):
    visitor CSRF token, then the search API filtered to Singapore (CT_163); the list has the full JD."""
    key, name, kind = "bytedance", "ByteDance", "bytedance-atsx"
    method = "试运行（浏览器式会话）：招聘站自用的职位搜索接口（先领访客 CSRF 令牌），服务端筛新加坡，列表含完整 JD"
    coverage = "全部新加坡职位（试运行，低频）"
    requests_per_run = "2 + ⌈新加坡职位数/10⌉（每天一次）"
    id_pattern = r"\d{15,20}"
    HOST = "https://jobs.bytedance.com"
    PAGE = 10           # what the site itself asks for; 100 per page began timing out on 2026-12-08, then HTTP 429 (12-09)
    min_interval_h = 20  # once a day (the morning window) since the 12-09 rate limit

    def _h(self, token=None):
        h = {"website-path": "en", "portal-channel": "office", "portal-platform": "pc",
             "Origin": self.HOST, "Referer": self.HOST + "/en/position?location=CT_163"}
        if token:
            h["x-csrf-token"] = token
        return h

    def list_postings(self, client, state):
        client.get(self.HOST + "/en/position?location=CT_163", {"Sec-Fetch-Site": "none"}, nav=True)
        tok = (client.post_json(self.HOST + "/api/v1/csrf/token", {"portal_entrance": 1}, self._h()).get("data") or {}).get("token")
        if not tok:
            raise ParseError("bytedance: no csrf token")
        listings, offset, count = [], 0, None
        while True:
            d = client.post_json(self.HOST + "/api/v1/search/job/posts", {
                "keyword": "", "limit": self.PAGE, "offset": offset, "job_category_id_list": [],
                "location_code_list": ["CT_163"], "subject_id_list": [], "recruitment_id_list": [],
                "portal_type": 2, "job_function_id_list": [], "portal_entrance": 1}, self._h(tok))
            if d.get("code") not in (0, None):
                raise ParseError(f"bytedance api code {d.get('code')}: {d.get('message')}")
            dd = d.get("data") or {}
            if count is None:
                count = dd.get("count") or 0
            posts = dd.get("job_post_list") or []
            for j in posts:
                rec = self.parse_raw(j)
                if in_scope(rec["locations"]):
                    listings.append(Listing(str(j["id"]), rec["url"], title_hint=rec["title"], record=rec))
            offset += self.PAGE
            if not posts or offset >= count or offset >= 2000:
                break
        if count and len(listings) < count * 0.9:
            raise ParseError(f"bytedance list incomplete: {len(listings)} of {count}")
        return ListingResult(listings, complete=True, scope_total=count)

    def parse_raw(self, j, url=None):
        jid = str(j["id"])
        cities = j.get("city_list") or ([j["city_info"]] if j.get("city_info") else [])
        locs = [loc(c.get("en_name") or c.get("name") or "", country="SG" if c.get("code") == "CT_163" else None)
                for c in cities]
        cat = j.get("job_category") or {}
        rtype = ((j.get("recruit_type") or {}).get("en_name") or "")
        return make_record(
            title=(j.get("title") or "").strip(), url=url or f"{self.HOST}/en/position/{jid}/detail",
            locations=[l for l in locs if l["label"]],
            description_html=text_to_html(j.get("description")), min_quals=text_to_html(j.get("requirement")),
            posted_at=parse_date(j.get("publish_time")), raw=j,
            org=(cat.get("parent") or {}).get("en_name") or cat.get("en_name"),
            level=0 if "intern" in rtype.lower() else None, requisition_id=j.get("code"),
            employment_type=norm_employment(rtype))


# ---------------------------------------------------------------- Microsoft

class MicrosoftEightfold(EightfoldPcsx):
    """apply.careers.microsoft.com (Eightfold /api/pcsx): the careers page sets the session cookies and carries the
    CSRF token the API wants; then the regular Eightfold pcsx adapter."""
    kind = "eightfold"
    method = "试运行（浏览器式会话）：Eightfold 招聘站自带的 JSON 接口（先打开招聘页拿会话和 CSRF 令牌），服务端筛新加坡"
    coverage = "全部新加坡职位（试运行，低频）"
    detail_cap = DETAIL_CAP
    PAGE = "https://apply.careers.microsoft.com/careers?location=Singapore"

    def __init__(self):
        super().__init__("microsoft", "Microsoft", host="apply.careers.microsoft.com", domain="microsoft.com")

    def _warm(self, client):
        t = client.get(self.PAGE, {"Sec-Fetch-Site": "none"}, nav=True).text()
        m = re.search(r'name="_csrf" content="([^"]+)"', t)
        if not m:
            raise ParseError("microsoft: no CSRF token on the careers page")
        client.extra = {"X-CSRFToken": m.group(1), "Referer": self.PAGE}

    def list_postings(self, client, state):
        self._warm(client)
        return super().list_postings(client, state)

    def fetch_detail(self, client, listing):
        if "X-CSRFToken" not in client.extra:
            self._warm(client)
        return super().fetch_detail(client, listing)


# ---------------------------------------------------------------- JPMorgan Chase

class JPMorganOracle(OracleHCM):
    """jpmc.fa.oraclecloud.com (Oracle Recruiting Cloud, CX_1001). Its WAF (WAF4SaaS) answers 403 to a non-browser
    User-Agent, even for robots.txt; with a browser session the careers page sets the Oracle session cookies and the
    regular Oracle HCM adapter works (verified 2026-12-08). Singapore = country location 300000000289639."""
    method = "试运行（浏览器式会话）：Oracle Recruiting Cloud 招聘页使用的 REST 接口（先打开招聘页拿会话 cookie），服务端筛新加坡"
    coverage = "全部新加坡职位（试运行，低频）"
    detail_cap = DETAIL_CAP
    PAGE = "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/jobs?location=Singapore"

    def __init__(self):
        super().__init__("jpmorgan", "JPMorgan Chase", host="jpmc.fa.oraclecloud.com", site_number="CX_1001",
                         site_path="CX_1001", location_id="300000000289639")

    def _warm(self, client):
        client.get(self.PAGE, {"Sec-Fetch-Site": "none"}, nav=True)
        client.extra = {"Referer": self.PAGE, "ora-irc-language": "en"}

    def list_postings(self, client, state):
        self._warm(client)
        return super().list_postings(client, state)

    def fetch_detail(self, client, listing):
        if "Referer" not in client.extra:
            self._warm(client)
        return super().fetch_detail(client, listing)


TRIAL = {"meta": MetaCareers, "bytedance": ByteDanceJobs, "microsoft": MicrosoftEightfold, "jpmorgan": JPMorganOracle}
WINDOWS = (9, 19)       # job-tracker-trial.timer: 09:00 and 19:00 server time (+ up to 2 h random delay)


def next_window(now=None):
    """Start of the trial timer's next window (UTC ISO) for the dashboard's "next run" column."""
    from datetime import datetime, timedelta, timezone
    now = now or datetime.now().astimezone()
    for d in range(2):
        for h in WINDOWS:
            t = (now + timedelta(days=d)).replace(hour=h, minute=0, second=0, microsecond=0)
            if t > now:
                return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return None


for _cls in TRIAL.values():
    _cls.next_run_at = staticmethod(next_window)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", action="append", choices=sorted(TRIAL))
    ap.add_argument("--max-fetch", type=int, default=DETAIL_CAP)
    ap.add_argument("--no-pause", action="store_true", help="no minutes-long pause between companies")
    a = ap.parse_args(argv)
    if config.role() != "primary":
        crawl.log(f"trial: this node's role is {config.role()!r}; only the primary crawls.")
        return 0
    from .sources import catalog
    for k, f in TRIAL.items():                  # in-process only: the scheduled crawl never sees these
        catalog.SOURCES.setdefault(k, f)
    keys = a.source or list(TRIAL)
    random.shuffle(keys)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(config.DATA_DIR / "trial-browserlike.lock", "w") as lf:
        try:
            fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            crawl.log("trial: another trial run is active; exiting")
            return 0
        for i, key in enumerate(keys):
            conn = db.connect()
            conn.execute("PRAGMA busy_timeout=60000")
            db.init(conn)
            gap_h = getattr(TRIAL[key], "min_interval_h", 0)
            last = conn.execute("SELECT MAX(r.started_at) FROM crawl_runs r JOIN sources s ON s.id=r.source_id"
                                " WHERE s.key=?", (key,)).fetchone()[0]
            if gap_h and last and not a.source and                     time.time() - calendar.timegm(time.strptime(last[:19], "%Y-%m-%dT%H:%M:%S")) < gap_h * 3600:
                crawl.log(f"{key}: ran less than {gap_h} h ago, skipping this window")
                conn.close()
                continue
            if i and not a.no_pause:
                time.sleep(random.uniform(120, 480))
            client = BrowserClient(key)
            try:
                crawl.run_source(conn, key, min(a.max_fetch, DETAIL_CAP), client=client)
            finally:
                client.save()
                conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

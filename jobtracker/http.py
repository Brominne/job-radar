"""A deliberately slow, honest HTTP client.

- one request at a time, at least MIN_GAP (+ jitter) seconds apart per host
- a User-Agent that says what we are; no browser disguise, no proxies
- robots.txt is checked before every URL
- gzip to keep the transfer small; ETag / Last-Modified when the caller has them
- a 429, a 403, a 503 or Google's /sorry/ captcha page raises Blocked, and the
  crawler stops for the day instead of retrying
"""
from __future__ import annotations

import gzip
import json
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from . import config


GZIP_MAGIC = bytes([0x1F, 0x8B])


class Blocked(Exception):
    """The site asked us to back off. Stop the whole run."""


class Disallowed(Exception):
    """robots.txt does not allow this URL."""


class FetchError(Exception):
    """Transient failure after retries."""


@dataclass
class Response:
    status: int
    url: str
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class Robots:
    """robots.txt per RFC 9309: longest matching rule wins, '*' and '$' wildcards,
    Allow wins a tie. (urllib.robotparser turns 'Disallow: /?' into 'Disallow: /'
    and uses first-match, which misreads google.com/robots.txt.)"""

    def __init__(self, text: str, token: str):
        groups, agents, rules = [], [], None
        for raw in text.splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if rules is not None:
                    groups.append((agents, rules))
                    agents, rules = [], None
                agents.append(v.lower())
            elif k in ("allow", "disallow") and agents:
                rules = rules if rules is not None else []
                rules.append((k == "allow", v))
        if agents:
            groups.append((agents, rules or []))
        tok = token.lower()
        mine = [r for a, r in groups if tok in a]
        chosen = mine or [r for a, r in groups if "*" in a]
        self.rules = [(allow, self._compile(p), len(p)) for rs in chosen for allow, p in rs if p]

    @staticmethod
    def _compile(pattern: str):
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        rx = ".*".join(re.escape(part) for part in body.split("*"))
        return re.compile(rx + ("$" if anchored else ""))

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        best = None
        for allow, rx, ln in self.rules:
            if rx.match(path) and (best is None or ln > best[0] or (ln == best[0] and allow)):
                best = (ln, allow)
        return True if best is None else best[1]


class PoliteClient:
    def __init__(self, min_gap=None, jitter=None, user_agent=None):
        self.min_gap = config.MIN_GAP if min_gap is None else min_gap
        self.jitter = config.JITTER if jitter is None else jitter
        self.ua = user_agent or config.USER_AGENT
        self._last = {}
        self._robots = {}
        self.requests = 0

    def _wait(self, host: str) -> None:
        due = self._last.get(host, 0) + self.min_gap + random.uniform(0, self.jitter)
        delay = due - time.time()
        if delay > 0:
            time.sleep(delay)

    def _raw(self, url: str, headers: dict, data: bytes | None = None, method: str | None = None) -> Response:
        host = urlparse(url).netloc
        self._wait(host)
        req = urllib.request.Request(url, data=data, method=method, headers={
            "User-Agent": self.ua,
            "Accept-Encoding": "gzip",
            "Accept-Language": "en-US,en;q=0.8",
            **headers,
        })
        self.requests += 1
        try:
            with urllib.request.urlopen(req, timeout=config.TIMEOUT) as r:
                status, final, hdrs, body = r.status, r.geturl(), dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            status, final, hdrs, body = e.code, e.geturl() or url, dict(e.headers or {}), e.read() or b""
        finally:
            self._last[host] = time.time()
        hdrs = {k.title(): v for k, v in hdrs.items()}          # header names are case-insensitive
        if body[:2] == GZIP_MAGIC:  # gzip, whatever the headers say
            body = gzip.decompress(body)
        return Response(status, final, hdrs, body)

    def allowed(self, url: str) -> bool:
        p = urlparse(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            try:
                r = self._raw(base + "/robots.txt", {})
                if 400 <= r.status < 500:
                    rp = Robots("", config.ROBOTS_TOKEN)   # no robots.txt: all allowed
                elif r.status >= 500:
                    rp = None                              # server trouble: stay away
                else:
                    rp = Robots(r.text(), config.ROBOTS_TOKEN)
            except Exception:
                rp = None                                  # unreachable: be conservative
            self._robots[base] = rp
        rp = self._robots[base]
        return bool(rp and rp.allowed(url))

    def get(self, url: str, headers: dict | None = None, retries: int = 2) -> Response:
        return self.request("GET", url, headers, None, retries)

    def get_json(self, url: str, headers: dict | None = None):
        r = self.get(url, {"Accept": "application/json", **(headers or {})})
        if r.status != 200:
            raise FetchError(f"HTTP {r.status} for {url}")
        return json.loads(r.body)

    def post_json(self, url: str, payload, headers: dict | None = None):
        """POST a JSON body to an endpoint that only reads (search APIs)."""
        r = self.request("POST", url, {"Content-Type": "application/json", "Accept": "application/json",
                                       **(headers or {})}, json.dumps(payload).encode(), 2)
        if r.status != 200:
            raise FetchError(f"HTTP {r.status} for POST {url}")
        return json.loads(r.body)

    def request(self, method, url, headers=None, data=None, retries: int = 2) -> Response:
        if not self.allowed(url):
            raise Disallowed(url)
        last_err = None
        for attempt in range(retries + 1):
            try:
                r = self._raw(url, headers or {}, data, method)
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
                last_err = e
                time.sleep(30 * (attempt + 1))
                continue
            if "/sorry/" in r.url or r.status in (403, 429):
                raise Blocked(f"HTTP {r.status} at {r.url}")
            if r.status == 503:
                # One polite retry if the server says when; otherwise stop.
                ra = r.headers.get("Retry-After", "")
                if attempt == 0 and ra.isdigit() and int(ra) <= 300:
                    time.sleep(int(ra))
                    continue
                raise Blocked(f"HTTP 503 at {r.url}")
            if r.status >= 500:
                last_err = FetchError(f"HTTP {r.status}")
                time.sleep(30 * (attempt + 1))
                continue
            return r
        raise FetchError(f"{url}: {last_err}")

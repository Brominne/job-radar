"""The dashboard's job list, computed on the server (GET api/list).

The page used to download every posting and filter, search, count and sort in the browser (web/app.js). That stops
working at tens of thousands of postings, so the same rules now run here and the page asks for one page at a time.
Each answer carries that page plus everything the page shows about the whole result: the total, facet counts (a
facet ignores its own selection), the tiles, group sizes, separator counts and, on request, the tag / department /
company lists.

Filter decoding and the per-posting values (AI layer, salary buckets ...) come from alerts.py, which mirrors
web/app.js; the scored fuzzy search below mirrors app.js Search. Everything works on an in-memory index of the light
fields the filters need (never the JD); the rows of the requested page are read from the database. The index is
rebuilt when the database or the salary data changes (PRAGMA data_version, estimate.signature), at most every few
seconds, and the page's own stage changes
are applied to it at once (note_state).
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qs

from . import alerts, config
from .alerts import ALIAS, ARR, CJK, MARKED, STOP, decode_filters, osa, parse_query, toks

DAY = 86400
POSTED = ["1", "3", "7", "30"]
FOUND = ["1", "7"]
SORTS = ["posted", "relevance", "found", "updated", "salary", "years", "title", "fit"]
W = [1, 0.8, 0.78, 0.78, 0.55]                     # match weight per field: title, tags, org, company, location
BIT = {"status": 1, "posted": 2, "found": 4, "source": 8, "org": 16, "country": 32, "level": 64, "years": 128, "tag": 256,
       "salary": 512, "workplace": 1024, "degree": 2048, "stage": 4096, "employment": 8192, "review": 16384, "family": 32768,
       "fit": 65536}
# resume mode (?resume=<id>, resumes.py): every posting's fit for that resume; "fit" filters and sorts by it
FIT_RANK = {"strong": 5, "good": 4, "weak": 3, "no": 2, "excluded": 1, "none": 0}
FIT_LABEL = {"strong": "强匹配", "good": "值得投", "weak": "偏弱", "no": "不匹配", "excluded": "规则排除（不在你的规则内）",
             "none": "还没匹配（新职位等下一轮；没有职位描述的不匹配）"}
KEEP = ("id", "source", "status", "title", "posted_at", "first_seen", "updated_at", "tags", "countries", "_co", "_org",
        "_locs", "_lv", "_yr", "_dg", "_emp", "_wp", "_sal", "_salM", "_rv", "_fam", "_aitags", "_pt", "_ft", "_fresh", "_st")
DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE = 50, 500
MIN_REBUILD_GAP = 10                               # seconds; grows with the time a rebuild takes
BODY_ONLY = "只在职位描述正文里命中"


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _fold(s):
    s = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


# Punctuation and symbols in the order of the Unicode collation (CLDR root), which the browser's localeCompare uses.
_PUNCT = {c: i for i, c in enumerate(" _-‐‑‒–—―,;:!¡?¿.…'‘’\"“”"
                                         "«»()[]{}§¶@*/\\&#%‰†‡•`´^¨"
                                         "°©®+±÷×<=>¬|¦~¤¢$£¥€")}


def _title_key(s):
    """Close to the browser's localeCompare(..., "en", {sensitivity: "base"}): case and accents do not count;
    spaces and punctuation sort before digits, digits before letters."""
    out = []
    for c in _fold(s):
        cat = unicodedata.category(c)[0]
        if cat in "ZPSC":
            out.append((0, _PUNCT.get(" " if cat == "Z" else c, 200), c))
        else:
            out.append((1 if cat == "N" else 2, 0, c))
    return out


class Index:
    """Every posting reduced to what filtering, counting, sorting and the title/tag/org/company/location search need."""

    def __init__(self, conn):
        t0 = time.time()
        items = alerts.load_jobs(conn, status="all")
        self.vocab, self.words, self.freq = {}, [], []
        self.jobs, self.by_id = [], {}
        tag_n, org_co, src_n = {}, {}, {}
        for j in items:
            r = {k: j.get(k) for k in KEEP}
            ai = j.get("ai") or {}
            yrs = j.get("min_years")
            r["_years"] = yrs if yrs not in (None, "") else _num(ai.get("min_years"))
            r["_ct"] = alerts._ts(j.get("closed_at"))
            tt = toks(j.get("title"))
            r["_f"] = ([self._wid(w) for w in tt], self._ids(" ".join(r["tags"] + r["_aitags"])), self._ids(r["_org"]),
                       self._ids(f"{r['_co']} {r['source']}"), self._ids(" ".join(r["_locs"])))
            r["_wset"] = set().union(*r["_f"])
            r["_init"] = "".join(w[0] for w in tt if re.match(r"[a-z]", w) and w not in STOP)
            r["_compact"] = "".join(tt)
            r["_tagset"] = set(r["tags"])
            self.jobs.append(r)
            self.by_id[r["id"]] = r
            for t in r["tags"]:
                tag_n[t] = tag_n.get(t, 0) + 1
            org_co.setdefault(r["_org"], set()).add(r["_co"])
            src_n[r["source"]] = src_n.get(r["source"], 0) + 1
        self.tags = [t for t, _ in sorted(tag_n.items(), key=lambda x: (-x[1], x[0]))]
        self.org_co = {o: sorted(c) for o, c in org_co.items()}
        try:
            from .sources import registry
            keys = set(src_n) | set(registry())
        except Exception:  # noqa: BLE001 - the list must work even if an adapter is broken
            keys = set(src_n)
        self.sources = sorted(keys, key=lambda k: (-src_n.get(k, 0), k))
        self.search_cache = {}
        self.built_in = time.time() - t0

    def _wid(self, w):
        i = self.vocab.get(w)
        if i is None:
            i = self.vocab[w] = len(self.words)
            self.words.append(w)
            self.freq.append(0)
        self.freq[i] += 1
        return i

    def _ids(self, text):
        return [self._wid(w) for w in toks(text)]

    # ---------------------------------------------------------------- search (web/app.js Search.run)
    def direct(self, sub):
        """word id -> (score, kind): x exact, p prefix, s substring."""
        n, r = len(sub), {}
        exact_only = n == 1 or (n == 2 and sub in self.vocab)      # "ai", "ml", "go" are whole words, not prefixes
        for i, w in enumerate(self.words):
            if w == sub:
                r[i] = (1.0, "x")
            elif exact_only:
                continue
            elif w.startswith(sub):
                r[i] = (0.9 - min(0.12, (len(w) - n) * 0.012), "p")
            elif n >= 4 and w.find(sub) > 0:
                r[i] = (0.66, "s")
        return r

    def fuzzy(self, sub):
        n, k, r = len(sub), (2 if len(sub) >= 8 else 1), {}
        for i, w in enumerate(self.words):
            if n < 6 and w[0] != sub[0] and not (len(w) > 1 and len(sub) > 1 and w[0] == sub[1] and w[1] == sub[0]):
                continue
            if abs(len(w) - n) <= k:
                d = osa(sub, w, k)
                if d <= k:
                    r[i] = (0.62 - 0.12 * (d - 1), "f")
                    continue
            if n >= 5 and len(w) > n + 1:                          # a typo in a word that is still being typed
                if min(osa(sub, w[:n], 1), osa(sub, w[:n + 1], 1), osa(sub, w[:n - 1], 1)) <= 1:
                    r[i] = (0.5, "f")
        return r

    def _merge_pairs(self, lst):
        out, i = [], 0
        while i < len(lst):
            a = lst[i]
            b = lst[i + 1] if i + 1 < len(lst) else None
            if b is not None and re.fullmatch(r"[a-z]+", a) and re.fullmatch(r"[a-z]+", b):
                joined, last = a + b, i + 2 == len(lst)
                if joined in self.vocab or (last and len(joined) >= 6 and b not in self.vocab
                                            and any(w.startswith(joined) for w in self.words)):
                    out.append((joined, [a, b]))
                    i += 2
                    continue
            out.append((a, None))
            i += 1
        return out

    def search(self, q):
        """-> None for an empty query, else {"hits": {id: score}, "terms": [...], "raw": [...]}."""
        if q in self.search_cache:
            return self.search_cache[q]
        lst = parse_query(q)
        if not lst:
            return None
        terms = []
        for t, pair in self._merge_pairs(lst):
            alts = [[t]] + ([pair] if pair else []) + [a.split(" ") for a in ALIAS.get(t, [])]
            alts = [[self.direct(s) for s in subs] for subs in alts]
            alpha = bool(re.fullmatch(r"[a-z]+", t))
            term = {"t": t, "alts": alts, "fuzzy": False, "fixed": [],
                    "acr": alpha and 3 <= len(t) <= 6 and t not in self.vocab}
            any_hit = any(all(m for m in a) for a in alts)
            if not any_hit and term["acr"]:
                any_hit = any(t in j["_init"] for j in self.jobs)
            if not any_hit and len(t) >= 5:
                any_hit = any(t in j["_compact"] for j in self.jobs)
            if not any_hit and len(t) >= 4 and not t.isdigit() and not CJK.search(t):   # nothing as typed: allow typos
                m = self.fuzzy(t)
                if m:
                    term["fuzzy"] = True
                    alts[0] = [m]
                    best = sorted(m.items(), key=lambda e: (-e[1][0], -self.freq[e[0]]))[:3]
                    term["fixed"] = [self.words[i] for i, _ in best]
            term["keys"] = set().union(*(a[0].keys() for a in alts))      # words that can start a match
            terms.append(term)
        hits = {}
        for j in self.jobs:
            total, in_title, ok = 0.0, 0, True
            for term in terms:
                best_s, best_f = None, None
                if not term["keys"].isdisjoint(j["_wset"]):
                    for ai, alt in enumerate(term["alts"]):
                        if len(alt) == 1:
                            mp = alt[0]
                            for f in range(5):
                                for p, wid in enumerate(j["_f"][f]):
                                    h = mp.get(wid)
                                    if h:
                                        s = h[0] * W[f] * (0.95 if ai else 1) + (0.03 if f == 0 and p == 0 else 0)
                                        if best_s is None or s > best_s:
                                            best_s, best_f = s, f
                        else:                                          # alias phrase: consecutive title words
                            a, n = j["_f"][0], len(alt)
                            for p in range(len(a) - n + 1):
                                sc, good = 1.0, True
                                for i in range(n):
                                    h = alt[i].get(a[p + i])
                                    if not h or h[1] == "s":
                                        good = False
                                        break
                                    sc = min(sc, h[0])
                                if good:
                                    if best_s is None or sc * 0.95 > best_s:
                                        best_s, best_f = sc * 0.95, 0
                                    break
                if not term["fuzzy"]:
                    t = term["t"]
                    if term["acr"] and (best_s is None or best_s < 0.7) and t in j["_init"]:
                        best_s, best_f = 0.7, 0
                    if len(t) >= 5 and (best_s is None or best_s < 0.66) and t in j["_compact"]:
                        best_s, best_f = 0.66, 0
                if best_s is None:
                    ok = False
                    break
                total += best_s
                in_title += best_f == 0
            if ok:
                hits[j["id"]] = (total / len(terms) + (0.12 if in_title == len(terms) else 0)
                                 - min(0.06, len(j["_f"][0]) * 0.003))
        out = {"hits": hits, "raw": lst,
               "terms": [{"t": t["t"], "fuzzy": t["fuzzy"], "fixed": t["fixed"]} for t in terms]}
        if len(self.search_cache) > 200:
            self.search_cache.clear()
        self.search_cache[q] = out
        return out


# ------------------------------------------------------------------ the shared index
_lock = threading.Lock()
_S = {"index": None, "version": 0, "dv": None, "dv_conn": None, "built_at": 0.0}


def _data_version():
    c = _S["dv_conn"]
    if c is None:
        c = _S["dv_conn"] = sqlite3.connect(str(config.DB_PATH), check_same_thread=False)
    return c.execute("PRAGMA data_version").fetchone()[0]


def get_index(conn):
    from .salary import estimate                       # new salary data changes the estimates, as a new posting would
    with _lock:
        dv = (_data_version(), estimate.signature())
        idx = _S["index"]
        gap = max(MIN_REBUILD_GAP, 20 * idx.built_in) if idx else 0
        if idx is None or (dv != _S["dv"] and time.time() - _S["built_at"] >= gap):
            _S["index"] = idx = Index(conn)
            _S["dv"], _S["built_at"] = dv, time.time()
            _S["version"] += 1
        return idx, _S["version"]


def note_state(job_id, stage):
    """The page changed a posting's stage: apply it to the index now instead of waiting for a rebuild."""
    with _lock:
        idx = _S["index"]
        r = idx.by_id.get(job_id) if idx else None
        if r is not None:
            r["_st"] = stage or "none"


# ------------------------------------------------------------------ filtering, counting, sorting (app.js compute)
def compute(idx, f, sr, body, now, first_seen_days=None, fitmap=None, fitsel=None):
    sel = {k: (set(f[k]) if f[k] else None) for k in ARR}
    pd = now - float(f["posted_days"]) * DAY if f["posted_days"] else 0
    fd = now - float(f["found_days"]) * DAY if f["found_days"] else 0
    sd = now - float(first_seen_days) * DAY if first_seen_days else 0
    tag_all = f["tag_mode"] == "all" and sel["tag"]
    hits = sr["hits"] if sr else None
    C = {"status": {"open": 0, "closed": 0, "all": 0}, "posted": {}, "found": {}}
    for k in ARR:
        C[k] = {}
    if fitmap is not None:
        C["fit"] = {}

    def inc(m, k):
        m[k] = m.get(k, 0) + 1

    res = []
    for j in idx.jobs:
        if hits is not None and j["id"] not in hits and not (body and j["id"] in body):
            continue
        if sd and not (j["_ft"] is not None and j["_ft"] >= sd):
            continue
        fail = 0
        if f["status"] != "all" and j["status"] != f["status"]:
            fail |= BIT["status"]
        if pd and not (j["_pt"] is not None and j["_pt"] >= pd):
            fail |= BIT["posted"]
        if fd and not (j["_fresh"] and j["_ft"] >= fd):
            fail |= BIT["found"]
        if sel["source"] and j["source"] not in sel["source"]:
            fail |= BIT["source"]
        if sel["org"] and j["_org"] not in sel["org"]:
            fail |= BIT["org"]
        if sel["country"] and not any(c in sel["country"] for c in j["countries"]):
            fail |= BIT["country"]
        if sel["level"] and j["_lv"] not in sel["level"]:
            fail |= BIT["level"]
        if sel["years"] and j["_yr"] not in sel["years"]:
            fail |= BIT["years"]
        if sel["tag"] and not (all(t in j["_tagset"] for t in f["tag"]) if tag_all else
                               any(t in sel["tag"] for t in j["tags"])):
            fail |= BIT["tag"]
        if sel["salary"] and not any(s in sel["salary"] for s in j["_sal"]):
            fail |= BIT["salary"]
        if sel["workplace"] and (j["_wp"] or "none") not in sel["workplace"]:
            fail |= BIT["workplace"]
        if sel["employment"] and (j["_emp"] or "none") not in sel["employment"]:
            fail |= BIT["employment"]
        if sel["family"] and j["_fam"] not in sel["family"]:
            fail |= BIT["family"]
        if sel["review"] and j["_rv"] not in sel["review"]:
            fail |= BIT["review"]
        if sel["degree"] and j["_dg"] not in sel["degree"]:
            fail |= BIT["degree"]
        if (j["_st"] not in sel["stage"]) if sel["stage"] else j["_st"] == "hidden":
            fail |= BIT["stage"]
        fv = None
        if fitmap is not None:
            e = fitmap.get(j["id"])
            fv = e[0] if e else "none"
            if fitsel and fv not in fitsel:
                fail |= BIT["fit"]
        if not fail:
            res.append(j)
        # a facet's counts ignore that facet's own selection
        if not fail & ~BIT["status"]:
            C["status"][j["status"]] = C["status"].get(j["status"], 0) + 1
            C["status"]["all"] += 1
        if not fail & ~BIT["posted"] and j["_pt"] is not None:
            for d in POSTED:
                if j["_pt"] >= now - int(d) * DAY:
                    inc(C["posted"], d)
        if not fail & ~BIT["found"] and j["_fresh"]:
            for d in FOUND:
                if j["_ft"] >= now - int(d) * DAY:
                    inc(C["found"], d)
        if not fail & ~BIT["source"]:
            inc(C["source"], j["source"])
        if not fail & ~BIT["org"]:
            inc(C["org"], j["_org"])
        if not fail & ~BIT["country"]:
            for c in j["countries"]:
                inc(C["country"], c)
        if not fail & ~BIT["level"]:
            inc(C["level"], j["_lv"])
        if not fail & ~BIT["years"]:
            inc(C["years"], j["_yr"])
        if (not fail) if tag_all else not fail & ~BIT["tag"]:
            for t in j["tags"]:
                inc(C["tag"], t)
        if not fail & ~BIT["salary"]:
            for s in j["_sal"]:
                inc(C["salary"], s)
        if not fail & ~BIT["workplace"]:
            inc(C["workplace"], j["_wp"] or "none")
        if not fail & ~BIT["employment"]:
            inc(C["employment"], j["_emp"] or "none")
        if not fail & ~BIT["family"]:
            inc(C["family"], j["_fam"])
        if not fail & ~BIT["review"]:
            inc(C["review"], j["_rv"])
        if not fail & ~BIT["degree"]:
            inc(C["degree"], j["_dg"])
        if not fail & ~BIT["stage"]:
            inc(C["stage"], j["_st"])
        if fv is not None and not fail & ~BIT["fit"]:
            inc(C["fit"], fv)
    return res, C


def eff_sort(f, sr):
    s = f["sort"] if f["sort"] in SORTS else ("relevance" if f["q"].strip() else "posted")
    return "posted" if s == "relevance" and not sr else s


def sort_results(res, key, sr, fitmap=None):
    """Same order as app.js sortResults (descending dates compare as strings; ties by id, newest first)."""
    posted = lambda j: (j["posted_at"] or "", j["id"])                 # noqa: E731
    if key == "fit" and fitmap is not None:                           # best fit first, then the model's score
        res.sort(key=posted, reverse=True)
        res.sort(key=lambda j: (FIT_RANK[(fitmap.get(j["id"]) or ("none",))[0]], (fitmap.get(j["id"]) or (0, 0.0))[1] or 0.0),
                 reverse=True)
    elif key == "found":
        res.sort(key=lambda j: (j["first_seen"] or "", j["posted_at"] or "", j["id"]), reverse=True)
    elif key == "updated":
        res.sort(key=lambda j: (j["updated_at"] or "", j["id"]), reverse=True)
    elif key == "salary":
        res.sort(key=lambda j: (j["_salM"], j["posted_at"] or "", j["id"]), reverse=True)
    elif key == "years":
        res.sort(key=posted, reverse=True)
        res.sort(key=lambda j: j["_years"] if j["_years"] is not None else 99)
    elif key == "title":
        res.sort(key=posted, reverse=True)          # equal titles keep the page's base order (newest first)
        res.sort(key=lambda j: j.setdefault("_tkey", _title_key(j["title"])))
    elif key == "relevance":
        h = sr["hits"]
        res.sort(key=lambda j: (h.get(j["id"], -1), j["posted_at"] or "", j["id"]), reverse=True)
    else:
        res.sort(key=posted, reverse=True)
    return res


def bucket_fn(key, sr, now, fitmap=None):
    if key == "fit" and fitmap is not None:
        return lambda j: FIT_LABEL[(fitmap.get(j["id"]) or ("none",))[0]]
    if key == "relevance":
        return lambda j: "" if j["id"] in sr["hits"] else BODY_ONLY
    if key == "posted":
        def by_posted(j):
            if j["_pt"] is None:
                return "来源未提供发布时间"
            d = (now - j["_pt"]) / DAY
            return "24 小时内发布" if d < 1 else "7 天内" if d < 7 else "30 天内" if d < 30 else "半年内" if d < 180 else "更早"
        return by_posted
    if key == "found":
        def by_found(j):
            d = (now - (j["_ft"] or 0)) / DAY
            return "24 小时内发现" if d < 1 else "7 天内发现" if d < 7 else "更早发现"
        return by_found
    return None


def tiles(idx, now):
    n = {"open": 0, "p1": 0, "p7": 0, "found": 0, "closed7": 0, "marked": 0}
    for j in idx.jobs:
        if not any(c in alerts.DEF_COUNTRY for c in j["countries"]):
            continue                 # a tile opens the default list (Singapore), so it counts that
        if j["_st"] in MARKED:
            n["marked"] += 1
        if j["_st"] == "hidden":
            continue
        if j["status"] == "open":
            n["open"] += 1
            if j["_pt"] is not None and j["_pt"] >= now - DAY:
                n["p1"] += 1
            if j["_pt"] is not None and j["_pt"] >= now - 7 * DAY:
                n["p7"] += 1
            if j["_fresh"] and j["_ft"] >= now - DAY:
                n["found"] += 1
        elif j["_ct"] is not None and j["_ct"] >= now - 7 * DAY:
            n["closed7"] += 1
    return n


def _rows(conn, ids):
    """Full list rows (the old api/jobs item shape, with the AI layer) for these ids, in this order."""
    if not ids:
        return []
    from .server import FROM, LIST_COLS, attach_ai, row_dict
    found = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(f"SELECT {LIST_COLS} {FROM} WHERE j.id IN ({','.join('?' * len(chunk))})", chunk):
            found[r["id"]] = row_dict(r)
    items = [found[i] for i in ids if i in found]
    attach_ai(conn, items)
    return items


def _int(qs, key, default, lo, hi):
    try:
        return max(lo, min(hi, int(qs.get(key, [default])[0])))
    except (TypeError, ValueError):
        return default


def query(conn, raw_qs: str, now=None):
    """GET api/list?<the page's filter string>&page=N&page_size=N[&meta=1][&first_seen_days=N]"""
    qs = parse_qs(raw_qs or "")
    f = decode_filters(raw_qs or "")
    f["group"] = "company" if f.get("group") == "company" else ""
    idx, version = get_index(conn)
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    sr = idx.search(f["q"]) if f["q"].strip() else None
    body = alerts.body_hits(conn, f["q"]) if sr else None
    fsd = (qs.get("first_seen_days") or [""])[0]
    rid = (qs.get("resume") or [""])[0]
    fitmap = fitsel = None
    if rid.isdigit():
        from . import resumes
        with _lock:
            dv = _data_version()
        fitmap = resumes.fit_map(conn, int(rid), dv)
        fitsel = {v for v in ",".join(qs.get("fit") or []).split(",") if v in FIT_RANK}
    res, counts = compute(idx, f, sr, body, now, float(fsd) if re.fullmatch(r"\d+(\.\d+)?", fsd) else None,
                          fitmap, fitsel)
    key = eff_sort(f, sr)
    if fitmap is not None and not f["sort"]:
        key = "fit"                                   # a resume's list opens best fit first
    elif key == "fit" and fitmap is None:
        key = "posted"
    sort_results(res, key, sr, fitmap)
    groups = buckets = None
    bfn = None
    if f["group"] == "company":
        by = {}
        for j in res:
            by.setdefault(j["source"], []).append(j)
        order = sorted(by, key=lambda k: (-len(by[k]), k))
        res = [j for k in order for j in by[k]]
        groups = [[k, len(by[k])] for k in order]
    else:
        bfn = bucket_fn(key, sr, now, fitmap)
        if bfn:
            buckets = {}
            for j in res:
                b = bfn(j)
                buckets[b] = buckets.get(b, 0) + 1
    size = _int(qs, "page_size", DEFAULT_PAGE_SIZE, 1, MAX_PAGE_SIZE)
    pages = max(1, -(-len(res) // size))
    page = _int(qs, "page", 1, 1, pages)
    window = res[(page - 1) * size: page * size]
    items = _rows(conn, [j["id"] for j in window])
    for it, j in zip(items, window):
        if bfn:
            it["_b"] = bfn(j)
        if fitmap is not None:
            from . import resumes
            e = fitmap.get(j["id"])
            it["_fit"] = resumes.fit_detail(e) if e else {"fit": "none"}
        if sr:
            it["_body"] = j["id"] not in sr["hits"]                  # matched only in the JD text (server full-text search)
    out = {"version": version, "total": len(res), "all": len(idx.jobs), "page": page, "page_size": size, "pages": pages,
           "sort": key, "items": items, "counts": counts, "tiles": tiles(idx, now), "groups": groups, "buckets": buckets,
           "search": {"terms": sr["terms"], "raw": sr["raw"]} if sr else None,
           "resume": int(rid) if fitmap is not None else None}
    if (qs.get("meta") or [""])[0] == "1":
        out["meta"] = {"tags": idx.tags, "org_co": idx.org_co, "sources": idx.sources}
    return out

"""Crawl sources: refresh each one's listing for its regions (Singapore; some also the US), then fetch details only where needed.

    python3 -m jobtracker.crawl --due                 # scheduled (hourly timer): whatever is due now
    python3 -m jobtracker.crawl                       # every enabled source (lanes in parallel)
    python3 -m jobtracker.crawl --source google       # one source (repeatable)
    python3 -m jobtracker.crawl --list                # show sources
    python3 -m jobtracker.crawl --reparse             # re-parse stored raw records (no network)
    python3 -m jobtracker.crawl --prune               # back up the DB, then drop out-of-scope postings

Schedule (--due): every source has its own time of day (a stable hash of its key), so the
companies are spread over 24 h instead of all being hit at once. At its time a source gets a
full run: listing + at most DETAIL_CAP detail requests. A source with a backlog (postings
listed but not fetched yet, e.g. after its first run) gets details-only runs of DETAIL_CAP
requests, at least BACKLOG_GAP_H apart, until the backlog is gone. A source that has never
run is due at once.

Lanes: sources on the same servers run one after another in one lane (all Greenhouse
companies share one API host, Workday tenants share a cluster such as wd5, all Feishu Hire
sites share Feishu's servers); different lanes run at the same time, at most MAX_LANES. One
HTTP client per lane, so the per-host gap also holds from one company to the next. In each
hourly invocation a lane stops starting new work after RUN_BUDGET requests, so no platform
gets more than that per hour.
"""
from __future__ import annotations

import argparse
import hashlib
import time
import json
import re
import sqlite3
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from . import config, db
from .http import Blocked, Disallowed, FetchError, PoliteClient
from .sources import Listing, ParseError, all_keys, get_source, regions_of
from .sources.common import dedup_key, in_scope

JOB_FIELDS = [
    "title", "org", "apply_url", "url", "locations_text", "remote", "level", "min_years", "degree",
    "salary_min", "salary_max", "salary_currency", "summary", "responsibilities", "min_quals",
    "pref_quals", "about", "notes_html", "posted_at", "updated_at", "raw",
    # schema v2
    "salary_period", "salary_basis", "posted_at_basis", "requisition_id", "employment_type",
    "workplace_type", "dedup_key", "parser_version",
]
# Fields whose fill rate is tracked per run (source_metrics); a sharp drop flags a format change.
COVERAGE_FIELDS = ["title", "org", "locations_text", "posted_at", "about", "min_years", "level",
                   "employment_type", "workplace_type", "requisition_id", "salary_max"]
CONTRACT_MAX_BAD = 0.2      # more than this share of invalid listings aborts the source run
INTERVAL_HOURS = 24         # default time between full runs of a source (adapter may set interval_hours)
DETAIL_CAP = 40             # detail requests per source per run ("small batches")
BACKLOG_GAP_H = 2           # hours between details-only runs of a source with a backlog
RUN_BUDGET = 300            # requests per lane per --due invocation (about 30-40 min at 5-8 s per request)
MAX_LANES = 8               # lanes (platforms) crawled at the same time
LANE_BUSY_TIMEOUT_MS = 60000  # lanes write to the same SQLite file; a writer waits this long for another


class ContractError(Exception):
    """The source's data no longer matches its contract: write nothing this run."""


def check_listing(src, l) -> str | None:
    """Per-source data contract for one listing. Returns the problem, or None."""
    pat = getattr(src, "id_pattern", r".+")
    if not l.external_id or not re.fullmatch(pat, str(l.external_id)):
        return f"id {l.external_id!r} does not match {pat}"
    r = l.record
    if r is not None:
        if not (r.get("title") or "").strip():
            return "empty title"
        if not r.get("url"):
            return "no url"
        if not r.get("locations"):
            return "no locations"
    return None


def check_record(r) -> str | None:
    if not r or not (r.get("title") or "").strip():
        return "empty title"
    if not r.get("url"):
        return "no url"
    if not r.get("locations"):
        return "no locations"
    return None


def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


class Lock:
    def __init__(self, path):
        self.path, self.fh = path, None

    def __enter__(self):
        self.fh = open(self.path, "w")
        try:
            import fcntl
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except ImportError:
            pass  # not on Linux; fine for development
        except BlockingIOError:
            self.fh.close()
            log("another crawl is already running; nothing to do")
            raise SystemExit(0)
        return self

    def __exit__(self, *a):
        self.fh.close()


def content_hash(d):
    h = hashlib.sha256()
    for k in ("title", "locations_text", "body_text", "org"):
        h.update((str(d.get(k) or "") + "\x00").encode())
    return h.hexdigest()


def apply_detail(conn, job, d, stats, baseline_at, keep_fetch_marks=False):
    now = db.now_iso()
    new_hash = content_hash(d)
    first = job["fetched_at"] is None
    unchanged = (not first) and job["content_hash"] == new_hash
    jid = job["id"]
    if unchanged and not keep_fetch_marks:
        conn.execute("UPDATE jobs SET fetched_at=?, fetched_lastmod=listed_lastmod, fetch_errors=0 WHERE id=?",
                     (now, jid))
        return
    if first and not d.get("posted_at") and baseline_at and not keep_fetch_marks:
        # Source gives no posting date (Sea, Garena): a posting first seen after
        # tracking began was posted since the previous run, so "now" is close.
        d = dict(d, posted_at=now, posted_at_basis="first_seen")
    elif not d.get("posted_at") and job["posted_at"]:
        d = dict(d, posted_at=job["posted_at"], posted_at_basis=job["posted_at_basis"] or "first_seen")
    if not d.get("dedup_key"):
        company = conn.execute("SELECT name FROM sources WHERE id=?", (job["source_id"],)).fetchone()
        d = dict(d, dedup_key=dedup_key(company[0] if company else "", d.get("title"), d.get("locations")))
    sets = ", ".join(f"{k}=?" for k in JOB_FIELDS)
    vals = [d.get(k) for k in JOB_FIELDS]
    if keep_fetch_marks:
        conn.execute(f"UPDATE jobs SET {sets}, content_hash=? WHERE id=?", vals + [new_hash, jid])
    else:
        conn.execute(
            f"UPDATE jobs SET {sets}, content_hash=?, fetched_at=?, fetched_lastmod=listed_lastmod,"
            " fetch_errors=0 WHERE id=?", vals + [new_hash, now, jid])
    conn.execute("DELETE FROM job_locations WHERE job_id=?", (jid,))
    conn.executemany(
        "INSERT INTO job_locations(job_id, label, city, region, country) VALUES (?,?,?,?,?)",
        [(jid, l.get("label"), l.get("city"), l.get("region"), l.get("country")) for l in d["locations"]])
    conn.execute("DELETE FROM job_tags WHERE job_id=?", (jid,))
    conn.executemany("INSERT OR IGNORE INTO job_tags(job_id, tag) VALUES (?,?)", [(jid, t) for t in d["tags"]])
    conn.execute("DELETE FROM jobs_fts WHERE rowid=?", (jid,))
    conn.execute("INSERT INTO jobs_fts(rowid, title, org, locations, body) VALUES (?,?,?,?,?)",
                 (jid, d.get("title"), d.get("org"), d.get("locations_text"), d.get("body_text")))
    if keep_fetch_marks:
        return
    if first:
        prev = find_repost(conn, job, d)
        if prev:
            conn.execute("UPDATE jobs SET repost_of=? WHERE id=?", (prev, jid))
            db.add_event(conn, jid, "repost", f"re-posting of job {prev}", now)
            stats["reposts"] = stats.get("reposts", 0) + 1
        db.add_event(conn, jid, "new", None if baseline_at else "initial", now)
        stats["new"] += 1
    else:
        db.add_event(conn, jid, "updated", None, now)
        stats["updated"] += 1


def find_repost(conn, job, d):
    """A closed posting of the same source that this new one re-posts: same requisition
    (ignoring a -1 / -12 posting suffix), or same dedup key closed within the last 30 days."""
    req = re.sub(r"-\d{1,2}$", "", d.get("requisition_id") or "") or None    # "-1" posting suffix; not "R-1518" -> "R"
    since = (datetime.now(timezone.utc) - timedelta(days=30)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    row = None
    if req:
        row = conn.execute(
            "SELECT id FROM jobs WHERE source_id=? AND id!=? AND status='closed' AND requisition_id IS NOT NULL "
            "AND (requisition_id=? OR requisition_id LIKE ?) ORDER BY closed_at DESC LIMIT 1",
            (job["source_id"], job["id"], req, req + "-%")).fetchone()
    if row is None and d.get("dedup_key"):
        row = conn.execute(
            "SELECT id FROM jobs WHERE source_id=? AND id!=? AND status='closed' AND dedup_key=? AND closed_at>=? "
            "ORDER BY closed_at DESC LIMIT 1", (job["source_id"], job["id"], d["dedup_key"], since)).fetchone()
    return row[0] if row else None


def close_job(conn, job_id, reason, stats):
    now = db.now_iso()
    conn.execute("UPDATE jobs SET status='closed', closed_at=?, fetched_at=COALESCE(fetched_at, ?),"
                 " fetched_lastmod=listed_lastmod WHERE id=?", (now, now, job_id))
    db.add_event(conn, job_id, "closed", reason, now)
    stats["closed"] += 1


def reconcile(conn, sid, res, stats, baseline_at, regions=None):
    now = db.now_iso()
    existing = {r["external_id"]: r for r in conn.execute("SELECT * FROM jobs WHERE source_id=?", (sid,))}
    open_before = sum(1 for r in existing.values() if r["status"] == "open")
    seen = set()
    for l in res.listings:
        if l.record is not None and not in_scope(l.record["locations"], regions):
            stats["skipped"] += 1
            continue
        seen.add(l.external_id)
        row = existing.get(l.external_id)
        if row is None:
            conn.execute(
                "INSERT INTO jobs(source_id, external_id, url, title, listed_lastmod, first_seen, last_seen)"
                " VALUES (?,?,?,?,?,?,?)",
                (sid, l.external_id, l.url, l.title_hint, l.lastmod, now, now))
        else:
            conn.execute("UPDATE jobs SET last_seen=?, missed_count=0, url=?,"
                         " listed_lastmod=COALESCE(?, listed_lastmod) WHERE id=?",
                         (now, l.url, l.lastmod, row["id"]))
            if row["status"] == "closed":
                conn.execute("UPDATE jobs SET status='open', closed_at=NULL WHERE id=?", (row["id"],))
                db.add_event(conn, row["id"], "reopened", "back in listing", now)
                stats["reopened"] += 1
        if l.record is not None:
            job = conn.execute("SELECT * FROM jobs WHERE source_id=? AND external_id=?",
                               (sid, l.external_id)).fetchone()
            apply_detail(conn, job, l.record, stats, baseline_at)
            stats["fetched"] += 1

    def miss(row, reason):
        missed = row["missed_count"] + 1
        if missed >= config.MISSES_TO_CLOSE:
            conn.execute("UPDATE jobs SET missed_count=? WHERE id=?", (missed, row["id"]))
            close_job(conn, row["id"], reason, stats)
        else:
            conn.execute("UPDATE jobs SET missed_count=? WHERE id=?", (missed, row["id"]))

    others = [r for ext, r in existing.items() if ext not in seen and r["status"] == "open"]
    if res.alive is not None:
        for row in others:
            if row["external_id"] in res.alive:
                conn.execute("UPDATE jobs SET last_seen=?, missed_count=0,"
                             " listed_lastmod=COALESCE(?, listed_lastmod) WHERE id=?",
                             (now, res.alive[row["external_id"]], row["id"]))
            else:
                miss(row, "removed from listing")
    elif res.complete:
        # Guard: a listing that suddenly lost over half of a sizeable set is more
        # likely an API hiccup than a hiring freeze. Do not close anything then.
        if open_before >= 10 and len(seen) < open_before * 0.5:
            res.warnings.append(f"列表从 {open_before} 骤降到 {len(seen)}，本次不做下架判断")
        else:
            for row in others:
                miss(row, "removed from listing")


def _iso_in(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0) \
        .isoformat().replace("+00:00", "Z")


def run_source(conn, key: str, max_fetch: int, details_only: bool = False, client=None) -> str:
    src = get_source(key)
    srow = db.ensure_source(conn, src.key, src.name, src.kind)
    sid = srow["id"]
    if srow["cooldown_until"] and srow["cooldown_until"] > db.now_iso():
        log(f"{key}: cooling down until {srow['cooldown_until']}, skipping")
        return "skipped"
    stats = dict(fetched=0, new=0, updated=0, closed=0, reopened=0, errors=0, skipped=0)
    run_id = conn.execute("INSERT INTO crawl_runs(source_id, started_at, status, mode) VALUES (?,?, 'running', ?)",
                          (sid, db.now_iso(), "details" if details_only else "full")).lastrowid
    conn.commit()
    client = client or PoliteClient()
    req0 = client.requests                     # the client may be shared by the sources of a lane
    status, notes, listed, scope_total = "ok", [], None, None
    try:
        state_key = f"{src.key}.listing_state"
        state = json.loads(db.meta_get(conn, state_key) or "{}")
        state["_first_run"] = not srow["baseline_at"]      # adapters may fetch in bulk the first time
        res = None if details_only else src.list_postings(client, state)
        state.pop("_first_run", None)
        if details_only:
            log(f"{key}: details only (backlog)")
        elif res is None:
            log(f"{key}: listing unchanged (304)")
        else:
            # Data contract: a run whose listings largely fail the contract writes nothing.
            bad = [(l.external_id, p) for l in res.listings for p in [check_listing(src, l)] if p]
            if res.listings and len(bad) > max(2, CONTRACT_MAX_BAD * len(res.listings)):
                raise ContractError(f"{len(bad)}/{len(res.listings)} listings break the contract, e.g. {bad[:3]}")
            if bad:
                notes.append(f"{len(bad)} 条不符合数据约定已跳过：{bad[:3]}")
                bad_ids = {b[0] for b in bad}
                res.listings = [l for l in res.listings if l.external_id not in bad_ids]
                res.complete = False          # don't close anything on a partial listing
            listed, scope_total = len(res.listings), res.scope_total
            reconcile(conn, sid, res, stats, srow["baseline_at"], regions_of(src))
            db.meta_set(conn, state_key, json.dumps(state))
            notes += res.warnings
            if res.note:
                notes.append(res.note)
            conn.commit()
            log(f"{key}: listed {listed}" + (f" (site says {scope_total})" if scope_total is not None else ""))

        if hasattr(src, "fetch_detail"):
            queue = conn.execute(
                "SELECT * FROM jobs WHERE source_id=? AND status='open' AND fetch_errors < 5 AND"
                " (fetched_at IS NULL OR COALESCE(fetched_lastmod,'') != COALESCE(listed_lastmod,''))"
                " ORDER BY listed_lastmod DESC LIMIT ?", (sid, max_fetch)).fetchall()
            for job in queue:
                try:
                    d = src.fetch_detail(client, Listing(job["external_id"], job["url"], job["listed_lastmod"]))
                except (Blocked, Disallowed):
                    raise
                except (FetchError, ParseError, ValueError) as e:
                    log(f"{key}: error on {job['external_id']}: {e}")
                    stats["errors"] += 1
                    conn.execute("UPDATE jobs SET fetch_errors=fetch_errors+1 WHERE id=?", (job["id"],))
                    conn.commit()
                    continue
                if d is None:
                    close_job(conn, job["id"], "detail page gone", stats)
                elif check_record(d):
                    log(f"{key}: contract: {job['external_id']} {check_record(d)}")
                    stats["errors"] += 1
                    conn.execute("UPDATE jobs SET fetch_errors=fetch_errors+1 WHERE id=?", (job["id"],))
                else:
                    apply_detail(conn, job, d, stats, srow["baseline_at"])
                    stats["fetched"] += 1
                conn.commit()

        notes += record_coverage(conn, sid, run_id)
        pending = conn.execute("SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open'"
                               " AND fetched_at IS NULL AND fetch_errors < 5", (sid,)).fetchone()[0]
        if not srow["baseline_at"] and pending == 0:
            conn.execute("UPDATE sources SET baseline_at=? WHERE id=?", (db.now_iso(), sid))
        if pending or stats["errors"]:
            status = "partial"
            if pending:
                notes.append(f"{pending} 个待抓取")
        if notes:
            status = "partial" if status == "ok" and any("遗漏" in n or "骤降" in n for n in notes) else status
    except Blocked as e:
        until = _iso_in(config.COOLDOWN_HOURS)
        conn.execute("UPDATE sources SET cooldown_until=? WHERE id=?", (until, sid))
        status = "blocked"
        notes.append(f"{e}; 暂停到 {until}")
        log(f"{key}: BLOCKED {e}")
    except Disallowed as e:
        status = "error"
        notes.append(f"robots.txt 不允许：{e}")
        log(f"{key}: robots.txt disallows {e}")
    except Exception as e:  # noqa: BLE001
        status = "error"
        notes.append(f"{type(e).__name__}: {e}")
        traceback.print_exc()
    finally:
        conn.execute(
            "UPDATE crawl_runs SET finished_at=?, status=?, listed=?, requests=?, fetched=?, new=?,"
            " updated=?, closed=?, reopened=?, errors=?, scope_total=?, message=? WHERE id=?",
            (db.now_iso(), status, listed or 0, client.requests - req0, stats["fetched"], stats["new"],
             stats["updated"], stats["closed"], stats["reopened"], stats["errors"], scope_total,
             "；".join(notes) or None, run_id))
        conn.commit()
    log(f"{key}: {status} {stats} requests={client.requests - req0}")
    return status


def slot_offset_s(key: str, interval_h: int) -> int:
    """Stable per-source offset inside its interval: spreads the sources over the day."""
    return int(hashlib.sha1(key.encode()).hexdigest(), 16) % (interval_h * 3600)


def last_slot(key: str, interval_h: int, now: float) -> float:
    period, off = interval_h * 3600, slot_offset_s(key, interval_h)
    return ((now - off) // period) * period + off


def next_slot(key: str, interval_h: int, now: float | None = None) -> float:
    now = time.time() if now is None else now
    return last_slot(key, interval_h, now) + interval_h * 3600


def _epoch(iso_s):
    if not iso_s:
        return None
    return datetime.fromisoformat(iso_s.replace("Z", "+00:00")).timestamp()


def plan_due(conn, keys, now=None):
    """-> (full, backlog): source keys due for a full run, and keys due for a details-only run."""
    now = time.time() if now is None else now
    full, new, backlog = [], [], []
    for key in keys:
        src = get_source(key)
        interval = getattr(src, "interval_hours", INTERVAL_HOURS)
        row = conn.execute("SELECT id, baseline_at FROM sources WHERE key=?", (key,)).fetchone()
        if row is None:
            new.append((0, key))
            continue
        lf = conn.execute("SELECT MAX(started_at) FROM crawl_runs WHERE source_id=? AND COALESCE(mode,'full')='full'",
                          (row["id"],)).fetchone()[0]
        la = conn.execute("SELECT MAX(started_at) FROM crawl_runs WHERE source_id=?", (row["id"],)).fetchone()[0]
        slot = last_slot(key, interval, now)
        if lf is None:
            new.append((0, key))
        elif _epoch(lf) < slot:
            full.append((slot, key))
        elif hasattr(src, "fetch_detail"):
            pending = conn.execute("SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open' AND fetch_errors < 5"
                                   " AND (fetched_at IS NULL OR COALESCE(fetched_lastmod,'') != COALESCE(listed_lastmod,''))",
                                   (row["id"],)).fetchone()[0]
            if pending and now - _epoch(la) >= BACKLOG_GAP_H * 3600:
                backlog.append((_epoch(la), key))
    full.sort()
    backlog.sort()
    return [k for _, k in full] + [k for _, k in new], [k for _, k in backlog]


def run_due(keys) -> int:
    conn = db.connect()
    db.init(conn)
    if config.role() != "primary":
        log(f"this node's role is {config.role()!r}; only the primary crawls. Nothing to do.")
        return 0
    full, backlog = plan_due(conn, keys)
    conn.close()
    log(f"due: full={full} backlog={backlog}")
    results, spent = run_lanes([(k, "full") for k in full] + [(k, "details") for k in backlog], DETAIL_CAP, RUN_BUDGET)
    log(f"summary ({sum(spent.values())} requests; per lane {spent}): " + ", ".join(f"{k}={v}" for k, v in results.items()))
    return 0


def lane_of(key: str) -> str:
    """Sources on the same servers share a lane (one after another); different lanes run at the same time."""
    src = get_source(key)
    if getattr(src, "lane", None):
        return src.lane
    name = type(src).__name__
    if name.startswith("Eightfold"):
        return "eightfold"
    if name == "Workday":                      # tenants share a cluster: ocbc.wd102, nvidia.wd5 ...
        m = re.match(r"[^.]+\.(wd\d+)\.myworkdayjobs\.com$", getattr(src, "host", "") or "")
        return "workday-" + (m.group(1) if m else getattr(src, "host", key))
    return name.lower()                         # one class = one platform (Greenhouse, Lever, FeishuHire ...) or one company


def run_lanes(work, max_fetch: int, budget=None):
    """work: [(key, mode)] in order. Runs each lane's share in order, lanes in parallel.
    -> ({"key:mode": status}, {lane: requests})"""
    lanes = {}
    for key, mode in work:
        lanes.setdefault(lane_of(key), []).append((key, mode))
    results, spent = {}, {}

    def lane(name, todo):
        conn = db.connect()
        conn.execute(f"PRAGMA busy_timeout={LANE_BUSY_TIMEOUT_MS}")
        client = PoliteClient()                # one client per lane: robots.txt cache and per-host gaps carry over
        try:
            for i, (key, mode) in enumerate(todo):
                if budget is not None and client.requests >= budget:
                    log(f"{name}: request budget ({budget}) used; {len(todo) - i} wait for the next run")
                    break
                results[f"{key}:{mode}"] = st = run_source(conn, key, max_fetch, details_only=(mode == "details"), client=client)
                if st == "blocked" and i + 1 < len(todo):   # the platform pushed back: leave its other companies alone too
                    log(f"{name}: {key} was refused; the other {len(todo) - i - 1} in this lane wait for the next run")
                    break
        except Exception:  # noqa: BLE001 - one lane failing must not stop the others
            traceback.print_exc()
        finally:
            spent[name] = client.requests
            conn.close()

    if lanes:
        log("lanes: " + "; ".join(f"{n}={[k for k, _ in t]}" for n, t in lanes.items()))
        with ThreadPoolExecutor(max_workers=min(MAX_LANES, len(lanes)), thread_name_prefix="lane") as ex:
            for f in [ex.submit(lane, n, t) for n, t in lanes.items()]:
                f.result()
    return results, spent


def record_coverage(conn, sid, run_id) -> list:
    """Store each tracked field's fill rate for this source; warn on a drop of >30 points."""
    total = conn.execute("SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open' AND fetched_at IS NOT NULL",
                         (sid,)).fetchone()[0]
    if not total:
        return []
    warnings = []
    for f in COVERAGE_FIELDS:
        filled = conn.execute(f"SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open' AND fetched_at IS NOT NULL "
                              f"AND {f} IS NOT NULL AND {f} != ''", (sid,)).fetchone()[0]
        prev = conn.execute("SELECT m.filled, m.total FROM source_metrics m JOIN crawl_runs r ON r.id=m.run_id "
                            "WHERE r.source_id=? AND m.field=? AND m.run_id<? ORDER BY m.run_id DESC LIMIT 1",
                            (sid, f, run_id)).fetchone()
        conn.execute("INSERT OR REPLACE INTO source_metrics(run_id, field, filled, total) VALUES (?,?,?,?)",
                     (run_id, f, filled, total))
        if prev and prev[1] and (prev[0] / prev[1]) - (filled / total) > 0.30:
            warnings.append(f"字段覆盖率骤降：{f} {prev[0]}/{prev[1]} → {filled}/{total}")
    return warnings


def run(keys, max_fetch: int) -> int:
    conn = db.connect()
    db.init(conn)
    if config.role() != "primary":
        log(f"this node's role is {config.role()!r}; only the primary crawls. Nothing to do.")
        return 0
    conn.close()
    results, spent = run_lanes([(k, "full") for k in keys], max_fetch)
    log(f"summary ({sum(spent.values())} requests; per lane {spent}): " + ", ".join(f"{k}={v}" for k, v in results.items()))
    return 0


def reparse(keys) -> int:
    """Re-run the parsers over stored raw records (after improving a parser). No network."""
    conn = db.connect()
    db.init(conn)
    n, failed = 0, 0
    for key in keys:
        src = get_source(key)
        if not hasattr(src, "parse_raw"):
            log(f"{key}: no parse_raw, skipped")
            continue
        sid = db.ensure_source(conn, src.key, src.name, src.kind)["id"]
        for job in conn.execute("SELECT * FROM jobs WHERE source_id=? AND raw IS NOT NULL", (sid,)).fetchall():
            raw = json.loads(job["raw"])
            if key == "grab" and isinstance(raw, dict) and "description" not in raw:
                raw["description"] = job["about"]          # v1 stored Grab raw without the JD
            try:
                d = src.parse_raw(raw, job["url"])
            except Exception as e:  # noqa: BLE001
                failed += 1
                log(f"{key}: cannot re-parse job {job['id']}: {type(e).__name__}: {e}")
                continue
            apply_detail(conn, job, d, {}, None, keep_fetch_marks=True)
            n += 1
    conn.commit()
    log(f"re-parsed {n} postings ({failed} failed)")
    return 0 if not failed else 1


def prune() -> int:
    """Back up the DB, then delete postings outside their source's regions (and never-fetched stubs)."""
    conn = db.connect()
    db.init(conn)
    backup = config.DATA_DIR / f"jobs-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
    dst = sqlite3.connect(str(backup))
    conn.backup(dst)
    dst.close()
    log(f"backup written: {backup}")
    ids = []
    for key, sid in conn.execute("SELECT key, id FROM sources").fetchall():
        try:
            regions = regions_of(get_source(key))
        except KeyError:
            continue                    # source no longer in the catalog: leave its postings alone
        q = ",".join("?" * len(regions))
        ids += [r[0] for r in conn.execute(
            "SELECT j.id FROM jobs j LEFT JOIN user_state u ON u.job_id=j.id WHERE j.source_id=? AND u.job_id IS NULL"
            " AND (j.fetched_at IS NULL OR NOT EXISTS (SELECT 1 FROM job_locations l WHERE l.job_id=j.id"
            f" AND l.country IN ({q})))", (sid, *regions))]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        conn.execute(f"DELETE FROM jobs_fts WHERE rowid IN ({q})", chunk)
        conn.execute(f"DELETE FROM jobs WHERE id IN ({q})", chunk)
    conn.commit()
    conn.execute("VACUUM")
    log(f"deleted {len(ids)} out-of-scope or unfetched postings (marked ones are kept)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", action="append", help="source key (repeatable); default: all enabled")
    ap.add_argument("--max-fetch", type=int, default=config.MAX_FETCH_PER_RUN)
    ap.add_argument("--reparse", action="store_true")
    ap.add_argument("--prune", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--due", action="store_true", help="scheduled mode: run what is due now")
    a = ap.parse_args(argv)
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    keys = a.source or all_keys()
    if a.list:
        for k in all_keys():
            s = get_source(k)
            print(f"{k:14} {s.name:22} {s.method}")
        return 0
    if a.reparse:
        return reparse(keys)
    with Lock(config.DATA_DIR / "crawl.lock"):
        if a.prune:
            return prune()
        if a.due:
            return run_due(keys)
        return run(keys, a.max_fetch)


if __name__ == "__main__":
    sys.exit(main())

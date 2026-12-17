"""Dashboard server: JSON API + static frontend. Standard library only.

    python3 -m jobtracker.server            # 127.0.0.1:8087 (nginx proxies /jobs/ to it)

API (all GET unless noted; filters are query parameters, see build_filters):
    /api/stats                      counts, crawl health, backfill progress
    /api/jobs?...                   filtered, sorted, paged list
    /api/facets?...                 counts per filter value, given the other filters
    /api/jobs/<id>                  full posting + history + your state
    POST /api/jobs/<id>/state       {"stage": "...", "note": "..."}
    /api/board                      postings you have marked, grouped by stage
    /api/runs                       recent crawl runs
    /api/export.csv?...             same filters as /api/jobs, as CSV
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import mimetypes
import os
import re
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import config, db
from .salary import estimate as salary_estimate


def review_progress() -> dict:
    """The AI review runner's latest progress, pushed here after every batch (review put-progress)."""
    jf, mf = config.DATA_DIR / "review-progress.json", config.DATA_DIR / "review-progress.md"
    if not jf.exists():
        return {"available": False}
    return {"available": True, "data": json.loads(jf.read_text(encoding="utf-8") or "{}"),
            "md": mf.read_text(encoding="utf-8") if mf.exists() else "",
            "published_at": datetime.fromtimestamp(jf.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")}


REVIEW_FIELDS = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree",
                 "posted_date"]
_quality_cache = {"t": 0.0, "data": None}


def review_quality(conn) -> dict:
    """What the reviews look like in the database (cached 60 s): which engine reviewed the open postings, how
    the local model's current reviews treated each field, and reviews stored per hour (last 24 h, by model)."""
    import time as _t
    if _quality_cache["data"] is not None and _t.time() - _quality_cache["t"] < 60:
        return _quality_cache["data"]
    by_engine = {}
    for eng, st, n in conn.execute(
            "SELECT COALESCE(review_engine, ''), COALESCE(review_status, ''), COUNT(*) FROM jobs "
            "WHERE status = 'open' AND fetched_at IS NOT NULL GROUP BY 1, 2"):
        key = eng if st == "verified" else ("given up" if st == "invalid" else "not reviewed")
        by_engine[key] = by_engine.get(key, 0) + n
    fields = {f: {"ok": 0, "corrected": 0, "filled": 0, "unknown": 0, "verified": 0, "unverified": 0}
              for f in REVIEW_FIELDS}
    ph = ",".join("?" * len(REVIEW_FIELDS))
    for f, st, n, ver, unver in conn.execute(
            "SELECT d.field, d.status, COUNT(*), SUM(d.verified = 1), SUM(d.verified = 0) FROM derived_fields d "
            "JOIN jobs j ON j.id = d.job_id WHERE j.status = 'open' AND j.review_status = 'verified' "
            f"AND j.review_engine LIKE 'local:%' AND d.field IN ({ph}) GROUP BY 1, 2", REVIEW_FIELDS):
        if st in fields[f]:
            fields[f][st] += n
        fields[f]["verified"] += ver or 0
        fields[f]["unverified"] += unver or 0
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%dT%H")
    hourly = [{"hour": h + ":00:00Z", "model": m, "n": n} for h, m, n in conn.execute(
        "SELECT substr(created_at, 1, 13), engine || ':' || model, COUNT(*) FROM job_reviews "
        "WHERE status = 'verified' AND created_at >= ? GROUP BY 1, 2 ORDER BY 1", (since,))]
    data = {"by_engine": by_engine, "local_fields": fields,
            "local_reviewed": sum(fields["title"][k] for k in ("ok", "corrected", "filled", "unknown")),
            "hourly": hourly, "computed_at": db.now_iso()}
    _quality_cache.update(t=_t.time(), data=data)
    return data


def _md_inline(s: str) -> str:
    import html as _h
    s = _h.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def progress_page(p: dict) -> str:
    """Self-contained, phone-friendly page; refreshes every 30 s."""
    if not p.get("available"):
        body = "<p>还没有审核进度。</p>"
    else:
        out, in_list, rows = [], False, []

        def flush_table():
            if rows:
                head, *rest = [r for r in rows if not re.fullmatch(r"\|[-| ]+\|", r)]
                cells = lambda r: [c.strip() for c in r.strip("|").split("|")]  # noqa: E731
                out.append("<div class=t><table><tr>" + "".join(f"<th>{_md_inline(c)}</th>" for c in cells(head))
                           + "</tr>" + "".join("<tr>" + "".join(f"<td>{_md_inline(c)}</td>" for c in cells(r))
                                              + "</tr>" for r in rest) + "</table></div>")
                rows.clear()
        for line in p["md"].splitlines():
            if line.startswith("|"):
                rows.append(line)
                continue
            flush_table()
            if line.startswith("- "):
                if not in_list:
                    out.append("<ul>")
                    in_list = True
                out.append(f"<li>{_md_inline(line[2:])}</li>")
                continue
            if in_list:
                out.append("</ul>")
                in_list = False
            if line.startswith("# "):
                out.append(f"<h1>{_md_inline(line[2:])}</h1>")
            elif line.strip():
                out.append(f"<p>{_md_inline(line)}</p>")
        flush_table()
        if in_list:
            out.append("</ul>")
        d = p.get("data") or {}
        pct = 100 * d.get("verified", 0) / d["open"] if d.get("open") else 0
        body = (f"<div class=bar><i style='width:{pct:.1f}%'></i></div>" + "".join(out)
                + f"<p class=m>发布于 {p['published_at']} · 每 30 秒自动刷新</p>")
    return ("<!doctype html><html lang=zh-CN><meta charset=utf-8><meta name=viewport content='width=device-width,"
            "initial-scale=1'><meta http-equiv=refresh content=30><title>AI 审核进度</title><style>"
            ":root{color-scheme:light dark}body{font:14px/1.5 -apple-system,'Segoe UI','PingFang SC',sans-serif;"
            "max-width:860px;margin:0 auto;padding:16px}h1{font-size:20px}.t{overflow-x:auto}table{border-collapse:"
            "collapse;font-size:13px}td,th{border:1px solid #8884;padding:4px 8px;text-align:left;white-space:nowrap}"
            "code{background:#8882;padding:0 4px;border-radius:4px}.bar{height:8px;background:#8883;border-radius:4px;"
            "overflow:hidden}.bar i{display:block;height:100%;background:#2f6fde}.m{color:#888;font-size:12px}"
            "</style>" + body + "</html>")

STAGES = ["starred", "applying", "applied", "interview", "offer", "closed", "hidden"]
SORTS = {
    "posted": "j.posted_at DESC, j.id DESC",
    "updated": "j.updated_at DESC, j.id DESC",
    "found": "j.first_seen DESC, j.posted_at DESC",
    "title": "j.title COLLATE NOCASE ASC",
    "years": "COALESCE(j.min_years, 99) ASC, j.posted_at DESC",
    "salary": "COALESCE(j.salary_max, 0) DESC, j.posted_at DESC",
}
LIST_COLS = (
    "j.id, j.external_id, j.title, j.org, j.locations_text, j.remote, j.level, j.min_years, j.degree,"
    " j.salary_min, j.salary_max, j.salary_currency, j.summary, j.url, j.posted_at, j.updated_at,"
    " j.first_seen, j.last_seen, j.status, j.closed_at, s.key AS source, s.name AS company, u.stage, u.note,"
    " j.employment_type, j.workplace_type, j.requisition_id, j.salary_period, j.salary_basis, j.posted_at_basis,"
    " j.review_status, j.reviewed_at, j.repost_of,"
    " (SELECT group_concat(tag, '|') FROM job_tags t WHERE t.job_id = j.id) AS tags,"
    " (SELECT group_concat(DISTINCT country) FROM job_locations l WHERE l.job_id = j.id) AS countries"
)
FROM = "FROM jobs j JOIN sources s ON s.id = j.source_id LEFT JOIN user_state u ON u.job_id = j.id"


def _csv(qs, key):
    vals = []
    for v in qs.get(key, []):
        vals += [x.strip() for x in v.split(",") if x.strip()]
    return vals


def _one(qs, key, default=None):
    v = qs.get(key)
    return v[0] if v and v[0] != "" else default


def iso_days_ago(days: float) -> str:
    t = datetime.now(timezone.utc) - timedelta(days=days)
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def fts_query(q: str) -> str:
    """User text -> safe FTS5 query: every word must match (prefix match on words of 3+ characters,
    so "ai" does not also find "aim")."""
    words = re.findall(r"[\w+#.]+", q, re.UNICODE)
    return " ".join('"' + w.replace('"', '""') + '"' + ("*" if len(w) > 2 else "") for w in words[:12])


def build_filters(qs, skip=None):
    """Return (where_sql, args). `skip` names one facet to leave out (for facet counts)."""
    w, a = ["j.fetched_at IS NOT NULL"], []
    status = _one(qs, "status", "open")
    if status in ("open", "closed"):
        w.append("j.status = ?")
        a.append(status)
    q = _one(qs, "q")
    if q and fts_query(q):
        w.append("j.id IN (SELECT rowid FROM jobs_fts WHERE jobs_fts MATCH ?)")
        a.append(fts_query(q))
    if skip != "source" and _csv(qs, "source"):
        vals = _csv(qs, "source")
        w.append(f"s.key IN ({','.join('?' * len(vals))})")
        a += vals
    if skip != "country" and _csv(qs, "country"):
        vals = _csv(qs, "country")
        w.append(f"j.id IN (SELECT job_id FROM job_locations WHERE country IN ({','.join('?' * len(vals))}))")
        a += vals
    if skip != "org" and _csv(qs, "org"):
        vals = _csv(qs, "org")
        w.append(f"j.org IN ({','.join('?' * len(vals))})")
        a += vals
    if skip != "level" and _csv(qs, "level"):
        vals = _csv(qs, "level")
        parts = []
        if "none" in vals:
            parts.append("j.level IS NULL")
        nums = [int(v) for v in vals if v.isdigit()]
        if nums:
            parts.append(f"j.level IN ({','.join('?' * len(nums))})")
            a += nums
        if parts:
            w.append("(" + " OR ".join(parts) + ")")
    if skip != "degree" and _csv(qs, "degree"):
        nums = [int(v) for v in _csv(qs, "degree") if v.isdigit()]
        if nums:
            w.append(f"j.degree IN ({','.join('?' * len(nums))})")
            a += nums
    if skip != "tag" and _csv(qs, "tag"):
        vals = _csv(qs, "tag")
        w.append(f"j.id IN (SELECT job_id FROM job_tags WHERE tag IN ({','.join('?' * len(vals))}))")
        a += vals
    if _one(qs, "remote") == "1":
        w.append("j.remote = 1")
    if _one(qs, "salary") == "1":
        w.append("j.salary_max IS NOT NULL")
    years_max = _one(qs, "years_max")
    if years_max and years_max.isdigit():
        w.append("(j.min_years IS NULL OR j.min_years <= ?)")
        a.append(int(years_max))
    posted = _one(qs, "posted_days")
    if posted:
        w.append("j.posted_at >= ?")
        a.append(iso_days_ago(float(posted)))
    found = _one(qs, "found_days")
    if found:
        w.append("j.id IN (SELECT job_id FROM job_events WHERE kind='new' AND detail IS NULL AND ts >= ?)")
        a.append(iso_days_ago(float(found)))
    stage = _one(qs, "stage", "")
    if skip != "stage":
        if stage == "":
            w.append("(u.stage IS NULL OR u.stage != 'hidden')")
        elif stage == "none":
            w.append("u.stage IS NULL")
        elif stage == "marked":
            w.append("u.stage IS NOT NULL AND u.stage != 'hidden'")
        elif stage in STAGES:
            w.append("u.stage = ?")
            a.append(stage)
        # stage == 'all': no condition
    return " AND ".join(w), a


def row_dict(r):
    d = dict(r)
    if "tags" in d:
        d["tags"] = d["tags"].split("|") if d["tags"] else []
    if "countries" in d:
        d["countries"] = d["countries"].split(",") if d["countries"] else []
    return d


def attach_ai(conn, items):
    """Add item["ai"]: the AI review's accepted field values ({field: value}), for verified postings.
    Source fields are never replaced; the frontend decides how to show the AI layer.
    Also item["est"]: the salary estimate (jobtracker.salary.estimate) or None."""
    ids = [i["id"] for i in items if i.get("review_status") == "verified"]
    by = {}
    for k in range(0, len(ids), 500):
        chunk = ids[k:k + 500]
        for r in conn.execute(f"SELECT job_id, field, value, status, verified FROM derived_fields WHERE accepted=1 "
                              f"AND job_id IN ({','.join('?' * len(chunk))})", chunk):
            try:
                v = json.loads(r[2]) if r[2] is not None else None
            except ValueError:
                v = r[2]
            by.setdefault(r[0], {})[r[1]] = v
    for i in items:
        i["ai"] = by.get(i["id"])
    salary_estimate.attach(items)          # item["est"]: the model's pay estimate where the posting states none

class Api:
    """One SQLite connection per server thread (WAL mode lets the crawler write meanwhile)."""

    def __init__(self):
        conn = db.connect()
        db.init(conn)
        conn.close()
        self._local = threading.local()

    @property
    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = self._local.conn = db.connect()
        return c

    def stats(self, qs):
        c = self.conn
        def one(sql, *a):
            row = c.execute(sql, a).fetchone()
            return row[0] if row else None
        try:
            from .sources import registry, regions_of
            reg = {k: f() for k, f in registry().items()}
        except Exception:  # noqa: BLE001 - the dashboard must work even if an adapter is broken
            reg = {}
        try:   # trial sources (jobtracker/trial_browserlike.py) run from their own timer, not from the catalog
            from .trial_browserlike import TRIAL
            for k, f in TRIAL.items():
                reg.setdefault(k, f())
        except Exception:  # noqa: BLE001
            pass
        sources = []
        for s in c.execute("SELECT * FROM sources ORDER BY id"):
            last = c.execute("SELECT * FROM crawl_runs WHERE source_id=? ORDER BY id DESC LIMIT 1",
                             (s["id"],)).fetchone()
            last_ok = c.execute("SELECT finished_at, scope_total FROM crawl_runs WHERE source_id=? AND status IN"
                                " ('ok','partial') ORDER BY id DESC LIMIT 1", (s["id"],)).fetchone()
            a = reg.get(s["key"])
            sources.append({
                "key": s["key"], "name": s["name"], "baseline_at": s["baseline_at"],
                "next_run_at": _next_run(s["key"], a),
                "cooldown_until": s["cooldown_until"], "active": a is not None,
                "method": getattr(a, "method", None), "coverage": getattr(a, "coverage", None),
                "requests_per_run": getattr(a, "requests_per_run", None),
                "regions": regions_of(a) if a is not None else [],
                "open": one("SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open'"
                            " AND fetched_at IS NOT NULL", s["id"]),
                "pending": one("SELECT COUNT(*) FROM jobs WHERE source_id=? AND status='open'"
                               " AND fetched_at IS NULL", s["id"]),
                "site_total": one("SELECT scope_total FROM crawl_runs WHERE source_id=? AND scope_total IS NOT NULL"
                                  " ORDER BY id DESC LIMIT 1", s["id"]) if last_ok else None,
                "last_run": dict(last) if last else None,
                "last_success_at": last_ok["finished_at"] if last_ok else None,
            })
        for k, a in reg.items():   # registered but never run yet
            if not any(x["key"] == k for x in sources):
                sources.append({"key": k, "name": a.name, "active": True, "method": a.method,
                                "coverage": a.coverage, "requests_per_run": getattr(a, "requests_per_run", None),
                                "regions": regions_of(a),
                                "open": 0, "pending": 0, "site_total": None, "last_run": None,
                                "last_success_at": None, "baseline_at": None, "cooldown_until": None,
                                "next_run_at": _next_run(k, a)})
        d1, d7 = iso_days_ago(1), iso_days_ago(7)
        return {
            "open": one("SELECT COUNT(*) FROM jobs WHERE status='open' AND fetched_at IS NOT NULL"),
            "closed": one("SELECT COUNT(*) FROM jobs WHERE status='closed' AND fetched_at IS NOT NULL"),
            "posted_24h": one("SELECT COUNT(*) FROM jobs WHERE status='open' AND posted_at >= ?", d1),
            "posted_7d": one("SELECT COUNT(*) FROM jobs WHERE status='open' AND posted_at >= ?", d7),
            # 'new' events without a detail are postings found after that source's first run
            "found_24h": one("SELECT COUNT(DISTINCT job_id) FROM job_events WHERE kind='new'"
                             " AND detail IS NULL AND ts >= ?", d1),
            "closed_7d": one("SELECT COUNT(*) FROM jobs WHERE closed_at >= ?", d7),
            "marked": one("SELECT COUNT(*) FROM user_state WHERE stage IS NOT NULL AND stage != 'hidden'"),
            "sources": sources,
            "now": db.now_iso(),
            # primary / standby; on a standby, when the replica was last synced (written by deploy/standby-sync.sh)
            "role": config.role(),
            # where changes are made (shown on the standby's read-only banner); set JT_PRIMARY_URL
            "primary_url": os.environ.get("JT_PRIMARY_URL") or None,
            "synced_at": (config.DATA_DIR / "SYNCED_AT").read_text(encoding="utf-8").strip()
            if (config.DATA_DIR / "SYNCED_AT").exists() else None,
        }

    def jobs(self, qs):
        where, args = build_filters(qs)
        if _one(qs, "ids_only") == "1":      # the page's body-text search only needs the ids, all of them
            return {"ids": [r[0] for r in self.conn.execute(f"SELECT j.id {FROM} WHERE {where}", args)]}
        sort, sort_args = self.order_by(qs)
        limit = max(1, min(int(_one(qs, "limit", "50")), 500))
        offset = max(0, int(_one(qs, "offset", "0")))
        total = self.conn.execute(f"SELECT COUNT(*) {FROM} WHERE {where}", args).fetchone()[0]
        rows = self.conn.execute(
            f"SELECT {LIST_COLS} {FROM} WHERE {where} ORDER BY {sort} LIMIT ? OFFSET ?",
            args + sort_args + [limit, offset]).fetchall()
        items = [row_dict(r) for r in rows]
        attach_ai(self.conn, items)
        return {"total": total, "offset": offset, "limit": limit, "items": items}

    @staticmethod
    def order_by(qs):
        """'relevance' ranks full-text hits (title weighted 10x); without a query it falls back to 'posted'."""
        key = _one(qs, "sort", "posted")
        q = fts_query(_one(qs, "q", "") or "")
        if key == "relevance" and q:
            return ("(SELECT bm25(jobs_fts, 10.0, 2.0, 1.0, 1.0) FROM jobs_fts"
                    " WHERE jobs_fts MATCH ? AND jobs_fts.rowid = j.id) ASC, j.posted_at DESC"), [q]
        return SORTS.get(key, SORTS["posted"]), []

    def facets(self, qs):
        c, out = self.conn, {}

        def grouped(name, select, group_from, order="n DESC", limit=200):
            where, args = build_filters(qs, skip=name)
            sql = (f"SELECT {select} AS v, COUNT(DISTINCT j.id) AS n {FROM} {group_from} WHERE {where}"
                   f" GROUP BY v ORDER BY {order} LIMIT {limit}")
            out[name] = [{"value": r["v"], "count": r["n"]} for r in c.execute(sql, args)]

        grouped("source", "s.key", "")
        grouped("country", "l.country", "JOIN job_locations l ON l.job_id = j.id")
        grouped("org", "j.org", "")
        grouped("level", "COALESCE(CAST(j.level AS TEXT), 'none')", "", order="v ASC")
        grouped("degree", "j.degree", "", order="v ASC")
        grouped("tag", "t.tag", "JOIN job_tags t ON t.job_id = j.id")
        grouped("stage", "COALESCE(u.stage, 'none')", "")
        return out

    def job(self, jid):
        r = self.conn.execute(
            f"SELECT j.*, s.key AS source, s.name AS source_name, u.stage, u.note, u.updated_at AS state_at,"
            f" (SELECT group_concat(tag, '|') FROM job_tags t WHERE t.job_id = j.id) AS tags,"
            f" (SELECT group_concat(DISTINCT country) FROM job_locations l WHERE l.job_id = j.id) AS countries"
            f" {FROM} WHERE j.id = ?", (jid,)).fetchone()
        if not r:
            return None
        d = row_dict(r)
        d.pop("raw", None)
        d["locations"] = [dict(x) for x in self.conn.execute(
            "SELECT label, city, region, country FROM job_locations WHERE job_id=?", (jid,))]
        d["events"] = [dict(x) for x in self.conn.execute(
            "SELECT ts, kind, detail FROM job_events WHERE job_id=? ORDER BY ts DESC, id DESC", (jid,))]
        attach_ai(self.conn, [d])
        # full field-level review detail (status, evidence, verified, accepted) for the detail view
        d["ai_fields"] = [
            {"field": x["field"], "value": json.loads(x["value"]) if x["value"] else None, "status": x["status"],
             "evidence": x["evidence"], "verified": x["verified"], "accepted": x["accepted"]}
            for x in self.conn.execute("SELECT field, value, status, evidence, verified, accepted FROM derived_fields "
                                       "WHERE job_id=? ORDER BY field", (jid,))]
        return d

    def set_state(self, jid, body):
        stage = body.get("stage")
        if stage in ("", "none"):
            stage = None
        if stage is not None and stage not in STAGES:
            raise ValueError("bad stage")
        note = body.get("note")
        cur = self.conn.execute("SELECT stage, note FROM user_state WHERE job_id=?", (jid,)).fetchone()
        if "note" not in body and cur:
            note = cur["note"]
        if "stage" not in body and cur:
            stage = cur["stage"]
        now = db.now_iso()
        if stage is None and not note:
            self.conn.execute("DELETE FROM user_state WHERE job_id=?", (jid,))
        else:
            self.conn.execute(
                "INSERT INTO user_state(job_id, stage, note, updated_at) VALUES (?,?,?,?)"
                " ON CONFLICT(job_id) DO UPDATE SET stage=excluded.stage, note=excluded.note,"
                " updated_at=excluded.updated_at", (jid, stage, note, now))
        if (cur["stage"] if cur else None) != stage:
            db.add_event(self.conn, jid, "stage", stage or "cleared", now)
        self.conn.commit()
        return {"ok": True, "stage": stage, "note": note}

    def board(self, qs):
        rows = self.conn.execute(
            f"SELECT {LIST_COLS}, u.updated_at AS state_at {FROM} WHERE u.stage IS NOT NULL"
            f" AND u.stage != 'hidden' ORDER BY u.updated_at DESC").fetchall()
        cols = {s: [] for s in STAGES if s != "hidden"}
        for r in rows:
            cols.setdefault(r["stage"], []).append(row_dict(r))
        return cols

    def runs(self, qs):
        n = max(1, min(int((qs.get("limit") or ["30"])[0]), 1000))
        return [dict(r) for r in self.conn.execute(
            "SELECT r.*, s.key AS source FROM crawl_runs r JOIN sources s ON s.id=r.source_id"
            " ORDER BY r.id DESC LIMIT ?", (n,))]

    def export_csv(self, qs):
        where, args = build_filters(qs)
        sort, sort_args = self.order_by(qs)
        rows = self.conn.execute(f"SELECT {LIST_COLS} {FROM} WHERE {where} ORDER BY {sort}", args + sort_args)
        buf = io.StringIO()
        cols = ["id", "source", "title", "org", "locations_text", "countries", "remote", "level", "min_years",
                "degree", "salary_min", "salary_max", "salary_currency", "tags", "posted_at", "first_seen",
                "status", "stage", "note", "url", "summary"]
        wr = csv.writer(buf)
        wr.writerow(cols)
        for r in rows:
            d = row_dict(r)
            wr.writerow(["|".join(d[k]) if isinstance(d.get(k), list) else d.get(k) for k in cols])
        return "﻿" + buf.getvalue()  # BOM so Excel opens UTF-8 correctly


def alerts_overview(conn):
    from . import alerts
    items = alerts.list_alerts(conn)
    counts = {a["id"]: len(js) for a, js in alerts.collect(conn, days=7)} if items else {}
    for a in items:
        a["matches_7d"] = counts.get(a["id"])
    nxt = [a["next_push"] for a in items if a["enabled"] and a.get("next_push")]
    return {"items": items, "email": alerts.email_status(), "last_run": alerts.last_run(conn),
            "next_digest": min(nxt) if nxt else None}


def _next_run(key, adapter):
    """When this source's next scheduled full run is (UTC ISO), from its daily slot."""
    if adapter is None:
        return None
    if hasattr(adapter, "next_run_at"):      # trial sources: their own timer
        return adapter.next_run_at()
    from . import crawl
    t = crawl.next_slot(key, getattr(adapter, "interval_hours", crawl.INTERVAL_HOURS))
    return datetime.fromtimestamp(t, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Handler(BaseHTTPRequestHandler):
    server_version = "JobTracker/0.1"
    timeout = 30  # drop idle connections (e.g. browser preconnects)
    api: Api = None

    def log_message(self, fmt, *args):
        pass  # quiet; nginx has the access log

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        extra = dict(extra or {})
        textual = ctype.startswith(("text/", "application/json", "application/javascript"))
        if textual:
            extra["Vary"] = "Accept-Encoding"
            if len(data) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                data = gzip.compress(data, 5)        # the full job list is ~2 MB of JSON
                extra["Content-Encoding"] = "gzip"
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False), extra={"Cache-Control": "no-store"})

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        path = u.path
        try:
            if path == "/api/review-progress":
                p = review_progress()
                try:
                    p["quality"] = review_quality(self.api.conn)
                except Exception as e:  # noqa: BLE001 - the progress itself must still show
                    p["quality_error"] = f"{type(e).__name__}: {e}"
                return self._json(p)
            if path in ("/review-progress", "/review-progress/") and "plain" not in qs:
                # the dashboard has its own review tab now; ?plain=1 keeps the bare server-rendered page
                return self._send(302, "", "text/plain; charset=utf-8",
                                  {"Location": ("../" if path.endswith("/") else "./") + "#review"})
            if path in ("/review-progress", "/review-progress/"):
                return self._send(200, progress_page(review_progress()), "text/html; charset=utf-8",
                                  {"Cache-Control": "no-store"})
            if path == "/api/alerts":
                return self._json(alerts_overview(self.api.conn))
            m = re.fullmatch(r"/api/alerts/(\d+)/preview", path)
            if m:
                from . import alerts
                out = []
                for a, js in alerts.collect(self.api.conn, only=int(m.group(1)), days=7):
                    out = [{"id": j["id"], "title": j["title"], "company": j["_co"], "found": j.get("first_seen"),
                            "salary": alerts.salary_text(j["_salary"])} for j in js[:30]]
                return self._json({"items": out})
            if path == "/api/excluded":
                from .sources.excluded import EXCLUDED, STATUS
                return self._json({"items": EXCLUDED, "statuses": STATUS})
            if path == "/api/stats":
                return self._json(self.api.stats(qs))
            if path == "/api/resumes" or path.startswith("/api/resumes/"):   # resume matching (resumes.py)
                from . import resumes
                return resumes.handle_get(self, path, qs)
            if path == "/api/list":            # the dashboard's paged list (filters, search, counts: listing.py)
                from . import listing
                return self._json(listing.query(self.api.conn, u.query))
            if path == "/api/jobs":
                return self._json(self.api.jobs(qs))
            if path == "/api/facets":
                return self._json(self.api.facets(qs))
            if path == "/api/board":
                return self._json(self.api.board(qs))
            if path == "/api/runs":
                return self._json(self.api.runs(qs))
            if path == "/api/export.csv":
                name = f"jobs-{datetime.now().strftime('%Y%m%d-%H%M')}.csv"
                return self._send(200, self.api.export_csv(qs), "text/csv; charset=utf-8",
                                  {"Content-Disposition": f'attachment; filename="{name}"'})
            m = re.fullmatch(r"/api/jobs/(\d+)", path)
            if m:
                d = self.api.job(int(m.group(1)))
                return self._json(d) if d else self._json({"error": "not found"}, 404)
            if path.startswith("/api/"):
                return self._json({"error": "not found"}, 404)
            return self._static(path)
        except (ValueError, KeyError) as e:
            return self._json({"error": str(e)}, 400)

    do_HEAD = do_GET

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/resumes" or path.startswith("/api/resumes/"):        # uploads are bigger than 100 kB
            from . import resumes
            return resumes.handle_post(self, path)
        m = re.fullmatch(r"/api/jobs/(\d+)/state", path)
        am = re.fullmatch(r"/api/alerts(?:/(\d+))?", path)
        if not m and not am and path != "/api/alerts/test":
            return self._json({"error": "not found"}, 404)
        if config.role() != "primary":
            return self._json({"error": "read-only: this is the standby copy; changes are made on the primary",
                               "role": config.role()}, 403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
            if path == "/api/alerts/test":
                from . import alerts
                try:
                    alerts.send_test()
                except Exception as e:  # noqa: BLE001 — tell the page why (not configured, SMTP refused …)
                    return self._json({"error": f"{type(e).__name__}: {e}"[:300]}, 502)
                return self._json({"sent": True})
            if am:
                from . import alerts
                if am.group(1):
                    r = alerts.update_alert(self.api.conn, int(am.group(1)), body)
                    return self._json(r) if r else self._json({"error": "not found"}, 404)
                return self._json(alerts.create_alert(self.api.conn, body.get("name"), body.get("filters") or "",
                                                      body.get("schedule")))
            r = self.api.set_state(int(m.group(1)), body)
            from . import listing
            listing.note_state(int(m.group(1)), r["stage"])   # the list sees the change at once
            return self._json(r)
        except (ValueError, KeyError) as e:
            return self._json({"error": str(e)}, 400)

    def _static(self, path):
        rel = path.lstrip("/") or "index.html"
        f = (config.WEB_DIR / rel).resolve()
        if config.WEB_DIR.resolve() not in f.parents or not f.is_file():
            f = config.WEB_DIR / "index.html"
        ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype, {"Cache-Control": "no-cache"})


class Server(ThreadingHTTPServer):
    daemon_threads = True


def main():
    Handler.api = Api()
    host = sys.argv[sys.argv.index("--host") + 1] if "--host" in sys.argv else config.HOST
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else config.PORT
    srv = Server((host, port), Handler)
    print(f"job tracker on http://{host}:{port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

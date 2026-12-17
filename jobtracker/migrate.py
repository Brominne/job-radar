"""Schema v1 -> v2 data migration.

    python -m jobtracker.migrate [--merge-from other.db]

1. back up the database next to it (jobs-pre-v2-<time>.db)
2. add the v2 columns and tables (db.init)
3. Workday sources: external_id = requisition token at the end of the path
4. re-parse every stored raw record offline (fills the v2 fields, dedup keys)
5. optionally merge Singapore postings from another (v1 or v2) database, by (source, external_id)
6. verify: per-source counts unchanged or grown, ids unique, ids match each source's contract
No network access.
"""
from __future__ import annotations

import re
import sqlite3
import sys
from datetime import datetime

from . import config, crawl, db
from .sources import all_keys, get_source
from .sources.ats import workday_ids

COPY_COLS = ["external_id", "url", "apply_url", "title", "org", "locations_text", "remote", "level", "min_years",
             "degree", "salary_min", "salary_max", "salary_currency", "summary", "responsibilities", "min_quals",
             "pref_quals", "about", "notes_html", "posted_at", "updated_at", "listed_lastmod", "fetched_lastmod",
             "first_seen", "last_seen", "fetched_at", "status", "closed_at", "missed_count", "fetch_errors",
             "content_hash", "raw"]


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def counts(conn):
    return {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT s.key, COUNT(*), SUM(j.fetched_at IS NOT NULL) FROM jobs j JOIN sources s ON s.id=j.source_id "
        "GROUP BY s.key")}


def backup(conn):
    path = config.DATA_DIR / f"jobs-pre-v2-{datetime.now():%Y%m%d-%H%M%S}.db"
    dst = sqlite3.connect(str(path))
    conn.backup(dst)
    dst.close()
    log(f"backup: {path}")
    return path


def fix_workday_ids(conn):
    n = 0
    for key in ("nvidia", "tencent"):
        for j in conn.execute("SELECT j.id, j.external_id, j.url FROM jobs j JOIN sources s ON s.id=j.source_id "
                              "WHERE s.key=?", (key,)).fetchall():
            ext, req = workday_ids(j["url"])
            if ext != j["external_id"]:
                conn.execute("UPDATE jobs SET external_id=?, requisition_id=COALESCE(requisition_id, ?) WHERE id=?",
                             (ext, req, j["id"]))
                n += 1
    log(f"workday ids rewritten: {n}")


def merge_from(conn, other_path):
    """Insert Singapore postings that exist in another database but not here."""
    other = sqlite3.connect(other_path)
    other.row_factory = sqlite3.Row
    added = 0
    src_ids = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM sources")}
    for o in other.execute(
            "SELECT j.*, s.key AS skey FROM jobs j JOIN sources s ON s.id=j.source_id WHERE j.fetched_at IS NOT NULL "
            "AND EXISTS (SELECT 1 FROM job_locations l WHERE l.job_id=j.id AND l.country='SG')").fetchall():
        sid = src_ids.get(o["skey"])
        if sid is None:
            continue
        if conn.execute("SELECT 1 FROM jobs WHERE source_id=? AND external_id=?", (sid, o["external_id"])).fetchone():
            continue
        cols = [c for c in COPY_COLS if c in o.keys()]
        jid = conn.execute(f"INSERT INTO jobs(source_id, {', '.join(cols)}) VALUES (?, {', '.join('?' * len(cols))})",
                           [sid] + [o[c] for c in cols]).lastrowid
        for l in other.execute("SELECT label, city, region, country FROM job_locations WHERE job_id=?", (o["id"],)):
            conn.execute("INSERT INTO job_locations(job_id, label, city, region, country) VALUES (?,?,?,?,?)",
                         (jid, *tuple(l)))
        for (t,) in other.execute("SELECT tag FROM job_tags WHERE job_id=?", (o["id"],)):
            conn.execute("INSERT OR IGNORE INTO job_tags(job_id, tag) VALUES (?,?)", (jid, t))
        db.add_event(conn, jid, "new", f"migrated from {other_path}", o["first_seen"])
        added += 1
    other.close()
    log(f"merged {added} Singapore postings from {other_path}")
    return added


def verify(conn, before):
    after = counts(conn)
    problems = []
    for k, (n, fetched) in before.items():
        if after.get(k, (0, 0))[0] < n:
            problems.append(f"{k}: rows {n} -> {after.get(k)}")
    dup = conn.execute("SELECT source_id, external_id, COUNT(*) FROM jobs GROUP BY source_id, external_id "
                       "HAVING COUNT(*) > 1").fetchall()
    if dup:
        problems.append(f"duplicate ids: {[tuple(d) for d in dup[:5]]}")
    for key in all_keys():
        pat = getattr(get_source(key), "id_pattern", ".+")
        bad = [r[0] for r in conn.execute("SELECT j.external_id FROM jobs j JOIN sources s ON s.id=j.source_id "
                                          "WHERE s.key=?", (key,)) if not re.fullmatch(pat, r[0] or "")]
        if bad:
            problems.append(f"{key}: {len(bad)} ids break the contract, e.g. {bad[:3]}")
    return after, problems


def main(argv):
    conn = db.connect()
    before = counts(conn)
    backup(conn)
    db.init(conn)
    fix_workday_ids(conn)
    conn.commit()
    if "--merge-from" in argv:
        merge_from(conn, argv[argv.index("--merge-from") + 1])
        conn.commit()
    rc = crawl.reparse(all_keys())
    db.meta_set(conn, "schema_version", "2")
    conn.commit()
    after, problems = verify(conn, before)
    for k in sorted(after):
        log(f"  {k:11} rows {before.get(k, (0, 0))[0]:>4} -> {after[k][0]:>4}   fetched {after[k][1]}")
    filled = conn.execute(
        "SELECT SUM(requisition_id IS NOT NULL), SUM(employment_type IS NOT NULL), SUM(workplace_type IS NOT NULL), "
        "SUM(dedup_key IS NOT NULL), SUM(parser_version='2'), COUNT(*) FROM jobs WHERE fetched_at IS NOT NULL").fetchone()
    log(f"v2 fields on fetched postings: requisition {filled[0]}, employment {filled[1]}, workplace {filled[2]}, "
        f"dedup_key {filled[3]}, parser v2 {filled[4]} of {filled[5]}")
    if problems or rc:
        log("PROBLEMS: " + "; ".join(problems) + (" (re-parse failures)" if rc else ""))
        return 1
    log("migration verified")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

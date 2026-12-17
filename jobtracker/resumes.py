"""Resumes and how well each posting fits them (dashboard tab "简历匹配").

Tables (created on demand by init_tables, no schema migration needed):
  resumes         one uploaded resume: name, parsed profile (no contact details), the user's preferences,
                  a short Chinese summary, status / progress of the matching run
  resume_matches  one row per (resume, posting): fit and the local model's reasoning
fit = strong | good | weak | no  (inside the resume's rules, judged by the local model)
    | excluded                   (outside the rules: years, level, internship, campus, management, not engineering;
                                  model_verdict keeps the model's own view of the work)
Only technical roles are matched (scope_families: the job list's default families, plus the resume's own target
families); matches of postings outside them are dropped (prune_matches).

Status: uploaded -> parsing -> matching -> ready; queued = a full re-match was asked for; error = see `error`.
The work happens on the desktop (jobtracker/match/runner.py: Claude parses the file once, the local model matches),
which talks to this module over ssh through the CLI at the bottom. New postings are matched automatically once the
review model has classified them. The uploaded file stays in data/resumes/.

API (server.py hands every /api/resumes path to handle_get / handle_post):
  GET  /api/resumes                 all resumes with summary and fit counts over open postings
  GET  /api/resumes/<id>            one resume, including the parsed profile
  GET  /api/resumes/<id>/file       the uploaded file
  POST /api/resumes                 {"name", "file_name", "data": base64}  upload (primary only)
  POST /api/resumes/<id>            {"name"?, "prefs"?}  a preference change queues a full re-match
  POST /api/resumes/<id>/rematch    queue a full re-match
  POST /api/resumes/<id>/delete     remove the resume, its matches and its file
"""
from __future__ import annotations

import base64
import json
import re
import sqlite3
import sys
import threading
from datetime import datetime, timezone

from . import config
from .salary.taxonomy import ESTIMATE_FAMILIES

FITS = ("strong", "good", "weak", "no", "excluded")
FIT_RANK = {"strong": 5, "good": 4, "weak": 3, "no": 2, "excluded": 1, "none": 0}
STATUSES = ("uploaded", "parsing", "matching", "ready", "queued", "error")
MAX_UPLOAD = 8 * 1024 * 1024           # bytes of JSON body (a base64 PDF of up to ~6 MB)
PREF_KEYS = ("std_level", "max_years_required", "accept_management", "target_families", "accept_intern")
TECH_FAMILIES = tuple(ESTIMATE_FAMILIES)   # "技术类", what the job list shows by default (alerts.DEF_FAMILY)


def scope_families(prefs) -> list:
    """The job families a resume is matched against: the technical ones plus the resume's own target families."""
    out = list(TECH_FAMILIES)
    for f in (prefs or {}).get("target_families") or []:
        if isinstance(f, str) and f and f not in out:
            out.append(f)
    return out

SCHEMA = """
CREATE TABLE IF NOT EXISTS resumes (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  file_name TEXT,
  uploaded_at TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'uploaded',
  summary TEXT,
  profile TEXT,
  prefs TEXT,
  progress TEXT,
  error TEXT,
  engine TEXT,
  matched_at TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS resume_matches (
  resume_id INTEGER NOT NULL,
  job_id INTEGER NOT NULL,
  fit TEXT NOT NULL,
  score REAL,
  verdict TEXT,
  model_verdict TEXT,
  level_fit TEXT,
  domain_fit TEXT,
  blockers TEXT,
  requirements TEXT,
  reason TEXT,
  engine TEXT,
  matched_at TEXT,
  PRIMARY KEY (resume_id, job_id)
);
CREATE INDEX IF NOT EXISTS resume_matches_job ON resume_matches(job_id);
"""
_init_done = set()


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def init_tables(conn) -> None:
    key = str(config.DB_PATH)
    if key in _init_done:
        return
    if config.role() == "primary" or _writable(conn):
        conn.executescript(SCHEMA)
        conn.commit()
    _init_done.add(key)


def _writable(conn) -> bool:
    try:
        return not conn.execute("PRAGMA query_only").fetchone()[0]
    except sqlite3.Error:
        return False


def _has_tables(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='resume_matches'").fetchone() is not None


def files_dir():
    d = config.DATA_DIR / "resumes"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _loads(s, default=None):
    try:
        return json.loads(s) if s else default
    except ValueError:
        return default


# ---------------------------------------------------------------- reading
def fit_counts(conn, rid: int) -> dict:
    out = {f: 0 for f in FITS}
    if not _has_tables(conn):
        return out
    for fit, n in conn.execute(
            "SELECT m.fit, COUNT(*) FROM resume_matches m JOIN jobs j ON j.id = m.job_id "
            "WHERE m.resume_id = ? AND j.status = 'open' GROUP BY m.fit", (rid,)):
        out[fit] = n
    return out


def resume_dict(conn, r, full=False) -> dict:
    profile = _loads(r["profile"], {}) or {}
    prefs = _loads(r["prefs"], {}) or {}
    scope = scope_families(prefs)
    d = {
        "id": r["id"], "name": r["name"], "file_name": r["file_name"], "uploaded_at": r["uploaded_at"],
        "status": r["status"], "summary": r["summary"] or "", "prefs": prefs,
        "scope": scope,
        # family= for the resume's job list: "" = the list's default (the technical families) when that is the scope
        "list_family": "" if len(scope) == len(TECH_FAMILIES) else ",".join(scope),
        "progress": _loads(r["progress"], {}) or {}, "error": r["error"] or "", "engine": r["engine"] or "",
        "matched_at": r["matched_at"], "updated_at": r["updated_at"],
        "has_file": (files_dir() / f"{r['id']}.pdf").exists(),
        "facts": {k: profile.get(k) for k in ("std_level", "years_exp", "job_family", "track", "degree")},
        "skills": [s.get("name") for s in (profile.get("skills") or [])][:8],
        "domains": (profile.get("domains") or [])[:5],
        "counts": fit_counts(conn, r["id"]),
    }
    if full:
        d["profile"] = profile
    return d


def list_resumes(conn) -> list[dict]:
    if not _has_tables(conn):
        return []
    return [resume_dict(conn, r) for r in conn.execute("SELECT * FROM resumes ORDER BY id DESC")]


def get_resume(conn, rid: int, full=True):
    if not _has_tables(conn):
        return None
    r = conn.execute("SELECT * FROM resumes WHERE id = ?", (rid,)).fetchone()
    return resume_dict(conn, r, full) if r else None


# The list (listing.py) asks for one resume's fit of every posting; cached per database version.
_cache_lock = threading.Lock()
_cache = {}


def fit_map(conn, rid: int, version) -> dict:
    """job_id -> (fit, score, row tuple for the page); rebuilt when the database changes."""
    key = (rid, version)
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None:
            return hit
    m = {}
    if _has_tables(conn):
        for row in conn.execute(
                "SELECT job_id, fit, score, verdict, model_verdict, level_fit, domain_fit, blockers, requirements, "
                "reason, engine, matched_at FROM resume_matches WHERE resume_id = ?", (rid,)):
            m[row[0]] = (row[1], row[2] if row[2] is not None else 0.0, tuple(row))
    with _cache_lock:
        if len(_cache) > 8:
            _cache.clear()
        _cache[key] = m
    return m


def fit_detail(entry) -> dict:
    """What a list row / the drawer shows about one posting's fit."""
    _, _, row = entry
    (_, fit, score, verdict, model_verdict, level_fit, domain_fit, blockers, reqs, reason, engine, matched_at) = row
    return {"fit": fit, "score": score, "verdict": verdict, "model_verdict": model_verdict, "level_fit": level_fit,
            "domain_fit": domain_fit, "blockers": _loads(blockers, []) or [], "requirements": _loads(reqs, []) or [],
            "reason": reason or "", "engine": engine or "", "matched_at": matched_at}


# ---------------------------------------------------------------- writing
def create_resume(conn, name: str, file_name: str, data: bytes | None) -> int:
    init_tables(conn)
    t = now_iso()
    cur = conn.execute("INSERT INTO resumes (name, file_name, uploaded_at, status, updated_at) VALUES (?, ?, ?, ?, ?)",
                       (name.strip()[:80] or "简历", (file_name or "")[:120], t, "uploaded", t))
    rid = cur.lastrowid
    conn.commit()
    if data:
        (files_dir() / f"{rid}.pdf").write_bytes(data)
    return rid


def update_resume(conn, rid: int, body: dict):
    r = conn.execute("SELECT * FROM resumes WHERE id = ?", (rid,)).fetchone()
    if not r:
        return None
    sets, args = [], []
    if isinstance(body.get("name"), str) and body["name"].strip():
        sets.append("name = ?")
        args.append(body["name"].strip()[:80])
    if isinstance(body.get("prefs"), dict):
        prefs = _loads(r["prefs"], {}) or {}
        new = dict(prefs)
        for k in PREF_KEYS:
            if k in body["prefs"]:
                new[k] = body["prefs"][k]
        if new != prefs:
            sets += ["prefs = ?", "status = ?", "progress = ?"]
            args += [json.dumps(new, ensure_ascii=False), "queued", json.dumps({"note": "偏好已修改，等待重新匹配"}, ensure_ascii=False)]
    if sets:
        sets.append("updated_at = ?")
        args.append(now_iso())
        conn.execute(f"UPDATE resumes SET {', '.join(sets)} WHERE id = ?", (*args, rid))
        conn.commit()
    return get_resume(conn, rid)


def set_status(conn, rid: int, status: str, progress: dict | None = None, error: str | None = None,
               engine: str | None = None) -> None:
    if status not in STATUSES:
        raise ValueError(f"bad status {status}")
    sets, args = ["status = ?", "updated_at = ?"], [status, now_iso()]
    if progress is not None:
        sets.append("progress = ?")
        args.append(json.dumps(progress, ensure_ascii=False))
    if error is not None:
        sets.append("error = ?")
        args.append(error[:500])
    if engine is not None:
        sets.append("engine = ?")
        args.append(engine)
    if status == "ready":
        sets.append("matched_at = ?")
        args.append(now_iso())
    conn.execute(f"UPDATE resumes SET {', '.join(sets)} WHERE id = ?", (*args, rid))
    conn.commit()


def put_profile(conn, rid: int, body: dict) -> None:
    r = conn.execute("SELECT prefs FROM resumes WHERE id = ?", (rid,)).fetchone()
    if not r:
        raise ValueError(f"no resume {rid}")
    prefs = _loads(r["prefs"], {}) or {}
    for k, v in (body.get("prefs") or {}).items():          # the parser's defaults never overwrite the user's choices
        prefs.setdefault(k, v)
    conn.execute("UPDATE resumes SET profile = ?, summary = ?, prefs = ?, updated_at = ? WHERE id = ?",
                 (json.dumps(body.get("profile") or {}, ensure_ascii=False), (body.get("summary") or "")[:600],
                  json.dumps(prefs, ensure_ascii=False), now_iso(), rid))
    conn.commit()


def put_matches(conn, rid: int, rows: list[dict]) -> int:
    t = now_iso()
    vals = []
    for m in rows:
        if m.get("fit") not in FITS:
            raise ValueError(f"bad fit {m.get('fit')}")
        vals.append((rid, int(m["job_id"]), m["fit"], m.get("score"), m.get("verdict"), m.get("model_verdict"),
                     m.get("level_fit"), m.get("domain_fit"), json.dumps(m.get("blockers") or [], ensure_ascii=False),
                     json.dumps(m.get("requirements") or [], ensure_ascii=False), (m.get("reason") or "")[:400],
                     m.get("engine"), m.get("matched_at") or t))
    conn.executemany(
        "INSERT OR REPLACE INTO resume_matches (resume_id, job_id, fit, score, verdict, model_verdict, level_fit, "
        "domain_fit, blockers, requirements, reason, engine, matched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        vals)
    conn.commit()
    return len(vals)


def prune_matches(conn, rid: int) -> int:
    """Drop the matches of postings the review model put outside the resume's job families (scope_families).
    Writes nothing when there is nothing to drop, so the list index is not rebuilt for nothing."""
    r = conn.execute("SELECT prefs FROM resumes WHERE id = ?", (rid,)).fetchone()
    if not r:
        return 0
    scope = scope_families(_loads(r["prefs"], {}) or {})
    vals = [json.dumps(f) for f in scope]                   # derived_fields.value is JSON-encoded
    q = (f"FROM resume_matches WHERE resume_id = ? AND job_id IN (SELECT job_id FROM derived_fields "
         f"WHERE field = 'job_family' AND value NOT IN ({','.join('?' * len(vals))}))")
    n = conn.execute("SELECT COUNT(*) " + q, (rid, *vals)).fetchone()[0]
    if n:
        conn.execute("DELETE " + q, (rid, *vals))
        conn.commit()
    return n


def delete_resume(conn, rid: int) -> bool:
    n = conn.execute("DELETE FROM resumes WHERE id = ?", (rid,)).rowcount
    conn.execute("DELETE FROM resume_matches WHERE resume_id = ?", (rid,))
    conn.commit()
    f = files_dir() / f"{rid}.pdf"
    if f.exists():
        f.unlink()
    return n > 0


# ---------------------------------------------------------------- HTTP (called from server.Handler)
def handle_get(h, path: str, qs: dict):
    conn = h.api.conn
    if path == "/api/resumes":
        return h._json({"items": list_resumes(conn), "role": config.role()})
    m = re.fullmatch(r"/api/resumes/(\d+)(/file)?", path)
    if not m:
        return h._json({"error": "not found"}, 404)
    rid = int(m.group(1))
    if m.group(2):
        f = files_dir() / f"{rid}.pdf"
        if not f.exists():
            return h._json({"error": "no file"}, 404)
        return h._send(200, f.read_bytes(), "application/pdf",
                       {"Cache-Control": "no-store", "Content-Disposition": f'inline; filename="resume-{rid}.pdf"'})
    d = get_resume(conn, rid)
    return h._json(d) if d else h._json({"error": "not found"}, 404)


def handle_post(h, path: str):
    if config.role() != "primary":
        return h._json({"error": "read-only: this is the standby copy; changes are made on the primary",
                        "role": config.role()}, 403)
    try:
        n = int(h.headers.get("Content-Length", "0"))
    except ValueError:
        n = 0
    if n > MAX_UPLOAD:
        return h._json({"error": "文件太大（上限约 6 MB）"}, 413)
    try:
        body = json.loads(h.rfile.read(n) or b"{}") if n else {}
    except ValueError:
        return h._json({"error": "bad JSON"}, 400)
    conn = h.api.conn
    init_tables(conn)
    if path == "/api/resumes":
        data = body.get("data") or ""
        try:
            raw = base64.b64decode(data, validate=True) if data else b""
        except ValueError:
            return h._json({"error": "文件内容无法解码"}, 400)
        if not raw.startswith(b"%PDF"):
            return h._json({"error": "目前只支持 PDF 简历"}, 400)
        rid = create_resume(conn, str(body.get("name") or body.get("file_name") or "简历"),
                            str(body.get("file_name") or ""), raw)
        return h._json(get_resume(conn, rid))
    m = re.fullmatch(r"/api/resumes/(\d+)(?:/(rematch|delete))?", path)
    if not m:
        return h._json({"error": "not found"}, 404)
    rid, act = int(m.group(1)), m.group(2)
    if act == "delete":
        return h._json({"deleted": delete_resume(conn, rid)})
    if act == "rematch":
        if not conn.execute("SELECT 1 FROM resumes WHERE id = ?", (rid,)).fetchone():
            return h._json({"error": "not found"}, 404)
        set_status(conn, rid, "queued", {"note": "等待重新匹配"})
        return h._json(get_resume(conn, rid))
    d = update_resume(conn, rid, body)
    return h._json(d) if d else h._json({"error": "not found"}, 404)


# ---------------------------------------------------------------- CLI for the desktop runner (over ssh)
def _conn():
    from . import db
    c = db.connect()
    init_tables(c)
    return c


def cli(argv) -> int:
    """python3 -m jobtracker.resumes <command> [args]; JSON in on stdin, JSON out on stdout."""
    cmd = argv[0] if argv else ""
    c = _conn()
    out = None
    if cmd == "pending":                              # resumes the runner should work on, plus their profile
        rows = c.execute("SELECT * FROM resumes WHERE status IN ('uploaded','parsing','matching','queued','ready') "
                         "ORDER BY id").fetchall()
        out = [dict(resume_dict(c, r, full=True), prefs=_loads(r["prefs"], {}) or {}) for r in rows]
    elif cmd == "get-file":
        f = files_dir() / f"{int(argv[1])}.pdf"
        out = {"data": base64.b64encode(f.read_bytes()).decode() if f.exists() else ""}
    elif cmd == "matched-ids":
        out = [r[0] for r in c.execute("SELECT job_id FROM resume_matches WHERE resume_id = ?", (int(argv[1]),))]
    elif cmd == "put-profile":
        put_profile(c, int(argv[1]), json.load(sys.stdin))
        out = {"ok": True}
    elif cmd == "put-matches":
        rows = [json.loads(line) for line in sys.stdin if line.strip()]
        out = {"stored": put_matches(c, int(argv[1]), rows)}
    elif cmd == "clear-matches":
        out = {"deleted": c.execute("DELETE FROM resume_matches WHERE resume_id = ?", (int(argv[1]),)).rowcount}
        c.commit()
    elif cmd == "prune-matches":                      # drop matches outside the resume's job families
        out = {"deleted": prune_matches(c, int(argv[1]))}
    elif cmd == "set-status":                         # stdin (optional): {"progress", "error", "engine"}
        body = json.loads(sys.stdin.read() or "{}")
        set_status(c, int(argv[1]), argv[2], body.get("progress"), body.get("error"), body.get("engine"))
        out = {"ok": True}
    elif cmd == "create":                             # {name, file_name, data?: base64, status?, prefs?}
        body = json.load(sys.stdin)
        raw = base64.b64decode(body["data"]) if body.get("data") else None
        rid = create_resume(c, body.get("name") or "简历", body.get("file_name") or "", raw)
        if body.get("prefs"):
            c.execute("UPDATE resumes SET prefs = ? WHERE id = ?", (json.dumps(body["prefs"], ensure_ascii=False), rid))
            c.commit()
        out = {"id": rid}
    else:
        print(__doc__)
        return 2
    sys.stdout.write(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))

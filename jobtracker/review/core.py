"""Build review input, validate model output, verify evidence, store results."""
from __future__ import annotations

import json
import re
import unicodedata

from .. import db, textutil
from .engines import CallResult

JD_MAX_CHARS = 12000
LEVEL_NAMES = {0: "intern", 1: "early", 2: "mid", 3: "advanced", 4: "director"}
DEGREE_NAMES = {1: "associate", 2: "bachelor", 3: "master", 4: "phd"}
SCALAR_FIELDS = ["title", "org", "locations", "workplace_type", "employment_type", "level", "min_years",
                 "degree", "requisition_id", "posted_date"]
PLAIN_FIELDS = ["job_family", "track", "std_level"]


def queue(conn, limit=None, job_ids=None, include_reviewed=False):
    """Fetched, open postings whose current content has not been verified yet."""
    where = ["j.fetched_at IS NOT NULL", "j.status = 'open'"]
    args = []
    if job_ids:
        where.append(f"j.id IN ({','.join('?' * len(job_ids))})")
        args += list(job_ids)
    if not include_reviewed:
        where.append("(j.review_status IS NULL OR j.review_status != 'verified' "
                     "OR COALESCE(j.reviewed_hash,'') != COALESCE(j.content_hash,''))")
    sql = (f"SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
           f"WHERE {' AND '.join(where)} ORDER BY j.id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, args).fetchall()


def jd_text(job) -> str:
    parts = []
    for col, head in (("responsibilities", "Responsibilities"), ("min_quals", "Minimum qualifications"),
                      ("pref_quals", "Preferred qualifications"), ("about", "About / description"),
                      ("notes_html", "Notes")):
        t = textutil.html_to_text(job[col])
        if t:
            parts.append(f"{head}:\n{t}")
    text = "\n\n".join(parts)
    return text[:JD_MAX_CHARS] + (" …[truncated]" if len(text) > JD_MAX_CHARS else "")


def payload(conn, job) -> dict:
    tags = [r[0] for r in conn.execute("SELECT tag FROM job_tags WHERE job_id=? ORDER BY tag", (job["id"],))]
    return {
        "job_id": job["id"],
        "company": job["company"],
        "parsed": {
            "title": job["title"],
            "org": job["org"],
            "locations": [x for x in (job["locations_text"] or "").split("; ") if x],
            "workplace_type": job["workplace_type"] or ("remote" if job["remote"] else None),
            "employment_type": job["employment_type"],
            "level": LEVEL_NAMES.get(job["level"]),
            "min_years": job["min_years"],
            "degree": DEGREE_NAMES.get(job["degree"]),
            "requisition_id": job["requisition_id"],
            "posted_date": (job["posted_at"] or "")[:10] or None,
            "tags": tags,
            "salary": ({"min": job["salary_min"], "max": job["salary_max"], "currency": job["salary_currency"],
                        "period": job["salary_period"]} if job["salary_max"] else None),
        },
        "jd": jd_text(job),
    }


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("–", "-").replace("—", "-")
    s = re.sub(r"[•·*●▪]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def evidence_found(quote: str, haystack_norm: str) -> bool:
    q = _norm(quote).strip(" .\"'")
    if not q:
        return False
    if q in haystack_norm:
        return True
    # tolerate an ellipsis joining two exact pieces
    pieces = [p.strip(" .") for p in re.split(r"\.\.\.|…", q) if p.strip(" .")]
    return len(pieces) > 1 and all(p in haystack_norm for p in pieces)


def check_batch(structured: dict | None, expected_ids: list) -> tuple:
    """-> (reviews_by_id, problems). Reviews for unexpected or duplicated ids are dropped."""
    problems = []
    if not isinstance(structured, dict) or not isinstance(structured.get("reviews"), list):
        return {}, ["no reviews array"]
    by_id = {}
    for rv in structured["reviews"]:
        jid = rv.get("job_id") if isinstance(rv, dict) else None
        if jid not in expected_ids:
            problems.append(f"unexpected job_id {jid}")
        elif jid in by_id:
            problems.append(f"duplicate job_id {jid}")
        else:
            by_id[jid] = rv
    missing = [j for j in expected_ids if j not in by_id]
    if missing:
        problems.append(f"missing job_ids {missing}")
    return by_id, problems


def assess(job, rv: dict) -> dict:
    """Field-level outcome: verified evidence, accepted values."""
    hay = _norm(" \n ".join([job["title"] or "", job["locations_text"] or "", jd_text(job)]))
    fields, ok, total = {}, 0, 0
    for f in SCALAR_FIELDS:
        fv = rv.get(f) or {}
        st, val, ev = fv.get("status"), fv.get("value"), fv.get("evidence")
        verified = None
        if st in ("corrected", "filled"):
            total += 1
            verified = 1 if (ev and evidence_found(ev, hay)) else 0
            ok += verified
        accepted = 1 if st in ("ok", "unknown") else (verified or 0)
        fields[f] = {"value": val, "status": st, "evidence": ev, "verified": verified, "accepted": accepted}
    for f in PLAIN_FIELDS:          # v3 models: plain values with no parsed counterpart and no quote
        if f in rv:
            v = rv.get(f)
            fields[f] = {"value": v, "status": "unknown" if v is None else "ok", "evidence": None, "verified": None,
                         "accepted": 1}
    if "salary" not in rv:          # the local model does not judge pay: leave the stored salary row alone
        fields["tags"] = {"value": rv.get("tags") or [], "status": "ok", "evidence": None, "verified": None,
                          "accepted": 1}
        fields["summary"] = {"value": rv.get("summary"), "status": "ok", "evidence": None, "verified": None,
                             "accepted": 1}
        return {"fields": fields, "evidence_ok": ok, "evidence_total": total, "issues": rv.get("issues") or []}
    sal = rv.get("salary") or {}
    sv = None
    if sal.get("basis") == "stated":
        total += 1
        sv = 1 if (sal.get("evidence") and evidence_found(sal["evidence"], hay)) else 0
        ok += sv
    # the source states pay: an AI estimate must never stand in for it
    source_pay = bool(job["salary_max"])
    fields["salary"] = {"value": {k: sal.get(k) for k in ("basis", "min", "max", "currency", "period", "confidence")},
                        "status": sal.get("basis"), "evidence": sal.get("evidence"), "verified": sv,
                        "accepted": 0 if (source_pay and sal.get("basis") != "stated")
                        else 1 if sal.get("basis") in ("estimated", "unknown") else (sv or 0)}
    fields["tags"] = {"value": rv.get("tags") or [], "status": "ok", "evidence": None, "verified": None, "accepted": 1}
    fields["summary"] = {"value": rv.get("summary"), "status": "ok", "evidence": None, "verified": None,
                         "accepted": 1}
    return {"fields": fields, "evidence_ok": ok, "evidence_total": total, "issues": rv.get("issues") or []}


def log_call(conn, run_id, batch_key, engine, model, batch_size, r: CallResult):
    conn.execute(
        "INSERT INTO review_calls(run_id, batch_key, engine, model, batch_size, ok, error, input_tokens, "
        "output_tokens, thinking_tokens, cache_read_tokens, cache_write_tokens, cost_usd, five_hour_util, "
        "seven_day_util, duration_s, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (run_id, batch_key, engine, model, batch_size, int(r.ok), (r.error or None) and r.error[:500],
         r.input_tokens, r.output_tokens, r.thinking_tokens, r.cache_read_tokens, r.cache_write_tokens,
         r.cost_usd, r.five_hour, r.seven_day, round(r.duration_s, 2), db.now_iso()))


def store(conn, run_id, batch_key, engine, model, job, rv: dict, verdict: dict, apply: bool, status: str = None):
    """Record a review. apply=True: write derived_fields and mark the job verified (production).
    apply=False: benchmark / trial — stored with status 'test' and never used."""
    status = status or ("verified" if apply else "test")
    now = db.now_iso()
    rid = conn.execute(
        "INSERT INTO job_reviews(job_id, content_hash, run_id, batch_key, engine, model, status, evidence_ok, "
        "evidence_total, result_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (job["id"], job["content_hash"] or "", run_id, batch_key, engine, model, status,
         verdict["evidence_ok"], verdict["evidence_total"], json.dumps(rv, ensure_ascii=False), now)).lastrowid
    if not apply:
        return rid
    for f, o in verdict["fields"].items():
        conn.execute(
            "INSERT INTO derived_fields(job_id, field, value, status, evidence, verified, accepted, review_id) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(job_id, field) DO UPDATE SET value=excluded.value, "
            "status=excluded.status, evidence=excluded.evidence, verified=excluded.verified, "
            "accepted=excluded.accepted, review_id=excluded.review_id",
            (job["id"], f, json.dumps(o["value"], ensure_ascii=False), o["status"], o["evidence"], o["verified"],
             o["accepted"], rid))
    conn.execute("UPDATE jobs SET review_status='verified', reviewed_hash=content_hash, reviewed_at=?, "
                 "review_engine=? WHERE id=?", (now, f"{engine}:{model}", job["id"]))
    return rid


def mark_invalid(conn, job, engine, model):
    conn.execute("UPDATE jobs SET review_status='invalid', reviewed_at=?, review_engine=? WHERE id=? "
                 "AND COALESCE(review_status,'') != 'verified'", (db.now_iso(), f"{engine}:{model}", job["id"]))

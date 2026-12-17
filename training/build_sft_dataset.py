"""Build an SFT (distillation) dataset for a small local review model from verified reviews.

    python -m training.build_sft_dataset --db COPY_OF_jobs.db --out DIR [--test-companies grab,stripe,...]

Always run it on a COPY of the database (it is opened read-only anyway).

Input  = exactly what production sends for one job (core.payload, minus job_id).
Target = the teacher's verified review, cleaned:
  - salary removed (stated pay -> rule parser, estimates -> salary model);
  - examples dropped when the review breaks the schema, or a corrected/filled field's evidence
    is not an exact quote of the posting (we only teach clean quoting).
Splits:
  gold  = jobs that also have an Opus benchmark review on the current content; target = Opus.
  test  = held-out companies (generalisation to unseen sites); teacher targets.
  val   = 5 % random of the rest; train = everything else.
Near-identical postings (same normalised title + jd) are kept once.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import sqlite3
import statistics
from pathlib import Path

from jobtracker.review import core
from training.sft_prompt import FIELD_ORDER, SYSTEM_PROMPT, output_schema

DEFAULT_TEST = "grab,stripe,nvidia,databricks"
GOLD_MODEL = "claude-opus-5-5"


from jobtracker.review.local import schema_errors  # noqa: E402  (moved to production)


def clean_target(job, rv: dict, schema: dict):
    """-> (target dict, None) or (None, reject reason)."""
    if not isinstance(rv, dict):
        return None, "not an object"
    verdict = core.assess(job, rv)
    for f in core.SCALAR_FIELDS:
        if f in FIELD_ORDER and verdict["fields"][f]["verified"] == 0:   # fields we do not train on never reject
            return None, f"unverified evidence: {f}"
    tgt = {k: rv.get(k) for k in FIELD_ORDER}
    # one canonical form for what teachers wrote several ways
    for f in [x for x in core.SCALAR_FIELDS if x in FIELD_ORDER]:
        fv = tgt.get(f)
        if isinstance(fv, dict) and fv.get("status") in ("ok", "unknown"):
            fv["evidence"] = None                     # evidence is only required for corrected/filled
            if fv["status"] == "unknown" or fv.get("value") == "unknown":
                fv["status"], fv["value"] = "unknown", None
        if isinstance(fv, dict):
            tgt[f] = {k: fv.get(k) for k in ("status", "value", "evidence")}   # fixed key order
    if isinstance(tgt.get("tags"), list):
        tags = []
        for t in tgt["tags"]:
            t = str(t).strip().lower()
            if t and t not in tags:
                tags.append(t)
        tgt["tags"] = tags[:8]
    errs = schema_errors(tgt, schema)
    if errs:
        return None, "schema: " + errs[0].split(":")[0]
    return tgt, None


def dedupe_key(user: dict) -> str:
    t = core._norm((user["parsed"].get("title") or "") + "\n" + user["jd"])
    return hashlib.sha1(t.encode()).hexdigest()


def example(user: dict, target: dict) -> dict:
    return {"messages": [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
        {"role": "assistant", "content": json.dumps(target, ensure_ascii=False, separators=(",", ":"))},
    ]}


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--test-companies", default=DEFAULT_TEST)
    ap.add_argument("--val-frac", type=float, default=0.05)
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args(argv)

    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    schema = output_schema()
    test_cos = {c.strip() for c in a.test_companies.split(",") if c.strip()}

    jobs = {r["id"]: r for r in conn.execute(
        "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
        "WHERE j.fetched_at IS NOT NULL")}

    def latest(status, model=None):
        sql = ("SELECT r.* FROM job_reviews r JOIN jobs j ON j.id = r.job_id WHERE r.status = ? "
               "AND r.content_hash = j.content_hash" + (" AND r.model = ?" if model else "") + " ORDER BY r.id")
        got = {}
        for r in conn.execute(sql, (status, model) if model else (status,)):
            got[r["job_id"]] = r          # later rows win
        return got

    verified, gold_rv = latest("verified"), latest("test", GOLD_MODEL)

    rejects = collections.Counter()
    rows = []                                  # (split, example, meta)
    seen = set()

    for jid, r in sorted(gold_rv.items()):
        job = jobs.get(jid)
        if not job:
            continue
        user = core.payload(conn, job)
        user.pop("job_id")
        tgt, why = clean_target(job, json.loads(r["result_json"]), schema)
        if why:
            rejects["gold: " + why] += 1
            continue
        seen.add(dedupe_key(user))
        rows.append(("gold", example(user, tgt), {"job_id": jid, "company": job["source"],
                                                  "teacher": f"{r['engine']}:{r['model']}"}))

    rng = random.Random(a.seed)
    for jid, r in sorted(verified.items()):
        job = jobs.get(jid)
        if not job or jid in gold_rv:
            continue
        user = core.payload(conn, job)
        user.pop("job_id")
        k = dedupe_key(user)
        if k in seen:
            rejects["duplicate posting"] += 1
            continue
        tgt, why = clean_target(job, json.loads(r["result_json"]), schema)
        if why:
            rejects[why] += 1
            continue
        seen.add(k)
        split = "test" if job["source"] in test_cos else ("val" if rng.random() < a.val_frac else "train")
        rows.append((split, example(user, tgt), {"job_id": jid, "company": job["source"],
                                                 "teacher": f"{r['engine']}:{r['model']}"}))

    files = {s: (out / f"{s}.jsonl").open("w", encoding="utf-8", newline="\n")
             for s in ("train", "val", "test", "gold")}
    with (out / "manifest.jsonl").open("w", encoding="utf-8", newline="\n") as man:
        for split, ex, meta in rows:
            files[split].write(json.dumps(ex, ensure_ascii=False) + "\n")
            man.write(json.dumps({"split": split, **meta}) + "\n")
    for f in files.values():
        f.close()
    (out / "system_prompt.txt").write_text(SYSTEM_PROMPT, encoding="utf-8")
    (out / "output_schema.json").write_text(json.dumps(schema, indent=1), encoding="utf-8")

    # ---- stats ----
    by_split = collections.Counter(s for s, _, _ in rows)
    by_co = collections.defaultdict(collections.Counter)
    by_teacher = collections.defaultdict(collections.Counter)
    labels = collections.defaultdict(collections.Counter)
    statuses = collections.defaultdict(collections.Counter)
    ulen, alen = [], []
    for split, ex, meta in rows:
        by_co[split][meta["company"]] += 1
        by_teacher[split][meta["teacher"]] += 1
        u, t = ex["messages"][1]["content"], ex["messages"][2]["content"]
        ulen.append(len(u))
        alen.append(len(t))
        if split == "train":
            tj = json.loads(t)
            for f in ("level", "employment_type", "workplace_type", "degree"):
                labels[f][str(tj[f]["value"])] += 1
            for f in core.SCALAR_FIELDS:
                if f in tj:
                    statuses[f][tj[f]["status"]] += 1
    sys_len = len(SYSTEM_PROMPT)
    stats = {
        "source_db": str(a.db), "test_companies": sorted(test_cos), "splits": dict(by_split),
        "companies": {s: dict(c.most_common()) for s, c in by_co.items()},
        "teachers": {s: dict(c.most_common()) for s, c in by_teacher.items()},
        "rejected": dict(rejects.most_common()),
        "train_labels": {f: dict(c.most_common()) for f, c in labels.items()},
        "train_field_status": {f: dict(c.most_common()) for f, c in statuses.items()},
        "chars": {"system": sys_len,
                  "user_p50": statistics.median(ulen), "user_p95": pct(ulen, .95), "user_max": max(ulen),
                  "assistant_p50": statistics.median(alen), "assistant_p95": pct(alen, .95),
                  "assistant_max": max(alen)},
        # rough: ~3.5 chars per token for English prose + JSON
        "approx_tokens_total_p95": round((sys_len + pct(ulen, .95) + pct(alen, .95)) / 3.5),
        "approx_tokens_total_max": round((sys_len + max(ulen) + max(alen)) / 3.5),
    }
    (out / "stats.json").write_text(json.dumps(stats, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(stats, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""How reliable are the Opus gold labels? Also writes the gold split in SFT format.

    python -m training.gold_report --db SNAPSHOT.db --data v1 --gold gold-opus

Reports, per field:
  - evidence check: corrected/filled values whose quote is really in the posting (core.assess);
  - self-consistency: Opus run 1 vs run 2 on the same jobs (different batch neighbours);
  - agreement with the training teacher (the label in test.jsonl).
Writes gold-opus/report.md, gold-opus/review.html (disagreements, for a human spot check)
and gold-opus/gold.jsonl (run-1 Opus labels, cleaned exactly like the training data).
"""
from __future__ import annotations

import argparse
import collections
import html
import json
import sqlite3
from pathlib import Path

from jobtracker.review import core
from training.build_sft_dataset import clean_target, example
from training.label_gold import load_jsonl
from training.sft_prompt import output_schema

COMPARE = ["title", "org", "locations", "workplace_type", "employment_type", "level", "min_years", "degree",
           "requisition_id", "posted_date"]


def canon(field, fv):
    v = (fv or {}).get("value") if isinstance(fv, dict) else fv
    if v is None:
        return None
    if isinstance(v, list):
        return tuple(sorted(core._norm(str(x)) for x in v))
    return core._norm(str(v))


def tag_jaccard(a, b):
    a, b = set(a or []), set(b or [])
    return len(a & b) / len(a | b) if (a | b) else 1.0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--data", required=True)
    ap.add_argument("--gold", required=True)
    a = ap.parse_args(argv)
    data, gold = Path(a.data), Path(a.gold)
    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    schema = output_schema()

    res = load_jsonl(gold / "results.jsonl")
    runs = collections.defaultdict(dict)              # run -> job_id -> review (last attempt wins)
    for r in res:
        runs[r["run"]][r["job_id"]] = r["review"]
    man = [m for m in load_jsonl(data / "manifest.jsonl")]
    test_rows = load_jsonl(data / "test.jsonl")
    test_ids = [m["job_id"] for m in man if m["split"] == "test"]
    teacher = {jid: json.loads(row["messages"][2]["content"]) for jid, row in zip(test_ids, test_rows)}
    teacher_name = {m["job_id"]: m["teacher"] for m in man if m["split"] == "test"}
    ids = sorted(runs[1])
    jobs = {r["id"]: r for r in conn.execute(
        "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
        f"WHERE j.id IN ({','.join('?' * len(ids))})", ids)} if ids else {}

    lines = [f"# Opus gold labels: reliability\n", f"- labelled (run 1): {len(runs[1])} / {len(test_ids)} test jobs",
             f"- re-labelled (run 2): {len(runs[2])}\n"]

    # evidence + cleaning
    ev = collections.Counter()
    gold_rows, cleaned, rejected = [], {}, collections.Counter()
    for jid in ids:
        job, rv = jobs[jid], runs[1][jid]
        v = core.assess(job, rv)
        for f in core.SCALAR_FIELDS:
            if v["fields"][f]["verified"] is not None:
                ev[(f, v["fields"][f]["verified"])] += 1
        tgt, why = clean_target(job, rv, schema)
        if why:
            rejected[why] += 1
            continue
        cleaned[jid] = tgt
        user = core.payload(conn, job)
        user.pop("job_id")
        gold_rows.append(example(user, tgt))
    with (gold / "gold.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for ex in gold_rows:
            f.write(json.dumps(ex, ensure_ascii=False) + "\n")
    lines.append(f"- usable gold examples: {len(gold_rows)} (rejected: {dict(rejected) or 'none'})\n")
    lines.append("## Evidence check (corrected/filled values with an exact quote)\n")
    lines.append("| field | verified | failed |\n|---|---|---|")
    for f in core.SCALAR_FIELDS:
        if ev[(f, 1)] or ev[(f, 0)]:
            lines.append(f"| {f} | {ev[(f, 1)]} | {ev[(f, 0)]} |")

    def agree_table(title, pairs):
        out = [f"\n## {title} (n={len(pairs)})\n", "| field | agree | % |\n|---|---|---|"]
        for f in COMPARE:
            n = sum(1 for x, y in pairs if canon(f, x.get(f)) == canon(f, y.get(f)))
            out.append(f"| {f} | {n}/{len(pairs)} | {100 * n / max(1, len(pairs)):.0f}% |")
        tj = sum(tag_jaccard(x.get("tags"), y.get("tags")) for x, y in pairs) / max(1, len(pairs))
        out.append(f"| tags (mean Jaccard) | | {100 * tj:.0f}% |")
        return out

    both = [jid for jid in runs[2] if jid in runs[1]]
    lines += agree_table("Self-consistency: Opus run 1 vs run 2", [(runs[1][j], runs[2][j]) for j in both])
    common = [jid for jid in ids if jid in teacher and jid in cleaned]
    lines += agree_table("Opus vs training teacher (Gemini)", [(cleaned[j], teacher[j]) for j in common])
    lines.append("\nDisagreements are listed in review.html for a human spot check.")
    (gold / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # review page: disagreements Opus vs teacher (+ run-2 flips), worst jobs first
    items = []
    for jid in common:
        o, t = cleaned[jid], teacher[jid]
        diffs = [f for f in COMPARE if canon(f, o.get(f)) != canon(f, t.get(f))]
        flips = [f for f in COMPARE if jid in runs[2] and canon(f, runs[1][jid].get(f)) != canon(f, runs[2][jid].get(f))]
        if diffs or flips:
            items.append((len(diffs) + len(flips), jid, diffs, flips))
    items.sort(reverse=True)
    e = html.escape

    def cell(fv):
        if not isinstance(fv, dict):
            return e(json.dumps(fv, ensure_ascii=False))
        s = f"<b>{e(str(fv.get('status')))}</b> {e(json.dumps(fv.get('value'), ensure_ascii=False))}"
        if fv.get("evidence"):
            s += f"<div class=ev>“{e(fv['evidence'])}”</div>"
        return s

    parts = ["<!doctype html><meta charset=utf-8><title>Gold spot check</title><style>"
             "body{font:14px system-ui,sans-serif;max-width:1100px;margin:16px auto;padding:0 16px}"
             "table{border-collapse:collapse;width:100%;margin:6px 0 4px}td,th{border:1px solid #ccc;padding:4px 6px;"
             "vertical-align:top;text-align:left}.ev{color:#555;font-size:12px}.flip{background:#fff3cd}"
             "details{margin-bottom:22px}pre{white-space:pre-wrap;font-size:12px;background:#f6f6f6;padding:8px}"
             "</style>", f"<h1>Gold spot check</h1><p>{len(items)} jobs where Opus and the training teacher "
             "disagree (or Opus changed its mind between runs; yellow). For each row decide who is right.</p>"]
    for _, jid, diffs, flips in items:
        job, user = jobs[jid], core.payload(conn, jobs[jid])
        parts.append(f"<h3>#{jid} · {e(job['company'])} · {e(job['title'] or '')}</h3>"
                     f"<a href='{e(job['url'] or '')}' target=_blank>posting</a>"
                     "<table><tr><th>field</th><th>parsed</th><th>Opus</th><th>teacher "
                     f"({e(teacher_name.get(jid, ''))})</th><th>Opus run 2</th></tr>")
        for f in sorted(set(diffs) | set(flips), key=COMPARE.index):
            r2 = runs[2].get(jid, {}).get(f) if jid in runs[2] else None
            parts.append(f"<tr class='{'flip' if f in flips else ''}'><td>{f}</td>"
                         f"<td>{e(json.dumps(user['parsed'].get(f), ensure_ascii=False))}</td>"
                         f"<td>{cell(cleaned[jid].get(f))}</td><td>{cell(teacher[jid].get(f))}</td>"
                         f"<td>{cell(r2) if r2 is not None else ''}</td></tr>")
        parts.append(f"</table><details><summary>job description</summary><pre>{e(user['jd'])}</pre></details>")
    (gold / "review.html").write_text("".join(parts), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()

"""Blind adjudication of Opus-vs-teacher disagreements on the gold jobs.

    python -m training.adjudicate export --db SNAP --data v1 --gold gold-opus [--chunks 4]
    python -m training.adjudicate score  --db SNAP --data v1 --gold gold-opus

export: for every gold job where Opus (run 1, cleaned) and the training teacher disagree on a scalar
        field, write one unit {unit, job, posting, fields: {f: {parsed, A, B}}} with A/B in random order,
        split into gold-opus/adjudication/chunk-N.jsonl; the A/B key goes to key.json (not for judges).
score:  reads adjudication/verdicts-*.jsonl lines {unit, field, verdict: A|B|both|neither,
        correct_value, evidence, note}; prints per-field who was right and writes
        gold-opus/gold-adjudicated.jsonl (gold labels with the judged corrections applied).
"""
from __future__ import annotations

import argparse
import collections
import json
import random
import sqlite3
from pathlib import Path

from jobtracker.review import core
from training.build_sft_dataset import clean_target, example
from training.gold_report import COMPARE, canon
from training.label_gold import load_jsonl
from training.sft_prompt import output_schema


def load(a):
    data, gold = Path(a.data), Path(a.gold)
    conn = sqlite3.connect(f"file:{Path(a.db).resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    run1 = {}
    for r in load_jsonl(gold / "results.jsonl"):
        if r["run"] == 1:
            run1[r["job_id"]] = r["review"]
    man = load_jsonl(data / "manifest.jsonl")
    test_ids = [m["job_id"] for m in man if m["split"] == "test"]
    teacher = {j: json.loads(row["messages"][2]["content"])
               for j, row in zip(test_ids, load_jsonl(data / "test.jsonl"))}
    ids = sorted(run1)
    jobs = {r["id"]: r for r in conn.execute(
        "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
        f"WHERE j.id IN ({','.join('?' * len(ids))})", ids)}
    schema = output_schema()
    opus = {}
    for j in ids:
        tgt, why = clean_target(jobs[j], run1[j], schema)
        if not why:
            opus[j] = tgt
    return conn, gold, jobs, opus, teacher


def export(a):
    conn, gold, jobs, opus, teacher = load(a)
    rng = random.Random(11)
    units, key = [], {}
    for j in sorted(opus):
        if j not in teacher:
            continue
        o, t = opus[j], teacher[j]
        diffs = [f for f in COMPARE if canon(f, o.get(f)) != canon(f, t.get(f))]
        if not diffs:
            continue
        user = core.payload(conn, jobs[j])
        uid = f"u{len(units) + 1:03d}"
        fields = {}
        for f in diffs:
            flip = rng.random() < 0.5
            a_, b_ = (t[f], o[f]) if flip else (o[f], t[f])
            key[f"{uid}:{f}"] = {"A": "teacher" if flip else "opus", "B": "opus" if flip else "teacher"}
            fields[f] = {"parsed": user["parsed"].get(f), "A": a_, "B": b_}
        units.append({"unit": uid, "job_id": j, "company": user["company"], "title": user["parsed"]["title"],
                      "locations": user["parsed"]["locations"], "jd": user["jd"], "fields": fields})
    d = gold / "adjudication"
    d.mkdir(exist_ok=True)
    n = max(1, a.chunks)
    for i in range(n):
        part = units[i::n]
        with (d / f"chunk-{i + 1}.jsonl").open("w", encoding="utf-8", newline="\n") as f:
            for u in part:
                f.write(json.dumps(u, ensure_ascii=False) + "\n")
    (d / "key.json").write_text(json.dumps(key, indent=0), encoding="utf-8")
    cnt = collections.Counter(f for u in units for f in u["fields"])
    print(f"{len(units)} jobs, {sum(cnt.values())} disputed fields: {dict(cnt.most_common())}; {n} chunks in {d}")


def score(a):
    conn, gold, jobs, opus, teacher = load(a)
    d = gold / "adjudication"
    key = json.loads((d / "key.json").read_text(encoding="utf-8"))
    units = {}
    for p in sorted(d.glob("chunk-*.jsonl")):
        for u in load_jsonl(p):
            units[u["unit"]] = u
    verdicts = {}
    for p in sorted(d.glob("verdicts-*.jsonl")):
        for v in load_jsonl(p):
            verdicts[f"{v['unit']}:{v['field']}"] = v
    missing = [k for k in key if k not in verdicts]
    tally = collections.defaultdict(collections.Counter)
    fixed = {j: json.loads(json.dumps(o)) for j, o in opus.items()}
    for k, v in verdicts.items():
        if k not in key:
            continue
        uid, f = k.split(":")
        who = v["verdict"]
        label = {"A": key[k]["A"], "B": key[k]["B"]}.get(who, who)    # opus | teacher | both | neither
        tally[f][label] += 1
        j = units[uid]["job_id"]
        if label == "teacher":
            fixed[j][f] = teacher[j][f]
        elif label == "neither":
            cv = v.get("correct_value")
            status = "unknown" if cv is None else ("ok" if canon(f, {"value": cv}) ==
                                                   canon(f, {"value": units[uid]["fields"][f]["parsed"]})
                                                   else ("filled" if units[uid]["fields"][f]["parsed"] in (None, [])
                                                         else "corrected"))
            fixed[j][f] = {"status": status, "value": cv,
                           "evidence": v.get("evidence") if status in ("filled", "corrected") else None}
    lines = ["| field | opus right | teacher right | both ok | neither |", "|---|---|---|---|---|"]
    tot = collections.Counter()
    for f in COMPARE:
        c = tally.get(f)
        if c:
            lines.append(f"| {f} | {c['opus']} | {c['teacher']} | {c['both']} | {c['neither']} |")
            tot.update(c)
    lines.append(f"| **all** | {tot['opus']} | {tot['teacher']} | {tot['both']} | {tot['neither']} |")
    with (gold / "gold-adjudicated.jsonl").open("w", encoding="utf-8", newline="\n") as fh:
        for j in sorted(fixed):
            user = core.payload(conn, jobs[j])
            user.pop("job_id")
            fh.write(json.dumps(example(user, fixed[j]), ensure_ascii=False) + "\n")
    out = "\n".join(lines) + f"\n\nverdicts: {len(verdicts)}, missing: {len(missing)}\n"
    (d / "score.md").write_text(out, encoding="utf-8")
    print(out)


KEYWORDS = {
    "degree": r"degree|bachelor|master|ph\.?d|doctor|diploma|graduat|undergrad|university|b\.?s\.?c?\b|m\.?s\.?c?\b",
    "min_years": r"\d+\s*\+?\s*(?:-|to)?\s*\d*\s*\+?\s*years?|years? of|experience",
    "level": r"\d+\s*\+?\s*years?|senior|staff|principal|lead|junior|intern|graduate|entry|manager|director|head",
    "employment_type": r"intern|contract|full[- ]time|part[- ]time|temporary|fixed[- ]term|permanent",
    "workplace_type": r"remote|hybrid|on[- ]?site|in[- ]office|office|work from",
    "requisition_id": r"req|job id|reference|\b[A-Z]{1,4}[-_]?\d{4,}\b",
    "posted_date": r"posted|20\d\d",
}


def _pending(d):
    done = set()
    for p in d.glob("verdicts-*.jsonl"):
        done |= {f"{v['unit']}:{v['field']}" for v in load_jsonl(p)}
    items = []
    for p in sorted(d.glob("chunk-*.jsonl")):
        for u in load_jsonl(p):
            items += [(u, f) for f in u["fields"] if f"{u['unit']}:{f}" not in done]
    return items, len(done)


def show(a):
    """Print ONE disputed field: both candidates and only the posting text relevant to it."""
    import re
    d = Path(a.gold) / "adjudication"
    items, ndone = _pending(d)
    if a.unit:
        items = [(u, f) for u, f in items if u["unit"] == a.unit and (not a.field or f == a.field)]
    if not items:
        print(f"nothing pending ({ndone} judged)")
        return
    u, f = items[0]
    x = u["fields"][f]
    print(f"[{ndone + 1}/{ndone + len(_pending(d)[0])}] {u['unit']} field={f} | {u['company']} | {u['title']} | "
          f"locations={u['locations']}")
    print("parsed:", json.dumps(x["parsed"], ensure_ascii=False))
    print("A:", json.dumps(x["A"], ensure_ascii=False))
    print("B:", json.dumps(x["B"], ensure_ascii=False))
    jd = u["jd"]
    if a.full or f in ("org", "title", "locations"):
        print("--- jd (first %d chars) ---" % a.chars)
        print(jd[:a.chars])
    else:
        print("--- jd lines matching the field ---")
        pat = re.compile(KEYWORDS.get(f, "."), re.I)
        for line in jd.splitlines():
            if pat.search(line):
                print("  " + line.strip()[:400])
    for c in ("A", "B"):
        ev = (x[c] or {}).get("evidence") if isinstance(x[c], dict) else None
        if ev:
            i = core._norm(jd).find(core._norm(ev)[:60])
            print(f"--- {c} evidence {'found' if i >= 0 else 'NOT found'} in jd")


def verdict(a):
    d = Path(a.gold) / "adjudication"
    rec = {"unit": a.unit, "field": a.field, "verdict": a.verdict,
           "correct_value": json.loads(a.value) if a.value is not None else None,
           "evidence": a.evidence, "note": a.note}
    with (d / "verdicts-me.jsonl").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print("saved", a.unit, a.field, a.verdict)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["export", "score", "show", "verdict"])
    ap.add_argument("unit", nargs="?")
    ap.add_argument("field", nargs="?")
    ap.add_argument("verdict", nargs="?", choices=["A", "B", "both", "neither"])
    ap.add_argument("--value")
    ap.add_argument("--evidence")
    ap.add_argument("--note")
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--chars", type=int, default=2500)
    ap.add_argument("--db")
    ap.add_argument("--data")
    ap.add_argument("--gold", required=True)
    ap.add_argument("--chunks", type=int, default=1)
    a = ap.parse_args(argv)
    {"export": export, "score": score, "show": show, "verdict": verdict}[a.cmd](a)


if __name__ == "__main__":
    main()

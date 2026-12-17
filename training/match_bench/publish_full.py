"""Publish a finished full_match run: every job in two result sets + category buttons on the card.

  python -m training.match_bench.publish_full --snap SNAP --out DIR --self-dir SELF_DIR

- set `self-full`   : the jobs inside my rules, all four verdicts, with JD (matches.html#set=self-full)
- set `self-full-x` : the rule-excluded jobs (final verdict "no"), model's own view, no JD (…#set=self-full-x)
- my blind labels (SELF_DIR) are copied onto the same jobs in both sets
- the Task Monitor card gets one button per suitability category
"""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from . import evaluate as ev
from . import full_match as fm
from . import self_bench as sb
from .select_set import load_candidates

SET_IN, SET_X = "self-full", "self-full-x"
MAX_BODY = 15_000_000  # Task Monitor accepts label-item uploads up to 16 MiB
REASON_PREFIX = re.compile(r"^\s*j\d+\s*[:：]\s*")
VERDICTS = ("strong", "good", "weak", "no")


def clean_reason(text: str) -> str:
    return REASON_PREFIX.sub("", text or "").strip()


def in_rule_item(r: dict, j: dict, jd_chars: int) -> dict:
    return {
        "pair_id": r["pair_id"], "company": j["company"], "title": j["title"], "url": j.get("url") or "",
        "std_level": j["std_level"], "min_years": j["min_years"], "locations": j.get("locations") or [],
        "jd": (j.get("jd") or "")[:jd_chars],
        "model": {
            "verdict": r["verdict"], "score": r.get("score"), "reason": clean_reason(r.get("reason")),
            "level_fit": r.get("level_fit"), "domain_fit": r.get("domain_fit"),
            "req": [[q.get("req", ""), q.get("kind", ""), q.get("status", "")] for q in r.get("requirements") or []][:8],
        },
    }


def short_blocker(b: str) -> str:
    """Compact rule text; keeps the prefixes matches.html groups on (要求至少 / 岗位大类 / 级别 / 实习 / 校招 / 管理)."""
    b = re.sub(r"，超出你能接受的.*$", "", b)
    b = b.replace("岗位大类不是软件工程（", "岗位大类：").rstrip("）")
    return b.replace(" 比你高两档或以上", "")


def excluded_item(r: dict, j: dict) -> dict:
    return {
        "pair_id": r["pair_id"], "company": j["company"], "title": j["title"], "url": j.get("url") or "",
        "std_level": j["std_level"], "min_years": j["min_years"],
        "model": {
            "verdict": "no", "model_verdict": r.get("model_verdict"), "score": r.get("audit_score"),
            "reason": clean_reason(r.get("reason"))[:40], "blockers": [short_blocker(b) for b in (j.get("blockers") or [])[:1]],
        },
    }


def push_set(set_id: str, title: str, items: list[dict]) -> int:
    body = {"title": title, "items": items}
    size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    if size > MAX_BODY:
        raise SystemExit(f"{set_id}: body {size} bytes is over the Task Monitor limit")
    sb._http("POST", f"{sb.TASKS_BASE}/api/labels/{set_id}/items", body, timeout=120)
    return size


def carry(self_dir: Path, set_id: str, rows_by_job: dict) -> int:
    """Copy my blind labels onto the same jobs in a result set (skips jobs that already have a label)."""
    sample = {p["pair_id"]: p["job_id"] for p in ev.load_jsonl(self_dir / "dataset.jsonl")}
    user = json.loads((self_dir / "user_labels.json").read_text(encoding="utf-8"))
    have = sb._http("GET", f"{sb.TASKS_BASE}/api/labels/{set_id}").get("labels") or {}
    n = 0
    for pid, v in user.items():
        r = rows_by_job.get(sample.get(pid))
        if not r or r["pair_id"] in have:
            continue
        sb._http("POST", f"{sb.TASKS_BASE}/api/labels/{set_id}",
                 {"pair_id": r["pair_id"], "label": v["label"], "reasons": v.get("reasons") or [], "note": "盲标沿用"})
        n += 1
    return n


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snap", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--self-dir", required=True)
    a = ap.parse_args(argv)
    out_dir, self_dir = Path(a.out), Path(a.self_dir)

    rows = list(ev._latest_by_pair(ev.load_jsonl(out_dir / "preds.jsonl")).values())
    rows = [r for r in rows if r.get("ok")]
    pool = {j["job_id"]: j for j in ev.load_jsonl(out_dir / "pool.jsonl")}
    jds = {j["job_id"]: j.get("jd") or "" for j in load_candidates(Path(a.snap))}
    in_rows = [r for r in rows if not pool[r["job_id"]].get("blockers")]
    x_rows = [r for r in rows if pool[r["job_id"]].get("blockers")]

    # in-rule set: shrink the JD excerpt until the body fits
    for jd_chars in (2500, 1800, 1200, 800):
        items = [in_rule_item(r, dict(pool[r["job_id"]], jd=jds.get(r["job_id"], "")), jd_chars) for r in in_rows]
        try:
            size_in = push_set(SET_IN, "本人简历 · 全量匹配（规则内）", items)
            break
        except SystemExit as exc:
            print(exc, "- retrying with a shorter JD excerpt", flush=True)
    else:
        raise SystemExit("in-rule set does not fit even with 800-char JD excerpts")
    size_x = push_set(SET_X, "本人简历 · 规则排除的岗位", [excluded_item(r, pool[r["job_id"]]) for r in x_rows])
    c_in = carry(self_dir, SET_IN, {r["job_id"]: r for r in in_rows})
    c_x = carry(self_dir, SET_X, {r["job_id"]: r for r in x_rows})
    print(f"pushed {SET_IN}: {len(in_rows)} jobs ({size_in} B), {SET_X}: {len(x_rows)} jobs ({size_x} B); "
          f"carried labels {c_in} + {c_x}", flush=True)

    # final card with one button per suitability category
    state = json.loads((out_dir / "state.json").read_text(encoding="utf-8"))
    kept_all = [pool[r["job_id"]] for r in rows]
    feedback = sb._http("GET", f"{sb.TASKS_BASE}/api/labels/{SET_IN}").get("labels") or {}
    durs = [float(r["duration_s"]) for r in rows if r.get("duration_s")]
    for r in rows:
        r["reason"] = clean_reason(r.get("reason"))
    meta = fm.build_meta(list(pool.values()), kept_all, rows, state.get("model_label", ""), state.get("choice_note", ""),
                         feedback, round(sum(durs) / len(durs), 2) if durs else None, "completed")
    dist = Counter(r["verdict"] for r in in_rows)
    liked = sum(1 for r in x_rows if r.get("model_verdict") in ("strong", "good"))
    base = f"{sb.TASKS_BASE}/matches.html#set="
    meta["links_title"] = "按适合度看岗位列表"
    meta["links"] = [
        {"label": f"强匹配 {dist['strong']}", "url": f"{base}{SET_IN}&f=strong"},
        {"label": f"值得投 {dist['good']}", "url": f"{base}{SET_IN}&f=good"},
        {"label": f"偏弱 {dist['weak']}", "url": f"{base}{SET_IN}&f=weak"},
        {"label": f"不匹配 {dist['no']}", "url": f"{base}{SET_IN}&f=no"},
        {"label": f"规则外·模型看好 {liked}", "url": f"{base}{SET_X}&f=liked"},
        {"label": f"规则排除 全部 {len(x_rows)}", "url": f"{base}{SET_X}&f=all"},
    ]
    meta["label_url"] = f"{base}{SET_IN}&f=rec"
    meta["label_cta"] = f"查看值得投以上（{dist['strong'] + dist['good']} 个）"
    state.update(status="completed", phase="全量完成", meta=meta)
    fm.push_card(state)
    print("card updated with", len(meta["links"]), "category buttons", flush=True)


if __name__ == "__main__":
    main()

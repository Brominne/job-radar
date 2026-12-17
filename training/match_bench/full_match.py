"""Run the v3 matcher over every reviewed open SG posting: code rules first, the local model on the rest.

  python -m training.match_bench.full_match --snap SNAP --out DIR --self-dir SELF_DIR [--model auto]

DIR gets pool.jsonl (every candidate + code blockers), preds.jsonl (model results; resumable), status.json.
Pushes the Task Monitor card `job-tracker:match-self-full` and the label set `self-full` (jobs the model
recommends, with its verdicts; my feedback there = labels). My blind labels from SELF_DIR
are carried over by job id.
Sweep-aware: the desktop review sweep runs every 5 h (review-lab/sweep.log); before it is due the run
unloads the model, releases the GPU lock, waits for the sweep to end, then resumes.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from jobtracker.review import local as jr_local
from jobtracker.review.run import LAB, LOCK_FILE, _take_lock

from . import evaluate as ev
from . import reporter, run_local
from . import rubric_v3 as r3
from . import self_bench as sb
from .select_set import load_candidates

TASK = {
    "id": "job-tracker:match-self-full",
    "name": "简历匹配 · 全量本地匹配（v3）",
    "description": "你的简历对 Job Radar 全部新加坡在招岗位：代码先按你的规则排除，再由本地模型逐条判断",
    "schedule_kind": "one_off",
    "schedule_expr": "全量（避开审核 sweep）",
}
SET_ID = "self-full"
SWEEP_LOG = LAB / "sweep.log"
SWEEP_EVERY = 5 * 3600
START_11435 = "/mnt/c/Users/Administrator/review-lab/match-bench/self-v1/tools/start_ollama_11435.sh"
STOP_11435 = "/mnt/c/Users/Administrator/review-lab/match-bench/self-v1/tools/stop_ollama_11435.sh"
VERDICT_TXT = {"strong": "强匹配", "good": "值得投", "weak": "偏弱", "no": "不匹配"}


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def wsl_script(path: str) -> str:
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    r = subprocess.run(["wsl.exe", "-u", "root", "--", "bash", path], capture_output=True, text=True, timeout=120, env=env)
    return (r.stdout + r.stderr).strip()


# ---------------------------------------------------------------- review sweep schedule

def next_sweep_ts() -> float | None:
    """Expected start of the next review sweep (last 'sweep start' + 5 h)."""
    try:
        lines = SWEEP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
    except OSError:
        return None
    starts = [l.split(" ", 1)[0] for l in lines if l.endswith("sweep start")]
    ends = [l for l in lines if l.endswith(("sweep end", "another run is active; retry later")) or "sweep failed" in l]
    if not starts:
        return None
    last = datetime.fromisoformat(starts[-1]).timestamp()
    # a sweep that found the lock busy retries 15 min later
    if ends and ends[-1].endswith("retry later"):
        return datetime.fromisoformat(ends[-1].split(" ", 1)[0]).timestamp() + 15 * 60
    return last + SWEEP_EVERY


def sweep_finished_since(ts: float) -> bool:
    try:
        lines = SWEEP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
    except OSError:
        return True
    for l in lines:
        stamp = l.split(" ", 1)[0]
        try:
            t = datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            continue
        if t >= ts and (l.endswith("sweep end") or "sweep failed" in l):
            return True
    return False


def sweep_started_since(ts: float) -> bool:
    try:
        lines = SWEEP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-200:]
    except OSError:
        return False
    for l in lines:
        try:
            if datetime.fromisoformat(l.split(" ", 1)[0]).timestamp() >= ts and l.endswith("sweep start"):
                return True
        except ValueError:
            continue
    return False


# ---------------------------------------------------------------- model choice

def pick_model(self_dir: Path) -> tuple[str, str]:
    """Best v3 model on my 60 blind labels (apply/not-apply accuracy, then rank correlation, then speed)."""
    pairs = {p["pair_id"]: p for p in ev.load_jsonl(self_dir / "dataset.jsonl")}
    user = json.loads((self_dir / "user_labels.json").read_text(encoding="utf-8"))
    best, why = None, "no v3 results on the 60; default qwen3_14b_fast"
    for tag in ("qwen3_14b_fast", "qwen3_14b_think"):
        rows = ev._latest_by_pair(ev.load_jsonl(self_dir / "preds" / f"{tag}_v3.jsonl"))
        if len([r for r in rows.values() if r.get("ok")]) < len(pairs):
            continue
        m = sb._user_metrics(pairs, rows, user)
        durs = [float(r["duration_s"]) for r in rows.values()]
        key = (m["bin_acc"] or 0, m["spearman_rho"] or 0, -sum(durs) / len(durs))
        if best is None or key > best[0]:
            best = (key, tag, m)
    if best:
        _, tag, m = best
        return tag, f"{ev.MODEL_LABELS.get(tag, tag)} v3 在你的 60 条盲标上：投/不投 {m['bin_acc']:.0f}%，召回 {m['bin_rec']:.0f}%，ρ {m['spearman_rho']:.2f}"
    return "qwen3_14b_fast", why


# ---------------------------------------------------------------- Task Monitor

def push_card(state: dict) -> None:
    meta = state["meta"]
    payload = {
        "project": reporter.PROJECT_META,
        "task": TASK,
        "run": {
            "id": state["run_id"], "status": state["status"], "started_at": state["started_at"],
            "finished_at": state.get("finished_at"), "phase": state["phase"], "current_item": state.get("current", ""),
            "progress_done": meta["local_done"], "progress_total": meta["local_total"], "progress_unit": "岗位",
            "items_fetched": meta["local_done"], "recent_events": state["events"][-40:], "meta": meta,
        },
    }
    try:
        sb._http("POST", f"{sb.TASKS_BASE}/api/report", payload)
    except Exception as exc:  # noqa: BLE001
        log(f"card push failed: {exc}")


MAX_AUDIT_ITEMS = 400


def push_items(rows: list[dict], pool_by_id: dict) -> int:
    """Recommended jobs (final strong/good/weak) with JD, plus rule-excluded jobs the model itself rated
    strong/good (audit view, no JD, capped) so I can check whether a rule is too strict."""
    items, audit = [], []
    for r in sorted(rows, key=lambda x: -(x.get("score") or 0)):
        j = pool_by_id[r["job_id"]]
        blocked = bool(j.get("blockers"))
        if not blocked and r.get("verdict") not in ("strong", "good", "weak"):
            continue
        if blocked and r.get("model_verdict") not in ("strong", "good"):
            continue
        item = {
            "pair_id": r["pair_id"], "company": j["company"], "title": j["title"], "url": j.get("url") or "",
            "std_level": j["std_level"], "min_years": j["min_years"], "employment_type": j["employment_type"],
            "workplace_type": j["workplace_type"], "locations": j["locations"],
            "jd": "" if blocked else (j.get("jd") or "")[:2500],
            "model": {
                "verdict": r["verdict"], "model_verdict": r.get("model_verdict"), "score": r.get("score"),
                "reason": r.get("reason") or "", "level_fit": r.get("level_fit"), "domain_fit": r.get("domain_fit"),
                "blockers": j.get("blockers") or [],
                "req": [[q.get("req", ""), q.get("kind", ""), q.get("status", "")] for q in r.get("requirements") or []][:8],
            },
        }
        if blocked:
            item["model"]["score"] = r.get("audit_score")
        (audit if blocked else items).append(item)
    audit.sort(key=lambda it: -(it["model"]["score"] or 0))
    items += audit[:MAX_AUDIT_ITEMS]
    if items:
        sb._http("POST", f"{sb.TASKS_BASE}/api/labels/{SET_ID}/items",
                 {"title": "本人简历 · 全量匹配结果", "items": items}, timeout=90)
    return len(items)


def carry_labels(self_dir: Path, rows: list[dict], out_dir: Path) -> int:
    """Copy my blind labels (self-v1, keyed s001..) onto the same jobs in the full set, once each."""
    done_path = out_dir / "carried_labels.json"
    done = set(json.loads(done_path.read_text(encoding="utf-8"))) if done_path.exists() else set()
    sample = {p["pair_id"]: p["job_id"] for p in ev.load_jsonl(self_dir / "dataset.jsonl")}
    user = json.loads((self_dir / "user_labels.json").read_text(encoding="utf-8"))
    by_job = {sample[pid]: v for pid, v in user.items() if pid in sample}
    shown = {r["pair_id"] for r in rows if r.get("verdict") in ("strong", "good", "weak")}
    n = 0
    for r in rows:
        pid = r["pair_id"]
        if pid in shown and pid not in done and r["job_id"] in by_job:
            v = by_job[r["job_id"]]
            try:
                sb._http("POST", f"{sb.TASKS_BASE}/api/labels/{SET_ID}",
                         {"pair_id": pid, "label": v["label"], "reasons": v.get("reasons") or [], "note": "盲标沿用"})
                done.add(pid)
                n += 1
            except Exception as exc:  # noqa: BLE001
                log(f"carry label {pid} failed: {exc}")
    done_path.write_text(json.dumps(sorted(done)), encoding="utf-8")
    return n


def build_meta(pool: list[dict], kept: list[dict], rows: list[dict], model_label: str, choice_note: str,
               feedback: dict, avg: float | None, status: str) -> dict:
    from collections import Counter

    n_pool = len(kept)  # every job the model looks at (scope all = the whole snapshot)
    all_ok = [r for r in rows if r.get("ok")]
    kept_ids = {j["job_id"] for j in kept if not j.get("blockers")}
    ok = [r for r in all_ok if r["job_id"] in kept_ids]
    audit = [r for r in all_ok if r["job_id"] not in kept_ids and r.get("model_verdict") in ("strong", "good")]
    dist = ev._dist(ok)
    blocked = Counter()
    for j in pool:
        if j["blockers"]:
            b = j["blockers"][0]
            key = ("年限 > 4 年" if b.startswith("要求至少") else "非软件工程岗" if b.startswith("岗位大类") else
                   "实习/学生岗" if b.startswith("实习") else "高两档及以上" if b.startswith("级别") else
                   "校招/毕业生" if b.startswith("校招") else "管理岗" if b.startswith("管理") else b[:10])
            blocked[key] += 1
    rec_rows = [r for r in ok if r["verdict"] in ("strong", "good")]
    top = sorted(rec_rows, key=lambda r: -(r.get("score") or 0))[:6]
    bullets = [
        f"你的规则排除 {sum(blocked.values())}/{len(pool)}（最终算不投，模型仍会逐条看）：" + " · ".join(f"{k} {v}" for k, v in blocked.most_common()),
        f"模型：{model_label}（{choice_note}）",
    ]
    if audit:
        bullets.append(f"规则外但模型看好：{len(audit)} 个（结果页「规则外」一栏，用来检查规则是否太严）")
    if top:
        bullets.append("得分最高：" + "；".join(
            f"{r.get('company', '')} · {(r.get('title') or '')[:40]}（{VERDICT_TXT[r['verdict']]} {r.get('score') or 0:.0f}）" for r in top))
    if feedback:
        fb = Counter(v["label"] for v in feedback.values())
        bullets.append(f"你的反馈：会投 {fb.get('yes', 0)} · 可能 {fb.get('maybe', 0)} · 不投 {fb.get('no', 0)}（含沿用的盲标）")
    headline = (f"已判断 {len(all_ok)}/{n_pool}；你规则内的 {len(kept_ids)} 个已判断 {len(ok)}：强匹配 {dist['strong']} · "
                f"值得投 {dist['good']} · 偏弱 {dist['weak']} · 不匹配 {dist['no']}")
    row = {"tag": "full_v3", "label": model_label + "（规则内）", "status": "done" if status == "completed" else "running",
           "count": len(ok), "valid_pct": round(100.0 * len(all_ok) / max(1, len(rows)), 1), "avg_sec": avg,
           "dist": dist, "is_best": True}
    by_pid = {r["pair_id"]: r for r in ok}
    fb_in = {pid: v for pid, v in feedback.items() if pid in by_pid}
    if fb_in:
        pairs_by_id = {r["pair_id"]: {"bucket": "全量"} for r in ok}
        row.update(sb._user_metrics(pairs_by_id, by_pid, fb_in))
    return {
        "kind": "benchmark",
        "dataset_summary": f"全量 {n_pool} 岗位",
        "stage1_title": "阶段 1 · 本地全量匹配",
        "stage2_title": "阶段 2 · 你的反馈",
        "ref_name": "你的反馈", "ref_short": "你", "col_exact": "3档一致", "col_within": "无冲突",
        "label_url": f"{sb.TASKS_BASE}/matches.html#set={SET_ID}",
        "label_cta": f"查看匹配结果（值得投以上 {len(rec_rows)} 个）",
        "empty_hint": "跑出第一批结果后显示",
        "diffs_hint": "这里不列分歧；在匹配结果页里给反馈",
        "waiting_quota": False,
        "local_done": len(all_ok), "local_total": n_pool,
        "local_models": [{"tag": "full_v3", "label": model_label, "status": row["status"], "done": len(all_ok),
                          "total": n_pool, "avg_sec": avg, "note": ""}],
        "opus_done": len(fb_in), "opus_total": len(rec_rows),
        "quota": {},
        "conclusion": {"stage": "final" if status == "completed" else "interim",
                       "badge": "全量完成" if status == "completed" else "匹配中",
                       "tone": "buy" if status == "completed" else "hold", "headline": headline, "bullets": bullets},
        "comparison": [row],
        "best_model": None, "per_profile": [], "diffs": [], "notes": [],
    }


# ---------------------------------------------------------------- main loop

def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--snap", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--self-dir", required=True)
    ap.add_argument("--model", default="auto")
    ap.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    ap.add_argument("--push-every", type=int, default=10, help="card refresh every N jobs")
    ap.add_argument("--items-every", type=int, default=40, help="result-page refresh every N jobs")
    ap.add_argument("--scope", default="all", choices=["all", "kept"],
                    help="all = the model also reads rule-excluded jobs (their final verdict stays no)")
    ap.add_argument("--sweep-margin-min", type=float, default=6)
    a = ap.parse_args(argv)

    out_dir, self_dir = Path(a.out), Path(a.self_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    profiles, _ = sb.load_profiles(self_dir)
    base = profiles[0]
    prof = r3.profile_v2(base, json.loads((self_dir / "profile_v2.json").read_text(encoding="utf-8")))

    cands = load_candidates(Path(a.snap))
    pool = []
    for j in cands:
        lc = r3.level_check(prof, j)
        pool.append(dict(j, blockers=lc["blockers"]))
    with (out_dir / "pool.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for j in pool:
            f.write(json.dumps({k: v for k, v in j.items() if k != "jd"}, ensure_ascii=False) + "\n")
    rel = lambda j: -r3.keyword(prof, base, dict(j, pair_id="x"))["score"]  # noqa: E731
    in_rules = sorted([j for j in pool if not j["blockers"]], key=rel)
    excluded = sorted([j for j in pool if j["blockers"]], key=rel)
    # in-rule jobs first (likely matches at the top), then the rule-excluded ones
    kept = in_rules + (excluded if a.scope == "all" else [])
    pool_by_id = {j["job_id"]: j for j in kept}
    log(f"candidates {len(pool)}, in rules {len(in_rules)}, model reads {len(kept)} (scope {a.scope})")

    state_path = out_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
        "run_id": f"match-self-full-{datetime.now():%Y%m%d%H%M}", "started_at": reporter.utc_now_iso(), "events": []}

    def event(msg: str, level: str = "info") -> None:
        state["events"].append({"ts": reporter.utc_now_iso(), "ts_label": reporter.local_hms(), "level": level, "msg": msg[:300]})
        state["events"] = state["events"][-40:]
        log(msg)

    preds_path = out_dir / "preds.jsonl"

    def load_rows() -> list[dict]:
        return list(ev._latest_by_pair(ev.load_jsonl(preds_path)).values())

    def save_state() -> None:
        state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    def refresh(status: str, phase: str, current: str = "", with_items: bool = False) -> None:
        rows = load_rows()
        feedback = {}
        try:
            feedback = sb._http("GET", f"{sb.TASKS_BASE}/api/labels/{SET_ID}").get("labels") or {}
        except Exception:  # noqa: BLE001
            pass
        durs = [float(r["duration_s"]) for r in rows if r.get("duration_s")]
        avg = round(sum(durs) / len(durs), 2) if durs else None
        if with_items:
            try:
                n_items = push_items([r for r in rows if r.get("ok")], pool_by_id)
                carried = carry_labels(self_dir, [r for r in rows if r.get("ok")], out_dir)
                if carried:
                    event(f"沿用你的盲标 {carried} 条到匹配结果页")
                state["items_pushed"] = n_items
            except Exception as exc:  # noqa: BLE001
                event(f"推送匹配结果失败：{exc}", level="error")
        state.update(status=status, phase=phase, current=current,
                     meta=build_meta(pool, kept, rows, state["model_label"], state["choice_note"], feedback, avg, status))
        if status == "completed" and not state.get("finished_at"):
            state["finished_at"] = reporter.utc_now_iso()
        save_state()
        push_card(state)

    # wait for the GPU (the v3 check on the 60 may still hold it), then choose the model
    while not _take_lock():
        log("GPU lock busy, waiting 60 s")
        time.sleep(60)
    try:
        tag = a.model
        if tag == "auto":
            tag, note = pick_model(self_dir)
        else:
            note = "手动指定"
        spec = {s["tag"]: s for s in run_local.MODEL_SPECS}[tag]
        state["model_label"] = ev.MODEL_LABELS.get(tag, tag) + " · v3"
        state["choice_note"] = note
        event(f"模型：{state['model_label']}（{note}）")
        time.sleep(30)  # the previous job's wrapper may still be stopping the 11435 server
        log(wsl_script(START_11435))
        jr_local.release_jr()

        done = {r["job_id"] for r in load_rows() if r.get("ok")}
        todo = [j for j in kept if j["job_id"] not in done]
        event(f"开始全量：待判断 {len(todo)}/{len(kept)}")
        refresh("running", f"本地全量匹配 {state['model_label']}", with_items=True)
        margin = a.sweep_margin_min * 60
        waited_for = None
        with preds_path.open("a", encoding="utf-8", newline="\n") as f:
            for i, j in enumerate(todo, start=1):
                nxt = next_sweep_ts()
                if nxt and nxt != waited_for and time.time() > nxt - margin:
                    waited_for = nxt
                    paused_at = time.time()
                    run_local._unload_model(a.ollama_url, spec["model"])
                    LOCK_FILE.unlink(missing_ok=True)
                    event("暂停：让出 GPU 给审核 sweep")
                    refresh("idle", "暂停中：等审核 sweep 跑完", with_items=True)
                    while True:
                        time.sleep(60)
                        if sweep_finished_since(paused_at - 60):
                            break
                        if not sweep_started_since(paused_at - 60) and time.time() > (nxt or paused_at) + 25 * 60:
                            event("审核 sweep 未启动，继续")
                            break
                    while not _take_lock():
                        time.sleep(60)
                    log(wsl_script(START_11435))
                    event("审核 sweep 已结束，继续全量")
                lc = r3.level_check(prof, j)
                pair = dict(j, pair_id=f"j{j['job_id']}")
                audit = bool(lc["blockers"])  # rule-excluded: quick check only, final verdict stays "no"
                msgs = r3.build_audit_messages(prof, pair) if audit else r3.build_messages(prof, pair, lc)
                schema = r3.AUDIT_SCHEMA if audit else r3.PAIR_SCHEMA_V3
                t0 = time.time()
                rec, err = None, None
                for _attempt in (1, 2):
                    try:
                        res = run_local._ollama_chat(
                            a.ollama_url, spec["model"], msgs, fmt=schema, think=spec["think"],
                            num_ctx=spec["num_ctx"] + 512, num_predict=200 if audit else spec["num_predict"],
                            temperature=spec["temperature"])
                        out = json.loads(run_local._strip_think((res.get("message") or {}).get("content") or ""))
                        out["pair_id"] = pair["pair_id"]
                        errs = jr_local.schema_errors(out, schema)
                        if errs:
                            raise ValueError("; ".join(errs)[:200])
                        rec = r3.finalize_audit(out, lc) if audit else r3.finalize(out, lc)
                        break
                    except Exception as exc:  # noqa: BLE001
                        err = f"{type(exc).__name__}: {exc}"[:240]
                        if "refused" in err.lower() or "URLError" in err:
                            log(wsl_script(START_11435))  # server gone: bring it back, then retry
                row = {"pair_id": pair["pair_id"], "job_id": j["job_id"], "company": j["company"], "title": j["title"],
                       "ok": rec is not None, "duration_s": round(time.time() - t0, 2)}
                row.update(rec if rec else {"error": err})
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                if i % a.push_every == 0 or i == len(todo):
                    refresh("running", f"本地全量匹配 {state['model_label']}", f"{len(done) + i}/{len(kept)}",
                            with_items=(i % a.items_every == 0 or i == len(todo) or i == len(in_rules) - len(done)))
        run_local._unload_model(a.ollama_url, spec["model"])
    finally:
        LOCK_FILE.unlink(missing_ok=True)
    rows = load_rows()
    event(f"全量完成：{sum(1 for r in rows if r.get('ok'))}/{len(kept)} 有效")
    refresh("completed", "全量完成", with_items=True)
    log(wsl_script(STOP_11435))


if __name__ == "__main__":
    sys.exit(main())

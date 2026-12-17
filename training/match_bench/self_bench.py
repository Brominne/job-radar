"""Validation set built from one real resume profile, plus my own blind labels.

The v1 benchmark code (rubric prompts, run_local, label_opus, evaluate helpers) is reused unchanged;
this module points it at another bench dir and adds a second reference: my labels.

  python -m training.match_bench.self_bench select --db SNAP --dir DIR
  python -m training.match_bench.self_bench labels-push --dir DIR      # label items -> Task Monitor
  python -m training.match_bench.self_bench local --dir DIR [--models t1,t2] [--ollama-url URL]
  python -m training.match_bench.self_bench opus  --dir DIR [label_opus options]
  python -m training.match_bench.self_bench eval  --dir DIR             # pull labels, rebuild both cards
  python -m training.match_bench.self_bench watch --dir DIR             # keep both cards fresh

DIR/profiles.json  profiles in the profiles.PROFILES schema plus a `select` block each
DIR/bench.json     set id, Task Monitor task ids and names, model tags to run
Personal data (the profile) stays in DIR on this desktop. The Task Monitor only receives
job postings, my labels and metrics.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from . import evaluate as ev
from . import label_opus, reporter, run_local
from .profiles import PROFILE_MAP
from .rubric import VERDICT_ORD, rubric_score
from .select_set import load_candidates

TASKS_BASE = os.environ.get("JT_TASKS_BASE", "https://lighthouse-sg.<tailnet>.ts.net/tasks")
USER_ORD = {"yes": 2, "maybe": 1, "no": 0}
USER_TXT = {"yes": "会投", "maybe": "可能", "no": "不投"}
BUCKET_TXT = {"direct": "对口", "stretch": "高一档", "borderline": "沾边", "far": "不对口", "mismatch": "错配"}
VERDICT_TO_USER = {"strong": 2, "good": 2, "weak": 1, "no": 0}
_orig_evaluate_dir = ev.evaluate_dir


# ---------------------------------------------------------------- config

def load_cfg(bench_dir: Path) -> dict:
    cfg = json.loads((bench_dir / "bench.json").read_text(encoding="utf-8"))
    cfg.setdefault("models", ["keyword_baseline", "qwen3_8b_think", "qwen3_14b_fast"])
    return cfg


def load_profiles(bench_dir: Path) -> tuple[list[dict], dict]:
    raw = json.loads((bench_dir / "profiles.json").read_text(encoding="utf-8"))
    profiles, selects = [], {}
    for p in raw:
        p = dict(p)
        selects[p["profile_id"]] = p.pop("select", {})
        profiles.append(p)
    return profiles, selects


def install(bench_dir: Path) -> dict:
    """Point the shared v1 modules at this bench dir (process-local)."""
    cfg = load_cfg(bench_dir)
    profiles, _ = load_profiles(bench_dir)
    PROFILE_MAP.clear()
    PROFILE_MAP.update({p["profile_id"]: p for p in profiles})
    reporter.TASK_META = {
        "id": cfg["task_opus"],
        "name": cfg["name_opus"],
        "description": cfg.get("desc_opus", ""),
        "schedule_kind": "one_off",
        "schedule_expr": "验证集（自动配额续跑）",
    }
    reporter.RUN_ID = cfg["run_id"]
    hook = lambda d, quota=None, waiting_quota=False: evaluate_self(Path(d), quota=quota, waiting_quota=waiting_quota)  # noqa: E731
    run_local.evaluate_dir = hook
    label_opus.evaluate_dir = hook
    run_local._push_progress = _push_progress
    orig_push_dash = label_opus._push_dash

    def push_dash(rep, bench_dir, *, status, phase, **kw):
        # Opus finishing first must not mark the card complete while local models still run
        if status == "completed" and not _local_complete(Path(bench_dir)):
            status, phase = "running", "Opus 已完成，本地模型运行中"
        return orig_push_dash(rep, bench_dir, status=status, phase=phase, **kw)

    label_opus._push_dash = push_dash
    return cfg


def _local_complete(bench_dir: Path) -> bool:
    try:
        st = json.loads((bench_dir / "local_status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    models = load_cfg(bench_dir)["models"]
    return all((st.get(t) or {}).get("status") in ("done", "skipped_vram") for t in models)


def _push_progress(rep, bench_dir, *, status: str, phase: str, current: str = "") -> None:
    """run_local's progress push, but 'completed' only when Opus and every configured model are done."""
    bench_dir = Path(bench_dir)
    quota = reporter.fetch_quota()
    meta = evaluate_self(bench_dir, quota=quota, waiting_quota=(status == "idle"))
    opus_full = meta["opus_done"] >= meta["opus_total"] > 0
    if opus_full and _local_complete(bench_dir):
        status, phase = "completed", "全部完成"
        meta["waiting_quota"] = False
    rep.push(status=status, phase=phase, current_item=current, progress_done=meta["opus_done"],
             progress_total=meta["opus_total"], meta=meta)


def _write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- selection

def _hits(pats: list[re.Pattern], text: str) -> int:
    return sum(1 for p in pats if p.search(text))


def build_pairs(cands: list[dict], prof: dict, sel: dict, seed: int = 7) -> list[dict]:
    rng = random.Random(seed)
    levels = set(sel.get("levels") or [prof["std_level"]])
    stretch = set(sel.get("stretch_levels") or [])
    title_re = re.compile(sel["title_regex"], re.I)
    core = [re.compile(p, re.I) for p in sel["core_keywords"]]
    excl = re.compile(sel["exclude_company_regex"], re.I) if sel.get("exclude_company_regex") else None
    adjacent = set(sel.get("adjacent_families") or [])
    counts = sel["counts"]
    cap = int(sel.get("max_per_company", 3))

    pools: dict[str, list[dict]] = {k: [] for k in ("direct", "borderline", "far", "stretch", "mis_level", "mis_mgmt", "mis_family")}
    for j in cands:
        if excl and (excl.search(j["company"] or "") or excl.search(j["source"] or "")):
            continue
        text = f"{j['title']}\n{j['jd']}"
        infra_title = bool(title_re.search(j["title"] or ""))
        h = _hits(core, text)
        j = dict(j, core_hits=h, infra_title=infra_title)
        swe_ic = j["family"] == "software-engineer" and j["track"] == "ic"
        intern = j["employment_type"] == "intern" or j["std_level"] == 0
        relevant = infra_title or h >= 3
        if swe_ic and not intern and j["std_level"] in levels:
            if relevant:
                pools["direct"].append(j)
            elif h >= 1:
                pools["borderline"].append(j)
            else:
                pools["far"].append(j)
        elif swe_ic and not intern and j["std_level"] in stretch:
            if relevant:
                pools["stretch"].append(j)
        elif swe_ic and (intern or j["std_level"] >= max(stretch | levels) + 1):
            if relevant:
                pools["mis_level"].append(j)
        elif j["family"] == "software-engineer" and j["track"] == "management":
            if relevant:
                pools["mis_mgmt"].append(j)
        elif j["family"] in adjacent:
            if relevant or h >= 2:
                pools["mis_family"].append(j)

    comp: dict[str, int] = {}

    def take(pool: list[dict], n: int) -> list[dict]:
        pool = pool[:]
        rng.shuffle(pool)
        out = []
        for j in pool:
            if len(out) >= n:
                break
            if comp.get(j["company"], 0) >= cap:
                continue
            comp[j["company"]] = comp.get(j["company"], 0) + 1
            out.append(j)
        return out

    picked: list[tuple[str, dict]] = []
    for bucket in ("direct", "stretch", "borderline", "far"):
        got = take(pools[bucket], counts.get(bucket, 0))
        picked += [(bucket, j) for j in got]
    n_mis = counts.get("mismatch", 0)
    mis = take(pools["mis_level"], round(n_mis * 5 / 12)) + take(pools["mis_mgmt"], round(n_mis * 2 / 12))
    mis += take(pools["mis_family"], n_mis - len(mis))
    picked += [("mismatch", j) for j in mis]

    sizes = {k: len(v) for k, v in pools.items()}
    print("pools:", sizes, "| picked:", {b: sum(1 for x, _ in picked if x == b) for b in ("direct", "stretch", "borderline", "far", "mismatch")}, flush=True)

    pairs = []
    for i, (bucket, j) in enumerate(picked, start=1):
        j = {k: v for k, v in j.items() if k not in ("core_hits", "infra_title")}
        pairs.append({"pair_id": f"s{i:03d}", "profile_id": prof["profile_id"], "bucket": bucket, **j})
    return pairs


def cmd_select(a) -> None:
    bench_dir = Path(a.dir)
    profiles, selects = load_profiles(bench_dir)
    cands = load_candidates(Path(a.db))
    print(f"candidates: {len(cands)} reviewed open SG postings", flush=True)
    pairs = []
    for prof in profiles:
        pairs += build_pairs(cands, prof, selects[prof["profile_id"]], seed=a.seed)
    out = bench_dir / "dataset.jsonl"
    if out.exists() and not a.force:
        raise SystemExit(f"{out} exists; pass --force to rebuild (labels are keyed by pair_id)")
    with out.open("w", encoding="utf-8", newline="\n") as f:
        for row in pairs:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"wrote {len(pairs)} pairs -> {out}", flush=True)


# ---------------------------------------------------------------- Task Monitor label API

def _http(method: str, url: str, body: dict | None = None, timeout: int = 20) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "X-Task-Dash": "1"})
    with urllib.request.urlopen(req, timeout=timeout, context=reporter._ssl_context()) as resp:
        return json.load(resp)


def label_items(pairs: list[dict], seed: int) -> list[dict]:
    items = [{
        "pair_id": p["pair_id"],
        "company": p["company"],
        "title": p["title"],
        "url": p.get("url") or "",
        "std_level": p["std_level"],
        "min_years": p["min_years"],
        "employment_type": p["employment_type"],
        "workplace_type": p["workplace_type"],
        "locations": p["locations"],
        "jd": p["jd"],
    } for p in pairs]
    random.Random(seed).shuffle(items)  # blind: no bucket order
    return items


def cmd_labels_push(a) -> None:
    bench_dir = Path(a.dir)
    cfg = load_cfg(bench_dir)
    pairs = ev.load_jsonl(bench_dir / "dataset.jsonl")
    body = {"title": cfg.get("label_title", "岗位盲标"), "items": label_items(pairs, seed=cfg.get("label_seed", 11))}
    res = _http("POST", f"{TASKS_BASE}/api/labels/{cfg['set_id']}/items", body, timeout=60)
    print(f"pushed {len(body['items'])} items -> {cfg['set_id']}: {res}", flush=True)


def pull_labels(bench_dir: Path, cfg: dict) -> dict:
    """Fetch my labels; keep the last good copy on disk when the API is unreachable."""
    path = bench_dir / "user_labels.json"
    try:
        data = _http("GET", f"{TASKS_BASE}/api/labels/{cfg['set_id']}")
        labels = data.get("labels") or {}
        tmp = bench_dir / f"user_labels.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(labels, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        return labels
    except Exception as exc:  # noqa: BLE001
        print(f"[labels] pull failed: {exc}", flush=True)
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        return {}


def local_labels(bench_dir: Path) -> dict:
    path = bench_dir / "user_labels.json"
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {}


# ---------------------------------------------------------------- evaluation

def _score(rec: dict) -> float:
    s = rec.get("score")
    return float(s) if s is not None else rubric_score(rec)


def _user_metrics(pairs_by_id: dict, preds: dict, user: dict) -> dict:
    """Model vs my 3-level labels (yes / maybe / no)."""
    ids = [pid for pid in user if pid in pairs_by_id and pid in preds and preds[pid].get("ok", True) and preds[pid].get("verdict")]
    out = {"n_compared": len(ids), "exact_acc": None, "within1_acc": None, "bin_acc": None, "bin_prec": None,
           "bin_rec": None, "bin_f1": None, "spearman_rho": None, "top10_hit": None, "by_bucket": {}}
    if not ids:
        return out
    exact = within = 0
    tp = fp = fn = tn = 0
    bucket: dict[str, list[int]] = {}
    for pid in ids:
        u = USER_ORD[user[pid]["label"]]
        m = VERDICT_TO_USER.get(preds[pid]["verdict"], 0)
        exact += int(u == m)
        within += int(abs(u - m) <= 1)
        if u != 1:  # 'maybe' carries no yes/no information
            pa, ua = m == 2, u == 2
            tp += int(pa and ua)
            fp += int(pa and not ua)
            fn += int(ua and not pa)
            tn += int(not pa and not ua)
            bucket.setdefault(pairs_by_id[pid]["bucket"], []).append(int(pa == ua))
    n = len(ids)
    nb = tp + fp + fn + tn
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    xs = [_score(preds[pid]) + VERDICT_ORD.get(preds[pid]["verdict"], 0) * 0.01 for pid in ids]
    ys = [float(USER_ORD[user[pid]["label"]]) for pid in ids]
    rho = ev.spearman(xs, ys)
    top = sorted(range(n), key=lambda i: xs[i], reverse=True)[:10]
    out.update({
        "exact_acc": round(100.0 * exact / n, 1),
        "within1_acc": round(100.0 * within / n, 1),
        "bin_acc": round(100.0 * (tp + tn) / nb, 1) if nb else None,
        "bin_prec": round(100.0 * prec, 1),
        "bin_rec": round(100.0 * rec, 1),
        "bin_f1": round(100.0 * (2 * prec * rec / (prec + rec)) if prec + rec else 0.0, 1),
        "spearman_rho": round(rho, 3) if rho is not None else None,
        "top10_hit": float(sum(1 for i in top if ys[i] == 2.0)) if n >= 15 else None,
        "by_bucket": {k: round(100.0 * sum(v) / len(v), 1) for k, v in sorted(bucket.items())},
    })
    return out


def _user_card(bench_dir: Path, cfg: dict, pairs: list[dict], preds_map: dict, opus_by_id: dict, user: dict,
               comparison_opus: list[dict]) -> dict:
    pairs_by_id = {p["pair_id"]: p for p in pairs}
    total = len(pairs)
    done = sum(1 for pid in user if pid in pairs_by_id)
    rows = []
    contestants = [("opus", "Claude Opus", opus_by_id, None)] + [
        (c["tag"], c["label"], preds_map.get(c["tag"]) or {}, c.get("avg_sec")) for c in comparison_opus
    ]
    for tag, label, preds, avg in contestants:
        valid = [r for r in preds.values() if r.get("ok", True) and r.get("verdict")]
        rows.append({
            "tag": tag, "label": label, "status": "done" if len(valid) >= total else "running",
            "count": len(valid), "valid_pct": round(100.0 * len(valid) / max(1, len(preds)), 1) if preds else 0.0,
            "avg_sec": avg, "dist": ev._dist(valid), "is_best": False,
            **_user_metrics(pairs_by_id, preds, user),
        })
    scored = [r for r in rows if (r.get("n_compared") or 0) > 0]
    best = max(scored, key=lambda r: (r.get("bin_acc") or -1, r.get("spearman_rho") or -1)) if scored else None
    if best:
        best["is_best"] = True
    local_rows = [r for r in scored if r["tag"] not in ("opus", "keyword_baseline")]
    best_local = max(local_rows, key=lambda r: (r.get("bin_acc") or -1, r.get("spearman_rho") or -1)) if local_rows else None

    n_yes = sum(1 for v in user.values() if v.get("label") == "yes")
    n_maybe = sum(1 for v in user.values() if v.get("label") == "maybe")
    conclusion = None
    if done >= 10 and best:
        opus_row = next((r for r in rows if r["tag"] == "opus"), None)
        kw_row = next((r for r in rows if r["tag"] == "keyword_baseline"), None)
        stage = "final" if done >= total else "interim"

        def fmt(r):
            if not r or r.get("bin_acc") is None:
                return "--"
            rho = f"，ρ {r['spearman_rho']:.2f}" if r.get("spearman_rho") is not None else ""
            return f"{r['bin_acc']:.0f}%{rho}"

        headline = (
            f"对照你的 {done} 条盲标：Opus {fmt(opus_row)}；最佳本地 {best_local['label'] if best_local else '--'} {fmt(best_local)}；关键词 {fmt(kw_row)}"
        )
        gap = None
        if opus_row and best_local and opus_row.get("bin_acc") is not None and best_local.get("bin_acc") is not None:
            gap = opus_row["bin_acc"] - best_local["bin_acc"]
        if opus_row and (opus_row.get("bin_acc") or 0) < 75:
            badge, tone = "Opus 也不懂你的口味", "warn"
        elif gap is not None and gap <= 5:
            badge, tone = "本地模型够用", "buy"
        else:
            badge, tone = "本地粗排 + Opus 精判", "hold"
        bullets = [
            f"你的标注：会投 {n_yes} · 可能 {n_maybe} · 不投 {done - n_yes - n_maybe}（投/不投准确率不计“可能”）",
            "3档一致 = 模型档位换算成 会投(strong/good) / 可能(weak) / 不投(no) 后与你完全一致；无冲突 = 没有“会投 vs 不投”的反向判断",
        ]
        if opus_row and opus_row.get("top10_hit") is not None:
            bullets.append(f"Top-10 里你会投的：Opus {opus_row['top10_hit']:.0f}/10" + (
                f"，{best_local['label']} {best_local['top10_hit']:.0f}/10" if best_local and best_local.get("top10_hit") is not None else ""))
        reasons: dict[str, int] = {}
        for v in user.values():
            for r in v.get("reasons") or []:
                reasons[r] = reasons.get(r, 0) + 1
        if reasons:
            bullets.append("你不投/犹豫的原因：" + " · ".join(f"{k} {n}" for k, n in sorted(reasons.items(), key=lambda x: -x[1])))
        by_tag = {r["tag"]: r for r in rows}
        deltas = []
        for r in rows:
            if not r["tag"].endswith(VERSION_SUFFIXES) or not r.get("n_compared"):
                continue
            v1 = by_tag.get(r["tag"][:-3])
            if v1 and v1.get("bin_acc") is not None and r.get("bin_acc") is not None:
                deltas.append(f"{r['label']}：{v1['bin_acc']:.0f}%→{r['bin_acc']:.0f}%（召回 {v1['bin_rec']:.0f}%→{r['bin_rec']:.0f}%）")
        if deltas:
            bullets.append("相对 v1 的投/不投准确率：" + "；".join(deltas))
        conclusion = {"stage": stage, "badge": badge, "tone": tone, "headline": headline, "bullets": bullets}

    # disagreements with my labels (shown only once labelling is complete, so they cannot bias it)
    diffs = []
    if done >= total:
        sides = [("opus", "Opus", opus_by_id)]
        if best_local:
            sides.append((best_local["tag"], best_local["label"], preds_map.get(best_local["tag"]) or {}))
        cands = []
        for pid, u in user.items():
            if pid not in pairs_by_id:
                continue
            ul = USER_ORD[u["label"]]
            for tag, label, preds in sides:
                r = preds.get(pid)
                if not r or not r.get("verdict"):
                    continue
                m = VERDICT_TO_USER.get(r["verdict"], 0)
                if abs(ul - m) == 2:
                    p = pairs_by_id[pid]
                    why = "、".join(u.get("reasons") or []) or u.get("note") or ""
                    cands.append((0 if tag == "opus" else 1, pid, {
                        "pair_id": pid, "profile_label": p["bucket"], "company": p["company"], "title": p["title"],
                        "url": p.get("url") or "", "opus_verdict": "u_" + u["label"], "opus_reason": why,
                        "local_model": label, "local_verdict": r["verdict"], "local_reason": r.get("reason") or "",
                    }))
        cands.sort(key=lambda x: (x[0], x[1]))
        diffs = [c[2] for c in cands[:12]]

    confusion = None
    if best and done:
        bpreds = opus_by_id if best["tag"] == "opus" else (preds_map.get(best["tag"]) or {})
        mat = [[0] * 4 for _ in range(3)]
        for pid, u in user.items():
            r = bpreds.get(pid)
            if r and r.get("verdict") in VERDICT_ORD:
                mat[2 - USER_ORD[u["label"]]][3 - VERDICT_ORD[r["verdict"]]] += 1
        confusion = {
            "labels": ["strong", "good", "weak", "no"],
            "row_labels": ["会投", "可能", "不投"],
            "agree": [[1, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            "matrix": mat,
        }

    by_bucket_counts: dict[str, dict[str, int]] = {}
    for pid, u in user.items():
        if pid in pairs_by_id:
            b = by_bucket_counts.setdefault(pairs_by_id[pid]["bucket"], {"yes": 0, "maybe": 0, "no": 0})
            b[u["label"]] += 1
    notes = []
    if by_bucket_counts:
        notes.append("抽样分层 × 你的标注：" + "；".join(
            f"{BUCKET_TXT.get(k, k)} 会投{v['yes']}/可能{v['maybe']}/不投{v['no']}" for k, v in sorted(by_bucket_counts.items())))

    # per sampling bucket: how the best contestant does against my labels
    per_bucket = []
    bpreds_all = (opus_by_id if best and best["tag"] == "opus" else preds_map.get(best["tag"]) or {}) if best else {}
    for bk in ("direct", "stretch", "borderline", "far", "mismatch"):
        ids = {p["pair_id"] for p in pairs if p["bucket"] == bk}
        if not ids:
            continue
        sub_user = {pid: v for pid, v in user.items() if pid in ids}
        pm = _user_metrics(pairs_by_id, bpreds_all, sub_user) if best and sub_user else {}
        per_bucket.append({
            "profile_id": bk, "label": BUCKET_TXT.get(bk, bk), "total": len(ids), "opus_done": len(sub_user),
            "best_model_label": best["label"] if best else "",
            "exact_acc": pm.get("exact_acc"), "bin_acc": pm.get("bin_acc"), "spearman_rho": pm.get("spearman_rho"),
            "local_dist": ev._dist([r for pid, r in bpreds_all.items() if pid in ids and r.get("verdict")]),
        })

    return {
        "kind": "benchmark",
        "dataset_summary": f"本人简历 × {total} 岗位",
        "ref_name": "你的盲标",
        "ref_short": "你",
        "diffs_hint": "你全部标完后，这里列出 Opus / 本地模型和你相反的判断" if done < total else "没有和你相反（会投 vs 不投）的判断",
        "stage2_title": "阶段 2 · 你的盲标",
        "col_exact": "3档一致",
        "col_within": "无冲突",
        "cm_title": "混淆矩阵（{best} vs 你）",
        "label_url": f"{TASKS_BASE}/label.html#set={cfg['set_id']}",
        "label_cta": f"去盲标（{done}/{total}）" if done < total else f"查看/修改盲标（{done}/{total}）",
        "empty_hint": "标满 10 条后开始对照；Opus 和本地模型都作为被评对象",
        "waiting_quota": False,
        "local_done": sum(min(r["count"], total) for r in rows if r["tag"] != "opus"),
        "local_total": total * sum(1 for r in rows if r["tag"] != "opus"),
        "local_models": [{"tag": r["tag"], "label": r["label"], "status": r["status"], "done": r["count"], "total": total,
                          "avg_sec": r["avg_sec"], "note": ""} for r in rows if r["tag"] != "opus"],
        "opus_done": done,
        "opus_total": total,
        "quota": {},
        "conclusion": conclusion,
        "comparison": rows,
        "best_model": {"tag": best["tag"], "label": best["label"], "confusion": confusion} if best and confusion else None,
        "per_profile": per_bucket,
        "diffs": diffs,
        "notes": notes,
    }


def evaluate_self(bench_dir: Path, *, quota: dict | None = None, waiting_quota: bool = False) -> dict:
    """Card A (models vs Opus) is returned for the v1 reporters; card B (vs my labels) is pushed here."""
    cfg = load_cfg(bench_dir)
    meta = _orig_evaluate_dir(bench_dir, quota=quota, waiting_quota=waiting_quota)
    models = cfg["models"]
    pairs = ev.load_jsonl(bench_dir / "dataset.jsonl")
    total = len(pairs)
    user = local_labels(bench_dir)
    done_labels = sum(1 for pid in user if any(p["pair_id"] == pid for p in pairs))

    meta["local_models"] = [m for m in meta["local_models"] if m["tag"] in models]
    live = [m for m in meta["local_models"] if m["status"] != "skipped_vram"]
    meta["local_total"] = total * len(live)
    meta["local_done"] = sum(min(m["done"], total) for m in live)
    meta["comparison"] = [c for c in meta["comparison"] if c["tag"] in models]
    meta["dataset_summary"] = f"本人简历 × {total} 岗位"
    meta["label_url"] = f"{TASKS_BASE}/label.html#set={cfg['set_id']}"
    meta["label_cta"] = f"去盲标（{done_labels}/{total}）" if done_labels < total else "盲标已完成"
    if done_labels < total:
        meta["diffs"] = []
        meta["diffs_hint"] = "你标完盲标之前不显示逐条分歧和 Opus 判词，避免影响你的判断"
    _write_atomic(bench_dir / "eval.json", json.dumps(meta, ensure_ascii=False, indent=2))
    _write_atomic(bench_dir / "report.md", ev._render_markdown(meta))

    opus_by_id = ev._latest_by_pair([r for r in ev.load_jsonl(bench_dir / "opus.jsonl") if r.get("ok", True)])
    all_tags = list(models) + [t + "_v2" for t in cfg.get("models_v2", [])] + [t + "_v3" for t in cfg.get("models_v3", [])]
    preds_map = {t: ev._latest_by_pair(ev.load_jsonl(bench_dir / "preds" / f"{t}.jsonl")) for t in all_tags}
    comp_rows = []
    for t in all_tags:
        durs = [float(r["duration_s"]) for r in preds_map[t].values() if r.get("duration_s") is not None]
        label = _tag_label(t)
        comp_rows.append({"tag": t, "label": label, "avg_sec": round(sum(durs) / len(durs), 2) if durs else None})
    card_b = _user_card(bench_dir, cfg, pairs, preds_map, opus_by_id, user, comp_rows)
    _write_atomic(bench_dir / "eval_user.json", json.dumps(card_b, ensure_ascii=False, indent=2))
    push_user_card(bench_dir, cfg, card_b)
    return meta


def push_user_card(bench_dir: Path, cfg: dict, meta: dict) -> None:
    sig = hashlib.sha1(json.dumps(meta, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    sig_path = bench_dir / "user_card.sig"
    if sig_path.exists() and sig_path.read_text() == sig:
        return
    state_path = bench_dir / "user_card_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"started_at": reporter.utc_now_iso()}
    done, total = meta["opus_done"], meta["opus_total"]
    status = "completed" if done >= total and all(r["status"] == "done" for r in meta["comparison"]) else "running"
    if status == "completed" and not state.get("finished_at"):
        state["finished_at"] = reporter.utc_now_iso()
    state_path.write_text(json.dumps(state), encoding="utf-8")
    payload = {
        "project": reporter.PROJECT_META,
        "task": {"id": cfg["task_user"], "name": cfg["name_user"], "description": cfg.get("desc_user", ""),
                 "schedule_kind": "one_off", "schedule_expr": "你的盲标为准"},
        "run": {
            "id": cfg["run_id"] + "-user", "status": status, "started_at": state["started_at"],
            "finished_at": state.get("finished_at") if status == "completed" else None,
            "phase": f"盲标 {done}/{total}" + ("，已完成" if done >= total else ""),
            "current_item": "", "progress_done": done, "progress_total": total, "progress_unit": "条",
            "items_fetched": done, "recent_events": [], "meta": meta,
        },
    }
    try:
        _http("POST", f"{TASKS_BASE}/api/report", payload)
        sig_path.write_text(sig)
    except Exception as exc:  # noqa: BLE001
        print(f"[user-card] push failed: {exc}", flush=True)


def cmd_eval(a) -> None:
    bench_dir = Path(a.dir)
    cfg = install(bench_dir)
    pull_labels(bench_dir, cfg)
    meta = evaluate_self(bench_dir, quota=reporter.fetch_quota())
    rep = reporter.BenchReporter(bench_dir)
    status = "completed" if meta["opus_done"] >= meta["opus_total"] > 0 and _local_complete(bench_dir) else "running"
    rep.push(status=status, phase="评估刷新" if status != "completed" else "全部完成", progress_done=meta["opus_done"],
             progress_total=meta["opus_total"], meta=meta)
    print(json.dumps({k: meta[k] for k in ("local_done", "local_total", "opus_done", "opus_total")}, ensure_ascii=False))


def cmd_watch(a) -> None:
    """Re-evaluate when labels or predictions change; stop when labels, Opus and local runs are all complete."""
    bench_dir = Path(a.dir)
    cfg = install(bench_dir)
    last = None
    deadline = time.time() + a.max_hours * 3600
    while time.time() < deadline:
        labels = pull_labels(bench_dir, cfg)
        files = [bench_dir / "opus.jsonl", bench_dir / "local_status.json"] + sorted((bench_dir / "preds").glob("*.jsonl"))
        sig = json.dumps([labels] + [(str(f), f.stat().st_mtime) for f in files if f.exists()], sort_keys=True, ensure_ascii=False)
        if sig != last:
            meta = evaluate_self(bench_dir, quota=reporter.fetch_quota())
            last = sig
            print(f"[{datetime.now():%H:%M:%S}] labels {meta.get('label_cta')} opus {meta['opus_done']}/{meta['opus_total']} "
                  f"local {meta['local_done']}/{meta['local_total']}", flush=True)
            pairs = ev.load_jsonl(bench_dir / "dataset.jsonl")
            if (len(labels) >= len(pairs) and meta["opus_done"] >= meta["opus_total"] > 0
                    and meta["local_done"] >= meta["local_total"] > 0):
                print("all complete", flush=True)
                return
        time.sleep(a.poll_sec)


V2_SUFFIX = "_v2"
VERSION_SUFFIXES = ("_v2", "_v3")


def _v2_label(tag: str, suffix: str = V2_SUFFIX) -> str:
    return ev.MODEL_LABELS.get(tag, tag) + " · " + suffix.lstrip("_")


def _tag_label(tag: str) -> str:
    for suf in VERSION_SUFFIXES:
        if tag.endswith(suf):
            return _v2_label(tag[: -len(suf)], suf)
    return ev.MODEL_LABELS.get(tag, tag)


def _rubric(version: str) -> dict:
    if version == "v3":
        from . import rubric_v3 as r
        return {"suffix": "_v3", "level_check": r.level_check, "build": r.build_messages, "schema": r.PAIR_SCHEMA_V3,
                "finalize": r.finalize, "keyword": r.keyword, "profile": r.profile_v2}
    from . import rubric_v2 as r
    return {"suffix": "_v2", "level_check": r.level_check, "build": r.build_messages_v2, "schema": r.PAIR_SCHEMA_V2,
            "finalize": r.finalize, "keyword": r.keyword_v2, "profile": r.profile_v2}


def cmd_local2(a) -> None:
    """Rubric v2 (rubric_v2.py) with the same local models; preds/<tag>_v2.jsonl."""
    from datetime import datetime as _dt

    from jobtracker.review import local as jr_local
    from jobtracker.review.run import LOCK_FILE, _take_lock

    R = _rubric(a.rubric)
    SUF = R["suffix"]

    bench_dir = Path(a.dir)
    cfg = install(bench_dir)
    profiles, _ = load_profiles(bench_dir)
    base = profiles[0]
    overrides = json.loads((bench_dir / "profile_v2.json").read_text(encoding="utf-8"))
    prof = R["profile"](base, overrides)
    pairs = ev.load_jsonl(bench_dir / "dataset.jsonl")
    preds_dir = bench_dir / "preds"
    status = run_local._load_status(bench_dir)
    rep = reporter.BenchReporter(bench_dir)

    # keyword baseline v2 (no GPU)
    with (preds_dir / f"keyword_baseline{SUF}.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for p in pairs:
            rec = R["keyword"](prof, base, p)
            f.write(json.dumps({"pair_id": p["pair_id"], "profile_id": p["profile_id"], "job_id": p["job_id"],
                                "model": "keyword_baseline" + SUF, "ok": True, "duration_s": 0.0, **rec},
                               ensure_ascii=False) + "\n")
    status["keyword_baseline" + SUF] = {"status": "done", "avg_sec": 0.0, "note": a.rubric}
    run_local._save_status(bench_dir, status)

    specs = {s["tag"]: s for s in run_local.MODEL_SPECS}
    tags = [t for t in a.models.split(",") if t]
    deadline = None
    if a.deadline:
        hh, mm = (int(x) for x in a.deadline.split(":"))
        deadline = _dt.now().replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
    while not _take_lock():
        print("GPU lock busy (review sweep), waiting 60 s", flush=True)
        time.sleep(60)
    try:
        jr_local.release_jr()
        for tag in tags:
            spec = specs[tag]
            vtag = tag + SUF
            pfile = preds_dir / f"{vtag}.jsonl"
            done = {r["pair_id"] for r in ev.load_jsonl(pfile) if r.get("ok")}
            todo = [p for p in pairs if p["pair_id"] not in done]
            est = len(todo) * float((status.get(tag) or {}).get("avg_sec") or 20.0) + 60
            if deadline and time.time() + est > deadline:
                status[vtag] = {"status": "deferred", "note": f"会撞上 {a.deadline} 的审核 sweep，改到之后跑"}
                run_local._save_status(bench_dir, status)
                print(f"[{vtag}] deferred: needs ~{est / 60:.0f} min", flush=True)
                continue
            status[vtag] = {"status": "running", "note": a.rubric}
            run_local._save_status(bench_dir, status)
            rep.add_event(f"{a.rubric} 开始 {_v2_label(tag, SUF)}（{len(todo)} 对）")
            with pfile.open("a", encoding="utf-8", newline="\n") as f:
                for i, pair in enumerate(todo, start=1):
                    lc = R["level_check"](prof, pair)
                    msgs = R["build"](prof, pair, lc)
                    t0 = time.time()
                    rec, err = None, None
                    for _attempt in (1, 2):
                        try:
                            res = run_local._ollama_chat(
                                a.ollama_url, spec["model"], msgs, fmt=R["schema"], think=spec["think"],
                                num_ctx=spec["num_ctx"] + 512, num_predict=spec["num_predict"], temperature=spec["temperature"])
                            out = json.loads(run_local._strip_think((res.get("message") or {}).get("content") or ""))
                            out["pair_id"] = pair["pair_id"]
                            errs = jr_local.schema_errors(out, R["schema"])
                            if errs:
                                raise ValueError("; ".join(errs)[:200])
                            rec = R["finalize"](out, lc)
                            rec.update({"prompt_tokens": res.get("prompt_eval_count") or 0,
                                        "output_tokens": res.get("eval_count") or 0})
                            break
                        except Exception as exc:  # noqa: BLE001
                            err = f"{type(exc).__name__}: {exc}"[:240]
                    row = {"pair_id": pair["pair_id"], "profile_id": pair["profile_id"], "job_id": pair["job_id"],
                           "model": vtag, "ok": rec is not None, "duration_s": round(time.time() - t0, 2)}
                    row.update(rec if rec else {"error": err})
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")
                    f.flush()
                    if i % 5 == 0 or i == len(todo):
                        print(f"[{vtag}] {len(done) + i}/{len(pairs)} ok={row['ok']} {row['duration_s']}s", flush=True)
                        _push_progress(rep, bench_dir, status="running", phase=f"{a.rubric} 本地推理 {_v2_label(tag, SUF)}",
                                       current=f"{pair['pair_id']} ({len(done) + i}/{len(pairs)})")
            rows = ev.load_jsonl(pfile)
            durs = [float(r["duration_s"]) for r in rows]
            status[vtag] = {"status": "done", "avg_sec": round(sum(durs) / max(1, len(durs)), 2),
                            "note": f"{a.rubric} · {sum(1 for r in rows if r.get('ok'))}/{len(pairs)} 有效"}
            run_local._save_status(bench_dir, status)
            rep.add_event(f"{a.rubric} 完成 {_v2_label(tag, SUF)}：{status[vtag]['note']}，均耗时 {status[vtag]['avg_sec']}s")
            run_local._unload_model(a.ollama_url, spec["model"])
    finally:
        LOCK_FILE.unlink(missing_ok=True)
    _push_progress(rep, bench_dir, status="running", phase=f"{a.rubric} 本地推理结束")


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    l2 = sub.add_parser("local2")
    l2.add_argument("--dir", required=True)
    l2.add_argument("--models", default="qwen3_14b_fast,qwen3_14b_think,qwen3_8b_think")
    l2.add_argument("--ollama-url", default="http://127.0.0.1:11435")
    l2.add_argument("--deadline", default="", help="HH:MM; skip a model that would run past it")
    l2.add_argument("--rubric", default="v2", choices=["v2", "v3"])
    s = sub.add_parser("select")
    s.add_argument("--db", required=True)
    s.add_argument("--dir", required=True)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--force", action="store_true")
    for name in ("labels-push", "eval"):
        sub.add_parser(name).add_argument("--dir", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--dir", required=True)
    w.add_argument("--poll-sec", type=int, default=120)
    w.add_argument("--max-hours", type=float, default=72)
    lo = sub.add_parser("local")
    lo.add_argument("--dir", required=True)
    lo.add_argument("--models", default="")
    lo.add_argument("--ollama-url", default="")
    op = sub.add_parser("opus")
    op.add_argument("--dir", required=True)
    a, rest = ap.parse_known_args(argv)

    if a.cmd == "select":
        return cmd_select(a)
    if a.cmd == "labels-push":
        return cmd_labels_push(a)
    if a.cmd == "eval":
        return cmd_eval(a)
    if a.cmd == "watch":
        return cmd_watch(a)
    if a.cmd == "local2":
        return cmd_local2(a)
    cfg = install(Path(a.dir))
    if a.cmd == "local":
        args = ["--dir", a.dir, "--models", a.models or ",".join(cfg["models"])]
        if a.ollama_url:
            args += ["--ollama-url", a.ollama_url]
        return run_local.main(args)
    if a.cmd == "opus":
        return label_opus.main(["--dir", a.dir] + rest)


if __name__ == "__main__":
    sys.exit(main())

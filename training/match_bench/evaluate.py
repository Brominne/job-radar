"""Evaluate local Zero-shot models and keyword baseline against Opus benchmark labels."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

from .profiles import PROFILE_MAP
from .rubric import VERDICTS, VERDICT_ORD, rubric_score

MODEL_LABELS = {
    "keyword_baseline": "关键词基线",
    "qwen3_8b_fast": "qwen3:8b (快)",
    "qwen3_8b_think": "qwen3:8b (思考)",
    "qwen3_14b_fast": "qwen3:14b (快·KV优化)",
    "qwen3_14b_q3xl_fast": "qwen3:14b-Q3XL (快·精简)",
    "qwen3_14b_think": "qwen3:14b (思考·KV优化)",
}


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def _latest_by_pair(rows: list[dict]) -> dict[str, dict]:
    out = {}
    for r in rows:
        pid = r.get("pair_id")
        if pid:
            out[pid] = r
    return out


def _ranks(vals: list[float]) -> list[float]:
    n = len(vals)
    indexed = sorted(enumerate(vals), key=lambda x: x[1])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and indexed[j + 1][1] == indexed[i][1]:
            j += 1
        avg_r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[indexed[k][0]] = avg_r
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx = sum(rx) / len(rx)
    my = sum(ry) / len(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx)
    dy = sum((b - my) ** 2 for b in ry)
    den = math.sqrt(dx * dy)
    if den <= 1e-12:
        return None
    return num / den


def _is_apply(verdict: str) -> bool:
    return verdict in ("strong", "good")


def _score_of(rec: dict) -> float:
    if rec.get("score") is not None:
        return float(rec["score"])
    return rubric_score(rec)


def _dist(records: list[dict]) -> dict[str, int]:
    d = {v: 0 for v in VERDICTS}
    for r in records:
        v = r.get("verdict")
        if v in d:
            d[v] += 1
    return d


def _pair_metrics(
    pairs_by_id: dict[str, dict],
    preds_by_id: dict[str, dict],
    opus_by_id: dict[str, dict],
) -> dict:
    common = [pid for pid in opus_by_id if pid in preds_by_id and preds_by_id[pid].get("ok")]
    if not common:
        return {
            "n_compared": 0,
            "exact_acc": None,
            "within1_acc": None,
            "bin_acc": None,
            "bin_prec": None,
            "bin_rec": None,
            "bin_f1": None,
            "level_acc": None,
            "domain_acc": None,
            "spearman_rho": None,
            "top10_hit": None,
            "by_bucket": {},
        }

    exact = within1 = bin_ok = lvl_ok = dom_ok = 0
    tp = fp = fn = 0
    by_profile_scores: dict[str, tuple[list[float], list[float], list[str]]] = {}
    bucket_hits: dict[str, list[int]] = {}

    for pid in common:
        pr = preds_by_id[pid]
        op = opus_by_id[pid]
        pv, ov = pr.get("verdict"), op.get("verdict")
        if pv == ov:
            exact += 1
        if pv in VERDICT_ORD and ov in VERDICT_ORD and abs(VERDICT_ORD[pv] - VERDICT_ORD[ov]) <= 1:
            within1 += 1
        pa, oa = _is_apply(pv), _is_apply(ov)
        if pa == oa:
            bin_ok += 1
        if pa and oa:
            tp += 1
        elif pa and not oa:
            fp += 1
        elif (not pa) and oa:
            fn += 1

        if pr.get("level_fit") == op.get("level_fit"):
            lvl_ok += 1
        if pr.get("domain_fit") == op.get("domain_fit"):
            dom_ok += 1

        prof_id = pairs_by_id[pid]["profile_id"]
        xs, ys, pids = by_profile_scores.setdefault(prof_id, ([], [], []))
        xs.append(_score_of(pr) + VERDICT_ORD.get(pv, 0) * 0.01)
        ys.append(_score_of(op) + VERDICT_ORD.get(ov, 0) * 0.01)
        pids.append(pid)

        bkt = pairs_by_id[pid]["bucket"]
        bucket_hits.setdefault(bkt, []).append(1 if pa == oa else 0)

    n = len(common)
    prec = (tp / (tp + fp)) if (tp + fp) else 0.0
    rec = (tp / (tp + fn)) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0

    rhos = []
    top10s = []
    for prof_id, (xs, ys, pids) in by_profile_scores.items():
        rho = spearman(xs, ys)
        if rho is not None:
            rhos.append(rho)
        if len(pids) >= 15:
            top_p = {pids[i] for i in sorted(range(len(pids)), key=lambda i: xs[i], reverse=True)[:10]}
            top_o = {pids[i] for i in sorted(range(len(pids)), key=lambda i: ys[i], reverse=True)[:10]}
            top10s.append(float(len(top_p & top_o)))

    return {
        "n_compared": n,
        "exact_acc": round(100.0 * exact / n, 1),
        "within1_acc": round(100.0 * within1 / n, 1),
        "bin_acc": round(100.0 * bin_ok / n, 1),
        "bin_prec": round(100.0 * prec, 1),
        "bin_rec": round(100.0 * rec, 1),
        "bin_f1": round(100.0 * f1, 1),
        "level_acc": round(100.0 * lvl_ok / n, 1),
        "domain_acc": round(100.0 * dom_ok / n, 1),
        "spearman_rho": round(sum(rhos) / len(rhos), 3) if rhos else None,
        "top10_hit": round(sum(top10s) / len(top10s), 1) if top10s else None,
        "by_bucket": {k: round(100.0 * sum(v) / len(v), 1) for k, v in sorted(bucket_hits.items())},
    }


def _confusion_matrix(preds_by_id: dict[str, dict], opus_by_id: dict[str, dict]) -> dict:
    idx = {v: i for i, v in enumerate(VERDICTS)}
    mat = [[0] * 4 for _ in range(4)]
    for pid, op in opus_by_id.items():
        pr = preds_by_id.get(pid)
        if not pr or not pr.get("ok"):
            continue
        ov, pv = op.get("verdict"), pr.get("verdict")
        if ov in idx and pv in idx:
            mat[idx[ov]][idx[pv]] += 1
    return {"labels": list(VERDICTS), "matrix": mat}


def _collect_diffs(
    pairs_by_id: dict[str, dict],
    preds_by_id: dict[str, dict],
    opus_by_id: dict[str, dict],
    model_label: str,
    limit: int = 10,
) -> list[dict]:
    items = []
    for pid, op in opus_by_id.items():
        pr = preds_by_id.get(pid)
        if not pr or not pr.get("ok"):
            continue
        ov, pv = op.get("verdict"), pr.get("verdict")
        if ov == pv:
            continue
        ord_diff = abs(VERDICT_ORD.get(ov, 0) - VERDICT_ORD.get(pv, 0))
        cross_bin = 1 if _is_apply(ov) != _is_apply(pv) else 0
        score_diff = abs(_score_of(op) - _score_of(pr))
        pair = pairs_by_id[pid]
        prof = PROFILE_MAP.get(pair["profile_id"], {})
        items.append((
            (cross_bin, ord_diff, score_diff),
            {
                "pair_id": pid,
                "profile_label": prof.get("label", pair["profile_id"]),
                "company": pair["company"],
                "title": pair["title"],
                "url": pair.get("url") or "",
                "opus_verdict": ov,
                "opus_reason": op.get("reason") or "",
                "local_model": model_label,
                "local_verdict": pv,
                "local_reason": pr.get("reason") or "",
            },
        ))
    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items[:limit]]


def _build_conclusion(
    opus_done: int,
    total_pairs: int,
    comparison: list[dict],
    best_row: dict | None,
) -> dict | None:
    if opus_done <= 0 or not best_row or not best_row.get("n_compared"):
        return None
    stage = "final" if opus_done >= total_pairs else "interim"
    bin_acc = best_row["bin_acc"] or 0.0
    within1 = best_row["within1_acc"] or 0.0
    rho = best_row["spearman_rho"]
    base = next((c for c in comparison if c["tag"] == "keyword_baseline"), None)
    delta_bin = (bin_acc - (base["bin_acc"] or 0.0)) if base and base.get("bin_acc") is not None else None

    if bin_acc >= 85.0 and (rho is None or rho >= 0.75):
        badge = "推荐本地 Zero-shot"
        tone = "buy"
        headline = f"{best_row['label']} 在二分类投递判断达到 {bin_acc:.1f}%，可直接作本地匹配主力（无需 SFT）"
    elif bin_acc >= 72.0 or within1 >= 85.0:
        badge = "本地粗排 + Opus 复核"
        tone = "hold"
        headline = f"{best_row['label']} 投/不投准确率 {bin_acc:.1f}%、±1 档 {within1:.1f}%，适合本地筛候选 + Opus 精判"
    else:
        badge = "建议加 Few-shot 或结构化"
        tone = "warn"
        headline = f"{best_row['label']} 投/不投准确率仅 {bin_acc:.1f}%，纯 Zero-shot 尚不足以替代强模型"

    bullets = [
        f"最优本地模型：{best_row['label']}（样本 {best_row['n_compared']} 对，4 档一致 {best_row['exact_acc']:.1f}%，±1 档 {within1:.1f}%，F1 {best_row['bin_f1']:.1f}%，平均 {best_row['avg_sec']:.2f}s/对）",
    ]
    if rho is not None:
        t10 = f"，Top-10 命中 {best_row['top10_hit']:.1f}/10" if best_row.get("top10_hit") is not None else ""
        bullets.append(f"排序一致性：Spearman ρ = {rho:.3f}{t10}")
    if delta_bin is not None and base:
        bullets.append(
            f"相对关键词基线（{base['bin_acc']:.1f}%）：投/不投准确率 {delta_bin:+.1f} 个百分点"
        )
    bkt = best_row.get("by_bucket") or {}
    if bkt:
        parts = [f"{k} {v:.1f}%" for k, v in bkt.items()]
        bullets.append("分层二分类准确率：" + " · ".join(parts))

    return {"stage": stage, "badge": badge, "tone": tone, "headline": headline, "bullets": bullets}


def evaluate_dir(bench_dir: Path, *, quota: dict | None = None, waiting_quota: bool = False) -> dict:
    pairs = load_jsonl(bench_dir / "dataset.jsonl")
    pairs_by_id = {p["pair_id"]: p for p in pairs}
    total_pairs = len(pairs)

    opus_rows = [r for r in load_jsonl(bench_dir / "opus.jsonl") if r.get("ok", True)]
    opus_by_id = _latest_by_pair(opus_rows)
    opus_done = len(opus_by_id)

    local_status = {}
    ls_path = bench_dir / "local_status.json"
    if ls_path.exists():
        try:
            local_status = json.loads(ls_path.read_text(encoding="utf-8"))
        except ValueError:
            pass

    preds_dir = bench_dir / "preds"
    ordered_tags = [
        "keyword_baseline",
        "qwen3_8b_fast",
        "qwen3_8b_think",
        "qwen3_14b_fast",
        "qwen3_14b_q3xl_fast",
        "qwen3_14b_think",
    ]
    if preds_dir.exists():
        for p in sorted(preds_dir.glob("*.jsonl")):
            if p.stem not in ordered_tags:
                ordered_tags.append(p.stem)

    preds_map: dict[str, dict[str, dict]] = {}
    comparison: list[dict] = []
    local_models: list[dict] = []
    notes: list[str] = []
    local_done_sum = 0
    local_total_sum = 0

    for tag in ordered_tags:
        st_info = local_status.get(tag) or {}
        pfile = preds_dir / f"{tag}.jsonl"
        raw_rows = load_jsonl(pfile)
        latest = _latest_by_pair(raw_rows)
        valid_rows = [r for r in latest.values() if r.get("ok")]
        preds_map[tag] = latest

        cnt = len(latest)
        valid_cnt = len(valid_rows)
        durs = [float(r["duration_s"]) for r in latest.values() if r.get("duration_s") is not None]
        avg_sec = round(sum(durs) / len(durs), 2) if durs else st_info.get("avg_sec")
        status = st_info.get("status") or ("done" if cnt >= total_pairs and total_pairs > 0 else ("running" if cnt > 0 else "pending"))
        if st_info.get("note"):
            notes.append(f"{MODEL_LABELS.get(tag, tag)}: {st_info['note']}")

        if status != "skipped_vram":
            local_total_sum += total_pairs
            local_done_sum += min(cnt, total_pairs)

        local_models.append({
            "tag": tag,
            "label": MODEL_LABELS.get(tag, tag),
            "status": status,
            "done": cnt,
            "total": total_pairs,
            "avg_sec": avg_sec,
            "note": st_info.get("note", ""),
        })

        if cnt == 0 and status == "pending":
            continue

        metrics = _pair_metrics(pairs_by_id, latest, opus_by_id) if opus_done > 0 else {}
        comparison.append({
            "tag": tag,
            "label": MODEL_LABELS.get(tag, tag),
            "status": status,
            "count": cnt,
            "valid_pct": round(100.0 * valid_cnt / cnt, 1) if cnt else 0.0,
            "avg_sec": avg_sec,
            "dist": _dist(valid_rows),
            "is_best": False,
            **metrics,
        })

    # Choose best local LLM (exclude keyword_baseline when LLMs have comparisons)
    llm_cands = [c for c in comparison if c["tag"] != "keyword_baseline" and (c.get("n_compared") or 0) > 0]
    pool_best = llm_cands or [c for c in comparison if (c.get("n_compared") or 0) > 0]
    best_row = None
    if pool_best:
        best_row = max(
            pool_best,
            key=lambda c: (c.get("bin_acc") or -1, c.get("spearman_rho") or -1, c.get("exact_acc") or -1),
        )
        best_row["is_best"] = True

    # Choose primary local model for per-profile local_dist (prefer best_row, else first done LLM)
    dist_tag = (best_row or {}).get("tag") or next(
        (c["tag"] for c in comparison if c["tag"] != "keyword_baseline" and c["count"] > 0),
        "keyword_baseline",
    )

    per_profile = []
    for prof_id, prof in PROFILE_MAP.items():
        prof_pairs = [p for p in pairs if p["profile_id"] == prof_id]
        prof_ids = {p["pair_id"] for p in prof_pairs}
        prof_opus = {pid: r for pid, r in opus_by_id.items() if pid in prof_ids}
        local_valid = [r for pid, r in (preds_map.get(dist_tag) or {}).items() if pid in prof_ids and r.get("ok")]

        pm = {}
        if best_row and prof_opus:
            pm = _pair_metrics(pairs_by_id, preds_map.get(best_row["tag"]) or {}, prof_opus)

        per_profile.append({
            "profile_id": prof_id,
            "label": prof.get("label", prof_id),
            "total": len(prof_pairs),
            "opus_done": len(prof_opus),
            "best_model_label": best_row["label"] if best_row else MODEL_LABELS.get(dist_tag, dist_tag),
            "exact_acc": pm.get("exact_acc"),
            "bin_acc": pm.get("bin_acc"),
            "spearman_rho": pm.get("spearman_rho"),
            "local_dist": _dist(local_valid),
        })

    best_meta = None
    diffs = []
    if best_row and opus_done > 0:
        bpreds = preds_map.get(best_row["tag"]) or {}
        best_meta = {
            "tag": best_row["tag"],
            "label": best_row["label"],
            "confusion": _confusion_matrix(bpreds, opus_by_id),
        }
        diffs = _collect_diffs(pairs_by_id, bpreds, opus_by_id, best_row["label"], limit=10)

    conclusion = _build_conclusion(opus_done, total_pairs, comparison, best_row)

    meta = {
        "kind": "benchmark",
        "dataset_summary": f"3 画像 × 30 岗位 = {total_pairs} 对",
        "waiting_quota": waiting_quota,
        "local_done": local_done_sum,
        "local_total": local_total_sum,
        "local_models": local_models,
        "opus_done": opus_done,
        "opus_total": total_pairs,
        "quota": quota or {},
        "conclusion": conclusion,
        "comparison": comparison,
        "best_model": best_meta,
        "per_profile": per_profile,
        "diffs": diffs,
        "notes": notes,
    }

    pid = os.getpid()
    eval_tmp = bench_dir / f"eval.{pid}.tmp"
    eval_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(eval_tmp, bench_dir / "eval.json")
    rep_tmp = bench_dir / f"report.{pid}.tmp"
    rep_tmp.write_text(_render_markdown(meta), encoding="utf-8")
    os.replace(rep_tmp, bench_dir / "report.md")
    return meta


def _render_markdown(meta: dict) -> str:
    lines = [
        "# 简历匹配 Zero-shot vs Opus 基准测试报告",
        "",
        f"- 数据集：{meta.get('dataset_summary')}",
        f"- 本地进度：{meta.get('local_done')}/{meta.get('local_total')}",
        f"- Opus 进度：{meta.get('opus_done')}/{meta.get('opus_total')}",
        "",
    ]
    conc = meta.get("conclusion")
    if conc:
        lines += [f"## 结论（{conc['badge']}）", "", f"**{conc['headline']}**", ""]
        lines += [f"- {b}" for b in conc.get("bullets") or []]
        lines.append("")

    lines += ["## 模型对比", ""]
    if meta.get("opus_done", 0) > 0:
        lines += [
            "| 模型 | 样本 | 有效率 | 4档一致 | ±1档内 | 投/不投准确 | F1 | 排序 ρ | Top-10 | 平均耗时 |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        for c in meta.get("comparison") or []:
            rho = f"{c['spearman_rho']:.3f}" if c.get("spearman_rho") is not None else "--"
            t10 = f"{c['top10_hit']:.1f}/10" if c.get("top10_hit") is not None else "--"
            sec = f"{c['avg_sec']:.2f}s" if c.get("avg_sec") is not None else "--"
            lines.append(
                f"| {c['label']} | {c.get('n_compared', 0)} | {c['valid_pct']:.1f}% | "
                f"{c.get('exact_acc') or 0:.1f}% | {c.get('within1_acc') or 0:.1f}% | "
                f"{c.get('bin_acc') or 0:.1f}% | {c.get('bin_f1') or 0:.1f}% | {rho} | {t10} | {sec} |"
            )
    else:
        lines += [
            "| 模型 | 样本 | 有效率 | strong | good | weak | no | 平均耗时 |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for c in meta.get("comparison") or []:
            d = c.get("dist") or {}
            sec = f"{c['avg_sec']:.2f}s" if c.get("avg_sec") is not None else "--"
            lines.append(
                f"| {c['label']} | {c['count']} | {c['valid_pct']:.1f}% | "
                f"{d.get('strong', 0)} | {d.get('good', 0)} | {d.get('weak', 0)} | {d.get('no', 0)} | {sec} |"
            )

    if meta.get("diffs"):
        lines += ["", "## 典型分歧案例", ""]
        for d in meta["diffs"]:
            lines.append(
                f"- **{d['pair_id']}** ({d['profile_label']}) {d['company']} · {d['title']}: "
                f"Opus={d['opus_verdict']} ({d['opus_reason']}) vs {d['local_model']}={d['local_verdict']} ({d['local_reason']})"
            )
    lines.append("")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    a = ap.parse_args(argv)
    meta = evaluate_dir(Path(a.dir))
    print(json.dumps({"opus_done": meta["opus_done"], "comparison": meta["comparison"], "conclusion": meta["conclusion"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

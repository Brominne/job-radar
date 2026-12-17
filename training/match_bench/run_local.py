"""Run keyword baseline and local Ollama Zero-shot models over the 90-pair benchmark set."""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from jobtracker.review import local
from jobtracker.review.run import LOCK_FILE, _take_lock
from .evaluate import evaluate_dir, load_jsonl
from .profiles import PROFILE_MAP
from .reporter import BenchReporter, fetch_quota
from .rubric import (
    PAIR_SCHEMA,
    build_compact_messages,
    build_single_messages,
    rubric_score,
    score_keyword_baseline,
)

OLLAMA_TIMEOUT = 240

MODEL_SPECS = [
    {"tag": "keyword_baseline", "label": "关键词基线", "kind": "baseline"},
    {
        "tag": "qwen3_8b_fast",
        "label": "qwen3:8b (快)",
        "kind": "ollama",
        "model": "qwen3:8b",
        "think": False,
        "compact": False,
        "num_ctx": 6144,
        "num_predict": 1400,
        "temperature": 0.0,
        "smoke_n": 0,
    },
    {
        "tag": "qwen3_8b_think",
        "label": "qwen3:8b (思考)",
        "kind": "ollama",
        "model": "qwen3:8b",
        "think": True,
        "compact": False,
        "num_ctx": 6144,
        "num_predict": 2400,
        "temperature": 0.6,
        "smoke_n": 1,
    },
    {
        "tag": "qwen3_14b_fast",
        "label": "qwen3:14b (快·KV优化)",
        "kind": "ollama",
        "model": "qwen3:14b",
        "think": False,
        "compact": False,
        "num_ctx": 4096,
        "num_predict": 1400,
        "temperature": 0.0,
        "smoke_n": 3,
    },
    {
        "tag": "qwen3_14b_q3xl_fast",
        "label": "qwen3:14b-Q3XL (快·精简)",
        "kind": "ollama",
        "model": "hf.co/unsloth/Qwen3-14B-GGUF:UD-Q3_K_XL",
        "think": False,
        "compact": True,
        "num_ctx": 3584,
        "num_predict": 1400,
        "temperature": 0.0,
        "smoke_n": 3,
    },
    {
        "tag": "qwen3_14b_think",
        "label": "qwen3:14b (思考·KV优化)",
        "kind": "ollama",
        "model": "qwen3:14b",
        "think": True,
        "compact": False,
        "num_ctx": 5120,
        "num_predict": 2400,
        "temperature": 0.6,
        "smoke_n": 1,
    },
]


def _save_status(bench_dir: Path, status_map: dict) -> None:
    p = bench_dir / "local_status.json"
    tmp = bench_dir / f"local_status.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(status_map, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _load_status(bench_dir: Path) -> dict:
    p = bench_dir / "local_status.json"
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {}


def _strip_think(raw: str) -> str:
    txt = (raw or "").strip()
    txt = re.sub(r"^<think>.*?</think>\s*", "", txt, flags=re.S)
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.S).strip()
    return txt


def _ollama_req(ollama_url: str, path: str, body: dict | None = None, timeout: int = 10) -> dict:
    url = ollama_url.rstrip("/") + path
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def _ensure_model(ollama_url: str, model: str) -> str | None:
    try:
        tags = _ollama_req(ollama_url, "/api/tags", timeout=10)
    except Exception as exc:  # noqa: BLE001
        if ollama_url.rstrip("/") == local.OLLAMA_URL.rstrip("/"):
            return local.ensure_ollama(model)
        return f"ollama at {ollama_url} unreachable: {exc}"
    names = {m.get("name") for m in tags.get("models") or []}
    if model in names or f"{model}:latest" in names:
        return None
    return f"model {model} not found at {ollama_url}"


def _unload_model(ollama_url: str, model: str) -> None:
    try:
        _ollama_req(ollama_url, "/api/generate", {"model": model, "keep_alive": 0}, timeout=60)
    except Exception:  # noqa: BLE001
        pass


def _ollama_chat(
    ollama_url: str,
    model: str,
    messages: list[dict],
    *,
    fmt,
    think: bool,
    num_ctx: int,
    num_predict: int,
    temperature: float,
) -> dict:
    body = {
        "model": model,
        "messages": messages,
        "format": fmt,
        "think": think,
        "stream": False,
        "keep_alive": "5m",
        "options": {
            "temperature": temperature,
            "num_ctx": num_ctx,
            "num_predict": num_predict,
        },
    }
    # count it in the engine counters (review-lab/engine-metrics) so the quota dashboard shows throughput
    local.ENGINE_METRICS.begin(model)
    t0 = time.time()
    try:
        res = _ollama_req(ollama_url, "/api/chat", body, timeout=OLLAMA_TIMEOUT)
    except Exception:
        local.ENGINE_METRICS.end(wall_s=time.time() - t0, error=True)
        raise
    local.ENGINE_METRICS.end(res, wall_s=time.time() - t0)
    return res


def _ollama_ps_stats(ollama_url: str, model: str) -> tuple[str, bool]:
    """Return (human summary string, is_100_pct_gpu)."""
    try:
        ps = _ollama_req(ollama_url, "/api/ps", timeout=5)
        for m in ps.get("models") or []:
            name = m.get("name") or ""
            if name == model or name.startswith(model.split(":")[0]):
                total_mb = round((m.get("size") or 0) / 2**20)
                vram_mb = round((m.get("size_vram") or 0) / 2**20)
                pct = round(100.0 * vram_mb / total_mb) if total_mb else 0
                return f"{name} VRAM {vram_mb}/{total_mb} MiB ({pct}% GPU)", (vram_mb >= total_mb and total_mb > 0)
    except Exception:  # noqa: BLE001
        pass
    return "", False


def _infer_one(
    ollama_url: str,
    spec: dict,
    profile: dict,
    pair: dict,
    *,
    use_json_fallback: bool = False,
    no_think_tag: bool = False,
) -> tuple[dict, bool]:
    """Return (record, saw_thinking)."""
    fmt = "json" if use_json_fallback else PAIR_SCHEMA
    if spec.get("compact"):
        msgs = build_compact_messages(
            profile, pair, strict_json_hint=use_json_fallback, no_think_tag=no_think_tag
        )
    else:
        msgs = build_single_messages(profile, pair, strict_json_hint=use_json_fallback)
        if no_think_tag:
            msgs[-1]["content"] += "\n/no_think"

    t0 = time.time()
    last_err = None
    saw_thinking = False
    for attempt in (1, 2):
        try:
            res = _ollama_chat(
                ollama_url,
                spec["model"],
                msgs,
                fmt=fmt,
                think=spec["think"],
                num_ctx=spec["num_ctx"],
                num_predict=spec["num_predict"],
                temperature=spec["temperature"],
            )
            msg = res.get("message") or {}
            raw_content = msg.get("content") or ""
            if (msg.get("thinking") or "").strip() or "<think>" in raw_content:
                saw_thinking = True
            content = _strip_think(raw_content)
            out = json.loads(content)
            if not out.get("pair_id"):
                out["pair_id"] = pair["pair_id"]
            errs = local.schema_errors(out, PAIR_SCHEMA)
            if errs:
                raise ValueError("; ".join(errs)[:240])
            if out["pair_id"] != pair["pair_id"]:
                raise ValueError(f"pair_id mismatch {out['pair_id']} != {pair['pair_id']}")
            dur = round(time.time() - t0, 2)
            return {
                "pair_id": pair["pair_id"],
                "profile_id": pair["profile_id"],
                "job_id": pair["job_id"],
                "model": spec["tag"],
                "ok": True,
                **{k: out[k] for k in ("requirements", "level_fit", "domain_fit", "dealbreakers", "verdict", "reason")},
                "score": rubric_score(out),
                "prompt_tokens": res.get("prompt_eval_count") or 0,
                "output_tokens": res.get("eval_count") or 0,
                "duration_s": dur,
            }, saw_thinking
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"[:240]
            if attempt == 1:
                time.sleep(0.5)
    return {
        "pair_id": pair["pair_id"],
        "profile_id": pair["profile_id"],
        "job_id": pair["job_id"],
        "model": spec["tag"],
        "ok": False,
        "error": last_err,
        "duration_s": round(time.time() - t0, 2),
    }, saw_thinking


def _run_baseline(bench_dir: Path, pairs: list[dict], status_map: dict) -> None:
    pfile = bench_dir / "preds" / "keyword_baseline.jsonl"
    pfile.parent.mkdir(parents=True, exist_ok=True)
    with pfile.open("w", encoding="utf-8", newline="\n") as f:
        for pair in pairs:
            rec = score_keyword_baseline(PROFILE_MAP[pair["profile_id"]], pair)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    status_map["keyword_baseline"] = {"status": "done", "avg_sec": 0.01, "note": ""}
    _save_status(bench_dir, status_map)


def _push_progress(reporter: BenchReporter, bench_dir: Path, *, status: str, phase: str, current: str = "") -> None:
    quota = fetch_quota()
    meta = evaluate_dir(bench_dir, quota=quota, waiting_quota=(status == "idle"))
    if meta["opus_done"] >= meta["opus_total"] and meta["opus_total"] > 0:
        status = "completed"
        phase = "全部完成"
        meta["waiting_quota"] = False
    reporter.push(
        status=status,
        phase=phase,
        current_item=current,
        progress_done=meta["opus_done"],
        progress_total=meta["opus_total"],
        meta=meta,
    )


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--models", default="", help="Comma-separated tags to run (default: all)")
    ap.add_argument("--ollama-url", default=local.OLLAMA_URL, help="Ollama HTTP base URL")
    a = ap.parse_args(argv)

    bench_dir = Path(a.dir)
    ollama_url = a.ollama_url.rstrip("/")
    pairs = load_jsonl(bench_dir / "dataset.jsonl")
    if not pairs:
        raise SystemExit(f"No dataset.jsonl found in {bench_dir}")
    (bench_dir / "preds").mkdir(parents=True, exist_ok=True)

    wanted = {x.strip() for x in a.models.split(",") if x.strip()} if a.models else None
    reporter = BenchReporter(bench_dir)
    status_map = _load_status(bench_dir)

    if wanted is None or "keyword_baseline" in wanted:
        _run_baseline(bench_dir, pairs, status_map)
        reporter.add_event(f"关键词基线完成：{len(pairs)}/{len(pairs)} 对")
        _push_progress(reporter, bench_dir, status="running", phase="关键词基线完成，准备本地 Zero-shot 模型")

    ollama_specs = [s for s in MODEL_SPECS if s["kind"] == "ollama" and (wanted is None or s["tag"] in wanted)]
    if not ollama_specs:
        return

    while not _take_lock():
        msg = "生产审核 sweep 正在占用 GPU 锁，等待 60 秒"
        print(msg, flush=True)
        reporter.add_event(msg)
        _push_progress(reporter, bench_dir, status="idle", phase=msg)
        time.sleep(60)

    loaded_models = set()
    try:
        local.release_jr()
        for spec in ollama_specs:
            tag = spec["tag"]
            model = spec["model"]
            err = _ensure_model(ollama_url, model)
            if err:
                note = f"模型不可用 ({err})"
                print(f"[{tag}] skipped: {note}", flush=True)
                status_map[tag] = {"status": "skipped_vram", "note": note}
                _save_status(bench_dir, status_map)
                reporter.add_event(f"{spec['label']} 跳过：{note}", level="error")
                continue

            pfile = bench_dir / "preds" / f"{tag}.jsonl"
            existing = {r["pair_id"]: r for r in load_jsonl(pfile) if r.get("pair_id")}
            if status_map.get(tag, {}).get("status") == "skipped_vram":
                print(f"[{tag}] already marked skipped_vram, skipping", flush=True)
                continue

            todo = [p for p in pairs if p["pair_id"] not in existing]
            if not todo:
                status_map[tag] = {
                    "status": "done",
                    "avg_sec": status_map.get(tag, {}).get("avg_sec"),
                    "note": status_map.get(tag, {}).get("note", ""),
                }
                _save_status(bench_dir, status_map)
                print(f"[{tag}] already complete ({len(existing)}/{len(pairs)})", flush=True)
                continue

            loaded_models.add(model)
            status_map[tag] = {"status": "running", "note": ""}
            _save_status(bench_dir, status_map)
            reporter.add_event(f"开始本地模型 {spec['label']}（剩余 {len(todo)} 对）")
            _push_progress(reporter, bench_dir, status="running", phase=f"本地推理 {spec['label']}", current=f"0/{len(pairs)}")

            use_json_fallback = False
            no_think_tag = False
            hw_note = ""

            # First-pair compatibility check for think models or community GGUFs
            if len(existing) == 0 and (spec["think"] or spec.get("compact")):
                p0 = todo[0]
                r0, saw_think = _infer_one(ollama_url, spec, PROFILE_MAP[p0["profile_id"]], p0)
                if not spec["think"] and saw_think:
                    no_think_tag = True
                    r1, _ = _infer_one(ollama_url, spec, PROFILE_MAP[p0["profile_id"]], p0, no_think_tag=True)
                    if r1.get("ok"):
                        r0 = r1
                        reporter.add_event(f"{spec['label']} 启用 /no_think 抑制多余思考")
                elif not r0.get("ok"):
                    print(f"[{tag}] PAIR_SCHEMA smoke failed ({r0.get('error')}), trying format=json fallback", flush=True)
                    r1, _ = _infer_one(
                        ollama_url, spec, PROFILE_MAP[p0["profile_id"]], p0,
                        use_json_fallback=True, no_think_tag=no_think_tag,
                    )
                    if r1.get("ok"):
                        use_json_fallback = True
                        r0 = r1
                        reporter.add_event(f"{spec['label']} 切换为 format=json + 本地 Schema 校验")
                with pfile.open("a", encoding="utf-8", newline="\n") as f:
                    f.write(json.dumps(r0, ensure_ascii=False) + "\n")
                existing[p0["pair_id"]] = r0
                todo = todo[1:]

            if spec["smoke_n"] == 3 and len(existing) < 3:
                smoke_need = 3 - len(existing)
                smoke_pairs = todo[:smoke_need]
                with pfile.open("a", encoding="utf-8", newline="\n") as f:
                    for sp in smoke_pairs:
                        res, _ = _infer_one(
                            ollama_url, spec, PROFILE_MAP[sp["profile_id"]], sp,
                            use_json_fallback=use_json_fallback, no_think_tag=no_think_tag,
                        )
                        f.write(json.dumps(res, ensure_ascii=False) + "\n")
                        existing[sp["pair_id"]] = res
                todo = todo[smoke_need:]
                smoke_rows = [existing[p["pair_id"]] for p in pairs[:3] if p["pair_id"] in existing]
                durs = [float(r.get("duration_s") or 0) for r in smoke_rows]
                hot_avg = sum(durs[1:]) / len(durs[1:]) if len(durs) > 1 else durs[0]
                all_avg = sum(durs) / len(durs)
                ok_smoke = sum(1 for r in smoke_rows if r.get("ok"))
                ps_str, is_100 = _ollama_ps_stats(ollama_url, model)
                print(
                    f"[{tag}] 3-pair smoke: all_avg={all_avg:.2f}s hot_avg={hot_avg:.2f}s ok={ok_smoke}/3 {ps_str}",
                    flush=True,
                )
                if ok_smoke == 0 or ((not is_100) and hot_avg > 30.0):
                    note = f"3条冒烟均耗时 {all_avg:.1f}s (热态 {hot_avg:.1f}s, {ps_str or 'VRAM溢出'})，跳过全量"
                    status_map[tag] = {"status": "skipped_vram", "avg_sec": round(all_avg, 2), "note": note}
                    _save_status(bench_dir, status_map)
                    reporter.add_event(f"{spec['label']} {note}", level="error")
                    _unload_model(ollama_url, model)
                    _push_progress(reporter, bench_dir, status="running", phase=f"{spec['label']} 显存不足已跳过")
                    continue
                hw_note = f"{ps_str} · 热态冒烟 {hot_avg:.1f}s/条" if ps_str else f"热态冒烟 {hot_avg:.1f}s/条"
                reporter.add_event(f"{spec['label']} 冒烟通过 ({hw_note})")

            with pfile.open("a", encoding="utf-8", newline="\n") as f:
                for idx, pair in enumerate(todo, start=1):
                    res, _ = _infer_one(
                        ollama_url, spec, PROFILE_MAP[pair["profile_id"]], pair,
                        use_json_fallback=use_json_fallback, no_think_tag=no_think_tag,
                    )
                    f.write(json.dumps(res, ensure_ascii=False) + "\n")
                    f.flush()
                    existing[pair["pair_id"]] = res
                    if not hw_note and idx == 1:
                        ps_str, _ = _ollama_ps_stats(ollama_url, model)
                        if ps_str:
                            hw_note = ps_str
                    if idx % 5 == 0 or idx == len(todo):
                        done_cnt = len(existing)
                        print(f"[{tag}] {done_cnt}/{len(pairs)} last={pair['pair_id']} ok={res['ok']} {res['duration_s']}s", flush=True)
                        _push_progress(
                            reporter,
                            bench_dir,
                            status="running",
                            phase=f"本地推理 {spec['label']}",
                            current=f"{pair['pair_id']} ({done_cnt}/{len(pairs)})",
                        )

            all_durs = [float(r["duration_s"]) for r in existing.values() if r.get("duration_s") is not None]
            avg_s = round(sum(all_durs) / len(all_durs), 2) if all_durs else None
            ok_rows = [r for r in existing.values() if r.get("ok")]
            ok_cnt = len(ok_rows)
            avg_pt = round(sum(r.get("prompt_tokens") or 0 for r in ok_rows) / max(1, ok_cnt))
            final_note = f"{hw_note} · avg输入 {avg_pt} tok" if hw_note else f"avg输入 {avg_pt} tok"
            status_map[tag] = {"status": "done", "avg_sec": avg_s, "note": final_note}
            _save_status(bench_dir, status_map)
            reporter.add_event(f"{spec['label']} 完成：{ok_cnt}/{len(pairs)} 有效，均耗时 {avg_s}s，{final_note}")
            _unload_model(ollama_url, model)

        _push_progress(reporter, bench_dir, status="running", phase="本地 Zero-shot 全部完成，继续同步 Opus 基准")
    finally:
        for m in loaded_models:
            _unload_model(ollama_url, m)
        LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

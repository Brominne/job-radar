"""Quota-aware incremental Opus benchmark labeler + live evaluator + Task Monitor watcher."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from jobtracker.review import local
from jobtracker.review.engines import call_claude
from .evaluate import evaluate_dir, load_jsonl
from .profiles import PROFILE_MAP
from .reporter import BenchReporter, fetch_quota
from .rubric import BATCH_SCHEMA, PAIR_SCHEMA, build_batch_prompt, rubric_score

MODEL = "claude-opus-5-5"


def _validate_batch(structured: dict | None, expected_ids: list[str]) -> tuple[dict[str, dict], list[str]]:
    if not isinstance(structured, dict) or not isinstance(structured.get("results"), list):
        return {}, ["no results array"]
    by_id: dict[str, dict] = {}
    problems: list[str] = []
    for item in structured["results"]:
        if not isinstance(item, dict):
            problems.append("non-dict result item")
            continue
        pid = item.get("pair_id")
        if pid not in expected_ids:
            problems.append(f"unexpected pair_id {pid}")
            continue
        if pid in by_id:
            problems.append(f"duplicate pair_id {pid}")
            continue
        errs = local.schema_errors(item, PAIR_SCHEMA)
        if errs:
            problems.append(f"{pid}: {errs[0]}")
            continue
        by_id[pid] = item
    missing = [pid for pid in expected_ids if pid not in by_id]
    if missing:
        problems.append(f"missing pair_ids {missing}")
    return by_id, problems


def _quota_blocked(quota: dict, max_5h: float, max_7d: float) -> tuple[bool, str]:
    if not quota:
        return False, ""
    fh = quota.get("five_hour_pct")
    sd = quota.get("seven_day_pct")
    fh_blocked = fh is not None and float(fh) >= max_5h and not quota.get("five_hour_reset_passed")
    sd_blocked = sd is not None and float(sd) >= max_7d and not quota.get("seven_day_reset_passed")
    if not (fh_blocked or sd_blocked):
        return False, ""
    parts = []
    if fh is not None:
        parts.append(f"5h {float(fh):.0f}%")
    if sd is not None:
        parts.append(f"7d {float(sd):.0f}%")
    resets = quota.get("resets_at") or ""
    reset_hint = ""
    if resets:
        try:
            dt = datetime.fromisoformat(resets.replace("Z", "+00:00")).astimezone()
            reset_hint = f"，预计 {dt.strftime('%H:%M')} 重置"
        except ValueError:
            pass
    return True, f"等待 Claude 额度恢复 ({' / '.join(parts)}{reset_hint})"


def _push_dash(reporter: BenchReporter, bench_dir: Path, *, status: str, phase: str, current: str = "", quota: dict | None = None, waiting: bool = False, reqs=(0, 0, 0), err: str = "") -> dict:
    meta = evaluate_dir(bench_dir, quota=quota or {}, waiting_quota=waiting)
    reporter.push(
        status=status,
        phase=phase,
        current_item=current,
        progress_done=meta["opus_done"],
        progress_total=meta["opus_total"],
        requests_total=reqs[0],
        requests_ok=reqs[1],
        requests_error=reqs[2],
        error_message=err,
        meta=meta,
    )
    return meta


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--batch", type=int, default=5)
    ap.add_argument("--effort", default="high")
    ap.add_argument("--max-5h", type=float, default=65.0)
    ap.add_argument("--max-7d", type=float, default=85.0)
    ap.add_argument("--watch", action="store_true", help="Keep waiting and polling until all 90 pairs complete")
    ap.add_argument("--poll-sec", type=int, default=300)
    ap.add_argument("--max-batches", type=int, default=0, help="Stop after N batches (for smoke tests)")
    a = ap.parse_args(argv)

    bench_dir = Path(a.dir)
    pairs = load_jsonl(bench_dir / "dataset.jsonl")
    if not pairs:
        raise SystemExit(f"No dataset.jsonl in {bench_dir}")

    reporter = BenchReporter(bench_dir)
    opus_path = bench_dir / "opus.jsonl"
    calls_path = bench_dir / "opus_calls.jsonl"

    existing_calls = load_jsonl(calls_path)
    req_tot = len(existing_calls)
    req_ok = sum(1 for c in existing_calls if c.get("complete"))
    req_err = req_tot - req_ok

    batches_run = 0
    cooldown_until = 0.0
    last_wait_log = 0.0
    fail_streak = 0

    while True:
        done_ids = {r["pair_id"] for r in load_jsonl(opus_path) if r.get("ok", True)}
        remaining = [p for p in pairs if p["pair_id"] not in done_ids]
        quota = fetch_quota()

        if not remaining:
            (bench_dir / "DONE").write_text(f"completed {len(done_ids)}/{len(pairs)}\n", encoding="utf-8")
            reporter.add_event(f"Opus 全部 {len(done_ids)}/{len(pairs)} 对标注完成，最终结论已生成")
            _push_dash(
                reporter,
                bench_dir,
                status="completed",
                phase="全部完成",
                quota=quota,
                waiting=False,
                reqs=(req_tot, req_ok, req_err),
            )
            print("All Opus benchmark pairs complete.", flush=True)
            return 0

        now = time.time()
        blocked, wait_phase = _quota_blocked(quota, a.max_5h, a.max_7d)
        if now < cooldown_until:
            blocked = True
            until_str = datetime.fromtimestamp(cooldown_until).strftime("%H:%M")
            wait_phase = f"Claude 返回限额保护，等待至 {until_str} 后继续 ({len(done_ids)}/{len(pairs)})"

        if blocked:
            if now - last_wait_log >= 1800:
                reporter.add_event(wait_phase)
                last_wait_log = now
            print(f"[{datetime.now().strftime('%H:%M:%S')}] {wait_phase}", flush=True)
            _push_dash(
                reporter,
                bench_dir,
                status="idle",
                phase=wait_phase,
                current=f"已完成 {len(done_ids)}/{len(pairs)} 对",
                quota=quota,
                waiting=True,
                reqs=(req_tot, req_ok, req_err),
            )
            if not a.watch:
                return 3
            targets = []
            if cooldown_until > now:
                targets.append(cooldown_until)
            if quota.get("resets_at"):
                try:
                    rts = datetime.fromisoformat(quota["resets_at"].replace("Z", "+00:00")).timestamp() + 90.0
                    if rts > now:
                        targets.append(rts)
                except ValueError:
                    pass
            sleep_sec = max(30, min(a.poll_sec, int(min(targets) - now))) if targets else max(30, a.poll_sec)
            time.sleep(sleep_sec)
            continue

        # Take one profile-homogeneous batch
        first_prof = remaining[0]["profile_id"]
        batch_pairs = [p for p in remaining if p["profile_id"] == first_prof][:a.batch]
        batch_ids = [p["pair_id"] for p in batch_pairs]
        prof = PROFILE_MAP[first_prof]

        print(f"[{datetime.now().strftime('%H:%M:%S')}] Running Opus batch {batch_ids} ({len(done_ids)}/{len(pairs)} done)", flush=True)
        _push_dash(
            reporter,
            bench_dir,
            status="running",
            phase=f"Opus 标注中 ({prof.get('label', first_prof)})",
            current=f"{batch_ids[0]}..{batch_ids[-1]} ({len(done_ids)}/{len(pairs)})",
            quota=quota,
            waiting=False,
            reqs=(req_tot, req_ok, req_err),
        )

        pending_pairs = batch_pairs[:]
        batch_got_any = False
        batch_over_quota = False
        last_err_text = ""
        for attempt in (1, 2):
            prompt = build_batch_prompt(prof, pending_pairs)
            r = call_claude(MODEL, prompt, effort=a.effort, schema=BATCH_SCHEMA)
            req_tot += 1
            by_id, problems = _validate_batch(r.structured if r.ok else None, [p["pair_id"] for p in pending_pairs])
            complete = r.ok and not problems
            if complete:
                req_ok += 1
            else:
                req_err += 1
                last_err_text = (r.error or str(problems))[:240]

            call_rec = {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "profile_id": first_prof,
                "pair_ids": [p["pair_id"] for p in pending_pairs],
                "attempt": attempt,
                "ok": r.ok,
                "complete": complete,
                "problems": problems,
                "error": r.error,
                "duration_s": round(r.duration_s, 1),
                "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens,
                "cost_usd": r.cost_usd,
                "five_hour": r.five_hour,
                "seven_day": r.seven_day,
                "resets_at": r.resets_at,
            }
            with calls_path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(call_rec, ensure_ascii=False) + "\n")

            if by_id:
                batch_got_any = True
                fail_streak = 0
                with opus_path.open("a", encoding="utf-8", newline="\n") as f:
                    for p in pending_pairs:
                        if p["pair_id"] in by_id:
                            item = by_id[p["pair_id"]]
                            rec = {
                                "pair_id": p["pair_id"],
                                "profile_id": p["profile_id"],
                                "job_id": p["job_id"],
                                "model": MODEL,
                                "ok": True,
                                **{k: item[k] for k in ("requirements", "level_fit", "domain_fit", "dealbreakers", "verdict", "reason")},
                                "score": rubric_score(item),
                                "duration_s": round(r.duration_s / max(1, len(by_id)), 2),
                            }
                            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

            # Check live rate-limit headers from claude CLI output
            five_pct = r.five_hour * 100.0 if r.five_hour is not None else None
            seven_pct = r.seven_day * 100.0 if r.seven_day is not None else None
            live_quota = dict(quota)
            if five_pct is not None:
                live_quota["five_hour_pct"] = round(five_pct, 1)
                live_quota["five_hour_reset_passed"] = False
            if seven_pct is not None:
                live_quota["seven_day_pct"] = round(seven_pct, 1)
                live_quota["seven_day_reset_passed"] = False
            if r.resets_at:
                live_quota["resets_at"] = datetime.fromtimestamp(r.resets_at).astimezone().isoformat()

            done_now = len({x["pair_id"] for x in load_jsonl(opus_path) if x.get("ok", True)})
            if by_id:
                reporter.add_event(
                    f"Opus 批次完成 +{len(by_id)} 对 ({done_now}/{len(pairs)}) · {round(r.duration_s)}s"
                    + (f" · 5h {five_pct:.0f}%" if five_pct is not None else "")
                )
            else:
                reporter.add_event(f"Opus 批次失败 attempt={attempt}: {r.error or problems}", level="error")

            _push_dash(
                reporter,
                bench_dir,
                status="running",
                phase=f"Opus 已标注 {done_now}/{len(pairs)} 对",
                current=f"最近批次 {batch_ids[0]}..{batch_ids[-1]}",
                quota=live_quota,
                waiting=False,
                reqs=(req_tot, req_ok, req_err),
                err="" if r.ok else (r.error or str(problems)[:200]),
            )

            over_quota = (
                r.exhausted
                or (five_pct is not None and five_pct >= a.max_5h)
                or (seven_pct is not None and seven_pct >= a.max_7d)
            )
            if over_quota:
                batch_over_quota = True
                cooldown_until = float(r.resets_at + 60) if r.resets_at and r.resets_at > time.time() else (time.time() + 900)
                break

            if complete:
                break
            pending_pairs = [p for p in pending_pairs if p["pair_id"] not in by_id]
            if not pending_pairs:
                break

        if not batch_got_any and not batch_over_quota:
            fail_streak += 1
            if fail_streak >= 5:
                msg = f"Opus 连续失败 {fail_streak} 次已停止: {last_err_text}"
                print(msg, file=sys.stderr, flush=True)
                reporter.add_event(msg, level="error")
                _push_dash(
                    reporter,
                    bench_dir,
                    status="failed",
                    phase=f"Opus 连续失败 {fail_streak} 次已停止",
                    quota=quota,
                    waiting=False,
                    reqs=(req_tot, req_ok, req_err),
                    err=last_err_text,
                )
                return 1
            backoff = min(900, 60 * fail_streak)
            msg = f"Opus 异常退避 {backoff}s (连续失败 {fail_streak}/5): {last_err_text}"
            print(msg, flush=True)
            reporter.add_event(msg, level="error")
            _push_dash(
                reporter,
                bench_dir,
                status="idle",
                phase=f"Opus 异常退避 {backoff}s ({fail_streak}/5)",
                quota=quota,
                waiting=False,
                reqs=(req_tot, req_ok, req_err),
                err=last_err_text,
            )
            time.sleep(backoff)
            continue

        batches_run += 1
        if a.max_batches and batches_run >= a.max_batches:
            print(f"Reached --max-batches {a.max_batches}", flush=True)
            return 0
        time.sleep(8)


if __name__ == "__main__":
    sys.exit(main())

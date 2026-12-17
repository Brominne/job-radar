"""Production review run: every open posting whose current content is not verified yet.

    python -m jobtracker.review run [--plan path] [--remote lhsg] [--max-hours 4.5]   # until the queue is empty
    python -m jobtracker.review status

--remote: the database is the primary on that SSH host (export-queue / import-results);
without it, the local database.

Engines are tried in plan order (Antigravity first, Claude after). An engine that
reports exhausted quota cools down (agy: 60 min, then tried first again; Claude:
until its five-hour window resets). Claude is never used past claude_stop_at of
its five-hour window (default 0.90, i.e. 10 % kept) or claude_week_stop_at of the
seven-day one. An engine that cannot run at all (model withdrawn,
logged out, or 3 output-less failures in a row) cools down the same way without
charging the postings. A failed batch is retried at half size; a posting that fails 3
times is given up (review_status 'invalid'). Progress goes to review-lab/progress.md
(+ .json) after every batch. Create review-lab/STOP to stop after the current batch.
With --remote, reading, writing and progress run on background threads (store.AsyncStore, plan
"async_io", default on): the next batch is already buffered when the engine finishes, results go
back to the primary while the engine works on the next batch.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime

from . import core
from .engines import ENGINES, LAB
from .prompt import build_prompt
from .store import MAX_ATTEMPTS, AsyncStore, LocalStore, RemoteStore

# The engine itself cannot run (model withdrawn from the CLI, login gone, ...): not the postings' fault.
UNAVAILABLE_PAT = re.compile(r"ollama unavailable|invalid model selection|not recognized as a known model|unknown model|"
                             r"model .{0,40}not (?:found|available|supported)|not logged in|please log ?in|"
                             r"authenticat|unauthori[sz]ed", re.I)
ENGINE_FAIL_STREAK = 3      # this many output-less failures in a row = the engine is broken right now

PROGRESS_MD = LAB / "progress.md"
PROGRESS_JSON = LAB / "progress.json"
STOP_FILE = LAB / "STOP"
LOCK_FILE = LAB / "run.lock"


def _ts(epoch):
    return datetime.fromtimestamp(epoch).strftime("%m-%d %H:%M") if epoch else "-"


class Runner:
    def __init__(self, plan, store):
        self.plan, self.store = plan, store
        self.chain = plan["chain"]
        self.max_size = {c["key"]: c["batch"] for c in self.chain}
        self.size = dict(self.max_size)
        self.stop_at = plan.get("claude_stop_at", 0.90)
        self.week_stop_at = plan.get("claude_week_stop_at", 0.95)
        self.agy_cooldown = plan.get("agy_cooldown_min", 60) * 60
        self.local_cooldown = plan.get("local_cooldown_min", 5) * 60      # local model server could not start
        self.cool, self.attempts, self.pending = {}, {}, []
        self.fail_streak = {}
        self.stats = {c["key"]: {"calls": 0, "ok": 0, "jobs": 0, "in": 0, "out": 0, "cost": 0.0, "sec": 0.0,
                                 "failed": 0, "gave_up": 0}
                      for c in self.chain}
        self.recent = []                      # last batches: {t, engine, n, ok, sec} (progress page throughput)
        self.local_engine = any(ENGINES[c["key"]][0] == "local" for c in self.chain)
        self.claude = {"five_hour": None, "seven_day": None, "resets_at": None}
        self.last_error, self.state, self.started = None, "starting", time.time()
        self.run_id = int(time.time())
        self.counts = {"verified": 0, "invalid": 0, "open": 0}
        self.deadline = None          # scheduled sweeps stop before the next one is due

    # ---------- queue ----------
    def next_items(self, n):
        if len(self.pending) < n:
            have = {i["job_id"] for i in self.pending}
            fresh = [i for i in self.store.queue(400, self.plan.get("rereview_unless_engine")) if i["job_id"] not in have
                     and self.attempts.get(i["job_id"], 0) < MAX_ATTEMPTS]
            self.pending += fresh
        batch, self.pending = self.pending[:n], self.pending[n:]
        return batch

    # ---------- progress ----------
    def write_progress(self, current=None):
        try:
            self.counts = self.store.counts()
        except Exception as e:  # noqa: BLE001
            self.last_error = f"counts: {e}"[:300]
        c = self.counts
        done = sum(s["jobs"] for s in self.stats.values())
        el = time.time() - self.started
        remaining = max(c["open"] - c["verified"] - c["invalid"], 0)
        eta = remaining / (done / el) if done and el > 0 else None
        data = {"run": self.run_id, "state": self.state, "current": current,
                "updated": datetime.now().isoformat(timespec="seconds"), **c, "remaining": remaining,
                "done_this_run": done, "elapsed_min": round(el / 60, 1), "eta_min": round(eta / 60) if eta else None,
                "claude": self.claude, "cooldowns": {k: _ts(v) for k, v in self.cool.items() if v > time.time()},
                "batch_sizes": self.size, "engines": self.stats, "last_error": self.last_error,
                "recent": self.recent}
        win = self.recent[-10:]
        if win and sum(b["sec"] for b in win) > 0:          # throughput over the last batches
            data["recent_rate"] = {"postings": sum(b["ok"] for b in win), "sec": round(sum(b["sec"] for b in win), 1),
                                   "sec_per_posting": round(sum(b["sec"] for b in win) / max(1, sum(b["ok"] for b in win)), 2)}
        perf = [b for b in win if b.get("perf")]
        if perf:
            # system throughput = tokens per wall-clock second across the parallel requests;
            # decode / prefill speed = per request, from Ollama's own timings
            wall = sum(b["sec"] for b in perf)
            ev, pr = sum(b["perf"]["eval_tokens"] for b in perf), sum(b["perf"]["prompt_tokens"] for b in perf)
            ev_ns, pr_ns = sum(b["perf"]["eval_ns"] for b in perf), sum(b["perf"]["prompt_ns"] for b in perf)
            data["throughput"] = {
                "batches": len(perf), "requests": sum(b["perf"]["requests"] for b in perf),
                "out_tok_s": round(ev / wall, 1) if wall else None,
                "in_tok_s": round(pr / wall, 1) if wall else None,
                "decode_tok_s": round(ev / (ev_ns / 1e9), 1) if ev_ns else None,
                "prefill_tok_s": round(pr / (pr_ns / 1e9), 1) if pr_ns else None,
            }
        if self.local_engine:
            if time.time() - getattr(self, "_snap_t", 0) > 20:        # GPU / Ollama state, at most every 20 s
                try:
                    from .local import runtime_snapshot
                    self._snap = runtime_snapshot()
                except Exception as e:  # noqa: BLE001
                    self._snap = {"error": f"{type(e).__name__}: {e}"[:200]}
                self._snap_t = time.time()
            data["local"] = self._snap
        if hasattr(self.store, "io_stats"):                              # async reading / writing
            data["io"] = self.store.io_stats()
        PROGRESS_JSON.write_text(json.dumps(data, indent=1), encoding="utf-8")
        pct = 100 * c["verified"] / c["open"] if c["open"] else 100.0
        lines = ["# AI review progress", "",
                 f"- **State**: {self.state}" + (f" — {current}" if current else ""),
                 f"- **Updated**: {data['updated']} (running {data['elapsed_min']} min)",
                 f"- **Verified**: {c['verified']} / {c['open']} open postings ({pct:.1f} %), "
                 f"given up {c['invalid']}, remaining {remaining}"
                 + (f", ETA ~{data['eta_min']} min" if data["eta_min"] else ""),
                 f"- **Claude 5h window**: {self.claude['five_hour']} (stops at {self.stop_at}), resets "
                 f"{_ts(self.claude['resets_at'])}; 7-day {self.claude['seven_day']} (stops at {self.week_stop_at})",
                 f"- **Cooling down**: {data['cooldowns'] or 'none'}", "",
                 "| engine | batch (max) | calls ok/total | jobs | failed | s/posting | input tok | output tok | Claude list $ | sec |",
                 "|---|---|---|---|---|---|---|---|---|---|"]
        for k, s in self.stats.items():
            spp = round(s["sec"] / s["jobs"], 2) if s["jobs"] else "-"
            lines.append(f"| {k} | {self.size[k]} ({self.max_size[k]}) | {s['ok']}/{s['calls']} | {s['jobs']} | "
                         f"{s['failed']} | {spp} | {s['in']} | {s['out']} | {round(s['cost'], 3) if s['cost'] else '-'} | "
                         f"{round(s['sec'])} |")
        gpu = (data.get("local") or {}).get("gpu")
        if gpu:
            lines += ["", f"GPU: {gpu['vram_used_mb']} / {gpu['vram_total_mb']} MB VRAM, {gpu['util_pct']} % busy; "
                      f"Ollama: {', '.join(m['name'] + ' ' + str(m['vram_mb']) + ' MB' for m in data['local'].get('ollama') or []) or 'no model loaded'}"]
        if self.last_error:
            lines += ["", f"Last error: `{self.last_error[:300]}`"]
        md = "\n".join(lines) + "\n"
        PROGRESS_MD.write_text(md, encoding="utf-8")
        try:                                   # publish on the dashboard (…/review-progress)
            self.store.push_progress(md, data)
        except Exception as e:  # noqa: BLE001 — progress publishing must never stop the run
            self.last_error = f"progress publish: {type(e).__name__}: {e}"[:300]

    # ---------- engine choice ----------
    def claude_ok(self):
        c = self.claude
        return not ((c["five_hour"] is not None and c["five_hour"] >= self.stop_at)
                    or (c["seven_day"] is not None and c["seven_day"] >= self.week_stop_at))

    def pick(self):
        now = time.time()
        for c in self.chain:
            k = c["key"]
            if self.cool.get(k, 0) > now:
                continue
            if ENGINES[k][0] == "claude" and not self.claude_ok():
                until = (self.claude["resets_at"] or now + 1800) + 60
                for cc in self.chain:
                    if ENGINES[cc["key"]][0] == "claude":
                        self.cool[cc["key"]] = until
                continue
            return k
        return None

    # ---------- one batch ----------
    def do_batch(self, key, items):
        engine, model, caller = ENGINES[key]
        bkey = f"run{self.run_id}:{key}:{int(time.time())}"
        payloads = [i["payload"] for i in items]
        r = caller(payloads) if engine == "local" else caller(build_prompt(payloads))
        st = self.stats[key]
        st["calls"] += 1
        st["in"] += r.input_tokens + r.cache_read_tokens + r.cache_write_tokens
        st["out"] += r.output_tokens + r.thinking_tokens
        st["cost"] += r.cost_usd or 0
        st["sec"] += r.duration_s
        if engine == "claude":
            for f in ("five_hour", "seven_day", "resets_at"):
                if getattr(r, f) is not None:
                    self.claude[f] = getattr(r, f)
        call = {"batch_size": len(items), "ok": int(r.ok), "error": (r.error or None) and r.error[:500],
                "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
                "thinking_tokens": r.thinking_tokens, "cache_read_tokens": r.cache_read_tokens,
                "cache_write_tokens": r.cache_write_tokens, "cost_usd": r.cost_usd, "five_hour": r.five_hour,
                "seven_day": r.seven_day, "duration_s": round(r.duration_s, 2)}
        msg = {"engine": engine, "model": model, "batch_key": bkey, "run_id": self.run_id, "call": call,
               "reviews": [], "give_up": []}
        if r.exhausted:
            self.last_error = f"{key}: quota/limit — {r.error}"[:400]
            self.cool[key] = (time.time() + self.agy_cooldown) if engine == "agy" else \
                ((self.claude["resets_at"] or time.time() + 1800) + 60)
            self.pending = items + self.pending          # not their fault: retry later, no attempt counted
            self.store.apply(msg)
            return
        if not r.ok and (UNAVAILABLE_PAT.search(r.error or "")
                         or self.fail_streak.get(key, 0) + 1 >= ENGINE_FAIL_STREAK):
            # engine-wide failure: cool the engine down, put the postings back without an attempt
            self.last_error = f"{key}: engine unavailable, cooling down — {r.error}"[:400]
            self.fail_streak[key] = 0
            self.cool[key] = time.time() + (self.local_cooldown if engine == "local" else self.agy_cooldown)
            self.size[key] = self.max_size[key]
            self.pending = items + self.pending
            self.store.apply(msg)
            return
        self.fail_streak[key] = 0 if r.ok else self.fail_streak.get(key, 0) + 1
        by_id, problems = core.check_batch(r.structured if r.ok else None, [i["job_id"] for i in items])
        if r.ok:
            st["ok"] += 1
        if not r.ok or problems:
            self.last_error = f"{key} b{len(items)}: {r.error or ''} {problems}"[:400]
        retry = []
        for i in items:
            rv = by_id.get(i["job_id"])
            if rv is not None:
                msg["reviews"].append({"job_id": i["job_id"], "content_hash": i["content_hash"], "review": rv})
                continue
            self.attempts[i["job_id"]] = self.attempts.get(i["job_id"], 0) + 1
            if self.attempts[i["job_id"]] >= MAX_ATTEMPTS:
                msg["give_up"].append({"job_id": i["job_id"], "content_hash": i["content_hash"]})
            else:
                retry.append(i)
        res = self.store.apply(msg)
        st["jobs"] += res.get("applied", 0)
        st["failed"] += len(items) - len(msg["reviews"])
        st["gave_up"] += len(msg["give_up"])
        batch = {"t": int(time.time()), "engine": key, "n": len(items), "ok": len(msg["reviews"]),
                 "sec": round(r.duration_s, 1)}
        if getattr(r, "perf", None):                      # Ollama token counts / durations (local engine)
            batch["perf"] = r.perf
        self.recent = (self.recent + [batch])[-20:]
        self.pending = retry + self.pending
        if not r.ok or problems:
            self.size[key] = max(1, self.size[key] // 2)
        else:
            self.size[key] = min(self.max_size[key], self.size[key] * 2)

    # ---------- main loop ----------
    def run(self):
        self.state = "running"
        while True:
            if STOP_FILE.exists():
                self.state = "stopped (STOP file)"
                break
            if self.deadline and time.time() >= self.deadline:
                self.state = "paused (time budget; the next scheduled sweep continues)"
                break
            key = self.pick()
            if key is None:
                wake = min([v for v in self.cool.values() if v > time.time()] or [time.time() + 600])
                self.state = "waiting"
                self.write_progress(f"all engines cooling down; next try {_ts(wake)}")
                if self.deadline and wake >= self.deadline:
                    self.state = "paused (engines cooling past this sweep's budget; the next sweep continues)"
                    break
                time.sleep(max(30, min(600, wake - time.time())))
                continue
            try:
                items = self.next_items(self.size[key])
            except Exception as e:  # noqa: BLE001 — store unreachable: wait and retry
                self.last_error = f"queue: {type(e).__name__}: {e}"[:400]
                self.state = "waiting"
                self.write_progress("cannot reach the database; retrying in 5 min")
                time.sleep(300)
                continue
            if not items:
                self.state = "done"
                break
            self.state = "running"
            self.write_progress(f"{key} reviewing {len(items)} postings")
            try:
                self.do_batch(key, items)
            except Exception as e:  # noqa: BLE001 — keep going; the items go back to the queue
                self.last_error = f"{key}: {type(e).__name__}: {e}"[:400]
                self.pending = items + self.pending
                self.cool[key] = time.time() + 300
            self.write_progress()
        self.write_progress("finished" if self.state == "done" else self.state)


def main(argv):
    plan_path = argv[argv.index("--plan") + 1] if "--plan" in argv else LAB / "plan.json"
    plan = json.loads(open(plan_path, encoding="utf-8").read())
    store = RemoteStore(argv[argv.index("--remote") + 1]) if "--remote" in argv else LocalStore()
    if "--remote" in argv and plan.get("async_io", True):
        # prefetch, write-back and progress on background threads: the engine never waits for SSH
        store = AsyncStore(store, rereview_unless=plan.get("rereview_unless_engine"))
    LAB.mkdir(parents=True, exist_ok=True)
    max_hours = float(argv[argv.index("--max-hours") + 1]) if "--max-hours" in argv else None
    if not _take_lock():
        print(f"another run holds {LOCK_FILE}")
        return False
    try:
        r = Runner(plan, store)
        r.deadline = time.time() + max_hours * 3600 if max_hours else None
        r.run()
    finally:
        if isinstance(store, AsyncStore):
            store.close()                    # every result written before the lock is released
        LOCK_FILE.unlink(missing_ok=True)
    return True


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":            # os.kill(pid, 0) would terminate the process on Windows
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259                       # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _take_lock() -> bool:
    """run.lock holds the pid; a lock left by a run that died (sleep, crash, reboot) is taken over."""
    for _ in range(2):
        try:
            fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                pid = int(LOCK_FILE.read_text().strip() or 0)
            except (OSError, ValueError):
                pid = 0
            if pid and _pid_alive(pid):
                return False
            LOCK_FILE.unlink(missing_ok=True)
    return False


def status_text():
    out = []
    if PROGRESS_MD.exists():
        out.append(PROGRESS_MD.read_text(encoding="utf-8"))
    else:
        out.append("no run yet")
    return "\n".join(out)

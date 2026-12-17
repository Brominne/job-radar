"""Where reviews come from and go to.

LocalStore  — the database on this machine (development, benchmarks).
RemoteStore — the primary on the cloud, reached over SSH from the desktop that runs
              the models: `python3 -m jobtracker.review export-queue` hands out work,
              `python3 -m jobtracker.review import-results` (stdin JSON) writes results.
              Every connection goes desktop -> cloud; the cloud never reaches home.

A queue item is {"job_id", "content_hash", "payload"}; results are applied only if
the job's content_hash is still the one that was reviewed (stale reviews are dropped).
"""
from __future__ import annotations

import json
import re
import os
import subprocess

from .. import db
from . import core

MAX_ATTEMPTS = 3


def export_queue(conn, limit=200, rereview_unless=None):
    """Postings awaiting review. rereview_unless="local:" also hands out, after every unreviewed posting,
    open postings whose current verified review came from an engine not starting with that prefix (they keep
    their old review until the new one is stored)."""
    items = []
    for j in core.queue(conn):
        if j["review_status"] == "invalid" and j["reviewed_hash"] == j["content_hash"]:
            continue                       # gave up on this content version already
        items.append({"job_id": j["id"], "content_hash": j["content_hash"], "payload": core.payload(conn, j)})
        if len(items) >= limit:
            return items
    if rereview_unless:
        for j in conn.execute(
                "SELECT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
                "WHERE j.status = 'open' AND j.fetched_at IS NOT NULL AND j.review_status = 'verified' "
                "AND j.reviewed_hash = j.content_hash AND COALESCE(j.review_engine, '') NOT LIKE ? "
                "ORDER BY j.id LIMIT ?", (rereview_unless + "%", limit - len(items))):
            items.append({"job_id": j["id"], "content_hash": j["content_hash"], "payload": core.payload(conn, j)})
    return items


def import_results(conn, msg: dict) -> dict:
    """msg = {engine, model, batch_key, run_id?, call: {...}, reviews: [{job_id, content_hash, review}],
              give_up: [{job_id, content_hash}]}"""
    engine, model, bkey = msg["engine"], msg["model"], msg.get("batch_key")
    out = {"applied": 0, "stale": 0, "missing": 0, "invalid": 0}
    c = msg.get("call")
    if c:
        conn.execute(
            "INSERT INTO review_calls(run_id, batch_key, engine, model, batch_size, ok, error, input_tokens, "
            "output_tokens, thinking_tokens, cache_read_tokens, cache_write_tokens, cost_usd, five_hour_util, "
            "seven_day_util, duration_s, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (msg.get("run_id"), bkey, engine, model, c.get("batch_size"), c.get("ok"), c.get("error"),
             c.get("input_tokens"), c.get("output_tokens"), c.get("thinking_tokens"), c.get("cache_read_tokens"),
             c.get("cache_write_tokens"), c.get("cost_usd"), c.get("five_hour"), c.get("seven_day"),
             c.get("duration_s"), db.now_iso()))
    for item in msg.get("reviews", []):
        rows = core.queue(conn, job_ids=[item["job_id"]], include_reviewed=True)
        if not rows:
            out["missing"] += 1
            continue
        job = rows[0]
        if job["content_hash"] != item["content_hash"]:
            out["stale"] += 1                # the posting changed while it was being reviewed
            continue
        core.store(conn, msg.get("run_id"), bkey, engine, model, job, item["review"],
                   core.assess(job, item["review"]), apply=True)
        out["applied"] += 1
    for item in msg.get("give_up", []):
        rows = core.queue(conn, job_ids=[item["job_id"]], include_reviewed=True)
        if rows and rows[0]["content_hash"] == item["content_hash"]:
            conn.execute("UPDATE jobs SET review_status='invalid', reviewed_hash=content_hash, reviewed_at=?, "
                         "review_engine=? WHERE id=? AND COALESCE(review_status,'') != 'verified'",
                         (db.now_iso(), f"{engine}:{model}", item["job_id"]))
            out["invalid"] += 1
    conn.commit()
    return out


def put_progress(msg: dict):
    """Store the runner's latest progress next to the database, for the dashboard to serve."""
    from .. import config
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "review-progress.json").write_text(json.dumps(msg.get("data") or {}, ensure_ascii=False,
                                                                       indent=1), encoding="utf-8")
    (config.DATA_DIR / "review-progress.md").write_text(msg.get("md") or "", encoding="utf-8")
    return {"ok": True}


def counts(conn):
    c = conn.execute("SELECT SUM(review_status='verified' AND reviewed_hash=content_hash), "
                     "SUM(review_status='invalid' AND reviewed_hash=content_hash), COUNT(*) FROM jobs "
                     "WHERE fetched_at IS NOT NULL AND status='open'").fetchone()
    return {"verified": c[0] or 0, "invalid": c[1] or 0, "open": c[2] or 0}


class LocalStore:
    def __init__(self):
        self.conn = db.connect()
        db.init(self.conn)

    def queue(self, limit=200, rereview_unless=None):
        return export_queue(self.conn, limit, rereview_unless)

    def apply(self, msg):
        return import_results(self.conn, msg)

    def counts(self):
        return counts(self.conn)

    def push_progress(self, md, data):
        return put_progress({"md": md, "data": data})


def ssh_exe() -> str:
    """The ssh client to use. On Windows a pythonw started from the Startup folder / PowerShell finds
    Windows' own OpenSSH (System32) first, which takes 15-60 s per connection to the primary here,
    while Git's / MSYS2's ssh takes < 1 s, so prefer those. JT_SSH overrides."""
    if os.environ.get("JT_SSH"):
        return os.environ["JT_SSH"]
    if os.name == "nt":
        for p in (r"C:\Program Files\Git\usr\bin\ssh.exe", r"C:\msys64\usr\bin\ssh.exe"):
            if os.path.exists(p):
                return p
    return "ssh"


class RemoteStore:
    def __init__(self, host="lhsg", workdir="~/job-tracker"):
        self.host, self.workdir = host, workdir
        self.ssh = ssh_exe()

    def _ssh(self, args, stdin=None, timeout=300):
        cmd = [self.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", self.host,
               f"cd {self.workdir} && python3 -m jobtracker.review {args}"]
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}   # CREATE_NO_WINDOW (scheduled runs)
        p = subprocess.run(cmd, input=(stdin or "").encode("utf-8"), capture_output=True, timeout=timeout, **kw)
        if p.returncode != 0:
            raise RuntimeError(f"ssh {args}: rc={p.returncode} {p.stderr.decode('utf-8', 'replace')[-400:]}")
        return json.loads(p.stdout.decode("utf-8"))

    def queue(self, limit=200, rereview_unless=None):
        extra = f" {rereview_unless}" if rereview_unless and re.fullmatch(r"[a-z0-9:_.-]+", rereview_unless) else ""
        return self._ssh(f"export-queue {int(limit)}{extra}")

    def apply(self, msg):
        return self._ssh("import-results", json.dumps(msg, ensure_ascii=False))

    def counts(self):
        return self._ssh("counts")

    def push_progress(self, md, data):
        return self._ssh("put-progress", json.dumps({"md": md, "data": data}, ensure_ascii=False), timeout=60)


class AsyncStore:
    """Wraps a (remote) store so reading and writing overlap with inference.

    - queue(): served from a local buffer that a background thread refills before it runs dry
      (the GPU never waits for export-queue unless the buffer is truly empty);
    - apply(): returns at once; a writer thread sends results to the primary in order, retrying with
      backoff (a slow or failing SSH call never stalls the GPU);
    - counts() / push_progress(): cached / latest-wins, refreshed by a background thread.
    Postings handed out in this run are never handed out again (a refill fetched before a write landed
    would otherwise return them). Call close() at the end: it waits for every write and the last progress.
    """

    def __init__(self, store, low_water=48, fetch_n=400, rereview_unless=None, progress_every=15.0):
        import threading
        from collections import deque
        self.store, self.low_water, self.fetch_n = store, low_water, fetch_n
        self.rereview_unless = rereview_unless
        self.progress_every = progress_every
        self.buf = deque()
        self.seen = set()                       # job ids handed out (or buffered) during this run
        self.writes = deque()
        self.lock = threading.Lock()
        self.wake_fetch, self.wake_write = threading.Event(), threading.Event()
        self.fetch_done = threading.Event()
        self.exhausted = False                  # the last fetch found nothing new
        self.next_auto = 0.0                    # no automatic refetch before this (after a fetch found nothing)
        self.wanted = False                     # queue() is waiting for a refill
        self.stop = False
        self._counts = None
        self._progress = None
        self.io = {"fetches": 0, "fetch_s": 0.0, "writes": 0, "write_s": 0.0, "write_errors": 0, "stale": 0,
                   "applied": 0, "last_error": None}
        self.threads = [threading.Thread(target=f, daemon=True) for f in (self._fetcher, self._writer, self._publisher)]
        for t in self.threads:
            t.start()
        self.wake_fetch.set()

    # ---------- background threads ----------
    def _fetcher(self):
        import time
        while not self.stop:
            self.wake_fetch.wait(5)
            self.wake_fetch.clear()
            if self.stop:
                return
            with self.lock:
                need = len(self.buf) < self.low_water and (self.wanted or time.time() >= self.next_auto)
            if not need:
                continue
            try:
                t0 = time.time()
                items = self.store.queue(self.fetch_n, self.rereview_unless)
                self.io["fetches"] += 1
                self.io["fetch_s"] += time.time() - t0
                with self.lock:
                    new = [i for i in items if i["job_id"] not in self.seen]
                    for i in new:
                        self.seen.add(i["job_id"])
                        self.buf.append(i)
                    self.exhausted = not new
                    self.next_auto = time.time() + 30 if not new else 0.0
            except Exception as e:  # noqa: BLE001
                self.io["last_error"] = f"fetch: {type(e).__name__}: {e}"[:300]
                time.sleep(10)
                self.wake_fetch.set()
            finally:
                self.fetch_done.set()

    def _writer(self):
        import time
        while True:
            self.wake_write.wait(2)
            self.wake_write.clear()
            while True:
                with self.lock:
                    msg = self.writes[0] if self.writes else None
                if msg is None:
                    break
                delay = 5
                while True:
                    try:
                        t0 = time.time()
                        res = self.store.apply(msg) or {}
                        self.io["writes"] += 1
                        self.io["write_s"] += time.time() - t0
                        self.io["applied"] += res.get("applied", 0)
                        self.io["stale"] += res.get("stale", 0)
                        break
                    except Exception as e:  # noqa: BLE001 - keep the message, retry with backoff
                        self.io["write_errors"] += 1
                        self.io["last_error"] = f"write: {type(e).__name__}: {e}"[:300]
                        time.sleep(delay)
                        delay = min(delay * 2, 120)
                with self.lock:
                    self.writes.popleft()
            if self.stop:
                with self.lock:
                    if not self.writes:
                        return

    def _publisher(self):
        import time
        last = 0.0
        while not self.stop:
            time.sleep(1)
            if time.time() - last < self.progress_every:
                continue
            last = time.time()
            self._publish()

    def _publish(self):
        try:
            self._counts = self.store.counts()
        except Exception as e:  # noqa: BLE001
            self.io["last_error"] = f"counts: {type(e).__name__}: {e}"[:300]
        p = self._progress
        if p is not None:
            try:
                self.store.push_progress(*p)
            except Exception as e:  # noqa: BLE001
                self.io["last_error"] = f"progress: {type(e).__name__}: {e}"[:300]

    # ---------- store interface ----------
    def queue(self, limit=200, rereview_unless=None):
        """Up to `limit` postings from the buffer; waits for a refill only when the buffer is empty."""
        if rereview_unless is not None:
            self.rereview_unless = rereview_unless
        while True:
            with self.lock:
                if self.buf:
                    out = [self.buf.popleft() for _ in range(min(limit, self.low_water, len(self.buf)))]
                    if len(self.buf) < self.low_water:
                        self.wake_fetch.set()
                    return out
                if self.exhausted and self.fetch_done.is_set():
                    # nothing new last time; one more fetch after pending writes landed, then give up
                    pending_writes = bool(self.writes)
                    if not pending_writes:
                        return []
            self.fetch_done.clear()
            self.wanted = True
            self.wake_fetch.set()
            self.fetch_done.wait(120)
            self.wanted = False
            with self.lock:
                if not self.buf and self.exhausted and not self.writes:
                    return []

    def apply(self, msg):
        with self.lock:
            self.writes.append(msg)
        self.wake_write.set()
        return {"applied": len(msg.get("reviews") or []), "queued": True}

    def counts(self):
        if self._counts is None:
            self._counts = self.store.counts()
        return self._counts

    def push_progress(self, md, data):
        data = dict(data, io=self.io_stats())
        self._progress = (md, data)
        return {"queued": True}

    def io_stats(self):
        with self.lock:
            buf, writes = len(self.buf), len(self.writes)
        io = dict(self.io)
        io.update(buffered=buf, writes_pending=writes,
                  fetch_avg_s=round(io["fetch_s"] / io["fetches"], 2) if io["fetches"] else None,
                  write_avg_s=round(io["write_s"] / io["writes"], 2) if io["writes"] else None)
        io.pop("fetch_s"); io.pop("write_s")
        return io

    def close(self, timeout=600):
        """Wait for every queued write, publish the last progress, stop the threads."""
        import time
        t0 = time.time()
        self.wake_write.set()
        while time.time() - t0 < timeout:
            with self.lock:
                if not self.writes:
                    break
            time.sleep(0.5)
        self.stop = True
        self.wake_write.set()
        self.wake_fetch.set()
        if self._progress is not None:
            self._progress = (self._progress[0], dict(self._progress[1], io=self.io_stats()))
        self._publish()

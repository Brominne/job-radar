"""Scheduled AI review sweep on the desktop: every 5 hours.

Each sweep reviews whatever the primary has not verified yet (new or changed postings, see
jobtracker.review) with the engines in ~/review-lab/plan.json - since 2026-12-01 only the local
fine-tuned model (jobtracker.review.local, server in WSL started on demand); agy is no longer used.
It stops after 4.5 h so sweeps never overlap, then stops the model server and releases WSL memory.

    pythonw review-sweep.py          # loop forever (started at logon from the Startup folder)
    python  review-sweep.py --once   # one sweep now

No console window (pythonw); log in ~/review-lab/sweep.log; progress on the dashboard's
"AI 审核" tab. The loop uses wall-clock time, so a sweep missed while the PC slept runs on
wake. Install: deploy/desktop/install-review-sweep.ps1 (Startup-folder shortcut, no admin).
"""
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LAB = Path.home() / "review-lab"
LOG = LAB / "sweep.log"
LOOP_LOCK = LAB / "sweep-loop.pid"
EVERY = 5 * 3600
BUSY_RETRY = 15 * 60
sys.path.insert(0, str(REPO))


def log(msg):
    LAB.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > 2_000_000:
        LOG.replace(LOG.with_suffix(".log.1"))
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


def sweep() -> bool:
    """One sweep. False if another run (manual or earlier sweep) is still going."""
    from jobtracker.review import run
    log("sweep start")
    try:
        took = run.main(["--remote", "lhsg", "--max-hours", "4.5"])
    except Exception:  # noqa: BLE001 — log and try again next time
        log("sweep failed:\n" + traceback.format_exc())
        return True
    log("sweep end" if took else "another run is active; retry later")
    if took:
        try:                                # free the GPU and WSL memory until the next sweep
            from jobtracker.review import local
            local.release_jr()
        except Exception:  # noqa: BLE001
            log("release failed: " + traceback.format_exc())
    return bool(took)


def loop():
    from jobtracker.review.run import _pid_alive
    import os
    try:                                   # one loop per user session
        old = int(LOOP_LOCK.read_text().strip())
        if old != os.getpid() and _pid_alive(old):
            return
    except (OSError, ValueError):
        pass
    LOOP_LOCK.write_text(str(os.getpid()))
    log("loop start")
    nxt = time.time()
    while True:
        if time.time() >= nxt:
            started = time.time()
            nxt = started + EVERY if sweep() else time.time() + BUSY_RETRY
        time.sleep(60)


if __name__ == "__main__":
    if sys.stdout is None:                 # pythonw: no console
        sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
    sweep() if "--once" in sys.argv else loop()

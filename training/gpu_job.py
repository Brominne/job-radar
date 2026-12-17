"""Run a WSL command that needs the whole GPU, without colliding with the scheduled review sweep.

    python -m training.gpu_job "bash ~/sft/gpu-queue-v3.sh"

Takes the review runner's lock first (waits while a sweep is running; a sweep that starts later sees the lock,
logs "another run is active" and retries 15 minutes later), unloads the Ollama model, runs the command, releases.
"""
from __future__ import annotations

import subprocess
import sys
import time

from jobtracker.review import local
from jobtracker.review.run import LOCK_FILE, _take_lock


def main(argv=None):
    cmd = (argv or sys.argv[1:])[0]
    while not _take_lock():
        print("review run active; waiting 60 s", flush=True)
        time.sleep(60)
    try:
        local.release_jr()                    # stop the jr server, unload Ollama models, drop caches
        print(f"lock taken; running: {cmd}", flush=True)
        rc = subprocess.run(["wsl", "-e", "bash", "-lc", cmd]).returncode
        print(f"exit {rc}", flush=True)
        return rc
    finally:
        LOCK_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())

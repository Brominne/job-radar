"""Desktop loop for resume matching (jobtracker/match/runner.py), started at logon by
"JobRadar resume match.vbs" in the Startup folder. Log: ~/review-lab/resume-match/runner.log (rotated at 2 MB).
Restart it (kill the python.exe whose command line ends in resume-match.py, run the .vbs) after changing
jobtracker/match/ code; one loop per user session (pid in ~/review-lab/resume-match/runner.pid)."""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
LOG = Path.home() / "review-lab" / "resume-match" / "runner.log"
LOG.parent.mkdir(parents=True, exist_ok=True)
if LOG.exists() and LOG.stat().st_size > 2_000_000:
    LOG.replace(LOG.with_suffix(".log.1"))
sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)

from jobtracker.match import runner  # noqa: E402

runner.main(["loop", "--poll", "600"])

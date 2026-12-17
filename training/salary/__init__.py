"""Offline salary work: level map, unified salary samples, diagnostics (docs/salary-diagnostics.md).

Nothing here runs on the servers. Inputs are read-only copies of jobs.db and levels.db;
outputs go to a scratch directory (default ~/review-lab/salary/out).

    python -m training.salary.build_samples --jobs <jobs copy> --levels <levels copy> --out <dir>
    python -m training.salary.diagnose --db <dir>/salary.db --out <dir> --report docs/salary-diagnostics.md

build_samples and diagnose need numpy (WSL: ~/sft/.venv/bin/python).
"""

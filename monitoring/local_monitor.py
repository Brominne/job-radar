"""Local inference monitor (WSL user service): sample the GPU every 15 s, busy or idle
(5 samples, 3 s apart: average + peak) and push the local section to the dashboard.

    python3 -m quota_dash.local_monitor [--interval 15] [--once]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request

from .collector import DEFAULT_CONFIG_PATH, load_config
from .local_infer import collect_local


def ingest_url(cfg: dict) -> str:
    base = os.environ.get("QUOTA_INGEST_URL") or cfg.get("ingest_url") or ""
    return base[: -len("/ingest")] + "/ingest/local" if base.endswith("/ingest") else base.rstrip("/") + "/local"


def push(url: str, token: str, local: dict) -> None:
    body = json.dumps({"collected_at_ts": local.get("collected_at_ts") or time.time(), "local": local},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {token}", "User-Agent": "local-monitor/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        r.read()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=15.0)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    token = os.environ.get("QUOTA_INGEST_TOKEN") or cfg.get("ingest_token")
    url = ingest_url(cfg)
    if not token or not url:
        print("missing ingest_url / ingest_token", file=sys.stderr)
        return 2
    samples = max(1, int(a.interval // 3))
    while True:
        t0 = time.time()
        try:
            local = collect_local(samples=samples, interval=a.interval / samples)
            push(url, token, local)
            g = local.get("gpu") or {}
            print(f"pushed gpu={g.get('util_avg_pct')}% vram={g.get('vram_used_mb')}MB", flush=True)
            wait = a.interval - (time.time() - t0)
        except Exception as e:  # noqa: BLE001 - keep monitoring
            print(f"error: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            wait = a.interval
        if a.once:
            return 0
        time.sleep(max(1.0, wait))


if __name__ == "__main__":
    raise SystemExit(main())

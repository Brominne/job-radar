"""Task Monitor reporter and Claude quota API helper for match-bench."""
from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPORT_URL = os.environ.get("JT_TASK_REPORT_URL", "https://lighthouse-sg.<tailnet>.ts.net/tasks/api/report")
QUOTA_URL = os.environ.get("JT_QUOTA_URL", "https://lighthouse-sg.<tailnet>.ts.net/quota/api/current")
GIT_CA = Path(r"C:\Program Files\Git\mingw64\etc\ssl\certs\ca-bundle.crt")

PROJECT_META = {
    "key": "job-tracker",
    "name": "Job Radar · 职位与薪资",
    "description": "新加坡与美国科技岗位抓取、AI 审核及 Levels.fyi 薪资基准数据采集",
    "accent": "#2563eb",
    "sort_order": 10,
}

TASK_META = {
    "id": "job-tracker:match-zeroshot-bench",
    "name": "简历匹配 Zero-shot vs Opus 基准测试",
    "description": "3 份 SG 技术画像 × 30 岗位（90 对）分层基准：对比本地 Ollama Zero-shot 模型、关键词粗排与 Claude Opus 的匹配准确率与排序相关性",
    "schedule_kind": "one_off",
    "schedule_expr": "基准评测（自动配额续跑）",
}

RUN_ID = "match-bench-v1"


def _ssl_context() -> ssl.SSLContext | None:
    ca = os.environ.get("SSL_CERT_FILE")
    if ca and Path(ca).is_file():
        return ssl.create_default_context(cafile=ca)
    if GIT_CA.is_file():
        return ssl.create_default_context(cafile=str(GIT_CA))
    return None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def fetch_quota(timeout: int = 10) -> dict:
    """Read Claude 5h/7d bucket percentages from quota-dashboard; returns {} on failure."""
    try:
        req = urllib.request.Request(QUOTA_URL, method="GET")
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            data = json.load(resp)
        cl = (data.get("providers") or {}).get("claude") or {}
        if cl.get("status") != "ok":
            return {}
        buckets = cl.get("buckets") or {}
        fh = buckets.get("five_hour") or {}
        sd = buckets.get("seven_day") or {}
        return {
            "five_hour_pct": fh.get("used_pct"),
            "five_hour_reset_passed": bool(fh.get("reset_passed")),
            "seven_day_pct": sd.get("used_pct"),
            "seven_day_reset_passed": bool(sd.get("reset_passed")),
            "resets_at": fh.get("resets_at"),
            "seven_day_resets_at": sd.get("resets_at"),
            "checked_at": utc_now_iso(),
        }
    except Exception:  # noqa: BLE001
        return {}


class BenchReporter:
    """Persists started_at and rolling events across run_local.py and label_opus.py."""

    def __init__(self, bench_dir: Path):
        self.bench_dir = Path(bench_dir)
        self.state_path = self.bench_dir / "dash_state.json"
        self.state = self._load()

    def _load(self) -> dict:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text(encoding="utf-8"))
            except ValueError:
                pass
        return {
            "started_at": utc_now_iso(),
            "finished_at": None,
            "events": [],
        }

    def _save(self) -> None:
        self.bench_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_name(f"dash_state.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.state_path)

    def add_event(self, msg: str, level: str = "info") -> None:
        fresh = self._load()
        if fresh.get("started_at"):
            self.state["started_at"] = fresh["started_at"]
        if fresh.get("finished_at"):
            self.state["finished_at"] = fresh["finished_at"]
        evs = fresh.get("events") or self.state.get("events") or []
        evs.append({"ts": utc_now_iso(), "ts_label": local_hms(), "level": level, "msg": msg[:300]})
        if len(evs) > 40:
            evs = evs[-40:]
        self.state["events"] = evs
        self._save()

    def push(
        self,
        *,
        status: str,
        phase: str,
        current_item: str = "",
        progress_done: int = 0,
        progress_total: int = 90,
        requests_total: int = 0,
        requests_ok: int = 0,
        requests_error: int = 0,
        error_message: str = "",
        meta: dict | None = None,
    ) -> bool:
        fresh = self._load()
        if fresh.get("events"):
            self.state["events"] = fresh["events"][-40:]
        if status == "completed" and not self.state.get("finished_at"):
            self.state["finished_at"] = utc_now_iso()
            self._save()
        elif status in ("running", "idle") and self.state.get("finished_at"):
            self.state["finished_at"] = None
            self._save()

        payload = {
            "project": PROJECT_META,
            "task": TASK_META,
            "run": {
                "id": RUN_ID,
                "status": status,
                "started_at": self.state["started_at"],
                "finished_at": self.state.get("finished_at"),
                "phase": phase,
                "current_item": current_item,
                "progress_done": progress_done,
                "progress_total": progress_total,
                "progress_unit": "对",
                "requests_total": requests_total,
                "requests_ok": requests_ok,
                "requests_effective": requests_ok,
                "requests_error": requests_error,
                "items_fetched": progress_done,
                "recent_events": self.state.get("events", [])[-40:],
                "error_message": error_message,
                "meta": meta or {},
            },
        }
        try:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                REPORT_URL,
                data=data,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15, context=_ssl_context()) as resp:
                return 200 <= resp.status < 300
        except Exception as exc:  # noqa: BLE001
            print(f"[reporter] warn: failed to push to Task Monitor: {exc}", flush=True)
            return False

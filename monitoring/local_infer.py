"""Local inference telemetry (collected on the WSL box next to the GPU).

GPU (sampled a few times so a 2-minute collector does not report one random instant), Ollama (up, version,
loaded and installed models), the Job Radar inference server, and the Job Radar AI review run that uses
them (read from the desktop's review-lab/progress.json). Every part is best effort: a missing piece is
reported as null, never raised.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import urllib.request

OLLAMA_URL = os.environ.get("QUOTA_OLLAMA_URL", "http://127.0.0.1:11434")
# Extra Ollama servers (e.g. a tuned instance on :11435 for review runs); probed every sample, closed ports fail fast
OLLAMA_EXTRA_URLS = [u for u in os.environ.get(
    "QUOTA_OLLAMA_EXTRA_URLS", ",".join(f"http://127.0.0.1:{p}" for p in range(11435, 11440))).split(",") if u]
JR_URL = os.environ.get("QUOTA_JR_URL", "http://127.0.0.1:8765")
REVIEW_PROGRESS = os.environ.get("QUOTA_REVIEW_PROGRESS", "/mnt/c/Users/Administrator/review-lab/progress.json")
ENGINE_METRICS_DIR = os.environ.get("QUOTA_ENGINE_METRICS_DIR", "/mnt/c/Users/Administrator/review-lab/engine-metrics")
ENGINE_LAST = os.path.expanduser(os.environ.get("QUOTA_ENGINE_LAST", "~/.cache/quota-dashboard/engine-last.json"))
GPU_FIELDS = ("name,memory.used,memory.total,utilization.gpu,power.draw,power.limit,temperature.gpu,"
              "utilization.memory,clocks.sm,clocks.max.sm")
# WSL puts nvidia-smi in /usr/lib/wsl/lib, which is on a login shell's PATH but not a systemd service's
NVIDIA_SMI = shutil.which("nvidia-smi") or next(
    (p for p in ("/usr/lib/wsl/lib/nvidia-smi", "/usr/bin/nvidia-smi") if os.path.exists(p)), "nvidia-smi")


def _get(url: str, timeout: float = 3.0):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def sample_gpu(samples: int = 5, interval: float = 1.0) -> dict | None:
    rows = []
    for i in range(samples):
        try:
            out = subprocess.run([NVIDIA_SMI, f"--query-gpu={GPU_FIELDS}", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=10).stdout.strip().splitlines()
            if out:
                rows.append([c.strip() for c in out[0].split(",")])
        except (OSError, subprocess.SubprocessError):
            return None
        if i < samples - 1:
            time.sleep(interval)
    if not rows:
        return None
    col = lambda k: [v for v in (_num(r[k]) for r in rows) if v is not None]  # noqa: E731
    util, used, power = col(3), col(1), col(4)
    memu, clk = col(7), col(8)
    plimit, clk_max = _num(rows[-1][5]), _num(rows[-1][9])
    return {
        "name": rows[-1][0],
        "vram_used_mb": int(used[-1]) if used else None,
        "vram_max_mb": int(max(used)) if used else None,
        "vram_total_mb": int(_num(rows[-1][2]) or 0) or None,
        "util_avg_pct": round(sum(util) / len(util), 1) if util else None,
        "util_max_pct": max(util) if util else None,
        "power_avg_w": round(sum(power) / len(power), 1) if power else None,
        "power_limit_w": _num(rows[-1][5]),
        "temp_c": _num(rows[-1][6]),
        # memory-controller busy time: LLM decoding is bandwidth-bound, so this tracks real work better
        "mem_util_avg_pct": round(sum(memu) / len(memu), 1) if memu else None,
        "mem_util_max_pct": max(memu) if memu else None,
        "power_pct": round(100 * sum(power) / len(power) / plimit, 1) if power and plimit else None,
        "sm_clock_mhz": round(sum(clk) / len(clk)) if clk else None,
        "sm_clock_max_mhz": int(clk_max) if clk_max else None,
        "samples": len(rows),
    }


def _ollama_loaded(url: str, timeout: float = 3.0) -> list:
    out = []
    for m in _get(url + "/api/ps", timeout=timeout).get("models") or []:
        out.append({"name": m.get("name"), "vram_mb": round((m.get("size_vram") or 0) / 2**20),
                    "size_mb": round((m.get("size") or 0) / 2**20),
                    "context": m.get("context_length"), "expires_at": m.get("expires_at")})
    return out


def _port(url: str) -> int | None:
    try:
        return int(url.rsplit(":", 1)[1].split("/")[0])
    except (IndexError, ValueError):
        return None


def ollama_state() -> dict:
    """The main Ollama server, plus models loaded by any extra Ollama server (tagged with its port)."""
    extra = []
    for url in OLLAMA_EXTRA_URLS:
        try:
            for m in _ollama_loaded(url, timeout=1.0):
                m["port"] = _port(url)
                extra.append(m)
        except Exception:  # noqa: BLE001 - not running
            pass
    try:
        ver = _get(OLLAMA_URL + "/api/version").get("version")
    except Exception:  # noqa: BLE001
        return {"up": bool(extra), "version": None, "loaded": extra, "installed": []} if extra else {"up": False}
    st = {"up": True, "version": ver, "loaded": [], "installed": []}
    try:
        st["loaded"] = _ollama_loaded(OLLAMA_URL)
    except Exception:  # noqa: BLE001
        pass
    st["loaded"] += extra
    try:
        for m in _get(OLLAMA_URL + "/api/tags").get("models") or []:
            d = m.get("details") or {}
            st["installed"].append({"name": m.get("name"), "size_mb": round((m.get("size") or 0) / 2**20),
                                    "params": d.get("parameter_size"), "quant": d.get("quantization_level")})
    except Exception:  # noqa: BLE001
        pass
    return st


def jr_server_state() -> dict:
    try:
        h = _get(JR_URL + "/health", timeout=2)
        return {"up": True, "model": h.get("model")}
    except Exception:  # noqa: BLE001
        return {"up": False}


def review_run(path: str = REVIEW_PROGRESS) -> dict | None:
    """The Job Radar review runner's latest progress (written after every batch)."""
    try:
        d = json.load(open(path, encoding="utf-8"))
        age = time.time() - os.path.getmtime(path)
    except (OSError, ValueError):
        return None
    keep = ("run", "state", "current", "updated", "open", "verified", "invalid", "remaining", "done_this_run",
            "elapsed_min", "eta_min", "recent_rate", "throughput", "last_error")
    out = {k: d.get(k) for k in keep}
    out["age_s"] = round(age)
    out["engines"] = d.get("engines") or {}
    return out


def collect_local(samples: int = 5, interval: float = 1.0) -> dict:
    return {"collected_at_ts": round(time.time(), 3), "gpu": sample_gpu(samples, interval), "ollama": ollama_state(),
            "engine": engine_state(),
            "jr_server": jr_server_state(), "review": review_run()}


def is_active(state: dict) -> bool:
    """A model is in use: Ollama holds one in VRAM, the Job Radar inference server runs, or a review is running."""
    o, jr, rv = state.get("ollama") or {}, state.get("jr_server") or {}, state.get("review") or {}
    review_running = rv.get("state") in ("running", "waiting", "starting") and (rv.get("age_s") or 1e9) < 300
    eng = state.get("engine") or {}
    engine_busy = bool(eng.get("inflight")) or (eng.get("last_request_age_s") or 1e9) < 120
    return bool(o.get("loaded")) or bool(jr.get("up")) or review_running or engine_busy


def quick_state() -> dict:
    """Cheap activity check without GPU sampling."""
    return {"ollama": ollama_state(), "jr_server": jr_server_state(), "review": review_run(),
            "engine": engine_state(update_rates=False)}


def _read_engine_files(directory: str | None = None) -> list:
    directory = directory or ENGINE_METRICS_DIR
    out = []
    try:
        names = os.listdir(directory)
    except OSError:
        return out
    now = time.time()
    for n in names:
        if not (n.endswith(".json") and n[:-5].isdigit()):     # only the engine's <pid>.json files
            continue
        p = os.path.join(directory, n)
        try:
            d = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        age = now - (d.get("updated") or 0)
        if age > 86400:                       # a process that ended a day ago: tidy up
            try:
                os.remove(p)
            except OSError:
                pass
            continue
        d["age_s"] = age
        out.append(d)
    return out


def engine_state(update_rates: bool = True) -> dict:
    """Throughput of the Job Radar inference engine, from its own per-process counters.

    Rates are the change of the cumulative counters since the previous read (by this or another
    collector process; the previous totals are kept in ENGINE_LAST), divided by the wall time between
    the two reads: tokens out / in per second, requests per minute; per-request decode and prefill speed
    come from Ollama's own durations; overhead = client wall time not spent in prefill or decode
    (queueing for a slot, HTTP), per request."""
    files = _read_engine_files()
    now = time.time()
    st = {"processes": len([f for f in files if f["age_s"] < 600]),
          "inflight": sum(int(f.get("inflight") or 0) for f in files if f["age_s"] < 60),
          "last_request_age_s": round(min((f["age_s"] for f in files), default=1e9)),
          "model": next((f.get("model") for f in sorted(files, key=lambda f: f["age_s"]) if f.get("model")), None)}
    totals = {}
    for f in files:
        for k, v in (f.get("totals") or {}).items():
            totals[k] = totals.get(k, 0) + (v or 0)
    st["totals"] = totals
    if not update_rates:
        return st
    try:
        last = json.load(open(ENGINE_LAST, encoding="utf-8"))
    except (OSError, ValueError):
        last = {}
    prev_t, prev = last.get("t"), last.get("pids") or {}
    cur = {str(f["pid"]) + ":" + str(f.get("started")): f.get("totals") or {} for f in files}
    if prev_t and now - prev_t > 1:
        dt = now - prev_t
        d = {}
        for key, tot in cur.items():
            base = prev.get(key) or {}             # a new process counts from zero
            for k, v in tot.items():
                inc = (v or 0) - (base.get(k) or 0)
                if inc > 0:
                    d[k] = d.get(k, 0) + inc
        req = d.get("requests", 0)
        st["window_s"] = round(dt, 1)
        st["out_tok_s"] = round(d.get("output_tokens", 0) / dt, 1)
        st["in_tok_s"] = round(d.get("prompt_tokens", 0) / dt, 1)
        st["req_per_min"] = round(60 * req / dt, 1)
        st["errors_per_min"] = round(60 * d.get("errors", 0) / dt, 2)
        st["decode_tok_s"] = round(d["output_tokens"] / (d["eval_ns"] / 1e9), 1) if d.get("eval_ns") else None
        st["prefill_tok_s"] = round(d["prompt_tokens"] / (d["prompt_ns"] / 1e9), 1) if d.get("prompt_ns") else None
        st["overhead_ms"] = (round((d.get("wall_ns", 0) - d.get("prompt_ns", 0) - d.get("eval_ns", 0)) / req / 1e6)
                             if req else None)
    try:
        os.makedirs(os.path.dirname(ENGINE_LAST), exist_ok=True)
        tmp = ENGINE_LAST + ".tmp"
        json.dump({"t": now, "pids": cur}, open(tmp, "w", encoding="utf-8"))
        os.replace(tmp, ENGINE_LAST)
    except OSError:
        pass
    return st

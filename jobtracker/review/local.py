"""Local review engine: the fine-tuned small model on the desktop GPU.

Backends: "jr" (default) = deploy/desktop/jr_server.py in WSL, the evaluated 4-bit model + LoRA, batched,
outputs checked against OUTPUT_SCHEMA and retried; "ollama" = a GGUF import served by Ollama with
constrained decoding (`format`), for when the model has been converted. The model sees exactly what it was
trained on (SYSTEM_PROMPT + the posting's payload without job_id).
It does not judge org, requisition_id or salary (design decision, 2026-12-01): org and
requisition_id are passed through from the parser as "ok", and the review carries no salary at all,
so storing it never overwrites an earlier salary estimate.

Prompt versions: a model only ever sees the prompt and schema it was trained on (SPECS / spec_for).
v2 = the fields above; v3 (2026-12-04) adds job_family, track and std_level - plain values, the inputs
of the salary estimate (jobtracker/salary) and of the family filter.
"""
from __future__ import annotations

import copy
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from ..salary.taxonomy import AI_FAMILIES, TRACKS
from .engines import CallResult
from .prompt import REVIEW_SCHEMA

OLLAMA_URL = os.environ.get("JT_OLLAMA_URL", "http://127.0.0.1:11434")   # not "localhost": Windows tries ::1 first, 2 s lost per request
TIMEOUT = int(os.environ.get("JT_LOCAL_TIMEOUT", "120"))

SYSTEM_PROMPT = """You review one job posting that a program has already parsed. Check each parsed field against the description ("jd"), fix wrong values and fill missing ones. Output only the JSON object.

Each field is {status, value, evidence}:
- status: "ok" (parsed value is right), "corrected" (parsed value was wrong), "filled" (parsed value was empty), "unknown" (the posting does not say; value null).
- evidence: for "corrected"/"filled", an exact quote (max 200 chars) from the jd, title or locations, copied character for character. Otherwise null.
- Never guess. Reformatting the same value is "ok".

Fields:
- title; locations (keep the parsed list unless wrong or missing).
- workplace_type: onsite|hybrid|remote|unknown. Needs an explicit statement of the work arrangement; an office location alone is "unknown". Hands-on work only possible at a physical site is "onsite".
- employment_type: full_time|part_time|contract|intern|temporary|unknown.
- level: intern|early|mid|advanced|director|unknown. Stated years decide (minimum stated): 0-2 early, 3-7 mid, 8-12 advanced, 13+ director. Only without stated years use the title: senior/staff/lead/principal advanced, head/director/VP director. Internships are intern.
- min_years: minimum years of work experience required (integer), else null. Years of education are not experience.
- degree: lowest degree required: none|associate|bachelor|master|phd|unknown. "Currently pursuing X" counts as X; of alternatives take the lowest (diploma = associate); a degree listed only as preferred is "none"; no mention of education is "unknown".
- posted_date: keep the parsed date unless the jd states another.
- tags: up to 8 short lowercase skill/domain tags central to the role.
- summary: one plain sentence, max 30 words, what the role does.
- issues: short notes on other problems in the parsed data, or []."""

FIELD_ORDER = ["title", "locations", "workplace_type", "employment_type", "level", "min_years", "degree",
               "posted_date", "tags", "summary", "issues"]


# ---- v3: three more fields (plain values) ----
SYSTEM_PROMPT_V3 = SYSTEM_PROMPT.replace("\n- tags: up to 8", """
- job_family (plain value): the kind of work, one of """ + "|".join(AI_FAMILIES) + """. By the work done, not the department; a people manager belongs to the family of the team managed.
- track (plain value): ic|management. management only when the main job is managing people (a people-manager title, or the posting says direct reports); Product / Program / Account Manager are ic.
- std_level (plain value): seniority 0-9 or null: 0 intern, 1 entry, 2 mid, 3 senior, 4 staff/lead or first-line manager, 5 senior staff or senior manager, 6 principal or director, 7 distinguished or senior director, 8 VP, 9 SVP/C-level. A level word in the title decides (bank ranks: AVP 3, VP 4, SVP 5, ED 6, MD 7; two levels named: the lower); else the minimum years required: 0-1 -> 1, 2-3 -> 2, 4-9 -> 3, 10+ -> 4; else judge from the scope, preferring the lower.
- tags: up to 8""")
assert SYSTEM_PROMPT_V3 != SYSTEM_PROMPT
NEW_FIELDS_V3 = ["job_family", "track", "std_level"]
FIELD_ORDER_V3 = FIELD_ORDER[:FIELD_ORDER.index("tags")] + NEW_FIELDS_V3 + FIELD_ORDER[FIELD_ORDER.index("tags"):]


def output_schema(version: str = "v2") -> dict:
    """JSON schema of one review without job_id, org, requisition_id and salary."""
    item = copy.deepcopy(REVIEW_SCHEMA["properties"]["reviews"]["items"])
    for k in ("job_id", "salary", "org", "requisition_id"):
        item["properties"].pop(k, None)
    item["required"] = list(FIELD_ORDER)
    if version == "v3":
        item["properties"]["job_family"] = {"type": "string", "enum": list(AI_FAMILIES)}
        item["properties"]["track"] = {"type": "string", "enum": list(TRACKS)}
        item["properties"]["std_level"] = {"type": ["integer", "null"]}
        item["required"] = list(FIELD_ORDER_V3)
        item["properties"] = {k: item["properties"][k] for k in FIELD_ORDER_V3}      # generation order
    return item


OUTPUT_SCHEMA = output_schema()
SPECS = {"v2": {"system": SYSTEM_PROMPT, "fields": FIELD_ORDER, "schema": OUTPUT_SCHEMA},
         "v3": {"system": SYSTEM_PROMPT_V3, "fields": FIELD_ORDER_V3, "schema": output_schema("v3")}}


def spec_for(model: str) -> dict:
    """The prompt version a model was trained on, from its name (jr-v2c, jr-v2c-q8 -> v2; jr-v3... -> v3)."""
    return SPECS["v3" if "-v3" in (model or "") else "v2"]


# ---- minimal JSON-schema check (types, enum, required, properties, items, additionalProperties) ----
_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
          "null": type(None), "boolean": bool}


def schema_errors(v, s, path="$"):
    errs = []
    types = s.get("type")
    if types:
        types = types if isinstance(types, list) else [types]
        ok = any(isinstance(v, _TYPES[t]) and not (t in ("integer", "number") and isinstance(v, bool))
                 for t in types)
        if not ok:
            return [f"{path}: type {type(v).__name__} not in {types}"]
    if "enum" in s and v not in s["enum"]:
        errs.append(f"{path}: {v!r} not in enum")
    if isinstance(v, dict):
        for k in s.get("required", []):
            if k not in v:
                errs.append(f"{path}.{k}: missing")
        props = s.get("properties", {})
        for k, sub in v.items():
            if k in props:
                errs += schema_errors(sub, props[k], f"{path}.{k}")
            elif s.get("additionalProperties") is False:
                errs.append(f"{path}.{k}: not allowed")
    if isinstance(v, list) and "items" in s:
        for i, sub in enumerate(v):
            errs += schema_errors(sub, s["items"], f"{path}[{i}]")
    return errs


def messages_for(payload: dict, model: str | None = None) -> list:
    user = {k: v for k, v in payload.items() if k != "job_id"}
    return [{"role": "system", "content": spec_for(model)["system"]},
            {"role": "user", "content": json.dumps(user, ensure_ascii=False)}]


OLLAMA_KEEP_ALIVE = os.environ.get("JT_OLLAMA_KEEP_ALIVE", "10m")   # Ollama unloads the model after this idle time
OLLAMA_PARALLEL = int(os.environ.get("JT_OLLAMA_PARALLEL", "4"))      # postings in flight at once


class EngineMetrics:
    """Engine-side throughput counters for every Ollama request this process makes.

    Cumulative totals (requests, errors, prompt / output tokens, Ollama's prefill / decode / total time)
    plus the number of requests in flight, written to JT_ENGINE_METRICS_DIR/<pid>.json at most every 2 s
    (atomic replace). Readers (the quota dashboard's monitor) turn the deltas between two reads into rates,
    so any caller of the engine is counted, at whatever granularity the reader samples."""

    def __init__(self, directory=None, model=None):
        import threading
        self.dir = Path(directory or os.environ.get("JT_ENGINE_METRICS_DIR",
                                                    str(Path.home() / "review-lab" / "engine-metrics")))
        self.lock = threading.Lock()
        self.t = {"requests": 0, "errors": 0, "prompt_tokens": 0, "output_tokens": 0,
                  "prompt_ns": 0, "eval_ns": 0, "total_ns": 0, "wall_ns": 0}
        self.inflight = 0
        self.model = model
        self.started = time.time()
        self._last_flush = 0.0

    def begin(self, model):
        with self.lock:
            self.inflight += 1
            self.model = model
        self._flush()

    def end(self, res=None, wall_s=0.0, error=False):
        with self.lock:
            self.inflight -= 1
            if error or res is None:
                self.t["errors"] += 1
            else:
                self.t["requests"] += 1
                self.t["prompt_tokens"] += res.get("prompt_eval_count") or 0
                self.t["output_tokens"] += res.get("eval_count") or 0
                self.t["prompt_ns"] += res.get("prompt_eval_duration") or 0
                self.t["eval_ns"] += res.get("eval_duration") or 0
                self.t["total_ns"] += res.get("total_duration") or 0
                self.t["wall_ns"] += int(wall_s * 1e9)
        self._flush()

    def _flush(self, force=False):
        now = time.time()
        if not force and now - self._last_flush < 2:
            return
        self._last_flush = now
        with self.lock:
            snap = {"pid": os.getpid(), "started": round(self.started, 3), "updated": round(now, 3),
                    "model": self.model, "inflight": self.inflight, "totals": dict(self.t)}
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f"{os.getpid()}.json.tmp"
            tmp.write_text(json.dumps(snap), encoding="utf-8")
            os.replace(tmp, self.dir / f"{os.getpid()}.json")
        except OSError:
            pass                                   # metrics must never break a review


ENGINE_METRICS = EngineMetrics()


def _chat(model: str, msgs: list) -> dict:
    body = {"model": model, "messages": msgs, "format": spec_for(model)["schema"], "stream": False,
            "keep_alive": OLLAMA_KEEP_ALIVE,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 1500}}
    req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    ENGINE_METRICS.begin(model)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            res = json.load(r)
    except Exception:
        ENGINE_METRICS.end(wall_s=time.time() - t0, error=True)
        raise
    ENGINE_METRICS.end(res, wall_s=time.time() - t0)
    return res


def to_review(payload: dict, out: dict) -> dict:
    """Model output -> the production review shape (job_id; org / requisition_id passed through as "ok")."""
    parsed = payload["parsed"]
    out["job_id"] = payload["job_id"]
    out["org"] = {"status": "ok", "value": parsed.get("org"), "evidence": None}
    out["requisition_id"] = {"status": "ok", "value": parsed.get("requisition_id"), "evidence": None}
    return out


def review_one(model: str, payload: dict) -> tuple:
    """Ollama backend. -> (review dict in the production shape, prompt_tokens, output_tokens, timing).
    timing: Ollama's own prefill / decode durations (ns) for throughput stats. Raises on failure."""
    res = _chat(model, messages_for(payload, model))
    out = json.loads(res["message"]["content"])
    errs = schema_errors(out, spec_for(model)["schema"])
    lv = out.get("std_level")
    if errs or (lv is not None and not (isinstance(lv, int) and 0 <= lv <= 9)):
        raise ValueError(f"schema: {(errs or ['std_level out of range'])[0]}")
    timing = {"prompt_ns": res.get("prompt_eval_duration") or 0, "eval_ns": res.get("eval_duration") or 0}
    return to_review(payload, out), res.get("prompt_eval_count", 0), res.get("eval_count", 0), timing


def _ollama(path, body=None, timeout=10):
    req = urllib.request.Request(OLLAMA_URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ensure_ollama(model: str, wait_s: int = 90) -> str | None:
    """Ollama runs as a systemd service in WSL; if it does not answer (WSL not booted, service stopped),
    boot WSL / start the service and wait. The model itself is loaded by Ollama on the first request.
    -> error text or None."""
    t0 = time.time()
    started = False
    while time.time() - t0 < wait_s:
        try:
            tags = _ollama("/api/tags")
            names = {m.get("name") for m in tags.get("models") or []}
            if model in names or f"{model}:latest" in names:
                return None
            return f"model {model} not found in Ollama"
        except (urllib.error.URLError, OSError, ValueError):
            if not started:
                _wsl("systemctl start ollama", root=True)
                started = True
            time.sleep(5)
    return "ollama unavailable: service did not answer"


def call_ollama(model: str, payloads: list) -> CallResult:
    """Ollama backend: postings in parallel (OLLAMA_PARALLEL), constrained decoding to OUTPUT_SCHEMA, one retry
    per posting; a dropped connection re-checks the service first."""
    from concurrent.futures import ThreadPoolExecutor
    t0 = time.time()
    err = ensure_ollama(model)
    if err:
        return CallResult(False, error=f"ollama unavailable: {err}", duration_s=time.time() - t0)

    def one(p):
        last = None
        for attempt in (1, 2):
            try:
                return review_one(model, p), None
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
            except (urllib.error.URLError, OSError) as e:
                last = f"{type(e).__name__}: {e}"
                ensure_ollama(model)
            except Exception as e:  # noqa: BLE001 - bad JSON etc.
                last = f"{type(e).__name__}: {e}"
        return None, f"{p['job_id']}: {last}"[:200]

    with ThreadPoolExecutor(max_workers=OLLAMA_PARALLEL) as ex:
        results = list(ex.map(one, payloads))
    reviews, errors, tin, tout = [], [], 0, 0
    perf = {"requests": 0, "prompt_tokens": 0, "eval_tokens": 0, "prompt_ns": 0, "eval_ns": 0}
    for ok, e in results:
        if ok:
            rv, a, b, tm = ok
            reviews.append(rv)
            tin, tout = tin + a, tout + b
            perf["requests"] += 1
            perf["prompt_tokens"] += a or 0
            perf["eval_tokens"] += b or 0
            perf["prompt_ns"] += tm["prompt_ns"]
            perf["eval_ns"] += tm["eval_ns"]
        else:
            errors.append(e)
    r = CallResult(bool(reviews), structured={"reviews": reviews}, input_tokens=tin, output_tokens=tout,
                   duration_s=time.time() - t0, cost_usd=0.0)
    r.perf = perf                     # token counts + Ollama's prefill / decode time, for throughput stats
    if errors:
        r.error = "; ".join(errors)[:500]
        if not reviews and all("ollama unavailable" in x or "Connection refused" in x for x in errors):
            r.error = "ollama unavailable: " + r.error
    return r


def unload_ollama(model: str):
    try:
        _ollama("/api/generate", {"model": model, "keep_alive": 0}, timeout=60)
    except Exception:  # noqa: BLE001 - not loaded / not running: nothing to free
        pass


# ---------- jr backend: deploy/desktop/jr_server.py in WSL ----------
JR_URL = os.environ.get("JT_JR_URL", "http://127.0.0.1:8765")
JR_START = ("cd ~/sft && setsid nohup .venv/bin/python /mnt/c/Users/Administrator/job-tracker/deploy/desktop/jr_server.py "
            "--adapter ~/sft/serve/{model} --port 8765 > ~/sft/logs/jr_server.log 2>&1 < /dev/null & disown; "
            "sleep 3")   # the short wait lets the detached process outlive this wsl call


def _jr(path, body=None, timeout=10):
    req = urllib.request.Request(JR_URL + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


JR_PROC = "^.venv/bin/python .*/jr_server.py"


def _wsl(cmd: str, root: bool = False, timeout: int = 60):
    import subprocess
    kw = {"creationflags": 0x08000000} if os.name == "nt" else {}      # no console window (pythonw)
    args = ["wsl", "-u", "root", "-e", "bash", "-c", cmd] if root else ["wsl", "-e", "bash", "-lc", cmd]
    return subprocess.run(args, timeout=timeout, capture_output=True, text=True, **kw)


def _jr_health(model: str):
    """-> True (up with this model), str (up with another model), None (not answering)."""
    try:
        h = _jr("/health")
        return True if h.get("model") == model else f"jr server runs {h.get('model')}, want {model}"
    except (urllib.error.URLError, OSError, ValueError):
        return None


def ensure_jr(model: str, wait_s: int = 300, starts: int = 2) -> str | None:
    """Make sure the server answers with this model; start it in WSL if it is not running. -> error or None.

    A server still loading the model (process alive, not answering yet) is waited for, not started twice.
    If it does not come up within wait_s, it is killed and started again (up to `starts` times)."""
    for attempt in range(starts):
        h = _jr_health(model)
        if h is True:
            return None
        if isinstance(h, str):
            return h
        if _wsl(f"pgrep -f '{JR_PROC}' >/dev/null").returncode != 0:     # not running: start it
            _wsl(JR_START.format(model=model))
        t0 = time.time()
        while time.time() - t0 < wait_s:                                   # loading takes ~1 min
            time.sleep(5)
            h = _jr_health(model)
            if h is True:
                return None
            if isinstance(h, str):
                return h
        _wsl(f"pkill -f '{JR_PROC}' || true")                              # stuck: kill, try again
    return f"jr server did not come up after {starts} starts (see ~/sft/logs/jr_server.log in WSL)"


def release_jr(ollama_models=("jr-v2c-q8", "jr-v3-q8")):
    """After a sweep: stop the jr server, unload the Ollama model(s) (frees VRAM) and let WSL hand its page
    cache back to Windows."""
    _wsl(f"pkill -f '{JR_PROC}' || true")
    for m in ollama_models:
        unload_ollama(m)
    _wsl("sync; echo 1 > /proc/sys/vm/drop_caches; echo 1 > /proc/sys/vm/compact_memory", root=True, timeout=120)


def call_jr(model: str, payloads: list) -> CallResult:
    """One batched request. The server is started first if needed (and waited for); if the connection fails
    (e.g. it just exited on idle, or crashed), it is ensured again and the request is retried once. Request
    timeout: 60 s + 120 s per posting (the server cuts a batch of 8 at 90 s and each retry at 60 s)."""
    t0 = time.time()
    body = {"items": [messages_for(p, model) for p in payloads]}
    res = None
    for attempt in (1, 2):
        err = ensure_jr(model)
        if err:
            return CallResult(False, error=f"ollama unavailable: {err}", duration_s=time.time() - t0)
        try:
            res = _jr("/review_batch", body, timeout=60 + 120 * len(payloads))
            break
        except urllib.error.HTTPError as e:                  # the server answered with an error: no retry
            return CallResult(False, error=f"jr server: HTTP {e.code}", duration_s=time.time() - t0)
        except (urllib.error.URLError, OSError) as e:       # gone/reset/timeout: ensure + retry once
            if attempt == 2:
                return CallResult(False, error=f"jr server: {type(e).__name__}: {e}"[:500],
                                  duration_s=time.time() - t0)
    reviews, errors, tin, tout = [], [], 0, 0
    for p, r in zip(payloads, res.get("results") or []):
        tin, tout = tin + (r.get("prompt_tokens") or 0), tout + (r.get("gen_tokens") or 0)
        if r.get("ok"):
            reviews.append(to_review(p, json.loads(r["content"])))
        else:
            errors.append(f"{p['job_id']}: {r.get('error')}"[:200])
    out = CallResult(bool(reviews), structured={"reviews": reviews}, input_tokens=tin, output_tokens=tout,
                     duration_s=time.time() - t0, cost_usd=0.0)
    if errors:
        out.error = "; ".join(errors)[:500]
    return out


def call_local(model: str, payloads: list, backend: str = "jr") -> CallResult:
    """Review a batch. jr: one batched request to the WSL server. ollama: parallel requests to Ollama with
    constrained decoding. A posting that fails is left out of the result (the runner retries it later)."""
    if backend == "jr":
        return call_jr(model, payloads)
    if backend == "ollama":
        return call_ollama(model, payloads)
    t0 = time.time()                       # legacy sequential Ollama path (kept for debugging)
    reviews, errors, tin, tout = [], [], 0, 0
    for p in payloads:
        for attempt in (1, 2):
            try:
                rv, a, b, _ = review_one(model, p)
                reviews.append(rv)
                tin, tout = tin + a, tout + b
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:                        # model not in Ollama: engine-wide failure
                    return CallResult(False, error=f"ollama unavailable: model {model} not found",
                                      duration_s=time.time() - t0)
                if attempt == 2:
                    errors.append(f"{p['job_id']}: HTTP {e.code}"[:200])
            except urllib.error.URLError as e:          # Ollama not running: engine-wide failure
                return CallResult(False, error=f"ollama unavailable: {e.reason}", duration_s=time.time() - t0)
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    errors.append(f"{p['job_id']}: {type(e).__name__}: {e}"[:200])
    r = CallResult(bool(reviews), structured={"reviews": reviews}, input_tokens=tin, output_tokens=tout,
                   duration_s=time.time() - t0, cost_usd=0.0)
    if errors:
        r.error = "; ".join(errors)[:500]
    return r


def runtime_snapshot() -> dict:
    """GPU and Ollama state for the progress page (best effort, never raises)."""
    snap = {}
    try:
        r = _wsl("nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader,nounits",
                 timeout=20)
        used, total, util = [int(x.strip()) for x in r.stdout.strip().splitlines()[0].split(",")]
        snap["gpu"] = {"vram_used_mb": used, "vram_total_mb": total, "util_pct": util}
    except Exception:  # noqa: BLE001
        pass
    try:
        ps = _ollama("/api/ps", timeout=5)
        snap["ollama"] = [{"name": m.get("name"), "vram_mb": round((m.get("size_vram") or 0) / 2**20),
                           "expires_at": m.get("expires_at")} for m in ps.get("models") or []]
    except Exception:  # noqa: BLE001
        snap["ollama"] = None                   # service not answering (WSL asleep / stopped)
    return snap

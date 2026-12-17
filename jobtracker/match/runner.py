"""Desktop runner for resume matching (dashboard tab "简历匹配"). Runs on the desktop with the GPU.

    python -m jobtracker.match.runner loop            # forever: poll the primary, parse new resumes, match postings
    python -m jobtracker.match.runner once            # one pass, then exit
    python -m jobtracker.match.runner import ...      # load a finished training/match_bench full run (see below)

What a pass does for every resume on the primary (python3 -m jobtracker.resumes pending, over ssh):
1. new upload: Claude reads the PDF once (claude -p with only the Read tool) and writes a profile without contact
   details, a Chinese summary and default preferences (put-profile)
2. "queued" (the user changed preferences / asked for a re-match): old matches are dropped
3. every reviewed open Singapore posting in a technical job family (or one of the resume's target families,
   resumes.scope_families) that has no match yet is judged (rubric.py): rules first, then the local model
   (qwen3:14b on the second Ollama, port 11435): full checklist inside the rules, quick check outside them.
   Postings the review model has not classified yet wait for a later pass, so new postings are matched within a
   pass or two of each review sweep. Matches of postings outside the families are dropped (prune-matches).
   Results go up in batches of 25.
The posting data comes from a snapshot of the standby database on this PC (WSL, synced from the primary every 15 min).
The runner takes the review GPU lock and steps aside before each 5-hourly review sweep (review-lab/sweep.log).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from datetime import datetime
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from ..resumes import scope_families
from ..review import local as jr_local
from ..review.run import LAB, LOCK_FILE, _take_lock
from ..review.store import ssh_exe
from . import rubric

WORK = LAB / "resume-match"
SNAP = WORK / "jobs-snap.db"
SNAP_MAX_AGE = 30 * 60
OLLAMA_URL = os.environ.get("JT_MATCH_OLLAMA", "http://127.0.0.1:11435")
MODEL = os.environ.get("JT_MATCH_MODEL", "qwen3:14b")
ENGINE = "local:qwen3-14b-v3"
PARSE_MODEL = os.environ.get("JT_PARSE_MODEL", "claude-opus-5-5")
PUSH_EVERY = 25
SWEEP_LOG = LAB / "sweep.log"
SWEEP_EVERY = 5 * 3600
SWEEP_MARGIN = 6 * 60
REPO = Path(__file__).resolve().parents[2]


def wsl_path(p) -> str:
    """C:/x/y (either slash) -> /mnt/c/x/y"""
    s = str(p).replace("\\", "/")
    return "/mnt/" + s[0].lower() + s[2:] if len(s) > 1 and s[1] == ":" else s


OLLAMA_SH = wsl_path(REPO / "deploy" / "desktop" / "ollama-11435.sh")


def log(msg: str) -> None:
    print(f"[{datetime.now():%m-%d %H:%M:%S}] {msg}", flush=True)


# ---------------------------------------------------------------- talking to the primary
class Remote:
    """python3 -m jobtracker.resumes <cmd> on the primary over ssh (or locally for tests: JT_MATCH_LOCAL=1)."""

    def __init__(self, host="lhsg", workdir="~/job-tracker"):
        self.host, self.workdir, self.local = host, workdir, os.environ.get("JT_MATCH_LOCAL") == "1"
        self.ssh = ssh_exe()

    def call(self, args: list[str], stdin: str = "", timeout=300):
        if self.local:
            cmd = [sys.executable, "-m", "jobtracker.resumes", *args]
        else:
            quoted = " ".join("'" + a.replace("'", "'\\''") + "'" for a in args)
            cmd = [self.ssh, "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", self.host,
                   f"cd {self.workdir} && python3 -m jobtracker.resumes {quoted}"]
        kw = {"creationflags": 0x08000000} if os.name == "nt" else {}
        p = subprocess.run(cmd, input=stdin.encode("utf-8"), capture_output=True, timeout=timeout,
                           cwd=str(REPO), **kw)
        if p.returncode != 0:
            raise RuntimeError(f"resumes {args[0]}: rc={p.returncode} {p.stderr.decode('utf-8', 'replace')[-400:]}")
        return json.loads(p.stdout.decode("utf-8") or "null")

    def pending(self):
        return self.call(["pending"])

    def status(self, rid, status, progress=None, error=""):
        body = {"progress": progress or {}, "error": (error or "")[:400], "engine": ENGINE}
        return self.call(["set-status", str(rid), status], json.dumps(body, ensure_ascii=False))

    def put_matches(self, rid, rows):
        return self.call(["put-matches", str(rid)], "\n".join(json.dumps(r, ensure_ascii=False) for r in rows))


# ---------------------------------------------------------------- posting data (standby snapshot)
def snapshot(force=False) -> Path:
    """A consistent copy of the standby database (WSL), refreshed when older than 30 minutes."""
    WORK.mkdir(parents=True, exist_ok=True)
    if not force and SNAP.exists() and time.time() - SNAP.stat().st_mtime < SNAP_MAX_AGE:
        return SNAP
    dst = wsl_path(SNAP)
    code = ("import sqlite3, os\n"
            "src = sqlite3.connect('file:' + os.path.expanduser('~/job-tracker/data/jobs.db') + '?mode=ro', uri=True)\n"
            f"dst = sqlite3.connect({dst + '.tmp'!r})\n"
            "src.backup(dst); dst.close(); src.close()\n")
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    p = subprocess.run(["wsl.exe", "--", "python3", "-c", code], capture_output=True, timeout=600, env=env,
                       creationflags=0x08000000 if os.name == "nt" else 0)
    if p.returncode != 0:
        raise RuntimeError("snapshot failed: " + p.stderr.decode("utf-8", "replace")[-300:])
    os.replace(str(SNAP) + ".tmp", SNAP)
    return SNAP


def load_jobs(db_path: Path) -> list[dict]:
    """Reviewed (job family / track / level known) open postings in Singapore, with their JD text."""
    import sqlite3
    from ..review import core
    conn = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT DISTINCT j.*, s.key AS source, s.name AS company FROM jobs j JOIN sources s ON s.id = j.source_id "
            "JOIN job_locations l ON l.job_id = j.id WHERE j.status = 'open' AND l.country = 'SG' "
            "AND j.review_engine LIKE 'local:jr-v3%' ORDER BY j.id").fetchall()
        by_job = {}
        for r in conn.execute("SELECT job_id, field, value FROM derived_fields WHERE field IN "
                              "('job_family','track','std_level','employment_type','min_years','workplace_type','locations')"):
            try:
                by_job.setdefault(r["job_id"], {})[r["field"]] = json.loads(r["value"])
            except (TypeError, ValueError):
                by_job.setdefault(r["job_id"], {})[r["field"]] = r["value"]
        out = []
        for r in rows:
            df = by_job.get(r["id"], {})
            if not df.get("job_family") or not df.get("track") or not isinstance(df.get("std_level"), int):
                continue
            jd = core.jd_text(r)
            if len(jd) < 400:
                continue
            out.append({
                "job_id": r["id"], "company": r["company"], "title": r["title"], "family": df["job_family"],
                "track": df["track"], "std_level": df["std_level"],
                "min_years": df.get("min_years") if df.get("min_years") is not None else r["min_years"],
                "employment_type": df.get("employment_type") or r["employment_type"] or "unknown",
                "workplace_type": df.get("workplace_type") or r["workplace_type"] or "unknown",
                "locations": df.get("locations") or [x for x in (r["locations_text"] or "").split("; ") if x],
                "jd": jd[:7500],
            })
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------- parsing a resume (Claude, once per upload)
PROFILE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["label", "summary_zh", "job_family", "track", "std_level", "years_exp", "degree", "summary",
                 "skills", "domains", "max_years_required"],
    "properties": {
        "label": {"type": "string"},
        "summary_zh": {"type": "string"},
        "job_family": {"type": "string"},
        "track": {"type": "string", "enum": ["ic", "management"]},
        "std_level": {"type": "integer", "minimum": 0, "maximum": 9},
        "years_exp": {"type": "number"},
        "degree": {"type": "string", "enum": ["none", "diploma", "bachelor", "master", "phd"]},
        "summary": {"type": "string"},
        "skills": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "years", "depth"],
            "properties": {"name": {"type": "string"}, "years": {"type": "number"},
                           "depth": {"type": "string", "enum": ["basic", "solid", "deep"]}}}},
        "domains": {"type": "array", "items": {"type": "string"}},
        "max_years_required": {"type": "integer", "minimum": 1, "maximum": 15},
    },
}

PARSE_PROMPT = """Read the resume in the file resume.pdf in the current directory and turn it into a candidate profile
for matching against job postings. Today is {today}.

Rules:
- Use only what the resume says. Never invent skills, employers or numbers.
- Leave out the name, phone, e-mail, address, photo, links and any other contact or identity details.
- years_exp: full-time professional experience in years (one decimal), computed from the dates up to today;
  internships do not count.
- std_level (standard level): 1 = entry (0-2 years), 2 = mid (2-5), 3 = senior (5-8), 4 = staff / first-line
  manager (8-12), 5+ above that; decide from years and scope.
- job_family: one of software-engineer, hardware-engineer, data-scientist, data-analyst, product-manager,
  product-designer, technical-program-manager, solution-architect (the candidate's main direction).
- summary: English, factual, <= 700 characters: roles, employers, scale, main stack, degree.
- skills: 8 to 12 entries, the most important first; years = how long the resume shows it in use; depth basic /
  solid / deep (deep only with clear ownership over several years).
- domains: 3 to 5 short phrases (e.g. "GPU / AI compute infrastructure").
- max_years_required: the most years a posting may ask for and still be worth applying to (a stretch):
  years_exp + 3, rounded, between 2 and 12.
- label: a short Chinese label for the card, e.g. "SRE / GPU 基础设施 · 中级".
- summary_zh: 2 to 3 Chinese sentences for the card: direction, level and years, strongest skills.
Return only the JSON object."""


def parse_resume(pdf: bytes) -> dict:
    from ..review import engines
    _, _, _, nomcp = engines._files()
    with tempfile.TemporaryDirectory(prefix="resume-") as d:
        Path(d, "resume.pdf").write_bytes(pdf)
        cmd = [engines._exe("claude"), "-p", "--model", PARSE_MODEL, "--effort", "medium", "--output-format",
               "stream-json", "--verbose", "--json-schema", json.dumps(PROFILE_SCHEMA), "--no-session-persistence",
               "--tools", "Read", "--allowedTools", "Read", "--permission-mode", "dontAsk", "--strict-mcp-config",
               "--mcp-config", str(nomcp), "--disable-slash-commands"]
        out, err, _ = engines._run(cmd, PARSE_PROMPT.format(today=datetime.now().strftime("%Y-%m-%d")), d)
    res = None
    for line in (out or "").splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "result":
            res = ev
    if not res or res.get("is_error") or not isinstance(res.get("structured_output"), dict):
        raise RuntimeError("resume parse failed: " + str((res or {}).get("result") or err or out)[-300:])
    p = res["structured_output"]
    profile = {k: p[k] for k in ("job_family", "track", "std_level", "years_exp", "degree", "summary", "skills",
                                 "domains")}
    profile["label"] = p["label"]
    profile["preferences"] = {"target_country": "SG", "target_families": [p["job_family"]],
                              "accept_management": p["track"] == "management", "accept_intern": False}
    prefs = {"std_level": p["std_level"], "max_years_required": p["max_years_required"],
             "accept_management": p["track"] == "management", "target_families": [p["job_family"]]}
    return {"profile": profile, "summary": p["summary_zh"], "prefs": prefs}


# ---------------------------------------------------------------- the local model
def ollama(cmd: str) -> str:
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    p = subprocess.run(["wsl.exe", "-u", "root", "--", "bash", OLLAMA_SH, cmd], capture_output=True, text=True,
                       timeout=180, env=env, creationflags=0x08000000 if os.name == "nt" else 0)
    return (p.stdout + p.stderr).strip()


def chat(messages, schema, num_predict) -> dict:
    body = {"model": MODEL, "messages": messages, "format": schema, "think": False, "stream": False,
            "keep_alive": "5m", "options": {"temperature": 0.0, "num_ctx": 4608, "num_predict": num_predict}}
    jr_local.ENGINE_METRICS.begin(MODEL)
    t0 = time.time()
    try:
        req = urllib.request.Request(OLLAMA_URL + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=240) as resp:
            res = json.load(resp)
    except Exception:
        jr_local.ENGINE_METRICS.end(wall_s=time.time() - t0, error=True)
        raise
    jr_local.ENGINE_METRICS.end(res, wall_s=time.time() - t0)
    text = (res.get("message") or {}).get("content") or ""
    out = json.loads(text.strip().removeprefix("```json").removesuffix("```").strip())
    errs = jr_local.schema_errors(out, schema)
    if errs:
        raise ValueError("; ".join(errs)[:200])
    return out


def unload() -> None:
    try:
        req = urllib.request.Request(OLLAMA_URL + "/api/generate", data=json.dumps({"model": MODEL, "keep_alive": 0}).encode(),
                                     headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=60).read()
    except Exception:  # noqa: BLE001
        pass


def judge(prof: dict, job: dict) -> dict:
    """One posting: rules, then the model (two tries). Returns the resume_matches row."""
    lc = rubric.level_check(prof, job)
    pid = f"j{job['job_id']}"
    quick = bool(lc["blockers"])
    msgs = rubric.quick_messages(prof, job, pid) if quick else rubric.full_messages(prof, job, pid, lc)
    err = None
    for _ in (1, 2):
        try:
            out = chat(msgs, rubric.AUDIT_SCHEMA if quick else rubric.PAIR_SCHEMA, 200 if quick else 1400)
            rec = rubric.finalize_quick(out, lc) if quick else rubric.finalize_full(out, lc)
            break
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"[:200]
            if "refused" in err.lower() or "URLError" in err:
                log(ollama("start"))
    else:
        raise RuntimeError(f"posting {job['job_id']}: {err}")
    return {"job_id": job["job_id"], "fit": "excluded" if quick else rec["verdict"], "score": rec["score"],
            "verdict": rec["verdict"], "model_verdict": rec["model_verdict"], "level_fit": rec["level_fit"],
            "domain_fit": rec["domain_fit"], "blockers": rec["dealbreakers"],
            "requirements": [{"req": q.get("req", ""), "kind": q.get("kind", ""), "status": q.get("status", ""),
                              "note": q.get("note", "")} for q in rec["requirements"]][:8],
            "reason": rec["reason"], "engine": ENGINE}


# ---------------------------------------------------------------- the review sweep comes first
def _log_times(pred):
    try:
        lines = SWEEP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            t = datetime.fromisoformat(line.split(" ", 1)[0]).timestamp()
        except ValueError:
            continue
        if pred(line):
            out.append(t)
    return out


def next_sweep() -> float | None:
    starts = _log_times(lambda l: l.endswith("sweep start"))
    retry = _log_times(lambda l: l.endswith("retry later"))
    if not starts:
        return None
    if retry and retry[-1] >= starts[-1]:
        return retry[-1] + 15 * 60
    return starts[-1] + SWEEP_EVERY


def yield_to_sweep(waited: set) -> bool:
    """Before a sweep is due: free the GPU, wait for the sweep to finish, take the GPU back. True if it waited."""
    nxt = next_sweep()
    if not nxt or nxt in waited or time.time() < nxt - SWEEP_MARGIN:
        return False
    waited.add(nxt)
    unload()
    LOCK_FILE.unlink(missing_ok=True)
    paused = time.time()
    log("review sweep due: GPU released")
    while True:
        time.sleep(60)
        if any(t >= paused - 60 for t in _log_times(lambda l: l.endswith("sweep end") or "sweep failed" in l)):
            break
        if not any(t >= paused - 60 for t in _log_times(lambda l: l.endswith("sweep start"))) and time.time() > nxt + 25 * 60:
            break                                  # the sweep loop is not running; carry on
    while not _take_lock():
        time.sleep(60)
    log(ollama("start"))
    log("review sweep done: GPU taken back")
    return True


# ---------------------------------------------------------------- one pass
def match(remote: Remote, r: dict, jobs: list[dict]) -> None:
    prof = rubric.effective_profile(r.get("profile") or {}, r.get("prefs") or {})
    inside = [j for j in jobs if not rubric.level_check(prof, j)["blockers"]]
    outside = [j for j in jobs if rubric.level_check(prof, j)["blockers"]]
    todo = inside + outside                        # the postings that can fit come first
    total, done, batch, t0 = len(todo), 0, [], time.time()
    remote.status(r["id"], "matching", {"done": 0, "total": total, "inside": len(inside), "phase": "开始匹配"})
    waited = set()
    for job in todo:
        if yield_to_sweep(waited):
            remote.status(r["id"], "matching", {"done": done, "total": total, "inside": len(inside),
                                                "phase": "审核 sweep 结束，继续匹配"})
        batch.append(judge(prof, job))
        done += 1
        if len(batch) >= PUSH_EVERY or done == total:
            remote.put_matches(r["id"], batch)
            batch = []
            rate = (time.time() - t0) / done
            remote.status(r["id"], "matching", {"done": done, "total": total, "inside": len(inside),
                                                "eta_min": round(rate * (total - done) / 60),
                                                "phase": "规则内逐条判断" if done <= len(inside) else "规则外快速检查"})
    log(f"resume {r['id']}: matched {done} postings in {(time.time() - t0) / 60:.0f} min")


def run_pass(remote: Remote) -> bool:
    pend = remote.pending()
    if not pend:
        return False
    did = False
    jobs = None
    for r in pend:
        rid = r["id"]
        try:
            if r["status"] in ("uploaded", "parsing") or not r.get("profile"):
                remote.status(rid, "parsing", {"phase": "Claude 正在读简历"})
                data = remote.call(["get-file", str(rid)]).get("data")
                if not data:
                    raise RuntimeError("the uploaded file is missing on the server")
                parsed = parse_resume(base64.b64decode(data))
                remote.call(["put-profile", str(rid)], json.dumps(parsed, ensure_ascii=False))
                log(f"resume {rid}: parsed ({parsed['profile'].get('label')})")
                r = next(x for x in remote.pending() if x["id"] == rid)
                did = True
            if r["status"] == "queued":
                remote.call(["clear-matches", str(rid)])
                remote.status(rid, "matching", {"phase": "按新的偏好重新匹配"})
            if jobs is None:
                jobs = load_jobs(snapshot())
            pruned = (remote.call(["prune-matches", str(rid)]) or {}).get("deleted", 0)
            if pruned:
                log(f"resume {rid}: dropped {pruned} matches outside its job families")
            scope = set(scope_families(r.get("prefs") or {}))
            have = set(remote.call(["matched-ids", str(rid)]))
            todo = [j for j in jobs if j["job_id"] not in have and j["family"] in scope]
            if os.environ.get("JT_MATCH_LIMIT"):             # tests: only the first N postings
                todo = todo[:int(os.environ["JT_MATCH_LIMIT"])]
            if todo:
                while not _take_lock():
                    log("GPU lock busy (review sweep or another run), waiting 60 s")
                    time.sleep(60)
                try:
                    log(ollama("start"))
                    match(remote, r, todo)
                finally:
                    unload()
                    LOCK_FILE.unlink(missing_ok=True)
                did = True
            if r["status"] != "ready" or todo:
                prog = {"done": len(todo), "total": len(todo), "phase": "已完成", "open_matched": len(have) + len(todo)}
                if have and todo:                    # new postings added to an existing result (not a full run)
                    prog["added"] = len(todo)
                remote.status(rid, "ready", prog, "")
        except Exception as e:  # noqa: BLE001 - one bad resume must not stop the others
            log(f"resume {rid} failed: {traceback.format_exc()}")
            try:
                remote.status(rid, "error", {"phase": "出错"}, f"{type(e).__name__}: {e}")
            except Exception:  # noqa: BLE001
                pass
    if did:
        log(ollama("stop"))
    return did


# ---------------------------------------------------------------- import a finished benchmark run
def import_run(remote: Remote, a) -> int:
    """Create a resume from training/match_bench files and load a finished full run (preds.jsonl + pool.jsonl)."""
    profiles = json.loads(Path(a.profile).read_text(encoding="utf-8"))
    base = profiles[0]
    over = json.loads(Path(a.overrides).read_text(encoding="utf-8")) if a.overrides else {}
    profile = {k: v for k, v in base.items() if k not in ("match_keywords", "select", "work_auth", "profile_id", "label")}
    profile["label"] = a.name
    profile["std_level"] = over.get("std_level", profile.get("std_level"))
    profile["preferences"] = {k: v for k, v in (base.get("preferences") or {}).items() if k != "work_auth_note"}
    po = over.get("preferences") or {}
    prefs = {"std_level": profile["std_level"], "max_years_required": po.get("max_years_required", 4),
             "accept_management": False, "target_families": (profile["preferences"].get("target_families")
                                                              or ["software-engineer"])}
    pdf = Path(a.pdf).read_bytes() if a.pdf else b""
    rid = remote.call(["create"], json.dumps({"name": a.name, "file_name": Path(a.pdf).name if a.pdf else "",
                                              "data": base64.b64encode(pdf).decode() if pdf else "",
                                              "prefs": prefs}, ensure_ascii=False))["id"]
    remote.call(["put-profile", str(rid)], json.dumps({"profile": profile, "summary": a.summary, "prefs": prefs},
                                                      ensure_ascii=False))
    pool = {}
    for line in open(a.pool, encoding="utf-8"):
        if line.strip():
            j = json.loads(line)
            pool[j["job_id"]] = j
    rows = []
    for line in open(a.preds, encoding="utf-8"):
        if not line.strip():
            continue
        p = json.loads(line)
        if not p.get("ok"):
            continue
        blocked = bool(pool.get(p["job_id"], {}).get("blockers"))
        rows.append({"job_id": p["job_id"], "fit": "excluded" if blocked else p["verdict"],
                     "score": p.get("audit_score") if blocked else p.get("score"), "verdict": p["verdict"],
                     "model_verdict": p.get("model_verdict"), "level_fit": p.get("level_fit"),
                     "domain_fit": p.get("domain_fit"), "blockers": p.get("dealbreakers") or [],
                     "requirements": [{"req": q.get("req", ""), "kind": q.get("kind", ""), "status": q.get("status", ""),
                                       "note": q.get("note", "")} for q in (p.get("requirements") or [])][:8],
                     "reason": rubric.clean_reason(p.get("reason")), "engine": ENGINE,
                     "matched_at": a.matched_at})
    for k in range(0, len(rows), 500):
        remote.put_matches(rid, rows[k:k + 500])
    remote.status(rid, "ready", {"done": len(rows), "total": len(rows), "phase": "已导入上次全量结果"}, "")
    log(f"imported resume {rid}: {len(rows)} matches")
    return rid


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("loop")
    lp.add_argument("--poll", type=int, default=300)
    sub.add_parser("once")
    im = sub.add_parser("import")
    im.add_argument("--name", required=True)
    im.add_argument("--summary", required=True)
    im.add_argument("--profile", required=True)
    im.add_argument("--overrides", default="")
    im.add_argument("--preds", required=True)
    im.add_argument("--pool", required=True)
    im.add_argument("--pdf", default="")
    im.add_argument("--matched-at", default=None)
    a = ap.parse_args(argv)
    remote = Remote()
    if a.cmd == "import":
        print(import_run(remote, a))
        return 0
    if a.cmd == "once":
        run_pass(remote)
        return 0
    lock = WORK / "runner.pid"
    WORK.mkdir(parents=True, exist_ok=True)
    try:
        old = int(lock.read_text().strip())
        from ..review.run import _pid_alive
        if old != os.getpid() and _pid_alive(old):
            log(f"another runner is active (pid {old})")
            return 0
    except (OSError, ValueError):
        pass
    lock.write_text(str(os.getpid()))
    log("resume match runner started")
    while True:
        try:
            did = run_pass(remote)
        except Exception:  # noqa: BLE001 - keep the loop alive (network, ssh, WSL hiccups)
            log("pass failed: " + traceback.format_exc())
            did = False
        time.sleep(30 if did else a.poll)


if __name__ == "__main__":
    sys.exit(main())

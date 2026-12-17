"""Run one review call through Antigravity (agy) or Claude Code (claude -p).

Both run with no usable tools: Claude Code with `--tools ""` and no MCP servers;
agy with deny rules for commands, files, web and MCP (deny rules apply in every
mode), the terminal sandbox, and an empty working directory. Prompts go in on
stdin, so batch size is not limited by the command line.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .prompt import REVIEW_SCHEMA

HERE = Path(__file__).resolve().parent
LAB = Path(os.environ.get("JT_REVIEW_LAB", Path.home() / "review-lab"))
SANDBOX = LAB / "sandbox"           # empty working directory for agy
TIMEOUT = int(os.environ.get("JT_REVIEW_TIMEOUT", "900"))

AGY_LOCKED = {
    "toolPermission": "strict",
    "enableTerminalSandbox": True,
    "allowNonWorkspaceAccess": False,
    "disableSlashCommands": True,
    "permissions": {"deny": ["command(*)", "read_file(*)", "write_file(*)", "read_url(*)",
                             "execute_url(*)", "mcp(*)", "unsandboxed(*)"]},
}
CLAUDE_SYSTEM = ("You are a careful data-review engine. Follow the user's instructions exactly and "
                 "return only the requested JSON.")

QUOTA_PAT = re.compile(r"quota|resource[_ ]exhausted|rate.?limit|too many requests|429|usage limit|"
                       r"limit reached|exhausted|credits", re.I)


@dataclass
class CallResult:
    ok: bool
    structured: dict | None = None
    error: str | None = None
    exhausted: bool = False                # quota / rate limit: switch engine or wait
    input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None
    five_hour: float | None = None
    seven_day: float | None = None
    resets_at: int | None = None           # epoch seconds, Claude five-hour window
    duration_s: float = 0.0
    raw_tail: str = field(default="", repr=False)


def _files():
    LAB.mkdir(parents=True, exist_ok=True)
    SANDBOX.mkdir(parents=True, exist_ok=True)
    schema = LAB / "review.schema.json"
    schema.write_text(json.dumps(REVIEW_SCHEMA), encoding="utf-8")
    locked = LAB / "agy-locked.json"
    locked.write_text(json.dumps(AGY_LOCKED), encoding="utf-8")
    sysf = LAB / "claude-system.md"
    sysf.write_text(CLAUDE_SYSTEM, encoding="utf-8")
    nomcp = LAB / "no-mcp.json"
    nomcp.write_text('{"mcpServers":{}}', encoding="utf-8")
    return schema, locked, sysf, nomcp


def _exe(name):
    p = shutil.which(name)
    if not p:
        for cand in (Path(os.environ.get("LOCALAPPDATA", "")) / "agy/bin/agy.exe",
                     Path.home() / ".local/bin/claude.exe", Path.home() / ".local/bin/claude"):
            if cand.name.startswith(name) and cand.exists():
                return str(cand)
        raise FileNotFoundError(name)
    return p


def _run(cmd, stdin_text, cwd):
    t0 = time.time()
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000   # CREATE_NO_WINDOW
    try:
        p = subprocess.run(cmd, input=stdin_text.encode("utf-8"), cwd=str(cwd), capture_output=True,
                           timeout=TIMEOUT, **kw)
        out = p.stdout.decode("utf-8", "replace")
        err = p.stderr.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return None, f"timeout after {TIMEOUT}s", time.time() - t0
    return out, err, time.time() - t0


def call_agy(model: str, prompt: str) -> CallResult:
    schema, locked, _, _ = _files()
    cmd = [_exe("agy"), "-p=", "--input-format", "stream-json", "--output-format", "stream-json",
           "--model", model, "--json-schema", str(schema), "--settings", str(locked), "--sandbox",
           "--print-timeout", f"{TIMEOUT - 30}s"]
    msg = json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False) + "\n"
    out, err, dur = _run(cmd, msg, SANDBOX)
    if out is None:
        return CallResult(False, error=err, duration_s=dur)
    res = None
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{") and '"event":"result"' in line.replace(" ", ""):
            try:
                res = json.loads(line)["result"]
            except (ValueError, KeyError):
                pass
    if res is None:
        text = (err or "") + out[-800:]
        return CallResult(False, error=f"no result event: {text[-500:]}", exhausted=bool(QUOTA_PAT.search(text)),
                          duration_s=dur, raw_tail=out[-2000:])
    u = res.get("usage") or {}
    r = CallResult(ok=res.get("status") == "SUCCESS" and isinstance(res.get("structured_output"), dict),
                   structured=res.get("structured_output"), error=res.get("error"),
                   input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0),
                   thinking_tokens=u.get("thinking_tokens", 0), cache_read_tokens=u.get("cache_read_tokens", 0),
                   duration_s=dur, raw_tail=out[-2000:])
    if not r.ok:
        r.error = r.error or f"status {res.get('status')}, no structured output"
        r.exhausted = bool(QUOTA_PAT.search(r.error or ""))
    return r


def call_claude(model: str, prompt: str, effort: str = "low", schema: dict | None = None) -> CallResult:
    """schema: the JSON schema the answer must follow (default: the review schema)."""
    schema_file, _, sysf, nomcp = _files()
    schema_text = json.dumps(schema) if schema is not None else schema_file.read_text(encoding="utf-8")
    cmd = [_exe("claude"), "-p", "--model", model, "--effort", effort, "--output-format", "stream-json",
           "--verbose", "--json-schema", schema_text, "--no-session-persistence",
           "--tools", "", "--strict-mcp-config", "--mcp-config", str(nomcp), "--system-prompt-file", str(sysf),
           "--disable-slash-commands"]
    out, err, dur = _run(cmd, prompt, SANDBOX)
    if out is None:
        return CallResult(False, error=err, duration_s=dur)
    r = CallResult(False, duration_s=dur, raw_tail=out[-2000:])
    res = None
    for line in out.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if d.get("type") == "rate_limit_event":
            info = d.get("rate_limit_info") or {}
            w = info.get("unifiedWindows") or {}
            if "five_hour" in w:
                r.five_hour = w["five_hour"].get("utilization")
                r.resets_at = w["five_hour"].get("resetsAt")
            if "seven_day" in w:
                r.seven_day = w["seven_day"].get("utilization")
            if info.get("status") not in (None, "allowed", "allowed_warning"):
                r.exhausted = True
        elif d.get("type") == "result":
            res = d
    if res is None:
        r.error = f"no result: {(err or '')[-300:]} {out[-300:]}"
        r.exhausted = r.exhausted or bool(QUOTA_PAT.search(r.error))
        return r
    u = res.get("usage") or {}
    r.input_tokens = u.get("input_tokens", 0)
    r.output_tokens = u.get("output_tokens", 0)
    r.thinking_tokens = (u.get("output_tokens_details") or {}).get("thinking_tokens", 0)
    r.cache_read_tokens = u.get("cache_read_input_tokens", 0)
    r.cache_write_tokens = u.get("cache_creation_input_tokens", 0)
    r.cost_usd = res.get("total_cost_usd")
    r.structured = res.get("structured_output")
    r.ok = (not res.get("is_error")) and isinstance(r.structured, dict)
    if not r.ok:
        r.error = (res.get("result") or res.get("subtype") or "error")[:500]
        r.exhausted = r.exhausted or bool(QUOTA_PAT.search(r.error or ""))
    return r


def _local(model, backend="jr"):
    def caller(payloads):              # the local engine takes the batch's payloads, not a prompt
        from .local import call_local
        return call_local(model, payloads, backend)
    return caller


ENGINES = {
    # key: (engine, model, caller)
    "local-v2c": ("local", "jr-v2c", _local("jr-v2c", "jr")),             # fine-tuned Qwen3-4B (v2, Opus labels), WSL jr server
    "ollama-v2c": ("local", "jr-v2c-q8", _local("jr-v2c-q8", "ollama")),  # same model as Q8_0 GGUF in Ollama
    "ollama-v3": ("local", "jr-v3-q8", _local("jr-v3-q8", "ollama")),     # + job_family / track / std_level (v3 prompt)
    "claude-haiku": ("claude", "claude-haiku-5-5", lambda p: call_claude("claude-haiku-5-5", p)),
    "claude-sonnet": ("claude", "claude-sonnet-5-5", lambda p: call_claude("claude-sonnet-5-5", p)),
    "claude-opus": ("claude", "claude-opus-5-5", lambda p: call_claude("claude-opus-5-5", p)),
    "agy-neon": ("agy", "gemini-4-neon-low", lambda p: call_agy("gemini-4-neon-low", p)),
    "agy-argon": ("agy", "gemini-4-argon-low", lambda p: call_agy("gemini-4-argon-low", p)),
    "agy-hydrogen": ("agy", "gemini-4-hydrogen-low", lambda p: call_agy("gemini-4-hydrogen-low", p)),
}

"""DeepSeek API access for teacher labelling experiments (not used by production).

The API key is read at run time from the `claude_ds` function in WSL's ~/.bashrc
(ANTHROPIC_AUTH_TOKEN=...), kept in memory only, never printed or written anywhere.
"""
from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
import urllib.request

from jobtracker.review.engines import CallResult

BASE = "https://api.deepseek.com"
_KEY = None


def api_key() -> str:
    global _KEY
    if _KEY is None:
        src = subprocess.run(["wsl", "-e", "bash", "-lc", "grep -m1 ANTHROPIC_AUTH_TOKEN ~/.bashrc"],
                             capture_output=True, text=True, timeout=60).stdout
        m = re.search(r"ANTHROPIC_AUTH_TOKEN=['\"]?([A-Za-z0-9_\-]+)", src)
        if not m:
            raise RuntimeError("DeepSeek key not found in WSL ~/.bashrc (claude_ds)")
        _KEY = m.group(1)
    return _KEY


def _req(method, path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Authorization": f"Bearer {api_key()}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def models() -> list:
    return [m["id"] for m in _req("GET", "/models")["data"]]


def call(model: str, prompt: str, effort: str | None = None, timeout: int = 900, schema: dict | None = None) -> CallResult:
    """One chat completion that must return a JSON object. effort -> reasoning_effort (none|minimal|low|medium|
    high|xhigh); schema -> strict json_schema output (all fields guaranteed), else plain json_object mode."""
    body = {"model": model, "messages": [
        {"role": "system", "content": "You are a careful data-review engine. Return only the requested JSON object."},
        {"role": "user", "content": prompt}], "stream": False,
        "response_format": ({"type": "json_schema", "json_schema": {"name": "reviews", "schema": schema, "strict": True}}
                            if schema else {"type": "json_object"})}
    if effort:
        body["reasoning_effort"] = effort
    t0 = time.time()
    try:
        res = _req("POST", "/chat/completions", body, timeout=timeout)
    except urllib.error.HTTPError as e:
        msg = e.read().decode(errors="replace")[:400]
        return CallResult(False, error=f"HTTP {e.code}: {msg}", duration_s=time.time() - t0,
                          exhausted=e.code in (402, 429))
    except Exception as e:  # noqa: BLE001
        return CallResult(False, error=f"{type(e).__name__}: {e}", duration_s=time.time() - t0)
    r = CallResult(False, duration_s=time.time() - t0)
    u = res.get("usage") or {}
    r.input_tokens = u.get("prompt_tokens", 0)
    r.output_tokens = u.get("completion_tokens", 0)
    r.thinking_tokens = (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
    r.cache_read_tokens = u.get("prompt_cache_hit_tokens", 0)
    text = ((res.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    r.raw_tail = text[-2000:]
    try:
        r.structured = json.loads(text)
        r.ok = isinstance(r.structured, dict)
    except ValueError:
        r.error = "reply is not JSON"
    if not r.ok and not r.error:
        r.error = "reply is not a JSON object"
    return r


if __name__ == "__main__":
    print(models())

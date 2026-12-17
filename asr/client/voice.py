"""Voice transcription bridge for Cloud Chat (local ASR or remote Windows node ASR)."""
from __future__ import annotations

import base64
import http.client
import json
import os
import urllib.parse

from . import config

MAX_AUDIO_BYTES = 15 * 1024 * 1024  # stays safely under cloud-gateway's 16 MiB cap


def _voice_config_path() -> str:
    env_path = (os.environ.get("CHAT_VOICE_CONFIG") or "").strip()
    if env_path:
        return env_path
    return os.path.join(config.get_data_dir(), "voice.json")


def load_voice_config() -> dict:
    cfg: dict = {}
    path = _voice_config_path()
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8-sig") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                cfg.update(data)
        except (OSError, ValueError):
            pass

    if os.environ.get("CHAT_ASR_URL"):
        cfg["asr_url"] = os.environ["CHAT_ASR_URL"].strip()
    if os.environ.get("CHAT_ASR_TOKEN"):
        cfg["asr_token"] = os.environ["CHAT_ASR_TOKEN"].strip()
    if os.environ.get("CHAT_ASR_NODE_ID"):
        cfg["node_id"] = os.environ["CHAT_ASR_NODE_ID"].strip()
    return cfg


def _resolve_target(nodes_registry) -> tuple[str, dict | None]:
    """Return ('direct', {url, token}) | ('node', node_dict) | ('none', None)."""
    cfg = load_voice_config()
    asr_url = str(cfg.get("asr_url") or "").strip().rstrip("/")
    if asr_url:
        return "direct", {"url": asr_url, "token": str(cfg.get("asr_token") or "").strip()}

    if nodes_registry is not None:
        node_id = str(cfg.get("node_id") or "").strip()
        if node_id:
            node = nodes_registry.get_node(node_id)
            if node and not node.get("is_local"):
                return "node", node
        # Fallback: pick first registered Windows node (GPU host)
        for n in nodes_registry.list_nodes():
            if not n.get("is_local") and str(n.get("platform") or "").lower() == "windows":
                full = nodes_registry.get_node(n["id"])
                if full:
                    return "node", full

    return "none", None


def _http_request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 45.0,
) -> tuple[int, bytes]:
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(host, port, timeout=timeout)
    try:
        hdrs = dict(headers or {})
        if body is not None:
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        try:
            conn.close()
        except Exception:
            pass


def check_status(nodes_registry=None) -> tuple[int, dict]:
    kind, target = _resolve_target(nodes_registry)
    if kind == "none" or target is None:
        return 200, {"ok": True, "enabled": False, "reachable": False, "error": "未配置语音服务"}

    try:
        if kind == "direct":
            hdrs = {}
            if target.get("token"):
                hdrs["Authorization"] = f"Bearer {target['token']}"
            code, raw = _http_request("GET", f"{target['url']}/health", headers=hdrs, timeout=2.5)
            data = json.loads(raw.decode("utf-8", "replace")) if raw else {}
            ok = 200 <= code < 300 and bool(data.get("ok", True))
            return 200, {
                "ok": True,
                "enabled": True,
                "reachable": ok,
                "model": data.get("model") or "Qwen3-ASR-1.7B-Q8_0",
                "vram_active": data.get("vram_active"),
                "ram_resident": data.get("ram_resident"),
            }
        # Remote Cloud Chat node agent
        url = f"http://{target['host']}:{target['port']}/api/voice/status"
        hdrs = {}
        if target.get("token"):
            hdrs["X-Node-Token"] = target["token"]
        code, raw = _http_request("GET", url, headers=hdrs, timeout=3.0)
        data = json.loads(raw.decode("utf-8", "replace")) if raw else {}
        if 200 <= code < 300 and isinstance(data, dict):
            data.setdefault("ok", True)
            data.setdefault("enabled", True)
            data["via_node"] = target.get("id")
            return 200, data
        return 200, {"ok": True, "enabled": True, "reachable": False, "via_node": target.get("id")}
    except Exception:
        return 200, {"ok": True, "enabled": True, "reachable": False}


def warmup(nodes_registry=None) -> tuple[int, dict]:
    """Trigger non-blocking VRAM pre-load on the ASR host (returns immediately)."""
    kind, target = _resolve_target(nodes_registry)
    if kind == "none" or target is None:
        return 200, {"ok": True, "triggered": False, "error": "未配置语音服务"}

    try:
        if kind == "direct":
            hdrs = {"Content-Type": "application/json"}
            if target.get("token"):
                hdrs["Authorization"] = f"Bearer {target['token']}"
            code, raw = _http_request("POST", f"{target['url']}/api/warmup", body=b"{}", headers=hdrs, timeout=3.0)
        else:
            url = f"http://{target['host']}:{target['port']}/api/voice/warmup"
            hdrs = {"Content-Type": "application/json"}
            if target.get("token"):
                hdrs["X-Node-Token"] = target["token"]
            code, raw = _http_request("POST", url, body=b"{}", headers=hdrs, timeout=3.5)

        data = json.loads(raw.decode("utf-8", "replace")) if raw else {}
        if 200 <= code < 300 and isinstance(data, dict):
            return 200, {"ok": True, "triggered": True, **data}
        return 200, {"ok": True, "triggered": False}
    except Exception:
        return 200, {"ok": True, "triggered": False}


def decode_json_audio(payload: dict) -> tuple[bytes, str, str, str]:
    b64 = str(payload.get("data_base64") or "").strip()
    if "," in b64 and b64.lower().startswith("data:"):
        b64 = b64.split(",", 1)[1]
    if not b64:
        raise ValueError("缺少录音数据")
    try:
        audio = base64.b64decode(b64, validate=False)
    except Exception as exc:
        raise ValueError("录音数据解码失败") from exc
    if not audio:
        raise ValueError("录音内容为空")
    if len(audio) > MAX_AUDIO_BYTES:
        raise ValueError("录音文件过大")
    mime = str(payload.get("mime") or "audio/webm").strip() or "audio/webm"
    filename = str(payload.get("filename") or "voice.webm").strip() or "voice.webm"
    lang = str(payload.get("language") or payload.get("lang") or "").strip()
    return audio, mime, filename, lang


def transcribe_audio(
    audio_bytes: bytes,
    *,
    content_type: str = "audio/webm",
    filename: str = "voice.webm",
    language: str = "",
    nodes_registry=None,
) -> tuple[int, dict]:
    if not audio_bytes:
        return 400, {"ok": False, "error": "录音内容为空"}
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        return 413, {"ok": False, "error": "录音文件过大"}

    kind, target = _resolve_target(nodes_registry)
    if kind == "none" or target is None:
        return 503, {"ok": False, "error": "语音服务未配置"}

    q_params: dict[str, str] = {}
    if filename:
        q_params["filename"] = filename
    if language:
        q_params["lang"] = language
    q_str = f"?{urllib.parse.urlencode(q_params)}" if q_params else ""

    try:
        if kind == "direct":
            url = f"{target['url']}/api/transcribe{q_str}"
            hdrs = {"Content-Type": content_type or "audio/webm"}
            if target.get("token"):
                hdrs["Authorization"] = f"Bearer {target['token']}"
            code, raw = _http_request("POST", url, body=audio_bytes, headers=hdrs, timeout=45.0)
        else:
            url = f"http://{target['host']}:{target['port']}/api/voice/transcribe{q_str}"
            hdrs = {"Content-Type": content_type or "audio/webm"}
            if target.get("token"):
                hdrs["X-Node-Token"] = target["token"]
            code, raw = _http_request("POST", url, body=audio_bytes, headers=hdrs, timeout=45.0)

        data = json.loads(raw.decode("utf-8", "replace")) if raw else {}
        if 200 <= code < 300 and isinstance(data, dict) and data.get("ok", True):
            return 200, {
                "ok": True,
                "text": str(data.get("text") or "").strip(),
                "language": str(data.get("language") or ""),
                "audio_sec": data.get("audio_sec"),
                "latency_ms": data.get("latency_ms"),
            }
        err_msg = (data.get("error") if isinstance(data, dict) else None) or f"语音服务异常 ({code})"
        return (code if 400 <= code < 600 else 502), {"ok": False, "error": str(err_msg)}
    except TimeoutError:
        return 504, {"ok": False, "error": "语音识别超时，请重试"}
    except OSError:
        return 503, {"ok": False, "error": "语音服务暂不可用，请确认 Windows 电脑在线"}
    except Exception:
        return 502, {"ok": False, "error": "语音识别失败，请重试"}

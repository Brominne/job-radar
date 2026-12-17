#!/usr/bin/env python3
"""Windows Qwen3-ASR-1.7B-Q8_0 Local Voice Transcription Service.

Architecture:
- Keeps both Qwen3-ASR-1.7B-Q8_0.gguf and mmproj-Qwen3-ASR-1.7B-Q8_0.gguf
  resident in system RAM via shared read-only mmap + Windows working-set pinning.
- Supervises a local CUDA llama-server.exe with `--sleep-idle-seconds 30` so
  weights upload from RAM -> VRAM on request (~1.1s) and automatically release
  VRAM after 30s of idleness.
- Normalizes any browser/mobile audio format (WebM/Opus, MP4/AAC/M4A, OGG, WAV)
  via ffmpeg into 16 kHz mono 16-bit PCM WAV.
- Exposes both `/api/transcribe` (Cloud Chat) and OpenAI-compatible
  `/v1/audio/transcriptions`, plus `/health` and `/api/status`.
"""
from __future__ import annotations

import atexit
import base64
import ctypes
import ctypes.wintypes as wintypes
import email.parser
import email.policy
import hmac
import http.client
import json
import logging
import mmap
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("ASR_CONFIG") or os.path.join(BASE_DIR, "config.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(os.path.join(LOG_DIR, "gateway.log"), encoding="utf-8"),
    ],
)
log = logging.getLogger("qwen3-asr")

_ASR_TAG_RE = re.compile(r"^\s*language\s+([^\n<]+?)\s*<asr_text>\s*", re.IGNORECASE | re.DOTALL)
_LANG_LINE_RE = re.compile(r"^\s*language\s+([^\r\n]+)", re.IGNORECASE)


def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8-sig") as fh:
        return json.load(fh)


def query_gpu_vram_mb() -> int | None:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        return int(out.splitlines()[0].strip())
    except Exception:
        return None


class ModelRamCache:
    """Memory-maps GGUF model files into RAM and pins/prefaults pages so
    llama-server can upload from physical RAM -> VRAM with zero disk I/O."""

    def __init__(self, paths: list[str], pin: bool = True) -> None:
        self.paths = paths
        self.pin = pin
        self._files: list = []
        self._mmaps: list[mmap.mmap] = []
        self.total_bytes = 0
        self.locked_bytes = 0
        self.ready = False
        self._stop = threading.Event()
        self._keeper: threading.Thread | None = None

    def load(self) -> None:
        t0 = time.perf_counter()
        total = 0
        for p in self.paths:
            if not os.path.isfile(p):
                raise FileNotFoundError(f"Model file missing: {p}")
            total += os.path.getsize(p)
        self.total_bytes = total

        if os.name == "nt" and self.pin:
            self._raise_working_set(total + 512 * 1024 * 1024)

        for p in self.paths:
            fh = open(p, "rb")
            mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
            self._files.append(fh)
            self._mmaps.append(mm)
            size = len(mm)
            # Prefault every page (64KB blocks touch all 4KB pages efficiently)
            step = 4096
            view = memoryview(mm)
            acc = 0
            for off in range(0, size, step):
                acc ^= view[off]
            view.release()
            _ = acc
            if os.name == "nt" and self.pin:
                locked = self._virtual_lock_mmap(mm, size)
                self.locked_bytes += locked
                log.info(
                    "RAM resident: %s (%.1f MB mapped, %.1f MB VirtualLocked)",
                    os.path.basename(p),
                    size / (1024 * 1024),
                    locked / (1024 * 1024),
                )
            else:
                log.info("RAM resident: %s (%.1f MB mapped)", os.path.basename(p), size / (1024 * 1024))

        self.ready = True
        log.info(
            "All model weights warm in RAM: %.1f MB (locked %.1f MB) in %.2fs",
            self.total_bytes / (1024 * 1024),
            self.locked_bytes / (1024 * 1024),
            time.perf_counter() - t0,
        )
        # Lightweight keep-warm thread if VirtualLock wasn't able to lock 100%
        if self.locked_bytes < self.total_bytes:
            self._keeper = threading.Thread(target=self._keep_warm_loop, daemon=True)
            self._keeper.start()

    @staticmethod
    def _raise_working_set(min_bytes: int) -> None:
        try:
            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.SetProcessWorkingSetSizeEx.argtypes = [
                wintypes.HANDLE,
                ctypes.c_size_t,
                ctypes.c_size_t,
                wintypes.DWORD,
            ]
            k32.SetProcessWorkingSetSizeEx.restype = wintypes.BOOL
            h = k32.GetCurrentProcess()
            max_bytes = min_bytes + 1024 * 1024 * 1024
            # QUOTA_LIMITS_HARDWS_MIN_ENABLE = 0x1
            ok = k32.SetProcessWorkingSetSizeEx(h, min_bytes, max_bytes, 0x1)
            if not ok:
                k32.SetProcessWorkingSetSizeEx(h, min_bytes, max_bytes, 0)
        except Exception as exc:
            log.warning("SetProcessWorkingSetSizeEx failed: %s", exc)

    @staticmethod
    def _virtual_lock_mmap(mm: mmap.mmap, size: int) -> int:
        class Py_buffer(ctypes.Structure):
            _fields_ = [
                ("buf", ctypes.c_void_p),
                ("obj", ctypes.py_object),
                ("len", ctypes.c_ssize_t),
                ("itemsize", ctypes.c_ssize_t),
                ("readonly", ctypes.c_int),
                ("ndim", ctypes.c_int),
                ("format", ctypes.c_char_p),
                ("shape", ctypes.POINTER(ctypes.c_ssize_t)),
                ("strides", ctypes.POINTER(ctypes.c_ssize_t)),
                ("suboffsets", ctypes.POINTER(ctypes.c_ssize_t)),
                ("internal", ctypes.c_void_p),
            ]

        buf = Py_buffer()
        got = False
        try:
            if ctypes.pythonapi.PyObject_GetBuffer(ctypes.py_object(mm), ctypes.byref(buf), 0) != 0:
                return 0
            got = True
            base_addr = buf.buf
            k32 = ctypes.windll.kernel32
            k32.VirtualLock.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            k32.VirtualLock.restype = wintypes.BOOL
            chunk = 64 * 1024 * 1024
            locked = 0
            for off in range(0, size, chunk):
                n = min(chunk, size - off)
                if k32.VirtualLock(ctypes.c_void_p(base_addr + off), n):
                    locked += n
            return locked
        except Exception as exc:
            log.warning("VirtualLock failed: %s", exc)
            return 0
        finally:
            if got:
                ctypes.pythonapi.PyBuffer_Release(ctypes.byref(buf))

    def _keep_warm_loop(self) -> None:
        while not self._stop.wait(90.0):
            try:
                for mm in self._mmaps:
                    view = memoryview(mm)
                    acc = 0
                    for off in range(0, len(view), 4096 * 4):
                        acc ^= view[off]
                    view.release()
                    _ = acc
            except Exception:
                pass

    def close(self) -> None:
        self._stop.set()
        for mm in self._mmaps:
            try:
                mm.close()
            except Exception:
                pass
        for fh in self._files:
            try:
                fh.close()
            except Exception:
                pass
        self._mmaps.clear()
        self._files.clear()


class LlamaAsrBackend:
    """Supervises llama-server.exe with automatic VRAM sleep after idle_vram_seconds."""

    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.host = cfg.get("llama_host", "127.0.0.1")
        self.port = int(cfg.get("llama_port", 18092))
        self.idle_sec = int(cfg.get("idle_vram_seconds", 30))
        self.ctx_size = int(cfg.get("ctx_size", 4096))
        self.bin_path = cfg["llama_server_bin"]
        self.model_path = cfg["model_path"]
        self.mmproj_path = cfg["mmproj_path"]
        self._proc: subprocess.Popen | None = None
        self._log_fh = None
        self._proc_lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._warming = False
        self.last_activity_ts: float = 0.0
        self.boot_ts: float = 0.0
        self.total_requests = 0

    def start(self) -> None:
        with self._proc_lock:
            self._start_locked()

    def _start_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stop_locked()
        llama_log = os.path.join(LOG_DIR, "llama.log")
        self._log_fh = open(llama_log, "a", encoding="utf-8", errors="replace")
        cmd = [
            self.bin_path,
            "-m", self.model_path,
            "-mm", self.mmproj_path,
            "--host", self.host,
            "--port", str(self.port),
            "-ngl", "99",
            "-c", str(self.ctx_size),
            "-np", "1",
            "-fa", "on",
            "-lm", "mmap",
            "--jinja",
            "--no-webui",
            "--sleep-idle-seconds", str(self.idle_sec),
        ]
        log.info("Starting llama-server: %s", " ".join(cmd))
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._proc = subprocess.Popen(
            cmd,
            stdout=self._log_fh,
            stderr=subprocess.STDOUT,
            cwd=os.path.dirname(self.bin_path),
            creationflags=creationflags,
        )
        t0 = time.perf_counter()
        deadline = t0 + 90.0
        while time.perf_counter() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"llama-server exited early with code {self._proc.returncode}")
            try:
                with urllib.request.urlopen(f"http://{self.host}:{self.port}/health", timeout=1.0) as r:
                    if r.status == 200:
                        now = time.time()
                        self.boot_ts = now
                        self.last_activity_ts = now
                        log.info("llama-server ready in %.2fs (idle VRAM release = %ds)", time.perf_counter() - t0, self.idle_sec)
                        return
            except Exception:
                pass
            time.sleep(0.25)
        raise TimeoutError("Timed out waiting for llama-server /health")

    def _stop_locked(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
            except Exception:
                pass
            self._proc = None
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None

    def stop(self) -> None:
        with self._proc_lock:
            self._stop_locked()

    def is_alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def estimated_vram_active(self) -> bool:
        if not self.is_alive() or self.last_activity_ts <= 0:
            return False
        return (time.time() - self.last_activity_ts) < self.idle_sec

    def idle_seconds(self) -> float | None:
        if not self.is_alive() or self.last_activity_ts <= 0:
            return None
        return round(max(0.0, time.time() - self.last_activity_ts), 1)

    def _do_warmup(self) -> None:
        try:
            with self._infer_lock:
                with self._proc_lock:
                    if not self.is_alive():
                        log.warning("llama-server not alive before warmup, starting...")
                        self._start_locked()
                t0 = time.perf_counter()
                was_warm = self.estimated_vram_active()
                payload = b'{"content":"a"}'
                conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
                try:
                    conn.request(
                        "POST",
                        "/tokenize",
                        body=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    resp = conn.getresponse()
                    resp.read()
                finally:
                    conn.close()
                self.last_activity_ts = time.time()
                log.info(
                    "VRAM warmup done in %.0fms (was_warm=%s)",
                    (time.perf_counter() - t0) * 1000.0,
                    was_warm,
                )
        except Exception as exc:
            log.warning("VRAM warmup failed: %s", exc)
        finally:
            self._warming = False

    def trigger_warmup(self, wait: bool = False) -> dict:
        idle = self.idle_seconds()
        was_warm = self.estimated_vram_active()
        # If warm and active within the last 10s, no need to ping llama-server again
        if was_warm and idle is not None and idle < 10.0:
            return {"ok": True, "status": "warm", "vram_active": True, "idle_sec": idle}
        if self._warming and not wait:
            return {"ok": True, "status": "waking", "vram_active": False, "idle_sec": idle}
        self._warming = True
        if wait:
            self._do_warmup()
            return {
                "ok": True,
                "status": "warm",
                "vram_active": self.estimated_vram_active(),
                "idle_sec": self.idle_seconds(),
            }
        threading.Thread(target=self._do_warmup, daemon=True).start()
        return {
            "ok": True,
            "status": "refreshing" if was_warm else "waking",
            "vram_active": was_warm,
            "idle_sec": idle,
        }

    def transcribe_wav(self, wav_bytes: bytes, language_hint: str = "") -> tuple[str, str]:
        """Send 16kHz mono WAV to llama-server and return (transcript, detected_language)."""
        wav_b64 = base64.b64encode(wav_bytes).decode("ascii")
        user_content: list[dict] = [
            {"type": "input_audio", "input_audio": {"data": wav_b64, "format": "wav"}}
        ]
        messages: list[dict] = []
        if language_hint:
            messages.append({"role": "system", "content": language_hint})
        messages.append({"role": "user", "content": user_content})

        payload = json.dumps(
            {
                "model": "Qwen3-ASR-1.7B-Q8_0",
                "temperature": 0.0,
                "max_tokens": 1024,
                "messages": messages,
            }
        ).encode("utf-8")

        with self._infer_lock:
            last_err: Exception | None = None
            for attempt in range(2):
                with self._proc_lock:
                    if not self.is_alive():
                        log.warning("llama-server not alive before request, starting...")
                        self._start_locked()
                try:
                    self.last_activity_ts = time.time()
                    conn = http.client.HTTPConnection(self.host, self.port, timeout=120)
                    try:
                        conn.request(
                            "POST",
                            "/v1/chat/completions",
                            body=payload,
                            headers={"Content-Type": "application/json"},
                        )
                        resp = conn.getresponse()
                        raw = resp.read()
                    finally:
                        conn.close()
                    self.last_activity_ts = time.time()
                    if resp.status != 200:
                        raise RuntimeError(f"llama-server HTTP {resp.status}: {raw[:300].decode('utf-8', 'replace')}")
                    data = json.loads(raw.decode("utf-8"))
                    msg = (data.get("choices") or [{}])[0].get("message") or {}
                    text = (msg.get("content") or "").strip()
                    reasoning = (msg.get("reasoning_content") or "").strip()
                    lang = ""
                    m_lang = _LANG_LINE_RE.match(reasoning)
                    if m_lang:
                        lang = m_lang.group(1).strip()
                    m_tag = _ASR_TAG_RE.match(text)
                    if m_tag:
                        if not lang:
                            lang = m_tag.group(1).strip()
                        text = text[m_tag.end() :].strip()
                    self.total_requests += 1
                    return text, lang
                except Exception as exc:
                    last_err = exc
                    log.warning("Transcription attempt %d failed: %s", attempt + 1, exc)
                    if attempt == 0:
                        with self._proc_lock:
                            self._stop_locked()
                            self._start_locked()
            raise RuntimeError(f"Transcription failed after retry: {last_err}")


def find_ffmpeg(cfg: dict) -> str:
    cand = cfg.get("ffmpeg_bin")
    if cand and os.path.isfile(cand):
        return cand
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("ffmpeg executable not found")


def convert_to_wav16k(audio_bytes: bytes, ext_hint: str, ffmpeg_bin: str) -> tuple[bytes, float]:
    """Convert arbitrary audio bytes (webm/mp4/m4a/ogg/wav/mp3) to 16kHz mono 16-bit PCM WAV."""
    safe_ext = re.sub(r"[^a-zA-Z0-9.]", "", ext_hint or "")
    if safe_ext and not safe_ext.startswith("."):
        safe_ext = "." + safe_ext
    if not safe_ext:
        safe_ext = ".bin"

    with tempfile.TemporaryDirectory(prefix="qwen3asr_") as td:
        in_path = os.path.join(td, "input" + safe_ext)
        out_path = os.path.join(td, "output.wav")
        with open(in_path, "wb") as fh:
            fh.write(audio_bytes)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel", "error",
            "-i", in_path,
            "-vn",
            "-ac", "1",
            "-ar", "16000",
            "-c:a", "pcm_s16le",
            "-f", "wav",
            out_path,
        ]
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not os.path.isfile(out_path):
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise ValueError(f"Audio decode failed: {err or 'ffmpeg error'}")
        with open(out_path, "rb") as fh:
            wav = fh.read()
    # 16kHz * 2 bytes/sample * 1 channel = 32000 bytes/sec
    pcm_bytes = max(0, len(wav) - 44)
    duration_sec = round(pcm_bytes / 32000.0, 2)
    return wav, duration_sec


def ext_from_content_type(ctype: str, filename: str = "") -> str:
    if filename:
        _, ext = os.path.splitext(filename)
        if ext and len(ext) <= 8:
            return ext.lower()
    ct = (ctype or "").split(";", 1)[0].strip().lower()
    mapping = {
        "audio/webm": ".webm",
        "video/webm": ".webm",
        "audio/mp4": ".m4a",
        "video/mp4": ".mp4",
        "audio/x-m4a": ".m4a",
        "audio/aac": ".aac",
        "audio/ogg": ".ogg",
        "audio/opus": ".opus",
        "audio/mpeg": ".mp3",
        "audio/mp3": ".mp3",
        "audio/wav": ".wav",
        "audio/x-wav": ".wav",
        "audio/wave": ".wav",
        "audio/flac": ".flac",
    }
    return mapping.get(ct, ".webm")


def parse_multipart_audio(content_type: str, body: bytes) -> tuple[bytes, str, str, str]:
    """Extract (audio_bytes, filename, part_ctype, language) from multipart/form-data."""
    header_block = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header_block + body)
    if not msg.is_multipart():
        raise ValueError("Invalid multipart/form-data payload")
    audio_bytes = b""
    filename = ""
    part_ctype = ""
    language = ""
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition") or ""
        if name in ("file", "audio"):
            audio_bytes = part.get_payload(decode=True) or b""
            filename = part.get_filename() or ""
            part_ctype = part.get_content_type() or ""
        elif name in ("language", "lang"):
            raw = part.get_payload(decode=True) or b""
            language = raw.decode("utf-8", errors="replace").strip()
    if not audio_bytes:
        raise ValueError("Missing 'file' or 'audio' field in multipart upload")
    return audio_bytes, filename, part_ctype, language


class AsrHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], cfg: dict, ram_cache: ModelRamCache, backend: LlamaAsrBackend) -> None:
        self.cfg = cfg
        self.ram_cache = ram_cache
        self.backend = backend
        self.ffmpeg_bin = find_ffmpeg(cfg)
        self.api_token = (cfg.get("api_token") or "").strip()
        self.max_upload_bytes = int(cfg.get("max_upload_mb", 25)) * 1024 * 1024
        super().__init__(addr, AsrHandler)


class AsrHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Qwen3ASR/1.0"

    def log_message(self, fmt: str, *args) -> None:
        log.info("%s - %s", self.address_string(), fmt % args)

    def _send_json(self, code: int, obj: dict) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(raw)

    def _check_auth(self) -> bool:
        expected = self.server.api_token
        if not expected:
            return True
        provided = (self.headers.get("X-ASR-Token") or "").strip()
        if not provided:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
        if provided and hmac.compare_digest(provided, expected):
            return True
        self._send_json(401, {"ok": False, "error": "Unauthorized"})
        return False

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-ASR-Token, X-Audio-Filename")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path in ("/health", "/api/health", "/api/status"):
            vram_mb = query_gpu_vram_mb() if path == "/api/status" else None
            payload = {
                "ok": True,
                "status": "ok",
                "model": "Qwen3-ASR-1.7B-Q8_0",
                "backend_alive": self.server.backend.is_alive(),
                "ram_resident": self.server.ram_cache.ready,
                "ram_mb": round(self.server.ram_cache.total_bytes / (1024 * 1024), 1),
                "ram_locked_mb": round(self.server.ram_cache.locked_bytes / (1024 * 1024), 1),
                "vram_active": self.server.backend.estimated_vram_active(),
                "idle_sec": self.server.backend.idle_seconds(),
                "idle_vram_timeout_sec": self.server.backend.idle_sec,
                "total_requests": self.server.backend.total_requests,
            }
            if vram_mb is not None:
                payload["gpu_vram_used_mb"] = vram_mb
            self._send_json(200, payload)
            return
        self._send_json(404, {"ok": False, "error": "Not found"})

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/warmup":
            if not self._check_auth():
                return
            cl_hdr = self.headers.get("Content-Length")
            if cl_hdr:
                try:
                    n = int(cl_hdr)
                    if 0 < n <= 65536:
                        self.rfile.read(n)
                except ValueError:
                    pass
            wait = (qs.get("wait") or ["0"])[0] == "1"
            self._send_json(200, self.server.backend.trigger_warmup(wait=wait))
            return

        if path not in ("/api/transcribe", "/v1/audio/transcriptions"):
            self._send_json(404, {"ok": False, "error": "Not found"})
            return
        if not self._check_auth():
            return

        cl_hdr = self.headers.get("Content-Length")
        if not cl_hdr:
            self._send_json(411, {"ok": False, "error": "Content-Length required"})
            return
        try:
            length = int(cl_hdr)
        except ValueError:
            self._send_json(400, {"ok": False, "error": "Invalid Content-Length"})
            return
        if length <= 0:
            self._send_json(400, {"ok": False, "error": "Empty audio payload"})
            return
        if length > self.server.max_upload_bytes:
            self._send_json(413, {"ok": False, "error": "Audio file too large"})
            return

        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type") or ""
        t_start = time.perf_counter()

        try:
            if ctype.lower().startswith("multipart/form-data"):
                audio_bytes, filename, part_ctype, lang_hint = parse_multipart_audio(ctype, body)
                ext = ext_from_content_type(part_ctype, filename)
            else:
                audio_bytes = body
                filename = (qs.get("filename") or [self.headers.get("X-Audio-Filename") or ""])[0]
                lang_hint = (qs.get("lang") or qs.get("language") or [""])[0].strip()
                ext = ext_from_content_type(ctype, filename)

            t_conv0 = time.perf_counter()
            wav_bytes, duration_sec = convert_to_wav16k(audio_bytes, ext, self.server.ffmpeg_bin)
            conv_ms = round((time.perf_counter() - t_conv0) * 1000.0, 1)

            if duration_sec < 0.15:
                if path == "/v1/audio/transcriptions":
                    self._send_json(200, {"text": "", "language": "", "duration": duration_sec})
                else:
                    self._send_json(200, {"ok": True, "text": "", "language": "", "audio_sec": duration_sec, "latency_ms": conv_ms})
                return

            was_warm = self.server.backend.estimated_vram_active()
            t_inf0 = time.perf_counter()
            text, detected_lang = self.server.backend.transcribe_wav(wav_bytes, language_hint=lang_hint)
            infer_ms = round((time.perf_counter() - t_inf0) * 1000.0, 1)
            total_ms = round((time.perf_counter() - t_start) * 1000.0, 1)

            log.info(
                "Transcribed %.2fs audio (%s) in %.0fms (conv=%.0fms, infer=%.0fms, was_warm=%s, lang=%s): %r",
                duration_sec,
                ext,
                total_ms,
                conv_ms,
                infer_ms,
                was_warm,
                detected_lang or "?",
                text[:80],
            )
            if path == "/v1/audio/transcriptions":
                self._send_json(200, {"text": text, "language": detected_lang, "duration": duration_sec})
            else:
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "text": text,
                        "language": detected_lang,
                        "audio_sec": duration_sec,
                        "latency_ms": total_ms,
                        "infer_ms": infer_ms,
                        "was_warm": was_warm,
                        "model": "Qwen3-ASR-1.7B-Q8_0",
                    },
                )
        except ValueError as exc:
            self._send_json(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            log.exception("Transcription error")
            self._send_json(500, {"ok": False, "error": str(exc)})


def main() -> None:
    cfg = load_config()
    ram_cache = ModelRamCache(
        [cfg["model_path"], cfg["mmproj_path"]],
        pin=bool(cfg.get("pin_ram", True)),
    )
    ram_cache.load()

    backend = LlamaAsrBackend(cfg)
    atexit.register(backend.stop)
    atexit.register(ram_cache.close)

    def _handle_sig(_signum, _frame):
        log.info("Shutting down...")
        backend.stop()
        ram_cache.close()
        os._exit(0)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_sig)
        except Exception:
            pass

    backend.start()
    host = cfg.get("host", "0.0.0.0")
    port = int(cfg.get("port", 8092))
    srv = AsrHttpServer((host, port), cfg, ram_cache, backend)
    log.info("Qwen3-ASR HTTP service listening on http://%s:%d", host, port)
    try:
        srv.serve_forever()
    finally:
        srv.server_close()
        backend.stop()
        ram_cache.close()


if __name__ == "__main__":
    main()

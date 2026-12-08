"""Local web dashboard, context controller, and llama-server runner. Linux and Python 3.10+."""

import argparse
from collections import deque
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
from threading import Event, Lock, Thread
import time
from urllib.parse import quote, unquote, urlsplit

from telemetry import INTERVAL, Telemetry


ROOT = Path(__file__).resolve().parent.parent
_MODULE_DIR = Path(__file__).resolve().parent
STATIC = (_MODULE_DIR / "static") if (_MODULE_DIR / "static").is_dir() else _MODULE_DIR

ASSETS = {
    "/dashboard": ("index.html", "text/html"),
    "/dashboard/": ("index.html", "text/html"),
    "/dashboard/context": ("context.html", "text/html"),
    "/dashboard/context/": ("context.html", "text/html"),
    "/dashboard/style.css": ("style.css", "text/css"),
    "/dashboard/app.js": ("app.js", "text/javascript"),
    "/dashboard/context.js": ("context.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
    "/context.js": ("context.js", "text/javascript"),
}

LOOPBACK = "127.0.0.1"
TAILNET_HTTP_DASHBOARD = 8789
TAILNET_HTTP_MODEL = 8788
AUTH_COOKIE = "local_llm_auth"
MAX_PROXY_BODY = 16 * 1024 * 1024
SHARD = re.compile(r"(.+)-(\d{5})-of-(\d{5})\.gguf", re.I)

ORNITH_Q5 = "Ornith-1.5-35B-A3B-CRACK-Q5_K_M.gguf"
QWEN4_Q4 = "Qwen4-35B-A3B-Q4_K_M.gguf"
QWEN4_DFLASH_Q4 = "Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf"

PRESETS = {
    "qwen4-64k": {"model": QWEN4_Q4, "context": 65536, "cache_mib": 992, "label": "Qwen4 35B-A3B · 64K Vulkan DFlash2"},
    "ornith-q5-16k": {"model": ORNITH_Q5, "context": 16384, "cache_mib": 2352, "label": "Ornith Vulkan · 16K speed"},
    "ornith-q5-64k": {"model": ORNITH_Q5, "context": 65536, "cache_mib": 2080, "label": "Ornith Vulkan · 64K context"},
}


def is_sidecar_gguf(filename):
    low = filename.lower()
    return low.startswith(("mmproj", "mtp-", "dflash2-")) or "-dflash2-" in low


def model_catalog(roots):
    models = {}
    for root in roots:
        if not root.exists():
            continue
        files = {}
        for candidate in root.rglob("*"):
            if candidate.suffix.lower() != ".gguf" or is_sidecar_gguf(candidate.name):
                continue
            try:
                if candidate.is_file() and candidate.resolve().is_relative_to(root):
                    files[candidate] = candidate.stat().st_size
            except OSError:
                continue
        for path, size in files.items():
            name = path.stem
            match = SHARD.fullmatch(path.name)
            if match:
                name, index, count = match.groups()
                if index != "00001":
                    continue
                siblings = [
                    path.with_name(f"{name}-{part:05d}-of-{count}{path.suffix}")
                    for part in range(1, int(count) + 1)
                ]
                if not siblings or any(part not in files for part in siblings):
                    continue
                size = sum(files[part] for part in siblings)
            if size > 0:
                models[str(path)] = {
                    "id": str(path), "name": name, "bytes": size,
                    "folder": str(path.parent.relative_to(root)),
                }
    return sorted(models.values(), key=lambda model: (model["name"].casefold(), model["id"]))


def find_llama(configured):
    if configured:
        return shutil.which(os.path.expanduser(configured))
    candidates = [
        Path.home() / ".local/opt/qwen4-llama-197fb06/llama-server",
        ROOT / "llama.cpp/build/bin/llama-server",
        Path.home() / "local-llm/llama.cpp/build/bin/llama-server",
        Path.home() / "llama.cpp/build/bin/llama-server",
    ]
    for candidate in candidates:
        built = shutil.which(str(candidate))
        if built:
            return built
    return shutil.which("llama-server")


def llama_env(binary):
    env = {key: value for key, value in os.environ.items() if not key.startswith("LLAMA_ARG_")}
    if binary:
        parent = Path(binary).resolve().parent
        if any(parent.glob("libllama.so*")) or any(parent.glob("libggml*.so*")):
            existing = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{parent}:{existing}" if existing else str(parent)
    return env


def collect_logs(stream, lines):
    with stream:
        while line := stream.readline(4096):
            lines.append(line)


def active_api_model(base_url):
    url = urlsplit(base_url)
    connect = HTTPSConnection if url.scheme == "https" else HTTPConnection
    connection = connect(url.hostname, url.port, timeout=0.8)
    try:
        connection.request("GET", url.path + "/models")
        response = connection.getresponse()
        if response.status == 200:
            payload = json.loads(response.read(65536))
            models = payload.get("data") if isinstance(payload, dict) else None
            if isinstance(models, list):
                for entry in models:
                    model_id = entry.get("id") if isinstance(entry, dict) else None
                    if isinstance(model_id, str) and model_id:
                        return model_id
    except (OSError, HTTPException, ValueError):
        return None
    finally:
        connection.close()


def mask_key(value):
    if not value:
        return ""
    if len(value) <= 8:
        return "•" * len(value)
    return f"{value[:4]}••••{value[-4:]}"


def validate_key_value(value):
    if not isinstance(value, str):
        raise ValueError("API key must be a string.")
    cleaned = value.strip()
    if not 8 <= len(cleaned) <= 256:
        raise ValueError("API key must be between 8 and 256 characters.")
    if any(ch.isspace() or ord(ch) < 33 or ord(ch) > 126 for ch in cleaned):
        raise ValueError("API key must contain printable ASCII characters with no whitespace.")
    if cleaned.startswith("#"):
        raise ValueError("API key cannot start with '#'.")
    return cleaned


class KeyStore:
    """Single-file interchangeable API key with mtime-cached hot reload."""

    def __init__(self, path):
        self.path = Path(path).expanduser().resolve()
        self.lock = Lock()
        self._stat = None
        self._key = None

    def current(self):
        with self.lock:
            try:
                st = self.path.stat()
                sig = (st.st_mtime_ns, st.st_size)
                if sig == self._stat and self._key:
                    return self._key
                raw = self.path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                self._stat = None
                self._key = None
                return None
            key = None
            for line in raw.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("#"):
                    key = stripped
                    break
            self._stat = sig
            self._key = key
            return key

    def verify(self, candidate):
        active = self.current()
        if not active or not isinstance(candidate, str) or not candidate:
            return False
        return hmac.compare_digest(candidate.encode("utf-8"), active.encode("utf-8"))

    def cookie_token(self):
        active = self.current()
        if not active:
            return None
        return hmac.new(
            active.encode("utf-8"),
            b"local-llm-dashboard-session-v1",
            hashlib.sha256,
        ).hexdigest()

    def verify_cookie(self, cookie_header):
        expected = self.cookie_token()
        if not expected or not cookie_header:
            return False
        jar = SimpleCookie()
        try:
            jar.load(cookie_header)
        except Exception:
            return False
        morsel = jar.get(AUTH_COOKIE)
        if not morsel or not morsel.value:
            return False
        return hmac.compare_digest(morsel.value.encode("utf-8"), expected.encode("utf-8"))

    def update(self, new_key):
        cleaned = validate_key_value(new_key)
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".api-key-", dir=str(self.path.parent))
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(cleaned + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            st = self.path.stat()
            self._stat = (st.st_mtime_ns, st.st_size)
            self._key = cleaned
            return cleaned

    def generate(self):
        return self.update("sk-llm-" + secrets.token_hex(16))

    def info(self):
        active = self.current()
        return {
            "configured": bool(active),
            "masked": mask_key(active),
            "path": str(self.path),
        }


class ActivityLog:
    """In-memory ring buffer tracking recent inference requests (metadata only)."""

    def __init__(self, maxlen=32):
        self.lock = Lock()
        self.items = deque(maxlen=maxlen)
        self.seq = 0

    def start(self, route, source):
        with self.lock:
            self.seq += 1
            entry = {
                "id": self.seq,
                "started": time.time(),
                "route": route,
                "source": source,
                "status": None,
                "duration_ms": None,
                "in_flight": True,
                "_t0": time.monotonic(),
            }
            self.items.appendleft(entry)
            return entry

    def finish(self, entry, status):
        with self.lock:
            entry["status"] = status
            entry["duration_ms"] = round((time.monotonic() - entry["_t0"]) * 1000)
            entry["in_flight"] = False

    def snapshot(self):
        with self.lock:
            return [
                {k: v for k, v in item.items() if not k.startswith("_")}
                for item in self.items
            ]


def parse_prometheus_metrics(text):
    wanted = {
        "llamacpp:kv_cache_usage_ratio": "kv_cache_usage_ratio",
        "llamacpp:prompt_tokens_total": "prompt_tokens_total",
        "llamacpp:tokens_predicted_total": "tokens_predicted_total",
        "llamacpp:prompt_tokens_seconds": "prompt_tps",
        "llamacpp:predicted_tokens_seconds": "predicted_tps",
        "llamacpp:requests_processing": "requests_processing",
        "llamacpp:requests_deferred": "requests_deferred",
    }
    parsed = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        metric_name = parts[0].split("{", 1)[0]
        if metric_name in wanted:
            try:
                parsed[wanted[metric_name]] = float(parts[-1])
            except ValueError:
                pass
    return parsed


class Runner:
    def __init__(self, binary, port, roots, lock_loopback=False):
        self.binary = binary
        self.help_text = b""
        self.preset_supported = False
        self.slot_actions_supported = False
        self.kv_unified_supported = False
        self.metrics_supported = False
        self.auth_flag_supported = False
        if binary:
            try:
                self.help_text = subprocess.run(
                    [binary, "--help"],
                    capture_output=True,
                    timeout=5,
                    check=True,
                    env=llama_env(binary),
                ).stdout
                self.preset_supported = b"--moe-cache-mib" in self.help_text
                self.slot_actions_supported = b"--slot-save-path" in self.help_text
                self.kv_unified_supported = b"--kv-unified" in self.help_text
                self.metrics_supported = b"--metrics" in self.help_text
                self.auth_flag_supported = b"--api-key-file" in self.help_text
            except (OSError, subprocess.SubprocessError):
                pass
        self.port = port
        self.roots = roots
        self.url = f"http://{LOOPBACK}:{port}"
        self.lock = Lock()
        self.process = None
        self.model = None
        self.preset = ""
        self.context = None
        self.parallel = 1
        self.state = "idle"
        self.exit_code = None
        self.stop_deadline = None
        self.closed = False
        self.logs = deque(maxlen=160)
        self._runtime_dir = None
        self._slot_dir = None
        self._internal_key = None
        self._internal_key_file = None
        self._lock_loopback = lock_loopback

    def _ensure_runtime_dir(self):
        if self._runtime_dir and Path(self._runtime_dir).is_dir():
            return Path(self._runtime_dir)
        base = Path(tempfile.mkdtemp(prefix="local-llm-runner-"))
        os.chmod(base, 0o700)
        self._runtime_dir = str(base)
        slots = base / "slots"
        slots.mkdir(mode=0o700, exist_ok=True)
        self._slot_dir = str(slots)
        if self._lock_loopback and self.auth_flag_supported:
            token = secrets.token_hex(24)
            key_path = base / "internal.key"
            fd = os.open(str(key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(token + "\n")
            self._internal_key = token
            self._internal_key_file = str(key_path)
        return base

    def _cleanup_runtime_dir(self):
        if self._runtime_dir:
            shutil.rmtree(self._runtime_dir, ignore_errors=True)
            self._runtime_dir = None
            self._slot_dir = None
            self._internal_key = None
            self._internal_key_file = None

    def internal_headers(self):
        if self._internal_key:
            return {"Authorization": f"Bearer {self._internal_key}"}
        return {}

    def _build_command(self, model, preset, context, threads, layers, parallel):
        model_id = model["id"]
        command = [
            self.binary,
            "--model", model_id,
            "--host", LOOPBACK,
            "--port", str(self.port),
            "--ctx-size", str(context),
            "--parallel", str(parallel),
            "--fit", "off",
            "--jinja",
        ]
        if re.search(rb"(?m)^\s*(?:-[a-z]+,\s+)?--ui[\s,]", self.help_text):
            command.append("--ui")
        if b"--no-ui-mcp-proxy" in self.help_text:
            command.append("--no-ui-mcp-proxy")
        if b"--slots" in self.help_text:
            command.append("--slots")
        if self.metrics_supported:
            command.append("--metrics")
        if b"--no-cors-credentials" in self.help_text:
            command.append("--no-cors-credentials")
        if b"--cors-origins" in self.help_text:
            command.extend(["--cors-origins", f"{self.url},http://localhost:{self.port}"])
        if self.slot_actions_supported and self._slot_dir:
            command.extend(["--slot-save-path", self._slot_dir])
        if self._internal_key_file:
            command.extend(["--api-key-file", self._internal_key_file])
        if parallel > 1 and self.kv_unified_supported:
            command.append("--kv-unified")

        if preset == "qwen4-64k":
            command.extend([
                "--alias", "qwen4-35b-a3b",
                "--threads", "6",
                "--threads-batch", "8",
                "--gpu-layers", "all",
                "--cpu-moe",
                "-ot", "per_layer_token_embd=CPU",
                "--load-mode", "none",
                "--lazy-mode", "on",
                "--no-repack",
                "--no-host",
                "--no-op-offload",
                "--moe-cache-mib", str(PRESETS["qwen4-64k"]["cache_mib"]),
                "--moe-cache-cpu-share", "0.98",
                "--batch-size", "1024",
                "--ubatch-size", "128",
                "--flash-attn", "on",
                "--cache-type-k", "q4_0",
                "--cache-type-v", "q4_0",
                "--cache-ram", "0",
                "--ctx-checkpoints", "2",
                "--poll", "100",
            ])
            draft = Path(model_id).with_name(QWEN4_DFLASH_Q4)
            if draft.is_file():
                command.extend([
                    "-md", str(draft),
                    "-ngld", "all",
                    "--spec-type", "ngram-mod,draft-dflash2",
                    "--spec-ngram-mod-n-match", "12",
                    "--spec-ngram-mod-n-min", "2",
                    "--spec-ngram-mod-n-max", "7",
                    "--spec-draft-n-max", "3",
                    "--spec-draft-p-min", "0.30",
                    "--spec-draft-n-ubatch", "32",
                ])
            else:
                command.extend([
                    "--spec-type", "ngram-mod",
                    "--spec-ngram-mod-n-match", "12",
                    "--spec-ngram-mod-n-min", "2",
                    "--spec-ngram-mod-n-max", "7",
                ])
        elif preset in ("ornith-q5-16k", "ornith-q5-64k"):
            cache_mib = PRESETS[preset]["cache_mib"]
            command.extend([
                "--alias", model["name"],
                "--threads", str(threads),
                "--gpu-layers", str(layers),
                "--device", "Vulkan0",
                "--flash-attn", "on",
                "--cache-type-k", "q4_0",
                "--cache-type-v", "q4_0",
                "--n-cpu-moe", "40",
                "--no-op-offload",
                "--load-mode", "mmap",
                "--no-host",
                "--no-repack",
                "--batch-size", "2048",
                "--ubatch-size", "128",
                "--cache-ram", "0",
                "--no-mmproj",
                "--offline",
                "--ctx-checkpoints", "0",
                "--no-context-shift",
                "--no-cache-idle-slots",
                "--spec-type", "none",
                "--reasoning", "off",
                "--perf",
                "--moe-cache-mib", str(cache_mib),
                "--moe-cache-cpu-share", "0.75",
            ])
        else:
            command.extend([
                "--alias", model["name"],
                "--threads", str(threads),
                "--gpu-layers", str(layers),
            ])
            if layers == 0:
                command.extend(["--device", "none", "--no-op-offload"])
        return command

    def start(self, params):
        model_id = params.get("model")
        model = next((m for m in model_catalog(self.roots) if m["id"] == model_id), None)
        if model is None:
            raise ValueError("Choose a GGUF from the model library.")
        preset = params.get("preset", "")
        if not isinstance(preset, str) or (preset and preset not in PRESETS):
            raise ValueError("Choose a supported launch preset.")
        if preset:
            spec = PRESETS[preset]
            if not self.preset_supported or Path(model_id).name != spec["model"]:
                raise ValueError(f"Preset '{preset}' requires {spec['model']} and an expert-cache llama.cpp build.")
            context = spec["context"]
            threads = min(6 if preset == "qwen4-64k" else 4, os.cpu_count() or 1)
            layers = 99
            parallel = params.get("parallel", 1)
            if parallel is None:
                parallel = 1
        else:
            context = params.get("context")
            threads = params.get("threads")
            layers = params.get("layers")
            parallel = params.get("parallel", 1)
        if type(context) is not int or not 256 <= context <= 262144:
            raise ValueError("Enter a context size between 256 and 262144.")
        if type(threads) is not int or not 1 <= threads <= (os.cpu_count() or 1):
            raise ValueError("Enter a thread count within the available CPU threads.")
        if type(layers) is not int or not 0 <= layers <= 999:
            raise ValueError("Enter a GPU layer count between 0 and 999.")
        if type(parallel) is not int or not 1 <= parallel <= 8:
            raise ValueError("Enter a parallel slot count between 1 and 8.")
        if not self.binary:
            raise ValueError("llama-server was not found. Start the monitor with --llama-server.")
        with self.lock:
            if self.closed or (self.process and self.process.poll() is None):
                raise ValueError("The runner is already busy.")
            with socket.socket() as probe:
                try:
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    probe.bind((LOOPBACK, self.port))
                except OSError as exc:
                    raise ValueError(f"Model port {self.port} is already in use.") from exc
            self._ensure_runtime_dir()
            command = self._build_command(model, preset, context, threads, layers, parallel)
            env = llama_env(self.binary)
            try:
                child = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, env=env, start_new_session=True,
                )
            except OSError as exc:
                raise ValueError(f"Could not launch llama-server. {exc.strerror}.") from exc
            self.process = child
            self.model = model["name"]
            self.preset = preset
            self.context = context
            self.parallel = parallel
            self.state = "loading"
            self.exit_code = None
            self.stop_deadline = None
            self.logs = deque(maxlen=160)
            Thread(target=collect_logs, args=(child.stdout, self.logs), daemon=True).start()

    def _upstream_request(self, method, path, timeout=1.5):
        connection = HTTPConnection(LOOPBACK, self.port, timeout=timeout)
        try:
            headers = self.internal_headers()
            if method == "POST":
                headers["Content-Length"] = "0"
            connection.request(method, path, headers=headers)
            response = connection.getresponse()
            body = response.read(262144)
            return response.status, body
        finally:
            connection.close()

    def refresh(self):
        with self.lock:
            if self.process is None:
                return
            code = self.process.poll()
            if code is not None:
                self.exit_code = code
                self.state = "idle" if self.state == "stopping" else "failed"
                self.process = None
            elif self.state == "stopping":
                if time.monotonic() >= self.stop_deadline:
                    self.process.kill()
            else:
                try:
                    status, body = self._upstream_request("GET", "/health", timeout=0.4)
                    data = json.loads(body) if status == 200 else None
                    ready = isinstance(data, dict) and data.get("status") == "ok"
                    self.state = "ready" if ready else "loading"
                except (OSError, ValueError, HTTPException):
                    self.state = "loading"

    def slots_snapshot(self):
        with self.lock:
            state = self.state
            model = self.model
            configured_ctx = self.context
            erase_supported = self.slot_actions_supported
        if state != "ready":
            return {
                "available": False,
                "state": state,
                "model": model,
                "slot_erase_supported": erase_supported,
                "total_slots": 0,
                "active_slots": 0,
                "idle_slots": 0,
                "total_ctx": configured_ctx or 0,
                "used_tokens": 0,
                "usage_pct": 0.0,
                "metrics": {},
                "slots": [],
            }
        raw_slots = []
        props = {}
        metrics = {}
        try:
            status, body = self._upstream_request("GET", "/slots", timeout=1.5)
            if status == 200:
                parsed = json.loads(body)
                if isinstance(parsed, list):
                    raw_slots = parsed
        except (OSError, ValueError, HTTPException):
            pass
        try:
            status, body = self._upstream_request("GET", "/props", timeout=1.0)
            if status == 200:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    props = parsed
        except (OSError, ValueError, HTTPException):
            pass
        if self.metrics_supported:
            try:
                status, body = self._upstream_request("GET", "/metrics", timeout=1.0)
                if status == 200:
                    metrics = parse_prometheus_metrics(body.decode("utf-8", errors="replace"))
            except (OSError, HTTPException):
                pass

        slots = []
        total_ctx = 0
        used_tokens = 0
        active_slots = 0
        for item in raw_slots:
            if not isinstance(item, dict):
                continue
            slot_id = item.get("id")
            n_ctx = item.get("n_ctx") or 0
            # llama-server reports cached/processed prompt tokens on the slot
            cached = item.get("n_prompt_tokens") or 0
            next_tok = item.get("next_token")
            n_decoded = 0
            n_remain = -1
            if isinstance(next_tok, list) and next_tok and isinstance(next_tok[0], dict):
                n_decoded = next_tok[0].get("n_decoded") or 0
                n_remain = next_tok[0].get("n_remain", -1)
            is_processing = bool(item.get("is_processing"))
            if is_processing:
                active_slots += 1
            total_ctx += n_ctx
            used_tokens += cached
            params = item.get("params") if isinstance(item.get("params"), dict) else {}
            slots.append({
                "id": slot_id,
                "n_ctx": n_ctx,
                "cached_tokens": cached,
                "usage_pct": round(100 * cached / n_ctx, 1) if n_ctx else 0.0,
                "is_processing": is_processing,
                "speculative": bool(item.get("speculative")),
                "id_task": item.get("id_task"),
                "n_decoded": n_decoded,
                "n_remain": n_remain,
                "temperature": params.get("temperature"),
                "stream": params.get("stream"),
            })

        return {
            "available": True,
            "state": state,
            "model": props.get("model_alias") or model,
            "slot_erase_supported": erase_supported,
            "total_slots": len(slots),
            "active_slots": active_slots,
            "idle_slots": max(0, len(slots) - active_slots),
            "total_ctx": total_ctx,
            "used_tokens": used_tokens,
            "usage_pct": round(100 * used_tokens / total_ctx, 1) if total_ctx else 0.0,
            "metrics": metrics,
            "slots": slots,
        }

    def erase_slot(self, slot_id):
        if type(slot_id) is not int or slot_id < 0:
            raise ValueError("Invalid slot ID.")
        snap = self.slots_snapshot()
        if not snap["available"]:
            raise ValueError("Model server is not ready.")
        if not self.slot_actions_supported:
            raise ValueError("This llama-server build does not support slot erase.")
        target = next((s for s in snap["slots"] if s["id"] == slot_id), None)
        if target is None:
            raise LookupError(f"Slot {slot_id} was not found.")
        if target["is_processing"]:
            raise RuntimeError(f"Slot {slot_id} is currently generating. Wait until idle before clearing.")
        try:
            status, body = self._upstream_request("POST", f"/slots/{slot_id}?action=erase", timeout=5.0)
        except (OSError, HTTPException) as exc:
            raise ValueError("Could not reach llama-server to clear slot.") from exc
        if status != 200:
            message = "Failed to erase slot context."
            try:
                err = json.loads(body)
                if isinstance(err, dict):
                    inner = err.get("error")
                    if isinstance(inner, dict) and inner.get("message"):
                        message = str(inner["message"])
                    elif isinstance(inner, str):
                        message = inner
            except ValueError:
                pass
            raise ValueError(message)
        try:
            result = json.loads(body)
        except ValueError:
            result = {"id_slot": slot_id, "n_erased": target["cached_tokens"]}
        return {
            "id_slot": result.get("id_slot", slot_id),
            "n_erased": result.get("n_erased", target["cached_tokens"]),
        }

    def erase_all_idle(self):
        snap = self.slots_snapshot()
        if not snap["available"]:
            raise ValueError("Model server is not ready.")
        cleared = []
        skipped_busy = []
        total_erased = 0
        for slot in snap["slots"]:
            if slot["is_processing"]:
                skipped_busy.append(slot["id"])
                continue
            res = self.erase_slot(slot["id"])
            cleared.append(res)
            total_erased += res["n_erased"]
        return {
            "cleared": cleared,
            "skipped_busy": skipped_busy,
            "total_erased": total_erased,
        }

    def stop(self):
        with self.lock:
            if self.process and self.process.poll() is None and self.state != "stopping":
                self.state = "stopping"
                self.process.terminate()
                self.stop_deadline = time.monotonic() + 4

    def close(self):
        with self.lock:
            self.closed = True
        self.stop()
        with self.lock:
            if self.process:
                try:
                    self.process.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
        self._cleanup_runtime_dir()

    def status(self):
        with self.lock:
            return {
                "state": self.state,
                "model": self.model,
                "preset": self.preset,
                "context": self.context,
                "parallel": self.parallel,
                "pid": self.process.pid if self.process else None,
                "exit_code": self.exit_code,
                "url": self.url,
                "binary": bool(self.binary),
                "preset_supported": self.preset_supported,
                "slot_erase_supported": self.slot_actions_supported,
                "kv_unified_supported": self.kv_unified_supported,
                "logs": b"".join(self.logs.copy())[-40000:].decode(errors="replace"),
            }


class Monitor(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, port, runner, tailnet_host=None, tailnet_ip=None, api_base_url=None, key_store=None):
        super().__init__((LOOPBACK, port), Handler)
        self.port = port
        self.runner = runner
        self.key_store = key_store
        self.activity = ActivityLog()
        self.origins = {f"{host}:{port}": f"http://{host}:{port}" for host in (LOOPBACK, "localhost")}
        self.runtime_urls = {}
        self.model_hosts = set()
        if tailnet_host:
            # Primary clean single-domain HTTPS entry (Tailscale Serve on 443)
            self.origins[tailnet_host] = f"https://{tailnet_host}"
            self.origins[f"{tailnet_host}:443"] = f"https://{tailnet_host}"
            # Legacy explicit-port HTTPS Serve compatibility
            dashboard = f"{tailnet_host}:{port}"
            model = f"{tailnet_host}:{runner.port}"
            self.origins[dashboard] = f"https://{dashboard}"
            self.origins[model] = f"https://{model}"
            self.runtime_urls[dashboard] = self.origins[model]
            self.model_hosts.add(model)
        if tailnet_ip:
            dashboard = f"{tailnet_ip}:{TAILNET_HTTP_DASHBOARD}"
            model = f"{tailnet_ip}:{TAILNET_HTTP_MODEL}"
            self.origins[dashboard] = f"http://{dashboard}"
            self.origins[model] = f"http://{model}"
            self.runtime_urls[dashboard] = self.origins[model]
            self.model_hosts.add(model)
        self.telemetry = Telemetry()
        self.snapshot = self.telemetry.sample()
        self.slots_cache = self.runner.slots_snapshot()
        self.stopped = Event()
        self.chat_api = {"base_url": api_base_url, "model": None, "checked": False} if api_base_url else None

    def sample_forever(self):
        next_api_check = 0
        while not self.stopped.wait(INTERVAL):
            self.snapshot = self.telemetry.sample()
            self.runner.refresh()
            self.slots_cache = self.runner.slots_snapshot()
            if self.chat_api and time.monotonic() >= next_api_check:
                base_url = self.chat_api["base_url"]
                self.chat_api = {"base_url": base_url, "model": active_api_model(base_url), "checked": True}
                next_api_check = time.monotonic() + 15


def detect_client_source(headers, route):
    if route.startswith("/llama"):
        return "LlamaUI"
    for name in ("X-Client", "X-Title", "HTTP-Referer"):
        val = headers.get(name)
        if val:
            return val.strip()[:48]
    ua = (headers.get("User-Agent") or "").strip()
    if not ua:
        return "API client"
    token = ua.split()[0][:48]
    return token


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *_):
        pass

    def _is_https(self):
        return self.headers.get("X-Forwarded-Proto") == "https"

    def _origin_base(self):
        host = self.headers.get("Host") or f"{LOOPBACK}:{self.server.port}"
        return self.server.origins.get(host, f"http://{host}")

    def reply(self, content, content_type, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", len(content))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
        )
        if extra_headers:
            for k, v in extra_headers:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def redirect(self, location, status=302):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def json(self, data, status=200, extra_headers=None):
        self.reply(json.dumps(data).encode("utf-8"), "application/json", status, extra_headers=extra_headers)

    def _session_cookie_header(self, token):
        parts = [f"{AUTH_COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Strict"]
        if self._is_https():
            parts.append("Secure")
        return ("Set-Cookie", "; ".join(parts))

    def _clear_cookie_header(self):
        parts = [f"{AUTH_COOKIE}=", "Path=/", "Max-Age=0", "HttpOnly", "SameSite=Strict"]
        if self._is_https():
            parts.append("Secure")
        return ("Set-Cookie", "; ".join(parts))

    def _bearer_token(self):
        auth = self.headers.get("Authorization") or ""
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        api_key = self.headers.get("X-Api-Key")
        if api_key:
            return api_key.strip()
        return None

    def is_authenticated(self):
        store = getattr(self.server, "key_store", None)
        if store is None:
            return True
        if store.verify(self._bearer_token()):
            return True
        if store.verify_cookie(self.headers.get("Cookie")):
            return True
        return False

    def check_origin(self):
        origin = self.server.origins.get(self.headers.get("Host"))
        if origin is None:
            self.json({"error": "Use the configured dashboard address."}, 403)
            return False
        if origin.startswith("https://") and self.headers.get("X-Forwarded-Proto") != "https":
            self.json({"error": "Use the dashboard HTTPS address."}, 403)
            return False
        if self.headers.get("Origin") not in (None, origin):
            self.json({"error": "The request must come from the same origin."}, 403)
            return False
        return True

    def runner_status(self):
        status = self.server.runner.status()
        base = self._origin_base().rstrip("/")
        status["url"] = base + "/llama/"
        status["api_base_url"] = base + "/v1"
        status["dashboard_url"] = base + "/dashboard"
        status["context_url"] = base + "/dashboard/context"
        status["auth_required"] = getattr(self.server, "key_store", None) is not None
        return status

    def _read_request_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            chunks = []
            total = 0
            while True:
                line = self.rfile.readline(128)
                if not line:
                    raise ValueError("Truncated chunked body.")
                size_str = line.split(b";", 1)[0].strip()
                size = int(size_str, 16)
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(128)
                        if trailer in (b"", b"\r\n", b"\n"):
                            break
                    break
                total += size
                if total > MAX_PROXY_BODY:
                    raise OverflowError("Request body exceeds 16 MiB limit.")
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError("Incomplete chunk.")
                chunks.append(data)
                self.rfile.read(2)  # trailing CRLF
            return b"".join(chunks)
        length = self.headers.get("Content-Length", "0")
        if not length.isascii() or not length.isdecimal() or len(length) > 15:
            raise ValueError("Invalid Content-Length.")
        size = int(length)
        if size > MAX_PROXY_BODY:
            raise OverflowError("Request body exceeds 16 MiB limit.")
        return self.rfile.read(size) if size else b""

    def proxy_model(self, upstream_path=None, track_route=None):
        if upstream_path is None:
            upstream_path = self.path
        if self.command in ("POST", "PUT", "PATCH"):
            try:
                body = self._read_request_body()
            except OverflowError as exc:
                self.json({"error": str(exc)}, 413)
                return
            except ValueError as exc:
                self.json({"error": str(exc)}, 400)
                return
        else:
            body = b""

        activity_entry = None
        if track_route and self.command == "POST" and any(
            track_route.endswith(suffix)
            for suffix in ("/chat/completions", "/completions", "/responses", "/completion")
        ):
            activity_entry = self.server.activity.start(
                track_route, detect_client_source(self.headers, track_route),
            )

        upstream = HTTPConnection(LOOPBACK, self.server.runner.port, timeout=600)
        status_code = 503
        try:
            upstream.putrequest(self.command, upstream_path, skip_accept_encoding=True)
            for name in ("Accept", "Accept-Encoding", "Content-Type"):
                if name in self.headers:
                    upstream.putheader(name, self.headers[name])
            internal_headers = self.server.runner.internal_headers()
            if internal_headers:
                for k, v in internal_headers.items():
                    upstream.putheader(k, v)
            else:
                for name in ("Authorization", "X-Api-Key"):
                    if name in self.headers:
                        upstream.putheader(name, self.headers[name])
            if body or self.command in ("POST", "PUT", "PATCH"):
                upstream.putheader("Content-Length", str(len(body)))
            upstream.endheaders()
            if body:
                upstream.send(body)
            response = upstream.getresponse()
            status_code = response.status
        except (OSError, HTTPException):
            upstream.close()
            if activity_entry:
                self.server.activity.finish(activity_entry, 503)
            self.json({"error": "The model server is unavailable. Check the GGUF runner."}, 503)
            return
        try:
            self.send_response(response.status)
            self.send_header("Connection", "close")
            self.send_header("Referrer-Policy", "no-referrer")
            for name in ("Content-Type", "Content-Encoding", "Cache-Control", "Location", "ETag"):
                if name in response.headers:
                    self.send_header(name, response.headers[name])
            self.end_headers()
            if self.command != "HEAD":
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except (OSError, HTTPException):
            pass
        finally:
            upstream.close()
            if activity_entry:
                self.server.activity.finish(activity_entry, status_code)

    def _read_json_body(self, max_size=8192):
        if self.headers.get_content_type() != "application/json":
            self.json({"error": "Use an application/json request."}, 415)
            return None
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 1 <= size <= max_size:
                raise ValueError
            params = json.loads(self.rfile.read(size))
            if not isinstance(params, dict):
                raise ValueError
            return params
        except (ValueError, TimeoutError):
            self.json({"error": "Invalid request body."}, 400)
            return None

    def _require_auth_or_401(self, openai_format=False, allow_html_redirect=False):
        if self.is_authenticated():
            return True
        if allow_html_redirect and "text/html" in (self.headers.get("Accept") or ""):
            self.redirect("/dashboard?next=" + quote(self.path, safe="/"))
            return False
        headers = [("WWW-Authenticate", "Bearer")]
        if openai_format:
            self.json(
                {"error": {"message": "Invalid or missing API key.", "type": "authentication_error"}},
                401,
                extra_headers=headers,
            )
        else:
            self.json({"error": "API key required."}, 401, extra_headers=headers)
        return False

    def _split_path(self):
        parsed = urlsplit(self.path)
        return parsed.path, parsed.query

    def _handle_proxy_routes(self, path, query):
        qs = f"?{query}" if query else ""
        if path == "/v1" or path.startswith("/v1/"):
            if not self._require_auth_or_401(openai_format=True):
                return True
            self.proxy_model(upstream_path=path + qs, track_route=path)
            return True
        if path == "/llama":
            self.redirect("/llama/" + qs)
            return True
        if path.startswith("/llama/"):
            is_html_nav = self.command == "GET" and path == "/llama/"
            if not self._require_auth_or_401(openai_format=True, allow_html_redirect=is_html_nav):
                return True
            stripped = path[len("/llama"):] or "/"
            self.proxy_model(upstream_path=stripped + qs, track_route=path)
            return True
        return False

    def do_GET(self):
        if not self.check_origin():
            return
        if self.headers["Host"] in self.server.model_hosts:
            if not self._require_auth_or_401(openai_format=True):
                return
            self.proxy_model()
            return
        path, query = self._split_path()
        if self._handle_proxy_routes(path, query):
            return
        if path == "/":
            self.redirect("/dashboard")
            return
        if path in ASSETS:
            filename, content_type = ASSETS[path]
            self.reply((STATIC / filename).read_bytes(), content_type)
            return
        if path == "/dashboard/api/auth":
            self.json({
                "auth_required": self.server.key_store is not None,
                "authenticated": self.is_authenticated(),
            })
            return
        if path in ("/dashboard/api/live", "/api/live"):
            if not self._require_auth_or_401():
                return
            self.json({
                **self.server.snapshot,
                "runner": self.runner_status(),
                "chat_api": self.server.chat_api,
                "context": self.server.slots_cache,
                "key": self.server.key_store.info() if self.server.key_store else None,
            })
            return
        if path in ("/dashboard/api/models", "/api/models"):
            if not self._require_auth_or_401():
                return
            self.json(model_catalog(self.server.runner.roots))
            return
        if path == "/dashboard/api/slots":
            if not self._require_auth_or_401():
                return
            snap = self.server.runner.slots_snapshot()
            self.server.slots_cache = snap
            self.json({**snap, "activity": self.server.activity.snapshot()})
            return
        if path == "/dashboard/api/key":
            if not self._require_auth_or_401():
                return
            if not self.server.key_store:
                self.json({"configured": False, "masked": "", "path": None})
            else:
                self.json(self.server.key_store.info())
            return
        self.json({"error": "Page not found."}, 404)

    def do_POST(self):
        if not self.check_origin():
            return
        if self.headers["Host"] in self.server.model_hosts:
            if not self._require_auth_or_401(openai_format=True):
                return
            self.proxy_model()
            return
        path, query = self._split_path()
        if self._handle_proxy_routes(path, query):
            return

        if path == "/dashboard/api/auth":
            if self.server.key_store is None:
                self.json({"authenticated": True, "auth_required": False})
                return
            params = self._read_json_body(2048)
            if params is None:
                return
            candidate = params.get("key")
            if not self.server.key_store.verify(candidate):
                self.json({"error": "Invalid API key."}, 401)
                return
            token = self.server.key_store.cookie_token()
            self.json(
                {"authenticated": True, "auth_required": True},
                extra_headers=[self._session_cookie_header(token)],
            )
            return

        if path == "/dashboard/api/logout":
            self.json({"authenticated": False}, extra_headers=[self._clear_cookie_header()])
            return

        if not self._require_auth_or_401():
            return

        if path in ("/dashboard/api/start", "/api/start", "/dashboard/api/stop", "/api/stop"):
            params = self._read_json_body()
            if params is None:
                return
            runner = self.server.runner
            try:
                if path.endswith("/start"):
                    runner.start(params)
                else:
                    runner.stop()
            except ValueError as exc:
                self.json({"error": str(exc)}, 400)
                return
            self.json(self.runner_status())
            return

        if path == "/dashboard/api/slots/clear-all":
            try:
                result = self.server.runner.erase_all_idle()
            except ValueError as exc:
                self.json({"error": str(exc)}, 400)
                return
            snap = self.server.runner.slots_snapshot()
            self.server.slots_cache = snap
            self.json({**result, "context": snap})
            return

        match = re.fullmatch(r"/dashboard/api/slots/(\d+)/clear", path)
        if match:
            slot_id = int(match.group(1))
            try:
                result = self.server.runner.erase_slot(slot_id)
            except LookupError as exc:
                self.json({"error": str(exc)}, 404)
                return
            except RuntimeError as exc:
                self.json({"error": str(exc)}, 409)
                return
            except ValueError as exc:
                self.json({"error": str(exc)}, 400)
                return
            snap = self.server.runner.slots_snapshot()
            self.server.slots_cache = snap
            self.json({**result, "context": snap})
            return

        if path == "/dashboard/api/key":
            if not self.server.key_store:
                self.json({"error": "API key authentication is not enabled. Start with --api-key-file."}, 400)
                return
            params = self._read_json_body(2048)
            if params is None:
                return
            try:
                if params.get("generate"):
                    new_key = self.server.key_store.generate()
                else:
                    new_key = self.server.key_store.update(params.get("key", ""))
            except (ValueError, OSError) as exc:
                self.json({"error": str(exc)}, 400)
                return
            token = self.server.key_store.cookie_token()
            self.json(
                {**self.server.key_store.info(), "key": new_key},
                extra_headers=[self._session_cookie_header(token)],
            )
            return

        self.json({"error": "Page not found."}, 404)

    def do_DELETE(self):
        if not self.check_origin():
            return
        path, query = self._split_path()
        if path.startswith("/llama/"):
            if not self._require_auth_or_401(openai_format=True):
                return
            qs = f"?{query}" if query else ""
            self.proxy_model(upstream_path=(path[len("/llama"):] or "/") + qs)
            return
        self.send_error(405)

    def do_HEAD(self):
        if not self.check_origin():
            return
        if self.headers["Host"] in self.server.model_hosts:
            if not self._require_auth_or_401(openai_format=True):
                return
            self.proxy_model()
            return
        path, query = self._split_path()
        if self._handle_proxy_routes(path, query):
            return
        if path in ASSETS:
            filename, content_type = ASSETS[path]
            self.reply((STATIC / filename).read_bytes(), content_type)
        else:
            self.send_error(405)

    def do_OPTIONS(self):
        if not self.check_origin():
            return
        path, query = self._split_path()
        if path == "/v1" or path.startswith("/v1/") or path.startswith("/llama/"):
            self.send_response(204)
            self.send_header("Allow", "GET, POST, HEAD, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_error(405)


def port_number(value):
    port = int(value)
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("choose a port between 1024 and 65535")
    return port


def api_base_url(value):
    try:
        url = urlsplit(value.rstrip("/"))
        if (
            url.scheme in ("http", "https") and url.hostname and url.username is None
            and url.path.endswith("/v1") and not url.query and not url.fragment
            and url.port != 0
        ):
            return url.geturl()
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("enter an HTTP or HTTPS base URL ending in /v1 with no credentials")


def autostart_model(runner, roots, preset):
    spec = PRESETS[preset]
    matches = [m for m in model_catalog(roots) if Path(m["id"]).name == spec["model"]]
    try:
        if len(matches) != 1:
            raise ValueError(f"Autostart requires exactly one {spec['model']} in the model library.")
        runner.start({"model": matches[0]["id"], "preset": preset})
    except ValueError as exc:
        runner.state = "failed"
        runner.logs.append((str(exc) + "\n").encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=port_number, default=8790)
    parser.add_argument("--model-port", type=port_number, default=8791)
    parser.add_argument("--models-dir", action="append", default=[], type=Path,
                        help="additional GGUF directory, repeatable")
    parser.add_argument("--llama-server", help="path to the llama-server executable")
    parser.add_argument("--api-key-file", "--model-key-file", dest="api_key_file", type=Path,
                        help="single API key file protecting /dashboard, /llama, and /v1")
    parser.add_argument("--autostart-preset", choices=sorted(PRESETS),
                        help="launch this preset when the dashboard starts")
    parser.add_argument("--tailnet-host", help="MagicDNS hostname for HTTPS via Tailscale Serve")
    parser.add_argument("--tailnet-ip", type=IPv4Address,
                        help="Tailscale IPv4 for direct access on TCP ports 8789 and 8788")
    parser.add_argument("--api-base-url", type=api_base_url,
                        help="URL for an existing no-key OpenAI-compatible server to display on the dashboard")
    args = parser.parse_args()
    if args.model_port == args.port:
        parser.error("the dashboard and model ports must be different")
    if args.tailnet_host:
        args.tailnet_host = args.tailnet_host.rstrip(".").lower()
        if not re.fullmatch(r"(?:[a-z0-9-]+\.)+ts\.net", args.tailnet_host):
            parser.error("--tailnet-host must be a .ts.net DNS hostname")
    if args.tailnet_ip:
        if args.tailnet_ip not in IPv4Network("100.64.0.0/10"):
            parser.error("--tailnet-ip must be a Tailscale IPv4 address")
        if args.tailnet_host and {args.port, args.model_port} & {TAILNET_HTTP_DASHBOARD, TAILNET_HTTP_MODEL}:
            parser.error("the two direct TCP ports must differ from the HTTPS Serve ports")

    key_store = None
    if args.api_key_file:
        key_store = KeyStore(args.api_key_file)
        if not key_store.current():
            parser.error(f"API key file {key_store.path} must exist and contain a key")

    roots = list(dict.fromkeys(p.expanduser().resolve() for p in [Path.home() / "models", *args.models_dir]))
    runner = Runner(find_llama(args.llama_server), args.model_port, roots, lock_loopback=key_store is not None)

    def shutdown(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, shutdown)
    with Monitor(args.port, runner, args.tailnet_host, args.tailnet_ip, args.api_base_url, key_store=key_store) as monitor:
        if args.autostart_preset:
            autostart_model(runner, roots, args.autostart_preset)
        print(f"Dashboard: http://{LOOPBACK}:{args.port}/dashboard", flush=True)
        print(f"Context:   http://{LOOPBACK}:{args.port}/dashboard/context", flush=True)
        print(f"Llama UI:  http://{LOOPBACK}:{args.port}/llama/", flush=True)
        print(f"API:       http://{LOOPBACK}:{args.port}/v1", flush=True)
        Thread(target=monitor.sample_forever, daemon=True).start()
        try:
            monitor.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            monitor.stopped.set()
            runner.close()


if __name__ == "__main__":
    main()

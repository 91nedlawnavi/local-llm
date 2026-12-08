#!/usr/bin/env python3
"""Apples-to-apples 64K benchmark harness matching Codex's probe.py workloads."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


PROMPTS = {
    "code": "Write a complete, typed Python implementation of an LRU cache with get, put, eviction, a linked list, and a small unittest suite. Output code only.",
    "prose": "Explain why the sky is blue, why sunsets look red, and why clouds look white. Use familiar examples and at least five paragraphs.",
}
_sample_code = "\n".join(
    f"def station_{i:02d}(value: float) -> float:\n"
    f"    return round(value * {1 + i/100:.2f}, 2)\n"
    for i in range(28)
)
PROMPTS["edit"] = (
    "Rewrite this entire Python module exactly. Change only the rounding precision in "
    "station_19 from 2 to 3. Keep the blank lines and every other function unchanged. "
    "Output the complete module as code only.\n\n" + _sample_code
)
PROMPTS["long"] = (
    "Here are inventory records produced by a simulation.\n"
    + "".join(
        f"Item {i:03}: the warehouse recorded {10+i%23} units of category {i%7} and moved {i%11} units to the dispatch shelf.\n"
        for i in range(40)
    )
    + "\nExplain how to design a Python inventory reconciliation program for these records, including data structures, edge cases, and examples."
)
PROMPTS["sustained"] = (
    "Write a long, complete Python module for a typed in-memory library catalogue. "
    "Implement books, patrons, loans, search, holds, validation, and a thorough unittest suite. "
    "Respond with code only."
)


def read_fields(path, keys):
    out = {}
    try:
        for line in Path(path).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                k = parts[0].rstrip(":")
                if k in keys:
                    out[k] = int(parts[1])
    except OSError:
        pass
    return out


def sample_proc(pid, vram_path):
    proc = Path(f"/proc/{pid}")
    evicted = 0
    try:
        for fd in (proc / "fdinfo").iterdir():
            try:
                for line in fd.read_text().splitlines():
                    if line.startswith("amd-evicted-vram:"):
                        evicted += int(line.split()[1])
            except OSError:
                pass
    except OSError:
        pass
    d = {
        **read_fields(proc / "io", {"read_bytes"}),
        **read_fields(proc / "status", {"VmRSS", "VmSwap"}),
        **read_fields("/proc/meminfo", {"MemAvailable"}),
        "vram": int(vram_path.read_text()) if vram_path.exists() else 0,
        "evicted_kib": evicted,
    }
    return d


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--port", type=int, default=18891)
    p.add_argument("--tokens", type=int, default=128)
    p.add_argument("--workloads", nargs="+", default=["code", "prose", "edit"])
    p.add_argument("--env", action="append", default=[])
    p.add_argument("--timeout", type=int, default=240)
    p.add_argument("--startup-timeout", type=int, default=240)
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    args = p.parse_args()

    cmd = args.cmd
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        p.error("missing command after --")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"{args.name}.server.log"
    vram_path = Path("/sys/class/drm/card0/device/mem_info_vram_used")
    opener = build_opener(ProxyHandler({}))

    env = os.environ.copy()
    for kv in args.env:
        k, v = kv.split("=", 1)
        env[k] = v

    with log_path.open("w") as logf:
        t0 = time.monotonic()
        proc = subprocess.Popen(cmd, stdout=logf, stderr=logf, env=env)
        try:
            ready = False
            for _ in range(args.startup_timeout):
                if proc.poll() is not None:
                    raise RuntimeError(f"{args.name}: exited early with code {proc.returncode}")
                try:
                    with opener.open(f"http://127.0.0.1:{args.port}/health", timeout=2) as r:
                        if r.status == 200 and json.load(r).get("status") == "ok":
                            ready = True
                            break
                except (OSError, HTTPError, URLError, ValueError):
                    pass
                time.sleep(1)
            if not ready:
                raise RuntimeError(f"{args.name}: startup timeout")
            load_s = round(time.monotonic() - t0, 2)

            rows = []
            for idx, kind in enumerate(args.workloads):
                n_pred = 256 if kind == "sustained" else (48 if kind == "long" else args.tokens)
                prompt = f"<|im_start|>user\n{PROMPTS[kind]}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"
                req = Request(
                    f"http://127.0.0.1:{args.port}/completion",
                    data=json.dumps({
                        "prompt": prompt,
                        "n_predict": n_pred,
                        "temperature": 0,
                        "stream": True,
                        "cache_prompt": False,
                    }).encode(),
                    headers={"Content-Type": "application/json"},
                )
                samples = [sample_proc(proc.pid, vram_path)]
                stop = threading.Event()

                def mon():
                    while not stop.wait(0.2):
                        if proc.poll() is not None:
                            return
                        samples.append(sample_proc(proc.pid, vram_path))

                th = threading.Thread(target=mon, daemon=True)
                th.start()
                req_t0 = time.monotonic()
                first = None
                final = {}
                try:
                    with opener.open(req, timeout=args.timeout) as resp:
                        for line in resp:
                            if not line.startswith(b"data: "):
                                continue
                            data = json.loads(line[6:])
                            if data.get("content") and first is None:
                                first = time.monotonic()
                            if data.get("stop"):
                                final = data
                    samples.append(sample_proc(proc.pid, vram_path))
                finally:
                    stop.set()
                    th.join(timeout=2)

                timing = final.get("timings", {})
                row = {
                    "name": args.name,
                    "load_s": load_s,
                    "workload": kind,
                    "prompt_n": timing.get("prompt_n"),
                    "pp_tps": round(timing.get("prompt_per_second") or 0, 2),
                    "pred_n": timing.get("predicted_n"),
                    "tg_tps": round(timing.get("predicted_per_second") or 0, 2),
                    "draft_n": timing.get("draft_n"),
                    "draft_acc": timing.get("draft_n_accepted"),
                    "ttft_s": round(first - req_t0, 3) if first else None,
                    "wall_s": round(time.monotonic() - req_t0, 3),
                    "read_mib": round((samples[-1].get("read_bytes", 0) - samples[0].get("read_bytes", 0)) / 2**20, 2),
                    "rss_mib": round(max(s.get("VmRSS", 0) for s in samples) / 1024, 1),
                    "swap_mib": round(max(s.get("VmSwap", 0) for s in samples) / 1024, 1),
                    "vram_mib": round(max(s.get("vram", 0) for s in samples) / 2**20, 1),
                    "evict_kib": max(s.get("evicted_kib", 0) for s in samples),
                    "min_avail_mib": round(min(s.get("MemAvailable", 0) for s in samples) / 1024, 1),
                }
                rows.append(row)
                with (out_dir / "results.jsonl").open("a") as rf:
                    rf.write(json.dumps(row) + "\n")
                print(json.dumps(row), flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()

    # Print key server log summary lines (memory, moe_cache, spec stats)
    lines = log_path.read_text(errors="replace").splitlines()
    for ln in lines:
        if any(k in ln for k in ("load_tensors:   ", "MoE cache size", "llama_moe_cache:", "memory breakdown", "Vulkan0 (", "CPU_REPACK", "statistics ")):
            print("LOG:", ln, flush=True)


if __name__ == "__main__":
    main()

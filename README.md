# local-llm

Run GGUF models with [llama.cpp](https://github.com/ggml-org/llama.cpp) on a
single Linux workstation, watch the hardware while they run, and expose an
OpenAI-compatible API on your own network. No cloud, no third-party Python
packages.

## Reference hardware

Everything here is developed and tuned on one modest desktop. Presets and
numbers in the docs are measured on it, so scale expectations accordingly.

| Component | Spec |
| --- | --- |
| CPU | Intel Core i3-10105F, 4 cores / 8 threads, 3.7 GHz |
| RAM | 24 GB DDR4 (23 GiB usable) + 12 GiB swap |
| GPU | Sapphire PULSE AMD Radeon RX 6500 XT (Navi 24), 4 GB VRAM, headless, Vulkan |
| OS | Debian 13 "trixie", Linux 6.12 (amd64) |

With only 4 GB of VRAM, large mixture-of-experts models run with experts held
in system RAM and a small expert cache on the GPU (see the presets below).

## What's inside

- **Dashboard (`/dashboard`)** — live CPU, GPU, RAM, temperature, fan, and
  power readings with two minutes of history, plus inline API key management.
- **Context control (`/dashboard/context`)** — monitor KV cache buildup across
  session slots, track recent harness/API traffic, and clear any idle slot's
  context on demand.
- **GGUF runner** — pick a model from `~/models`, set context, threads, GPU
  layers, and parallel slots, and start or stop one `llama-server` from the
  browser. Includes tuned Vulkan expert-cache presets for Qwen4-35B-A3B Q4_K_M
  (64K + DFlash2) and Ornith 1.5 35B-A3B Q5_K_M (16K speed, 64K context).
- **Unified single-domain routes & singular API key** — `/dashboard`,
  `/dashboard/context`, `/llama/` (LlamaUI), and `/v1` (OpenAI-compatible API)
  share one listener and one hot-reloadable `--api-key-file`.
- **RAPL power sampler** — optional root service that publishes Intel CPU and
  DRAM watts to the unprivileged dashboard.

## Quick start

Requires Python 3.10+ and a `llama-server` build. The monitor looks for
`./llama.cpp/build/bin/llama-server`, then `~/llama.cpp/build/bin/llama-server`,
then `PATH` (override with `--llama-server`).

```sh
git clone https://github.com/ggml-org/llama.cpp
cmake -S llama.cpp -B llama.cpp/build -DGGML_VULKAN=ON   # drop the flag for CPU-only
cmake --build llama.cpp/build --target llama-server -j
python3 monitor/server.py
```

Open <http://127.0.0.1:8790/dashboard>, choose a GGUF, and press **Start model**.
Once ready, open LlamaUI at `/llama/`, monitor KV cache at `/dashboard/context`,
and point any OpenAI-compatible client at `http://127.0.0.1:8790/v1`.

## Qwen4 64K on the RX 6500 XT

The standalone Qwen4-35B-A3B Q4_K_M profile uses a 992 MiB Vulkan expert cache
(`--moe-cache-cpu-share 0.98`), `--poll 100`, Q4_0 K/V, and a Q4_K_M DFlash2 +
n-gram (`--spec-ngram-mod-n-max 7`) drafter. On the reference i3-10105F /
RX 6500 XT 4 GB / 24 GB DDR4 host it reaches 20.7 tok/s on warm code and
validated a 65,000-token prompt with a 14.85 tok/s cached follow-up (zero swap,
zero VRAM eviction). The 8K tuning, OpenBLAS and Civo comparison, follow-up
64K sweep, exact service configuration, and benchmark evidence are in the
[Qwen4 homelab report](reports/qwen4-homelab-2026-12-08/README.md).

## Layout

```
monitor/          dashboard server, telemetry, tests
  static/         index.html, context.html, style.css, app.js, context.js
deploy/
  rapl/           root RAPL power sampler + systemd unit
  nginx/          optional public API proxy template
docs/dashboard.md runner options, Tailscale/SSH access, proxy, RAPL setup
```

## Checks

```sh
python3 -m unittest discover -s monitor
node --check monitor/static/app.js
node --check monitor/static/context.js
python3 -m py_compile monitor/*.py deploy/rapl/*.py
```

## License

MIT. See [LICENSE](LICENSE).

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

- **Dashboard** — live CPU, GPU, RAM, temperature, fan, and power readings
  with two minutes of history.
- **GGUF runner** — pick a model from `~/models`, set context, threads, and GPU
  layers, and start or stop one `llama-server` from the browser. Includes
  Vulkan expert-cache presets for Ornith 1.5 35B-A3B Q5_K_M (16K speed, 64K
  context).
- **API access** — the runner serves a chat UI and `/v1` API on loopback;
  reach it over SSH, Tailscale Serve, or an optional Nginx + Funnel proxy.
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

Open <http://127.0.0.1:8790/>, choose a GGUF, and press **Start model**. Once
it is ready, point any OpenAI-compatible client at `http://127.0.0.1:8791/v1`.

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
  static/         index.html, style.css, app.js
deploy/
  rapl/           root RAPL power sampler + systemd unit
  nginx/          optional public API proxy template
docs/dashboard.md runner options, Tailscale/SSH access, proxy, RAPL setup
```

## Checks

```sh
python3 -m unittest discover -s monitor
node --check monitor/static/app.js
python3 -m py_compile monitor/*.py deploy/rapl/*.py
```

## License

MIT. See [LICENSE](LICENSE).

# Dashboard, context control, runner, and remote access

Run the monitor on the Linux machine whose hardware you want to inspect. Python
3.10+ serves the dashboard without third-party Python packages. Install
`llama-server` to use the GGUF runner. The monitor checks
`~/.local/opt/qwen4-llama-197fb06/llama-server`, `./llama.cpp/build/bin/llama-server`,
`~/llama.cpp/build/bin/llama-server`, and then `PATH`. Use
`--llama-server /path/to/llama-server` to select a specific build.

## Run locally

From the repository root:

```sh
python3 monitor/server.py
```

Or with a singular interchangeable API key protecting all routes:

```sh
python3 monitor/server.py --api-key-file ~/.config/local-llm/api.key
```

The model picker scans `~/models` and supports complete split GGUF models
(sidecar `mmproj`, `dflash2`, and `mtp-` files are kept out of the base model
list and attached automatically by matching presets). Use
`--models-dir /path/to/models` to include another directory.

### Tuned presets

- **`qwen4-64k`** (`Qwen4-35B-A3B-Q4_K_M.gguf` + sibling `Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf`):
  65,536 context tokens, Vulkan hybrid offload, 992 MiB MoE expert cache
  (`--moe-cache-cpu-share 0.98`), Q4_0 KV cache, DFlash2 + n-gram speculative
  decoding, `--poll 100`. Verified at ~3,993 MiB VRAM with 0 KiB eviction and
  0 swap on a headless RX 6500 XT 4 GiB.
- **`ornith-q5-16k` / `ornith-q5-64k`** (`Ornith-1.5-35B-A3B-CRACK-Q5_K_M.gguf`):
  Vulkan MoE expert-cache presets requesting 2,352 MiB (16K) or 2,080 MiB (64K).

Pass `--autostart-preset qwen4-64k` to launch the model automatically when the
dashboard starts (used by headless `homelab-mode inference`).

## Single-host routes

All surfaces are served from one HTTP listener (default `127.0.0.1:8790`),
keeping `llama-server` strictly bound to loopback (`127.0.0.1:8791`):

| Route | Purpose |
| --- | --- |
| `/dashboard` | Hardware telemetry (CPU, GPU, RAM, power, fans), GGUF runner, endpoints, and API key rotation |
| `/dashboard/context` | Live KV cache / slot occupancy monitor, per-slot **Clear context** button, **Clear all idle**, and recent harness/API request activity |
| `/llama/` | Built-in `llama.cpp` LlamaUI chat interface (proxied to loopback `llama-server`) |
| `/v1` | OpenAI-compatible API (`GET /v1/models`, `POST /v1/chat/completions`, etc.) |

Visiting `/` redirects to `/dashboard`.

### Context & KV cache clearing

When `llama-server` supports `--slot-save-path`, the runner automatically creates
a private runtime slot directory so `/dashboard/context` can erase any idle
slot's KV cache via `POST /slots/<id>?action=erase`. Generating slots are guarded
against mid-response erasure (`409 Conflict`).

### Singular API key

When `--api-key-file /path/to/api.key` is provided:

- One key protects `/dashboard`, `/dashboard/context`, `/llama/`, and `/v1/*`.
- Browsers unlock once via the dashboard key gate (`HttpOnly; SameSite=Strict`
  HMAC session cookie); API clients pass `Authorization: Bearer <key>` or
  `X-Api-Key: <key>`.
- Replacing the key (either by editing the file or via the inline key control on
  `/dashboard`) takes effect **immediately across all routes** without reloading
  the model, and invalidates prior browser sessions.
- Loopback `llama-server` is locked down with an ephemeral per-process internal
  key injected only by the monitor proxy.

## Remote access

### SSH

Forward port `8790` from your client and open `http://127.0.0.1:8790/dashboard`:

```sh
ssh -N -L 8790:127.0.0.1:8790 user@192.0.2.10
```

### Tailscale Serve (single persistent domain)

Start the monitor with `--tailnet-host <your-node.ts.net>` so it accepts the
bare HTTPS origin `https://<your-node.ts.net>`:

```sh
tailscale serve --bg --https=443 http://127.0.0.1:8790
```

Then every route lives cleanly on one domain:

- `https://<your-node.ts.net>/dashboard`
- `https://<your-node.ts.net>/dashboard/context`
- `https://<your-node.ts.net>/llama/`
- `https://<your-node.ts.net>/v1`

## Intel CPU and DRAM power

When Linux restricts RAPL energy counters to root, install the dedicated
sampler from a trusted checkout. It publishes rounded two-second watt averages
to `/run/local-llm-rapl/power.json`. The dashboard runs unprivileged and
ignores samples older than ten seconds. Set the service group to a private
group belonging to the dashboard account.

```sh
sudo install -D -o root -g root -m 0644 deploy/rapl/rapl-sampler.py /usr/local/libexec/local-llm-rapl.py
sudo install -o root -g root -m 0644 deploy/rapl/local-llm-rapl.service /etc/systemd/system/local-llm-rapl.service
sudo install -d -o root -g root -m 0755 /etc/systemd/system/local-llm-rapl.service.d
printf '[Service]\nGroup=%s\n' "$(id -gn)" |
  sudo tee /etc/systemd/system/local-llm-rapl.service.d/access.conf >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now local-llm-rapl.service
```

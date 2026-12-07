# Repository guide

## Layout

- `monitor/` — dashboard server (`server.py`), telemetry (`telemetry.py`),
  tests, and `static/` (vanilla JS/CSS/HTML). Python 3.10+ stdlib only.
- `deploy/rapl/` — root RAPL power sampler and its systemd unit.
- `deploy/nginx/` — optional public API proxy template.
- `docs/dashboard.md` — runner, remote access, proxy, and RAPL setup.

## Conventions

- **Zero Python dependencies**: stdlib only.
- **Security boundaries**: `llama-server` binds to `127.0.0.1`; remote access
  goes through SSH, Tailscale Serve/Funnel, or Nginx. Keep the strict `Host`,
  `Origin`, and `X-Forwarded-Proto` checks in `monitor/server.py`.
- Never commit secrets, API keys, or real host IPs (use `192.0.2.10`).
- Keep hardware-specific tuning (RX 6500 XT presets) documented in the README.

## Checks

```sh
python3 -m unittest discover -s monitor
node --check monitor/static/app.js
python3 -m py_compile monitor/*.py deploy/rapl/*.py
```

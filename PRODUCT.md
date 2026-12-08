# Product

## Register

product

## Users

Homelab operator running local LLM inference on a headless Linux workstation (Intel i3-10105F, RX 6500 XT 4 GiB, 24 GB DDR4) accessed locally or over a Tailscale domain from desktop and mobile harnesses.

## Product Purpose

Provide a fast, reliable single-host control plane during headless inference mode: monitor live CPU/GPU/RAM/power telemetry, manage the local GGUF `llama-server` lifecycle, expose LlamaUI (`/llama`) and the OpenAI-compatible API (`/v1`) under one singular interchangeable API key, and inspect/clear KV context cache buildup across sessions (`/dashboard/context`).

## Brand Personality

Quiet, technical, utilitarian — aligned with Antigravity Desktop's restrained dark workspace. High information density without clutter; every control and reading earns its space.

## Anti-references

Generic SaaS "AI dashboard" templates: neon gradients, glowing borders, glassmorphism blur cards, giant hero stat tiles, uppercase tracked eyebrows on every block, and decorative animations.

## Design Principles

- **Zero visual noise**: Flat obsidian surfaces, crisp 1px hairlines, tabular monospace readings, and semantic color reserved strictly for state and live traces.
- **Direct control**: Start/stop models, rotate the singular API key, and erase slot KV cache in one action with clear inline feedback.
- **Single-domain clarity**: `/dashboard`, `/dashboard/context`, `/llama/`, and `/v1` behave as one cohesive system behind one key.

## Accessibility & Inclusion

WCAG AA+ contrast (≥4.5:1 body, ≥3:1 large/UI controls), full keyboard focus states (`:focus-visible`), `prefers-reduced-motion` compliance, semantic landmarks, and responsive layout down to mobile widths.

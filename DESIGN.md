# Design System

## Aesthetic Direction

Antigravity Desktop dark workspace: neutral obsidian charcoal surfaces with zero hue sludge, crisp hairline dividers, high-legibility slate-white typography, tabular numeric alignment for telemetry and token counts, and restrained semantic accents derived directly from Antigravity Desktop's palette.

## Color Palette

| Role | Token | Value | Notes |
| --- | --- | --- | --- |
| App canvas | `--bg` | `#0d0d0d` | Deep obsidian page background |
| Chrome / topbar | `--bg-chrome` | `#131313` | Antigravity Desktop primary dark surface |
| Panel surface | `--surface` | `#171717` | Main flat panels, zero drop shadows |
| Elevated / hover | `--surface-hover` | `#1f1f1f` | Interactive row/button hover |
| Inset / input / log | `--inset` | `#111111` | Form inputs, code blocks, chart wells |
| Hairline border | `--line` | `#2a2a2a` | Structural 1px dividers |
| Control border | `--control-line` | `#3c4043` | Form controls & secondary buttons |
| Primary ink | `--ink` | `#f5f5f5` | Headings, values, primary labels |
| Secondary ink | `--muted` | `#9a9a9a` | Labels, metadata, axis ticks (≥6.4:1 contrast) |
| Primary accent | `--accent` | `#4fa0ff` | Active tab, links, focus ring, primary chart trace |
| Success / Ready | `--green` | `#00b95c` | Live status, ready indicator, safe utilization |
| Warning / Busy | `--amber` | `#fbbc04` | Loading, stopping, high context usage |
| Danger / Error | `--red` | `#fc413d` | Errors, failed state, destructive clear/stop |

## Typography

- **UI sans**: `Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", system-ui, sans-serif` (fixed rem scale, no fluid clamp headings).
- **Numeric / code mono**: `"JetBrains Mono", "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace` with `font-variant-numeric: tabular-nums`.
- Scale: `1.25rem` page title, `0.9375rem` section headings, `0.875rem` body/controls, `0.8125rem` labels/readings, `0.75rem` axes/metadata.

## Surfaces & Components

- Flat `1px solid var(--line)` panels (`border-radius: 8px`), inputs/buttons (`border-radius: 6px`). No glassmorphism, no wide box shadows paired with borders, no side-stripe accent bars.
- Single top navigation bar linking `/dashboard`, `/dashboard/context`, and `/llama/` with live status and API key controls.
- Transitions limited to `150ms ease-out` on color/background/border state changes, disabled under `prefers-reduced-motion: reduce`.

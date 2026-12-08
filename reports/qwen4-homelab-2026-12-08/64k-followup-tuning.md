# 64K follow-up tuning: breaking 20 tok/s and roofline analysis

After the initial 64K pass in [64k-tuning.md](64k-tuning.md) peaked at 12.15 tok/s on code, 14.10 tok/s on repeated-code edit, and 10.19 tok/s at 65,000 tokens, a second sweep (204 recorded runs across `CPU_REPACK`, `ik_llama.cpp`, Vulkan MoE-cache share/size, polling, microbatch, and speculative parameters) pushed warm 64K generation past **20 tok/s** and improved 65,000-token cached follow-up decode by **+45.7%** with zero swap and zero VRAM eviction.

## Bottlenecks uncovered

1. **PCIe 3.0 x4 upload thrashing (`--moe-cache-cpu-share 0.90` -> `0.98`):** The RX 6500 XT sits behind a PCIe 3.0 x4 link (~3.2 GB/s). At `0.90`, `llama_moe_cache` uploaded ~17 GiB of experts over PCIe during a short probe. Raising the share to `0.98` cut PCIe uploads ~3x while preserving a ~25-27% GPU expert hit rate across all 40 layers.
2. **Cross-device wakeup latency (`--poll 100`):** Across 40 hybrid GPU/CPU layer hops per decode step, spin-polling eliminated futex wakeup jitter.
3. **Unused VRAM headroom (`--moe-cache-mib 960` -> `992`):** `992 MiB` keeps ~87-102 MiB of free VRAM headroom at 65,536 tokens (`amd-evicted-vram: 0 KiB`). `1024 MiB` also ran with zero eviction (~66-75 MiB free), while `1056 MiB` or `-ub 256` crossed the 4,080 MiB VRAM cliff and triggered 135-219 MiB of eviction, halving speed.
4. **N-gram verify batch spilling past `ubatch <= 8` (`--spec-ngram-mod-n-max 8` -> `7`):** Verifying an 8-token draft sends `8 + 1 = 9` tokens (`ubatch > 8`), tripping `llama_moe_cache`'s slower large-batch path. Lowering `--spec-ngram-mod-n-max` to `7` (`7 + 1 = 8`) keeps every n-gram verification strictly on the fast `ubatch <= 8` path.
5. **Cold `per_layer_token_embd` SATA reads:** With 19.6 GiB resident in a 21 GiB cgroup, ~1.4-1.5 GiB remains for Linux page cache. Cold tokens fault 4 KiB pages from the 14.3 GiB mmap'd embedding table on SATA SSD (10-25 MiB per turn, costing 3-5 tok/s); once hot vocabulary pages warm in cache (0-2 MiB read), decode sustains 19-20.7 tok/s.

## Sweep highlights (`-c 65536`, `MemorySwapMax=0`, `amd-evicted-vram = 0 KiB` unless noted)

| Configuration | Cold Code | Prose | Edit (pp / tg) | Sustained (256t) | Warm Code | Peak VRAM / RSS |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Initial 64K baseline (`mc960`, `cs=0.90`, `-t 6`) | 12.15 | 10.75 | 63.9 / 14.10 | — | — | 3,960 / 19,650 MiB |
| `ik_llama.cpp` CPU-only (`-t 4 -cr 0-3`, no GPU) | 7.68 | 7.82 | — (`pp 2.1`) | — | — | 24 / 21,139 MiB |
| `ik_llama.cpp` CPU-only + `-dple` (`-t 4 -cr 0-3`) | 6.45 | 6.87 | — (`pp 2.1`) | — | — | 24 / 20,654 MiB |
| `ik_llama.cpp` CPU-only + `-dple` + DFlash2 Q4 | 0.21 | 0.16 | — (`pp 1.7`) | — | — | 24 / 21,196 MiB |
| `CPU_REPACK` + 2 GPU layers + DFlash2 Q4 (`-t 4`, `n=3`) | 17.34 | 11.16 | 68.3 / 14.53 | 13.21 | — | 3,982 / 18,615 MiB |
| `mc960`, `cs=0.98`, `-t 6`, `--poll 100`, `n=3` | **17.01** | 15.62 | **71.5** / 19.16 | 15.35 | 19.72 | 3,944 / 19,595 MiB |
| `mc992`, `cs=0.98`, `-t 4` pinned (`0-3`), `--poll 100`, `n=3` | 16.08 | 14.02 | 70.1 / 18.03 | **18.63** | 20.10 | 3,977 / 19,599 MiB |
| `mc992`, `cs=0.98`, `-t 6`, `--poll 100`, `n=5`, `p=0.10` | 14.15 | 11.39 | 70.0 / 17.96 | **18.88** | 17.04 | 3,981 / 19,612 MiB |
| `mc1024`, `cs=0.98`, `-t 6`, `--poll 100`, `ng=7`, `n=3` | 12.00 | **16.13** | 67.5 / 19.37 | 13.96 | 16.55 | 4,006 / 19,606 MiB |
| `mc1024`, `cs=0.98`, `-t 6`, `-ub 256` *(219 MiB VRAM evict)* | 9.62 | 9.62 | 32.4 / 11.67 | 10.24 | 11.20 | 4,034 / 19,653 MiB |
| **`mc992`, `cs=0.98`, `-t 6`, `--poll 100`, `n=3`** *(selected)* | 13.59 | 14.13 | **71.5 / 19.41** | 18.30 | **20.67** | **3,977 / 19,596 MiB** |

Live `/v1/chat/completions` smoke test on the deployed service (`mc992`, `cs=0.98`, `ng=7`, `n=3`, `--poll 100`) measured **20.75 tok/s** (31 of 33 draft tokens accepted, `0 KiB` VRAM evicted, `0 kB` swap).

### Approaches ruled out

- **`ik_llama.cpp` CPU-only:** Without Vulkan offloading ~3 GiB of dense attention/KV/draft weights, 21.1 GiB of resident CPU weights plus 1.05 GiB of 64K KV cache exceed the 21 GiB RAM limit and continuously page-in from the SATA SSD (`6.5-7.8 tok/s` plain, `2.1 tok/s` prefill, `0.21 tok/s` with CPU DFlash2).
- **`ik_llama.cpp` Vulkan (`GGML_VULKAN=ON`):** Built cleanly with IQK AVX2 and Vulkan shaders, but its older `ggml-vulkan` backend hits `GGML_ASSERT(ggml_vk_op_supports_incontiguous(op) || ggml_vk_dim01_contiguous(src0))` during Qwen4 `qwen4exp` Gated DeltaNet warmup.
- **`CPU_REPACK` + static GPU layers:** Repacking cannot coexist with dynamic `--moe-cache-mib`, and ~25% dynamic GPU cache hit rate across all 40 layers outperformed 2 static GPU layers (~5% offload) by 3-5 tok/s.
- **Wider DFlash2 drafts (`n_max=5..7`, `p_min=0.00..0.10`):** Verifying 8-token batches doubled unique CPU MoE expert misses and PCIe uploads (11.1 GiB) for 3-13% acceptance on positions 4-7, dropping warm code to `14.8-15.8 tok/s`.

## Near-capacity 65,000-token validation (live service)

Re-running the exact [context-probe.py](evidence/64k/context-probe.py) fixture against the live tuned [selected.service](evidence/64k-tuned/selected.service):

| Metric (`-c 65536`) | Initial 64K baseline | Tuned 64K service | Change |
| --- | ---: | ---: | ---: |
| 65,000-token cold prefill | 58.43 tok/s (1,112.4 s) | **61.17 tok/s** (1,062.5 s) | **+4.7% (-50 s)** |
| Cold needle #1 recall (`COBALT HARBOR 4173`) | Pass (`10.19 tok/s`) | **Pass (`12.30 tok/s`)** | **+20.7%** |
| Cached follow-up TTFT (`cache_n=65011`, +43 tok) | 1.68 s | **1.29 s** | **-23%** |
| Cached follow-up decode (128 tok) | 10.19 tok/s | **14.85 tok/s** | **+45.7%** |
| Follow-up needle #2 recall (`SILVER MEADOW 8256`) | Pass (`truncated: false`) | **Pass (`truncated: false`)** | Exact match |
| Peak VRAM / `amd-evicted-vram` | 3,960.0 MiB / — | **3,992.6 MiB / 0 KiB** | Zero eviction |
| Peak RSS / Swap / Min `MemAvailable` | 19,650 / 0 / 1,396 MiB | **19,614 / 0 / 1,588 MiB** | Zero swap |

## Hardware roofline vs. Civo EPYC Genoa

The gap between **20.7 tok/s** here and **74.9 tok/s** on the Civo EPYC Genoa VPS ([civo-reference.json](evidence/civo-reference.json)) is physical memory bandwidth and SIMD width rather than software:

- **Memory bandwidth:** Each token activates ~1.8-2.1 GB of MoE experts. EPYC Genoa uses 12-channel DDR5-4800 (100-200+ GB/s sustained even on an 8-vCPU slice), whereas this host uses 24 GB DDR4-2666 in Intel Flex Mode (8 + 16 GB: ~28-34 GB/s in the lower 16 GB, ~15-17 GB/s in the upper 8 GB).
- **Compute & cache:** EPYC Genoa has 8 Zen 4 vCPUs with AVX-512/VNNI/BF16 and 32-96 MB L3 per CCD versus 4 Comet Lake AVX2-only cores with 6 MB L3.
- **4 GB VRAM ceiling:** After dense attention, 64K KV, and DFlash2, only 992 MiB (5.3%) of the 18.6 GiB expert weights fit on the RX 6500 XT, leaving ~75% of expert reads bound to DDR4-2666.
- **Hardware levers from here:** Replacing the 8 GB DIMM with a matching 16 GB stick (32 GB full dual-channel DDR4) removes the single-channel tail and SATA embedding faults; reaching 50-100+ tok/s requires either a 16-24 GB VRAM GPU or a multi-channel DDR5 / high-bandwidth unified-memory platform.

[Complete sweep measurements](evidence/64k-tuned/results.jsonl) · [65K validation measurements](evidence/64k-tuned/context-probe.jsonl) · [Tuned service unit](evidence/64k-tuned/selected.service) · [Sweep harness](evidence/64k-tuned/run_exp.py)

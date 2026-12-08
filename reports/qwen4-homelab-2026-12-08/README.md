# Qwen4 homelab tuning report

**December 8, 2026 · Debian 13 · Intel Core i3-10105F · RX 6500 XT 4 GiB · 24 GB DDR4**

The work started with a roughly 35 GiB Qwen4-35B-A3B Q4_K_M GGUF and a Q8 DFlash2 sidecar. The first pass tuned generation with an 8,192-token window. A separate OpenBLAS trial investigated the speed gap with Civo. The final pass selected and verified a 65,536-token profile on the same hardware and target weights.

| Phase | Result | Evidence |
| --- | --- | --- |
| [8K Vulkan tuning](8k-tuning.md) | 14.4 tok/s over 256 generated code tokens | [Measurements](evidence/8k/results.jsonl) · [8K service](evidence/8k/cache1056-dflash3.service) |
| [OpenBLAS and Civo](openblas-and-civo.md) | Matched warm code measured 17.0 versus 17.4 tok/s. The Civo peak was 74.9 tok/s on a separate `ik_llama.cpp` MTP trial. | [OpenBLAS measurements](evidence/openblas/results.jsonl) · [Build log](evidence/openblas/configure.log.txt) |
| [64K Vulkan tuning](64k-tuning.md) | A 65,000-token prompt passed recall. A follow-up reused 65,011 tokens and decoded at 10.2 tok/s. | [Measurements](evidence/64k/results.jsonl) · [Selected service](evidence/64k/selected.service) · [Server log](evidence/64k/qwen4-homelab.service.log.txt) |
| [64K follow-up tuning](64k-followup-tuning.md) | Pushed warm code to 20.7 tok/s (20.75 live), edit to 19.4 tok/s, and 65,000-token cached follow-up decode to 14.85 tok/s (+45.7%) with 0 KiB VRAM eviction and 0 swap. | [Sweep measurements](evidence/64k-tuned/results.jsonl) · [65K validation](evidence/64k-tuned/context-probe.jsonl) · [Tuned service](evidence/64k-tuned/selected.service) |

## Hardware and runtime

- The i3-10105F has four physical cores and eight hardware threads. The machine had 23,891 MiB usable RAM with 8 GB and 16 GB DDR4 DIMMs configured at 2,666 MT/s. The Radeon RX 6500 XT exposed 4,080 MiB of VRAM through RADV Vulkan. Models lived on a SATA SSD.
- The benchmark host ran headless with SDDM and Plasma stopped and the TTY session available. The production server used one slot and bound to `127.0.0.1:18891`.
- The production binary was `llama.cpp` 1.1.1-dev, build 390, commit `197fb0673dd5a1d5fd853b8ffc90d6dd5ef9932c`, built with GCC 14.2, Vulkan and native CPU optimizations. This revision captures the five mixed-attention inputs expected by the Qwen4 DFlash2 drafter. [Qwen4 DFlash2 patch](https://github.com/ggml-org/llama.cpp/pull/33695)
- The target contains about 18.16 GiB of routed expert weights, 2.40 GiB of other weights, and a 14.30 GiB per-layer n-gram embedding table. The selected profile holds the routed experts in system RAM, caches hot experts in VRAM, and maps the embedding table for on-demand reads.

## Model files

| File | Bytes | SHA-256 recorded during this work |
| --- | ---: | --- |
| `Qwen4-35B-A3B-Q4_K_M.gguf` | 37,449,203,072 | — |
| `dflash2-Qwen4-35B-A3B-Q8_0.gguf` | 431,124,672 | `485982f25cb5664ae57eb875ca6a3150d1ba3639e276611e01ce805cf67875ca` |
| `mtp-Qwen4-35B-A3B-Q4_0.gguf` | 1,087,188,640 | `a0ffbc982c16e9a51d47a1cd71259ee1aef68bcf37f1435b1d6df23949e2ae57` |
| `Qwen4-35B-A3B-DFlash2-Q4_K_M.gguf` | 240,356,608 | `a03cca1d7211e663fd032689fe8c128c7d7e8cb47f19632747875fa75cee0cac` |

The target GGUF identified itself as `qwen4exp`, `Qwen4-35B-A3B-UNCENSORED` by dealignai. The published sidecar revisions and checksums are in [model-sources.json](evidence/64k/model-sources.json).

## Benchmark method

The local harness sent greedy streaming requests to `/completion`. The short prompts ask for an LRU cache or a sky-color explanation. The edit prompt asks the model to rewrite a small Python module with one change. An inventory fixture tests prompt processing and retrieval. The 65K fixture uses exact token IDs and two fictional phrases near the beginning of the prompt. Ordinary comparisons disabled prompt reuse, and the follow-up tests enabled it explicitly.

The JSONL records preserve prompt and output counts, prompt processing and generation rates, time to first token, end-to-end time, storage reads, model RSS and swap, GPU VRAM, and available RAM. Where relevant, they also record accepted drafts, reused prompt tokens, and recall or truncation outcomes. Warm experts, exact prompt wording, and draft acceptance affect the rates.

The evidence folders contain the case results, configurations, local commands, prompt harnesses, and server output. Archived host paths use `/home/USER/` placeholders. Server logs and launch scripts have a `.txt` suffix to keep the evidence trackable and distinguish archived commands from runnable entry points. The Civo page includes the historical benchmark figures and build distinction. Its private session transcript stays outside the report archive.

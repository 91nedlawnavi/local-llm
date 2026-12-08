# 64K Vulkan tuning and near-capacity validation

The chosen profile serves one 65,536-token slot on the same Radeon RX 6500 XT, i3-10105F and 24 GB RAM host. It uses the same Qwen4 Q4_K_M target as the 8K work and keeps the experts resident in system RAM. The service uses a 960 MiB GPU expert cache, Q4_0 K/V, six decode threads, eight batch threads, a 128-token target microbatch and a 32-token draft microbatch.

The selected 230 MiB Q4_K_M DFlash2 sidecar uses up to three draft tokens and a 0.30 confidence cutoff. N-gram lookup can propose two to eight tokens after a 12-token match before the server falls back to the neural drafter. On the repeated-code probe, n-gram lookup accounted for 97 accepted tokens out of 111 proposals, and the combined profile generated the measured 128-token excerpt at 14.10 tok/s. [Q4_K_M DFlash2 sidecar](https://huggingface.co/gufo-org/Qwen4-35B-A3B-DFlash2-GGUF)

## Profiles compared

All rows allocated a 65,536-token window. The code and prose probes generated 128 tokens each. Prefill rates refer to the same 1,169-token synthetic prompt where reported.

| Configuration | Code tok/s | Prose tok/s | Repeated-code edit tok/s | Prefill tok/s |
| --- | ---: | ---: | ---: | ---: |
| Initial 704 MiB cache, Q8 DFlash2 at depth three | 9.84 | 7.28 | — | 52.14 |
| 576 MiB cache, Q4_0 MTP at depth two | 2.20 | 7.39 | — | 58.71 |
| 896 MiB cache, Q4_K_M DFlash2 at depth five | 8.77 | 8.90 | — | 63.17 |
| Sparse-gather QSA trial, 768 MiB cache, Q4_K_M DFlash2 at depth five | 11.46 | 9.24 | — | — |
| 1,184 MiB cache with n-gram lookup | 8.22 | **12.14** | 12.82 | — |
| Selected 960 MiB cache, Q4_K_M DFlash2 at depth three and n-gram lookup | **12.15** | 10.75 | **14.10** | **64.14** |

- The selected profile used the least combined wall time in the two profiles tested on all three short workloads. It finished code in 12.08 seconds and the edit excerpt in 22.15 seconds. The n-gram-only profile finished the prose reply in 11.88 seconds and remains a useful reference for that workload.
- MTP used the official 1.09 GB sidecar with its routed experts in CPU RAM. The first MTP code sample overlapped with compilation and observed low host-memory headroom, so the 2.20 tok/s reading is a trial result with a confound. Its later prose and 1,169-token runs are also archived. [Official Qwen4 GGUF and MTP files](https://huggingface.co/ggml-org/Qwen4-35B-A3B-GGUF/tree/main)
- The sparse QSA experiment took 97.43 seconds to prefill 6,144 tokens, compared with 93.10 seconds for the standard runner. Both recovered the early marker. Its 768 MiB expert cache differed from the standard run's 896 MiB cache. The adapted patch is archived with the matching license and provenance. [Sparse-gather patch source](https://github.com/shinbunbun/llama-cpp-p100-patches/blob/a4b79b5d20b289ce4a113e78bd319dcb1011bd38/patches/45-qwen4exp-qsa-sparse-gather.patch)
- The initial 64K direct-I/O run logged a fallback to buffered I/O. The selected profile uses `--load-mode none --lazy-mode on`.

## Near-capacity validation

| Metric | Cold request | Continued conversation |
| --- | ---: | ---: |
| Prompt tokens submitted | 65,000 | 65,054 |
| Prompt tokens reused | 0 | 65,011 |
| Prompt tokens processed | 65,000 | 43 |
| First token | 1,112.39 s | **1.68 s** |
| Output tokens | 12 | 128 |
| Decode | 10.19 tok/s | 10.19 tok/s |
| End-to-end | 1,113.47 s | **14.15 s** |

The cold prompt prefilled at **58.43 tok/s**, about 18 minutes and 32 seconds. Each response recalled its requested fictional phrase from the beginning of the synthetic inventory. The server reported `truncated: false` for both requests. Peak VRAM was **3,959.96 of 4,080 MiB**, model RSS reached **19,649.68 MiB**, and model swap was **zero**. The smallest observed host-available RAM was **1,395.71 MiB**. These measurements describe a single synthetic fixture and its continued conversation.

Two context checkpoints support prefix reuse in the active slot. Keeping a long conversation's shared prefix intact is the largest observed end-to-end latency gain. The 65,536 tokens are the combined prompt and generation budget for that slot.

## Selected service and replay

The archived [selected.service](evidence/64k/selected.service) holds the exact arguments and memory limits. It expects the Vulkan build with the Qwen4 DFlash2 capture patch and the two GGUFs under `~/models/`. The service binds to `127.0.0.1:18891` and was verified through `/health`, `/v1/models`, `/v1/chat/completions` and `/slots`. The API model alias is `qwen4-35b-a3b`.

For a replay, work from a copy of the harnesses in an empty output directory. Both append measurements alongside the script. The PID is the running `llama-server` process, and the harness reads telemetry from `/proc` and the first DRM card. The near-capacity replay holds the only slot during cold prefill.

```sh
python3 probe.py 18891 "$server_pid" replay --tokens 128 --workloads code prose edit
python3 context-probe.py "$server_pid" replay-64k --prompt 65000 --reply 128 --followup --append
```

[Complete measurements](evidence/64k/results.jsonl) · [Final server log](evidence/64k/qwen4-homelab.service.log.txt) · [Short probe](evidence/64k/probe.py) · [Context harness](evidence/64k/context-probe.py)

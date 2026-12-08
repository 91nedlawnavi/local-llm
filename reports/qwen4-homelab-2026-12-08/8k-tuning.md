# 8K Vulkan and DFlash2 tuning

The first pass targeted a single 8,192-token slot. Starting from the existing Q4_K_M target and the 412 MiB Q8 sidecar, it compared contiguous GPU layers, CPU-resident experts with a GPU cache, and a combination of the cache and DFlash2.

## What changed

1. The initial mmap run was stopped during its first 128-token request after sustained storage reads and slow progress. The partial slot record and server log are archived in the evidence. Later runs used `--load-mode none --lazy-mode on` to keep the backbone resident and map only the large embedding table on demand.
2. Contiguous GPU placement reached 7.05–7.10 tok/s over the 48-token code probe. The split that kept most experts on the CPU and moved dense layers to Vulkan measured 4.02 and 6.50 tok/s. The 6.50 run saw 77 MiB of model swap, and the initial resident trials overlapped with compilation.
3. The pinned DFlash2 build read mixed attention inputs at layers `[20, 24, 28, 32, 36]`. The server verified that it sent the features through a Vulkan device buffer. The Q8 drafter has a trained block size of eight, and the selected configuration asked for up to three draft tokens per verification step.
4. Disabling opportunistic offload of host operations reduced prefill overhead. In the contiguous three-draft runs the first code token went from 7.61 to 1.80 seconds, and the first prose token went from 7.38 to 1.49 seconds. The explicit GPU weights, expert cache and drafter still used Vulkan.
5. A shared 896 MiB expert cache and the Q8 drafter improved wall time but used up to 512 MiB of process swap. The selected profile requested a 1,056 MiB expert cache and set `MemorySwapMax=0` for the service. It used six decode threads, eight batch threads and Q8_0 K/V.

## Matched short responses

These requests used 45 prompt tokens for code, 41 for prose, and 96 generated tokens for each result.

| Profile | Code tok/s | Prose tok/s | Code wall time | Prose wall time |
| --- | ---: | ---: | ---: | ---: |
| Contiguous GPU, plain decode | 6.86 | 6.82 | 16.70 s | 16.19 s |
| Same placement, five Q8 DFlash2 drafts | 9.48 | 6.96 | 17.73 s | 20.61 s |
| Contiguous GPU, three drafts with local host operations | 10.08 | 9.60 | 11.22 s | 11.39 s |
| 1,320 MiB expert cache, plain decode | 8.12 | 11.92 | 15.33 s | 11.44 s |
| Selected 1,056 MiB expert cache and three Q8 DFlash2 drafts | **13.86** | **11.56** | **8.17 s** | **9.44 s** |

The five-draft test accepted 69 of 124 proposals on code and 60 of 172 on prose. The extra prompt latency outweighed its decode gain on those short end-to-end requests. The selected profile combined the best short-response times with zero model swap in the recorded verification.

## Verification and artifacts

- A 256-token code generation measured 14.38 tok/s and finished in 18.84 seconds. The first token arrived in 1.10 seconds.
- A 1,169-token inventory prompt prefilled at 50.85 tok/s and produced 48 tokens at 8.75 tok/s. Its first token arrived in 22.99 seconds.
- Peak use across these selected-profile probes was 3,838.87 MiB VRAM and 19,387.29 MiB model RSS. Minimum host-available RAM was 1,813.14 MiB. The model process used zero swap.
- The service answered the health check, listed model `qwen4-35b-a3b`, and answered an OpenAI-compatible chat completion on loopback. The later 64K profile replaced this 8K configuration on the same port.

[Raw measurements](evidence/8k/results.jsonl) · [Selected 8K service](evidence/8k/cache1056-dflash3.service) · [Server log](evidence/8k/qwen4-homelab.service.log.txt) · [Probe harness](evidence/8k/probe.py)

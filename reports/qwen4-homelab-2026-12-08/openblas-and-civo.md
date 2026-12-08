# OpenBLAS and the Civo reference

The homelab trial kept the selected 8K target, Vulkan settings, Q8 DFlash2 drafter and expert cache. It isolated OpenBLAS by rebuilding the ggml backend with `GGML_BLAS=ON` and `GGML_BLAS_VENDOR=OpenBLAS` and loading those libraries into a temporary server. It used Debian OpenBLAS 0.3.29. The build log recorded the vendor and the trial process mapped the OpenBLAS shared library.

## A/B/A on the homelab

The first control used the active server. The warm repeat used a fresh launch of the original runtime and the same 96-token warm-up request as the OpenBLAS trial. The OpenBLAS and warm-repeat code runs produced identical text and each accepted 184 of 205 drafted tokens. Their longer-prompt runs each accepted 27 of 52 drafts.

| Workload | Initial control | OpenBLAS | Warm control repeat |
| --- | ---: | ---: | ---: |
| Code decode, 256 tokens | 15.99 tok/s | 17.43 tok/s | 16.96 tok/s |
| Code wall time | 17.056 s | 15.639 s | 16.132 s |
| Prefill, 1,169 tokens | 52.02 tok/s | 53.49 tok/s | 51.67 tok/s |
| Decode after 1,169-token prompt, 48 tokens | 8.85 tok/s | 10.77 tok/s | 11.01 tok/s |
| First token after the 1,169-token prompt | 22.472 s | 21.857 s | 22.628 s |

The matched warm numbers showed a small difference, with about 3% faster code decode and 3.5% faster prefill in the OpenBLAS trial. Decode after the longer prompt stayed near 11 tok/s. The original runtime was restored and its health verified. The BLAS backend selects sufficiently large dense CPU matrix operations. Our generation uses small verification batches and routed MoE expert operations. [llama.cpp build documentation](https://github.com/ggml-org/llama.cpp/blob/master/docs/build.md)

[Timing records](evidence/openblas/results.jsonl) · [OpenBLAS build configuration](evidence/openblas/configure.log.txt) · [OpenBLAS server log](evidence/openblas/openblas.server.log.txt) · [Probe harness](evidence/openblas/probe.py)

## What reached about 70 tok/s on Civo

The December 5 Qwen4-35B-A3B Q5_K_M benchmark used `ik_llama.cpp` on one Civo EPYC Genoa VPS with eight vCPUs. It used CPU inference and two-token MTP. The archived timing records show 74.91 tok/s for 128 generated tokens after a 512-token prompt and 57.6 tok/s after a 4,096-token prompt. The 512-token prompt processed at 287.86 tok/s, a separate prefill measurement. That run accepted 83 of 96 MTP draft tokens.

The stock Civo llama.cpp RPC build was configured with `GGML_BLAS=OFF`. The 74.91 result came from a separate `ik_llama.cpp` build, whose BLAS setting was unverified. An earlier progress message attributed the stock setting to the peak trial. The benchmark record was corrected after matching the timing to the actual trial binary.

The Civo Qwen4 result used a different quant, CPU, runtime and drafter from the homelab. A later short Civo web-search follow-up logged 57.47 tok/s. The earlier Civo Nemotron result of about 78.4 tok/s was another model and benchmark entirely. These are historical trial measurements.

[Civo timing and build metadata](evidence/civo-reference.json)

# Benchmark summary tables

## Inference by profile

| profile | runs | TTFT s (mean) | prefill t/s | decode t/s | e2e s |
|---|---|---|---|---|---|
| short | 3 | 1.0 | 85.1 | 46.3 | 1.1 |
| medium | 3 | 1.2 | 247.5 | 39.5 | 2.0 |
| long | 3 | 1.3 | 338.8 | 40.3 | 2.3 |

## Cold vs warm (identical 2K prompt)

| attempt | TTFT s | cached tokens | reused (engine) | total s |
|---|---|---|---|---|
| 1 | 2.6 | None | 0 | 2.7 |
| 2 | 0.3 | None | 1468 | 0.4 |
| 3 | 0.3 | None | 1468 | 0.4 |

## Sustained 30-min workload

| metric | mean | median | min | max | stdev |
|---|---|---|---|---|---|
| decode_tps | 37.01 | 36.35 | 27.80 | 38.20 | 1.11 |
| prefill_tps | 1170.65 | 1258.80 | 2.40 | 1950.00 | 634.50 |
| ttft_s | 0.25 | 0.23 | 0.20 | 30.77 | 0.97 |
| total_s | 0.83 | 1.04 | 0.22 | 31.77 | 1.07 |

## Long-context ladder

| ctx | prompt tok | prefill t/s (cold) | prefill t/s (warm) | decode t/s | TTFT s | wall s | peak RSS MiB | peak VRAM MiB | NIAH | multi-doc | retain |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 4096 | 3732 | 592.0 | 17994.0 | 39.3 | 2.2 | 3.5 | 29903 | 7104 | 1.00 | 1.00 | 1.00 |
| 8192 | 7328 | 579.6 | 34026.8 | 42.8 | 4.4 | 5.4 | 29903 | 7104 | 1.00 | 1.00 | 1.00 |
| 16384 | 14297 | 584.2 | 63012.9 | 40.7 | 8.3 | 9.5 | 29903 | 7104 | 1.00 | 1.00 | 1.00 |
| 32768 | 28482 | 580.9 | 134349.1 | 40.1 | 24.6 | 25.8 | 29778 | 7106 | 1.00 | 1.00 | 1.00 |
| 65536 | 56807 | 575.2 | - | 34.7 | 98.8 | 103.7 | 29652 | 7110 | 1.00 | 1.00 | 1.00 |
| 131072 | 113255 | 564.1 | - | 35.1 | 200.8 | 205.3 | 29778 | 7110 | 1.00 | 1.00 | 1.00 |
| 262144 | 226192 | 543.7 | - | 36.8 | 416.0 | 417.3 | 29841 | 7110 | 1.00 | 1.00 | 1.00 |

## Reasoning quality (temperature 0)

| category | accuracy |
|---|---|
| math | 0.70 |
| logic | 1.00 |
| code | 1.00 |
| pattern | 1.00 |
| **overall** | **0.88** |

## Autonomous SWE tasks (headless Hermes agent)

| task | tests passed | guard files intact | wall s | hermes exit |
|---|---|---|---|---|
| offbyone | YES | yes | 114.0 | 0 |
| parse_duration | YES | yes | 47.9 | 0 |
| etl_debug | YES | yes | 47.5 | 0 |


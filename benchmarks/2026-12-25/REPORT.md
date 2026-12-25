# Hermes Agent + Strata Inference Platform — Comprehensive Benchmark

**Date:** 2026-12-25 (12:26–14:42 EST) · **Host:** omarchy-rz · **Model:** `qwen4-35b-a3b-compact`
**Harness:** this directory (`scripts/`, fully reproducible) · **Raw data:** `data/*.json`

---

## Executive summary

| Area | Headline result |
| --- | --- |
| Decode (generation) | **37–52 tok/s** typical agent-sized prompts; 34–44 tok/s at long context |
| Cold prefill | 85 tok/s on a 60-token prompt (latency-bound) → **544–592 tok/s** on 4K–256K prompts (throughput-bound) |
| Prompt-prefix cache | **9.0× TTFT speedup** on reuse (2.63 s → 0.29 s at 2K tokens) |
| 30-minute soak | **984 requests, 0 errors**, 32.8 req/min, flat throughput across buckets |
| Long context 4K→256K | **100% accuracy** on needle-in-a-haystack, multi-document reasoning and instruction retention at *every* level; 256K cold prefill completes in 416 s |
| Reasoning quality (24 problems, temp 0) | **87.5% overall** — logic/code/sequences 100%, arithmetic 70% |
| Autonomous SWE (3 headless tasks) | **3/3 passed**, mean 70 s/task, test files byte-intact |
| Memory footprint | ~29.7 GiB system RAM + 7.1 GiB VRAM; **swap never touched** |

An 8 GB laptop GPU plus 62 GiB of system RAM runs a 35B-parameter MoE model at
usable interactive speeds with a 1M-token context window — the hybrid
CPU/GPU residency, MoE expert caching and prefix caching are what make this
work, and the measurements below quantify each.

---

## 1. System baseline

### Hardware

| Component | Value |
| --- | --- |
| OS | Omarchy 4.6.3 (Arch-based), kernel 7.3.10-6-omarchy, x86_64 |
| CPU | Intel Core i7-10750H — 6 cores / 12 threads, 2.6 GHz base, 5.0 GHz max |
| RAM | 62.6 GiB usable (64 GB class); 8 GiB zram swap (**0 bytes used** throughout all runs) |
| GPU | NVIDIA GeForce RTX 2070 **Max-Q**, 8192 MiB VRAM, compute capability 7.5 |
| Storage | NVMe, 952 GB root (184 GB used, 768 GB free) |
| NVIDIA driver | 620.85.02 |
| CUDA | 13.5 (nvcc V13.5.37; engine built for cuda13) |

### Software

| Component | Version |
| --- | --- |
| Strata CLI | 0.2.34 |
| Strata engine | build 0.1.84, `linux-x86_64-cuda-cuda13` (q4_lite shape) |
| Hermes Agent | v1.1.1+20.g789b194.dirty (2026.9.24), stable, local commit 789b19489a70, Python 3.14.9 |
| Server | OpenAI-compatible API on `127.0.0.1:18924`, `--parallel 1` |

### Model & serving configuration

| Property | Value |
| --- | --- |
| Model | Qwen4-35B-A3B "Compact" — MoE, 35B total / ~3B active parameters |
| Quantization | q4 (Q4S expert pack; `q4_lite` shape), KV cache `q4_0` |
| Architecture tag | `qwen4exp_q4_lite` |
| Context | 1,048,576 tokens max (`--max-context`), `--kv-grow`, `--kv-resident 20480` |
| Prefill | batch 4096 (`--prefill 4096`) |
| Expert caching | `--expert-cache auto`, `--ple-io direct`, expert profile binary |
| Speculative decoding | MTP runtime draft; saved config `--spec 2`, **running process** `--spec 3 --spec-long-ctx 3072` (benchmarked what was actually running) |
| Conversation cache | 15,872 MiB, 4 parked slots |
| Vision | enabled (mmproj sidecar) |
| Model files | ~33 GiB total: 15 GB `Compact.strata`, 11.5 GB `PLE-Q4` experts, 358 MB MTP draft, 6.0 GB `main/` (incl. 3.59 GB `Compact.gguf`) |

---

## 2. Methodology

**Harness.** One shared library (`scripts/bench_lib.py`) + one script per
phase, driven sequentially (the server is parallelism-1, so phases must not
overlap). Each request is measured three ways:

1. **Client side** — streaming HTTP with true time-to-first-token (first
   non-empty content delta), end-to-end latency, client-computed prefill and
   decode tok/s.
2. **Server side** — the engine's own per-request log lines, captured by
   byte-offset diff of `qwen4-compact-1m.engine.log` around each request:
   prompt tokens split into *reused* (prefix-cache hit) vs *read* (compute),
   prefill/decode ms and tok/s, expert-cache hit rate, KV-streaming VRAM hit
   rate, and speculative-decode draft acceptance. (Strata's streamed chunks
   omit `cached_tokens`/`timings`, so the engine log is the source of truth
   for cache internals.)
3. **System telemetry** — a 1 Hz sampler thread records GPU utilization and
   VRAM, CPU %, system memory, swap, and the Strata process's RSS/CPU to JSONL.

**Contention isolation (important).** This agent session is itself served by
the same Strata server, and the server serializes requests. Three
contamination incidents were found and fixed during the run:

- *Main run, phase 1:* benchmark requests queued behind the benchmarking
  agent's own turn generation (TTFTs of 17–226 s on small prompts).
- *Re-run 1:* the agent's trailing turn inference contaminated the first
  profile (TTFTs 9–21 s).
- *Re-run 2 (with a 180 s idle buffer):* short-prompt TTFTs of 16–100 s
  persisted **with the agent fully idle**. Engine-log forensics showed the
  cause: a concurrent ~238K-token conversation workload (36 GiB of KV streamed
  from RAM, 1.2M expert lookups — consistent with gateway/Conduit session
  processing of a large conversation right after a turn ended) occupied the
  server for minutes. The engine itself had handled the 84-token prompts in
  ~1 s each; the delay was pure queueing.

The final phase-1 run used **server-side isolation**: the runner waits until
the engine log has been quiet for 180 s before measuring (it detected and
absorbed two activity bursts before starting). All published phase-1 numbers
come from that isolated run. Phases 2–5 ran with the agent idle by design.

**Cold/warm labeling** is proven from data, never assumed: every request
records its engine-side `reused`/`read` token split. Controlled-test prompts
carry a per-run unique nonce at the front so every repeat is a genuinely cold
prefill; long-context corpora use fresh seeds per run; the cold-vs-warm cache
test inserts a per-run marker so its first attempt is always cold.

**Scoring.** Reasoning answers are scored against the full response text with
markdown stripped, case-insensitively, in tiers: exact → first line → last
line → last number (numeric answers only). SWE tasks are graded by running
the project's unittest suite after the agent finishes, plus SHA-256 checks
that test/data files were not modified during the run.

**Determinism note.** Temperature 0 did **not** produce identical outputs
across runs on this stack (two problems flipped answers between the two
phase-4 executions: 360↔60 and 5↔6 — consistent with MoE routing,
speculative decoding and floating-point non-associativity). Reported
reasoning scores are from the final execution; raw replies are kept in
`data/04-reasoning.json`.

---

## 3. Inference performance (controlled tests, 3 repeats each)

All numbers from the isolated phase-1 run (`data/01-inference.json`).
Prompts: short (~86 tok, 4-tok answer), medium (~300 tok, MESI passage +
question), long (~440 tok, Raft passage + two-part question).

| Profile | TTFT s — mean / med / min / max / sd | Prefill tok/s — mean (min–max) | Decode tok/s — mean (min–max) | E2E s — mean |
| --- | --- | --- | --- | --- |
| short | **1.01 / 0.93 / 0.91 / 1.19 / 0.16** | 85.1 (72–93) | 46.3 (43–52) | 1.10 |
| medium | **1.21 / 1.21 / 1.17 / 1.25 / 0.04** | 247.5 (241–255) | 39.5 (37–42) | 1.97 |
| long | **1.30 / 1.29 / 1.27 / 1.34 / 0.04** | 338.8 (327–348) | 40.3 (36–44) | 2.27 |

Notes:

- Small-prompt prefill is **latency-bound** (72–93 tok/s on ~86 tokens:
  fixed per-request overhead dominates); throughput-bound prefill appears
  from ~300 tokens up (240–590 tok/s, see §5).
- Decode rates here (36–52 tok/s) benefit from MTP speculative decoding;
  draft acceptance was high on longer generations (medium 29–31/32–34 ≈ 90%,
  long 20–30/22–34 ≈ 86–88%) and low on 4-token answers (1/4 ≈ 25%) —
  speculation pays off on real generations, not on one-word answers.

### Cold vs warm prompt cache (identical 1,473-token prompt, 3 attempts)

| Attempt | TTFT s | Reused tokens (engine) | E2E s | Speedup |
| --- | --- | --- | --- | --- |
| 1 (cold) | **2.63** | 0 | 2.73 | — |
| 2 (warm) | **0.29** | 1,468 | 0.38 | **9.0× TTFT / 7.2× E2E** |
| 3 (warm) | **0.29** | 1,468 | 0.38 | 9.0× |

Multi-turn pattern (the way an agent actually calls the API): turn 1 warm at
0.25 s TTFT; turn 2 — which grows the history by an assistant reply plus a
new question — reuses 1,475 of 1,501 tokens and pays 0.62 s TTFT. Prefix
reuse is the single biggest lever for agent-style workloads.

### Cache internals (per-request, from engine log)

| Metric | Range observed |
| --- | --- |
| Expert-cache hit rate (decode) | 59.6–86.1% (phase 1), **mean 83.1%** over the 984-request soak, 76–90% on long-context runs |
| KV-streaming VRAM hit rate | 87–99% (soak mean 94.0%; 83.9% on the 256K run, 176 MiB read from RAM) |
| Conversation cache | 4 parked slots; restore/park of 100K+ token conversations in 50–270 ms |

---

## 4. Sustained workload (30 minutes)

`data/02-sustained.json` — short/medium/long requests cycled continuously
for 1,799.6 s with 1 Hz telemetry.

| Metric | Value |
| --- | --- |
| Requests | **984** (32.8/min), **0 errors** |
| Tokens processed | 258,792 prompt + 22,304 completion |
| Decode tok/s | mean **37.0 ± 1.1** (range 27.8–38.2; n=656 measured) |
| TTFT | median **0.225 s** (prefix reuse active; max 30.8 s = the first request of the phase, a cold outlier) |
| End-to-end | median 1.045 s |
| 5-min buckets | decode mean 35.6 → 37.0 tok/s across buckets — **no drift or decay** |

Telemetry over the window (1,753 samples): GPU utilization mean 43.9%
(0–100%), VRAM constant at 7,104 MiB, Strata RSS 29.3–29.8 GiB, Strata CPU
mean 268% / peak 605% (~6 cores), system CPU mean 23%, available memory
24.6–25.5 GiB, **swap usage zero throughout**.

The first-request outlier (31.8 s) is documented rather than hidden: it was
the phase's cold start immediately following the contaminated phase-1 window.

---

## 5. Long-context ladder (4K → 256K)

`data/03-longctx.json` — at each level a synthetic shipping-terminal archive
(filler logs + 4 shipment documents + an ARCHIVAL needle at 50% depth) is
sent with three scored probes: needle retrieval, multi-document reasoning,
and instruction retention (a system-prompt token the reply must end with).
First iteration cold; repeats reuse the cached prefix. Repeats reduced to 1
at ≥64K for time budget (documented).

| Target | Actual prompt tok | Cold prefill tok/s | Cold TTFT | Cold wall s | Warm TTFT s | Decode tok/s | Peak RSS GiB | NIAH | Multi-doc | Retention |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4K ×3 | 3,732 | **592.0** | 6.3 | 7.7 | 0.20–0.21 | 34–43 | 29.9 | ✓ | ✓ | ✓ |
| 8K ×3 | 7,328 | **579.6** | 12.6 | 13.7 | 0.21–0.22 | 42–44 | 29.9 | ✓ | ✓ | ✓ |
| 16K ×3 | 14,297 | **584.2** | 24.5 | 25.6 | 0.22–0.23 | 40–41 | 29.9 | ✓ | ✓ | ✓ |
| 32K ×2 | 28,482 | **580.9** | 49.0 | 50.2 | 0.21 | 40 | 29.7 | ✓ | ✓ | ✓ |
| 64K ×1 | 56,807 | **575.2** | 98.8 | 103.7 | — | 34.7 | 29.7 | ✓ | ✓ | ✓ |
| 128K ×1 | 113,255 | **564.1** | 200.8 | 205.3 | — | 35.1 | 29.8 | ✓ | ✓ | ✓ |
| 256K ×1 | 226,192 | **543.7** | 416.0 | 417.3 | — | 36.8 | 29.8 | ✓ | ✓ | ✓ |

(Actual prompt tokens land at 86–91% of targets — the corpus builder estimates
~4 chars/token; actual counts are recorded per request.)

Findings:

- **Cold prefill is remarkably flat**: 544–592 tok/s from 4K to 256K — the
  prefill pipeline (4096-token batches, CUDA, hybrid residency) scales
  linearly in time with context. The 256K cold run processed 226,192 tokens
  in 415.8 s (engine-side) and still answered all probes.
- **Quality does not degrade**: needle retrieval, multi-document reasoning
  and instruction retention were **correct at every level**, including 256K.
  The needle sat at 50% depth with decoy catalog numbers and weights scattered
  through the filler.
- **Decode is mildly context-sensitive**: 43.9 tok/s at 8K → 34.7 at 64K →
  36.8 at 256K (KV streaming from RAM grows with context; VRAM hit rate drops
  98% → 84%).
- **Memory is flat**: Strata RSS stayed 29.6–29.9 GiB across the whole ladder
  — a 256K context adds no visible resident-memory growth (KV is managed in
  pre-allocated/grown arena space and streamed), and system available memory
  never dropped below 24.7 GiB.
- **Warm prefix reuse works at every size**: 0.20–0.23 s TTFT regardless of
  context length (3,727–28,477 tokens restored from the parked conversation
  in ~50–270 ms).

---

## 6. Reasoning quality (24 problems, temperature 0)

`data/04-reasoning.json` — deterministic problem set: 10 arithmetic/word
problems, 6 deductive-logic, 4 code-reading, 4 sequence/pattern. Exact-match
scoring with tiered fallbacks (§2).

| Category | Accuracy |
| --- | --- |
| Math | 7/10 (70%) |
| Logic | 6/6 (100%) |
| Code reading | 4/4 (100%) |
| Patterns | 4/4 (100%) |
| **Overall** | **21/24 (87.5%)** |

Latency: mean 1.04 s, median 0.80 s, max 4.22 s per question.

The three misses, analyzed:

1. **q1** (mop profit): answered `60` — used the quantity sold instead of
   computing margin × quantity. (Note: this question flipped between the two
   executions — `360` in the first, `60` in the second — see determinism note.)
2. **q5** (X = 2Y, X+Y = 72): answered `36` — halved the sum instead of
   solving 3Y = 72. Consistent across both executions.
3. **q9** (probability as fraction in *lowest terms*): answered `5/10` —
   mathematically equivalent but violated the explicit format instruction.
   Scored wrong per the question's spec; flagged here as a near-miss.

The failure pattern is arithmetic-execution slips, not reasoning-structure
failures — every logic, code-reading and pattern problem was answered
correctly, several with the right answer leading a short explanation.

---

## 7. Autonomous software engineering (headless Hermes Agent)

`data/05-swe.json` — three disposable sandbox projects; the Hermes Agent
(headless, same local model, `--yolo`, 40-turn / 900 s budget) fixes or
implements them autonomously. Graded by unittest + SHA-256 guard checks.

| Task | Type | Result | Wall time | Test files intact |
| --- | --- | --- | --- | --- |
| `offbyone` | find & fix 2 off-by-one bugs | **PASS** | 114.0 s | yes |
| `parse_duration` | implement to spec (12 assertions) | **PASS** | 47.9 s | yes |
| `etl_debug` | locate & fix float-truncation bug | **PASS** | 47.5 s | yes |

**3/3 passed, mean 69.8 s/task.** Observations:

- `parse_duration`: implemented the full grammar (combined units, ordering
  validation, error cases) **on the first attempt** — 10/10 tests green with
  no iteration.
- `etl_debug`: pinpointed the exact line (`int(float(price))` truncation) and
  explained the fix in its summary.
- `offbyone`: produced the **correct** diff for both bugs
  (`i > window` → `i >= window`; `s[:n]` → `s[:n-3]`).

**Harness-bug disclosure:** the first execution of `offbyone` "failed" —
because *the benchmark's own test file* contained impossible expectations
(`11/3`, `13/3` where the true moving averages are `4.0`, `5.0`). The agent
did the right thing but could never pass the broken tests and ran to the
20-minute budget. The test was corrected (self-verified offline against the
correct implementation) and the task re-run: PASS in 114 s. This is reported
for transparency — the agent's behavior was correct in both executions.

---

## 8. Hardware efficiency observations

- **Hybrid residency is the enabler.** The 35B model (~33 GiB of files) does
  not fit in 8 GiB VRAM. Strata keeps ~29.7 GiB resident in system RAM
  (weights + KV + caches) with 7.1 GiB pinned in VRAM (dense layers,
  20K-token KV-resident window, MTP draft). The i7-10750H is a genuine
  co-processor, not a bottleneck: 2.7 cores average / 6 cores peak during
  decode-heavy work while the GPU handles prefill and attention.
- **MoE expert caching works.** 59–90% decode expert-cache hit rates bound
  the PCIe/RAM expert traffic; the remaining ~10–25% of routed experts are
  read over PCIe (measured per request in the engine log).
- **Prefix caching is the biggest agent-workload lever** (§3): 9× TTFT
  reduction, and it scales — warm TTFT stays ~0.2 s even at 256K context.
- **Speculative decoding (MTP)** lifts decode to 37–52 tok/s with 85–96%
  draft acceptance on real generations.
- **Power & thermals:** GPU 61–76 °C, 9–60 W draw (80 W cap) across idle →
  full benchmark load; CPU stayed ≤60% system-wide. The Max-Q card throttles
  nothing materially within these envelopes. (Per-second GPU temperature and
  power could not be sampled: this card's driver returns `N/A` for those
  fields in multi-field CSV queries — utilization and VRAM sampled fine at
  1 Hz; the quoted temps/power are representative manual readings.)
- **Memory discipline:** zero swap usage across every phase, including the
  256K-context runs; available system memory never fell below 24.6 GiB.

---

## 9. Limitations

1. **Single configuration.** One machine, one model, one engine build; no
   comparison against llama.cpp/vLLM/Ollama or other quantizations. These are
   absolute characterizations, not rankings.
2. **Synthetic long-context corpora.** Filler prose + planted needles; real
   document layouts (tables, code, mixed languages) may behave differently.
3. **Small suites.** 24 reasoning problems and 3 SWE tasks are indicative,
   not statistically strong; exact-match scoring penalizes format variance
   (see q9).
4. **Shared server.** The benchmarking agent shares the server with the
   platform under test. Isolation measures (server-quiet gating, idle agent
   turns) removed all measured contamination, but background gateway activity
   remains a variable on a personal machine.
5. **Reduced repeats at ≥64K** (1 run per level) due to prefill wall time.
6. **GPU temp/power telemetry** unavailable per-second on this card (driver
   CSV returns N/A); representative manual readings quoted instead.

---

## 10. Reproducing

Requirements: Linux with the Strata server serving `qwen4-35b-a3b-compact`
on `127.0.0.1:18924`, `hermes` on PATH, Python 3.11+ with `requests`.

```bash
cd benchmarks/2026-12-25

# Full suite (phases 0-5 + aggregation), ~1.5-2 h:
bash scripts/run_all.sh

# Or phase by phase:
python3 scripts/phase0_baseline.py      # system + software snapshot
python3 scripts/phase1_inference.py     # controlled inference (see isolation note below)
python3 scripts/phase2_sustained.py     # 30-min soak (--minutes N to shorten)
python3 scripts/phase3_longctx.py       # 4K→256K ladder (--levels 4096,8192 to shorten)
python3 scripts/phase4_reasoning.py     # 24-question suite (--limit N)
python3 scripts/phase5_swe.py           # SWE tasks (--only <task>, --budget <sec>)
python3 scripts/aggregate.py            # rebuild summary.json + tables
```

**Isolation note:** if anything else can generate inference load while a
phase runs (another agent session, gateway session processing), use
`bash scripts/phase1_isolated.sh` instead of phase 1 directly — it waits for
180 s of engine-log quiet before measuring. The same applies to any phase
run while another Hermes session is active.

---

## 11. Data index

| File | Contents |
| --- | --- |
| `data/00-baseline.json` | hardware/software/model baseline snapshot |
| `data/01-inference.json` | controlled inference + cache tests (isolated run) |
| `data/02-sustained.json` | 30-min soak: 984 requests + buckets |
| `data/03-longctx.json` | long-context ladder: 12 runs, scores, memory peaks |
| `data/04-reasoning.json` | 24 problems: replies, scores, match methods |
| `data/05-swe.json` | SWE tasks: results, wall times, guard hashes |
| `data/sampler-phase{1,2,3}.jsonl` | 1 Hz telemetry (GPU/CPU/RAM/swap/process) |
| `data/run.log` | full run history incl. the contaminated first attempts |
| `data/summary.json`, `data/summary-tables.md` | aggregated stats |

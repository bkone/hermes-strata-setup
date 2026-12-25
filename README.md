# My local Hermes setup on an 8 GB RTX 2070 — Qwen4-35B-A3B, Strata and Conduit

I'm running Hermes Agent against a local Qwen4-35B-A3B Compact model on an older laptop GPU. Strata makes the setup possible by moving expert weights and part of the context cache into system RAM. I use Hermes Conduit as a client for the agent, with both the inference server and Hermes dashboard running as systemd user services.

The surprising part is the speed: around **37 tokens/sec** during ordinary agent use, with observed long conversations reaching **260K tokens** on an 8 GB card.

## Benchmark report

A full reproducible benchmark of this setup — hardware baseline, controlled inference performance, a 30-minute soak, the 4K→256K long-context ladder, reasoning quality, and autonomous SWE tasks — was run on 2026-12-25. Results, methodology, harness scripts and raw data: [`benchmarks/2026-12-25/REPORT.md`](benchmarks/2026-12-25/REPORT.md).

## Quick specs

| Component | My setup |
| --- | --- |
| GPU | NVIDIA GeForce RTX 2070 Max-Q, 8 GiB VRAM (Turing, compute capability 7.5) |
| CPU | Intel Core i7-10750H, 6 cores / 12 threads |
| System memory | 64 GB class (about 62.6 GiB available to the OS) |
| Storage | NVMe SSDs, about 32 GiB for the local Qwen4 model directory |
| OS | Omarchy 4.6.1 (Arch-based Linux) |
| NVIDIA driver | 620.85.02 |
| Inference engine | Strata 0.1.84, CUDA build |
| Model | Qwen4-35B-A3B Compact, Strata Q4S expert pack |
| Agent | Hermes Agent v0.21.0, git install (commit `9fa23760`) |
| Client | Hermes Conduit, plugin `conduit_push` v0.298.2 |
| Configured context | 1,048,576 tokens (experimental; see the context notes below) |

## Measured performance

These are real requests from my inference logs on December 18, 2026, including reasoning and tool calls. I sampled 231 completed generations from the last 3,000 lines of the Strata systemd journal.

| Metric | Decode rate |
| --- | ---: |
| Mean | 37.6 tok/s |
| Median | 37.1 tok/s |
| Lowest in sample | 23.4 tok/s |
| Highest in sample | 51.6 tok/s |
| Latest request (512 generated tokens) | 35.3 tok/s |

Here are representative individual requests from the engine log. Cached input tokens were already available from previous turns. Prompt processing time covers the input read for that request; decoding speed is the engine's measured output rate.

| Total prompt | Cached tokens | New tokens read | Prompt processing | Decode |
| ---: | ---: | ---: | ---: | ---: |
| 15,999 | 0 | 15,999 | 27.9 s | 35.7 tok/s |
| 29,581 | 0 | 29,581 | 52.6 s | 37.0 tok/s |
| 40,080 | 39,313 | 767 | 2.0 s | 51.6 tok/s |
| 89,123 | 87,261 | 1,862 | 4.1 s | 51.1 tok/s |
| 93,508 | 93,307 | 201 | 1.0 s | 35.3 tok/s |
| 260,635 | 258,562 | 2,073 | 5.1 s | 36.6 tok/s |

These are observations from a single machine under a real workload. The short processing times for long conversations depend heavily on prompt reuse. I haven't run a controlled cold-prefill benchmark at 260K or 1M tokens.

## How it fits together

```mermaid
flowchart LR
    C[Hermes Conduit] --> H["Hermes dashboard<br/>127.0.0.1:9119"]
    H --> A[Hermes Agent]
    A -->|"OpenAI-compatible API"| S["Strata<br/>127.0.0.1:18924/v1"]
    S --> G["RTX 2070 Max-Q<br/>8 GiB VRAM"]
    S --> R["System RAM<br/>Experts and KV cache"]
    S --> D["NVMe SSD<br/>Model files and PLE table"]
```

## How Strata fits the model

The useful part of the Compact build is that the system doesn't have to hold every expert in GPU memory. The startup log shows the following allocations and settings:

- 1,714 expert slots in GPU memory, taking about 2.06 GiB.
- An 11.34 GiB page-locked expert tier in host RAM, with PCIe transfers and CPU workers for experts outside the GPU cache.
- 20,480 KV cells per QSA layer resident in VRAM, with 5.63 GiB of pinned RAM for the streamed KV cache.
- A conversation cache sized at 15,872 MiB by Strata.
- Five CPU expert-pool workers, plus a host thread.
- About 612 MiB of VRAM free immediately after loading. A later NVIDIA driver reading showed 7,324 MiB in use out of 8,192 MiB.

In my last request, the expert cache reported an 81.2% hit rate, with another 14.9% of routed experts read over PCIe. Reusing hot experts and previous prompt state helps make an interactive agent practical on this hardware.

## Strata configuration

I installed [Strata](https://github.com/Niko1221/Strata) on Linux and prepared its Qwen4-35B-A3B Compact preset. The generated service profile lives at `~/.config/strata/qwen4-compact-1m.service.json`.

These are the data-independent engine arguments from that profile:

```text
--ple-io direct
--expert-cache auto
--kv-grow
--prefill 4096
--kv q4_0
--spec 2
--max-context 1048576
--kv-resident 20480
```

The profile also sets:

```json
{
  "exe": "component:strata-q4-lite",
  "model_name": "qwen4-35b-a3b-compact",
  "arch": "qwen4exp_q4_lite",
  "host": "127.0.0.1",
  "port": 18924,
  "gpu": 0,
  "drafting": "off",
  "qwen4_mtp_mode": "auto",
  "qwen4_mtp_spec": 2,
  "effort": "off",
  "thinking": "off",
  "env": {
    "STRATA_PREFILL_CPU_SHARE": "auto",
    "STRATA_KV_GROW": "0"
  }
}
```

Keep the model-specific paths from your own Strata-generated profile (the pack, native GGUF, PLE GGUF, expert profile, tokenizer and MTP files). The excerpt above omits those paths.

A few details:

- `--kv q4_0` reduces the KV cache footprint.
- `--kv-resident 20480` enables the VRAM-resident portion of the streamed context cache.
- `--expert-cache auto` lets Strata size its GPU expert cache against available VRAM.
- `--ple-io direct` reads the per-layer embedding table directly from disk.
- `--prefill 4096` requests a 4,096-token prefill chunk. At startup Strata shrinks it to 2,048 to fit the available buffers.
- MTP (multi-token prediction) is configured to use the model's native draft layer automatically, with speculative depth 2. The engine log confirms draft acceptance during real requests.
- Strata's default thinking is off, while incoming Hermes requests can select a reasoning effort.

### The context limit

The server advertises 1,048,576 tokens and Hermes uses the same context length. The startup log warns that this exceeds the model's trained 262,144-token context and that the current profile has no RoPE scaling active. The largest request observed in my logs was 260,635 tokens, which is still within that trained limit.

For this setup, 1M is a configured capacity. I still need to test recall, reasoning quality, and speed at longer lengths. The engine suggests `--rope-scaling yarn --rope-scale 4` for extending the context; I haven't applied or benchmarked that change.

## Hermes configuration

The relevant portion of `~/.hermes/config.yaml`:

```yaml
model:
  default: qwen4-35b-a3b-compact
  provider: custom
  base_url: http://127.0.0.1:18924/v1
  api_mode: chat_completions
  context_length: 1048576

agent:
  max_turns: 500
  reasoning_effort: medium

compression:
  enabled: true
  threshold: 0.5
  target_ratio: 0.2
  protect_last_n: 20
  protect_first_n: 3

delegation:
  max_iterations: 250

terminal:
  backend: local
  timeout: 180

plugins:
  enabled:
    - conduit_push
```

With a compression threshold of 0.5, Hermes is configured to compact at roughly half the advertised context (524,288 tokens, subject to its token accounting). Medium reasoning gives Hermes a larger reasoning budget than Strata's default setting. The agent runs terminal commands locally, so its tool access is tied to the host user account.

## Keeping both services running

I use systemd user services so I can start the agent from Conduit without manually opening the inference server each time.

Save this as `~/.config/systemd/user/strata-qwen4.service`:

```ini
[Unit]
Description=Strata Qwen4 Compact 1M inference server

[Service]
Type=simple
ExecStart=%h/.local/bin/strata serve --profile %h/.config/strata/qwen4-compact-1m.service.json --host 127.0.0.1 --port 18924 --parallel 1
Restart=on-failure
RestartSec=10s
TimeoutStopSec=60s

[Install]
WantedBy=default.target
```

Save this as `~/.config/systemd/user/hermes-dashboard.service`:

```ini
[Unit]
Description=Hermes Agent web dashboard for Conduit
Wants=strata-qwen4.service
After=strata-qwen4.service

[Service]
Type=simple
ExecStart=%h/.local/bin/hermes dashboard --host 127.0.0.1 --port 9119 --no-open --skip-build
Restart=on-failure
RestartSec=10s
TimeoutStopSec=60s

[Install]
WantedBy=default.target
```

After installing the model and Hermes and building the dashboard, enable the services:

```bash
systemctl --user daemon-reload
systemctl --user enable --now strata-qwen4.service hermes-dashboard.service
journalctl --user -u strata-qwen4.service -f
```

Wait until Strata reports its API is ready. The service dependency orders startup, but model loading can take a minute or two. The inference API listens at `http://127.0.0.1:18924/v1` and the dashboard at `http://127.0.0.1:9119`. Both use loopback addresses.

## Conduit

I use [Hermes Conduit](https://hermesconduit.app/) to interact with Hermes. The notifier plugin needs to be installed on the host where Hermes is running.

```bash
hermes plugins install kaishi00/hermes-conduit-notifier --enable
systemctl --user restart hermes-dashboard.service
hermes plugins list
```

My installed plugin appears as `conduit_push`, and Hermes mounts its dashboard API routes at `/api/plugins/conduit_push/`. I keep installation scanning enabled after setup. The actual plugin's installation scan flagged the checkout, so review any scanner findings before proceeding. Client connection and authentication details are specific to each installation.

## Reproducing the performance numbers

The following command calculates the same statistics from the most recent 3,000 journal lines without copying prompts, responses or credentials:

```bash
journalctl --user -u strata-qwen4.service -n 3000 --no-pager -o cat |
python -c '
import re, statistics, sys
rates = [float(x) for x in re.findall(
    r"done: \d+ tokens in .*?\(([\d.]+) tok/s\)", sys.stdin.read()
)]
if rates:
    print(f"Generations: {len(rates)}")
    print(f"Mean: {statistics.mean(rates):.1f} tok/s")
    print(f"Median: {statistics.median(rates):.1f} tok/s")
    print(f"Range: {min(rates):.1f}–{max(rates):.1f} tok/s")
    print(f"Latest: {rates[-1]:.1f} tok/s")
'
```

For per-request prefill times, cached input counts and decode rates, see Strata's engine log at `~/.local/state/strata/launch/qwen4-compact-1m.engine.log`.

## Trade-offs and limits

- This setup benefits from 64 GB of system RAM and fast NVMe storage. A smaller RAM configuration could behave very differently.
- Long cold prompts take longer than cached follow-up requests.
- The model directory alone takes about 32 GiB of disk.
- The 1M-token setting is experimental, with recall and quality beyond 262K still unverified.
- These results come from ordinary agent usage on one machine, with different prompt sizes and output lengths. I haven't compared every engine or quantization.
- I documented the setup with help from an AI assistant, using the host's configuration and measured inference logs.

## Experiment: the Local Autonomous Software Engineering Challenge

On December 24, 2026 I ran the Hermes agent on this machine through an
autonomous build challenge: design and implement a production-ready,
self-hosted CI/CD orchestration platform from scratch — FastAPI backend,
React frontend, PostgreSQL, YAML pipelines executed as parallel DAGs in
isolated Docker containers, RBAC and auth, a secrets vault, real-time
logs, retries and crash recovery, SBOM generation and security scanning,
OpenTelemetry, automated tests, a Compose deployment, and full
documentation — under hard rules: design before code, diagnose test
failures independently, security-review your own work and fix what it
finds, no external LLM APIs, don't stop until it works, and back every
claim with evidence.

It worked. The write-up — architecture, results (64/64 tests passing,
30/30 live end-to-end checks against the deployed stack, browser-verified
UI, clean bandit and pip-audit runs), the six real bugs the verification
gates caught along the way, and how to run it — is in
[`experiments/local-autonomous-se-challenge/`](experiments/local-autonomous-se-challenge/).
The generated code ("Forge") ships alongside that write-up under its
`forge/` directory, and the raw verification transcripts are in its
`evidence/` directory.

Quick start (from the repo root):

```bash
cd experiments/local-autonomous-se-challenge/forge
cp .env.example .env    # fill in the values it documents
docker compose up --build -d
# UI: http://localhost:8080 — log in with the admin account from .env
```

## Links

- [Strata inference engine](https://github.com/Niko1221/Strata)
- [Hermes Agent](https://github.com/NousResearch/hermes-agent)
- [Hermes Conduit](https://hermesconduit.app/)
- [Conduit notifier plugin](https://github.com/kaishi00/hermes-conduit-notifier)
- [Omarchy](https://omarchy.org/)
- [Reddit setup that inspired this write-up](https://www.reddit.com/r/hermesagent/comments/1yn8u7s/my_local_hermes_setup_uncensored_qwen435ba3b_with/)

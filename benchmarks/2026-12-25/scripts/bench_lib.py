"""Shared harness library for the 2026-12-25 Hermes + Strata benchmark.

Talks to the local Strata OpenAI-compatible endpoint, measures client-side and
server-side inference metrics, diffs the Strata engine log per request (expert
cache / KV streaming / speculative-decode stats), and samples system telemetry
(GPU, CPU, RAM, strata process) at 1 Hz.
"""
import json
import os
import re
import subprocess
import threading
import time
import statistics
from pathlib import Path

import requests

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent                      # benchmarks/2026-12-25
DATA = ROOT / "data"
DATA.mkdir(parents=True, exist_ok=True)

BASE_URL = os.environ.get("STRATA_BASE_URL", "http://127.0.0.1:18924/v1")
MODEL = os.environ.get("STRATA_MODEL", "qwen4-35b-a3b-compact")
ENGINE_LOG = Path(os.environ.get(
    "STRATA_ENGINE_LOG",
    "/home/bk/.local/state/strata/launch/qwen4-compact-1m.engine.log"))

TECH_SENTENCES = [
    "The operating system schedules threads onto cores using a work-conserving queue that balances load across the run queue.",
    "Memory bandwidth is often the limiting factor for inference workloads rather than raw compute throughput.",
    "A branch misprediction flushes the pipeline and costs tens of cycles of wasted work on modern out-of-order cores.",
    "Cache lines are typically sixty-four bytes and the coherence protocol tracks the state of each line in every core cache.",
    "Speculative decoding drafts several tokens with a small model and verifies them in parallel with the target model.",
    "Quantization to four bits reduces memory traffic by roughly a factor of eight compared with sixteen bit weights.",
    "The kernel moves pages between memory tiers based on access frequency hints gathered by the hardware page walker.",
    "Prefill workloads are compute bound while decode workloads are memory bound because each step reads the full weight set.",
    "Expert routing selects a sparse subset of feed forward blocks per token which keeps active parameters small.",
    "The PCIe bus connects the host memory pool to the device memory and limits how fast weights can be streamed in.",
    "Batching requests amortizes weight reads across many sequences and raises effective throughput at some latency cost.",
    "A prefix cache stores key value tensors for repeated prompt prefixes so later requests skip recomputation.",
    "Thermal limits on mobile GPUs cause clocks to drop under sustained load which reduces achieved tokens per second.",
    "The tokenizer splits text into subword units and the embedding table maps each unit to a dense vector.",
    "Attention complexity grows quadratically with context length which motivates sparse and linear attention variants.",
    "Sampling strategies such as temperature scaling reshape the probability distribution before a token is chosen.",
    "The scheduler admits waiting requests when free key value blocks become available and preempts low priority work otherwise.",
    "Numerical stability in low precision training requires loss scaling and careful accumulation of gradients.",
    "Device to host copies of sampled tokens happen once per step and are cheap compared with the matrix multiplies.",
    "Kernel fusion reduces launch overhead by combining several elementwise operations into a single device program.",
    "The model checkpoint stores weights in a tiled layout that matches the kernel access pattern for efficient loading.",
    "Paged key value management avoids fragmentation by allocating fixed size blocks and freeing them on sequence end.",
    "Draft models must be well aligned with the target model or the acceptance rate of speculative tokens collapses.",
    "Power management policies trade clock frequency against sustained throughput and can be tuned per workload phase.",
    "The inference engine keeps a small pool of checkpoints so conversations can be parked and restored quickly.",
    "Memory fragmentation in the key value cache forces compaction passes that stall decoding until they finish.",
    "Continuous batching lets new sequences join a running batch at token boundaries instead of waiting for the batch to end.",
    "The attention kernel tiles the query and key matrices to fit shared memory and reuse data across warps.",
    "RoPE position embeddings rotate query and key vectors so that relative positions emerge from the dot product.",
    "Weight only quantization keeps activations in higher precision while storing the bulk of the model in low bits.",
]

LOGISTICS_SENTENCES = [
    "The harbor master logged forty-two containers arriving at dawn of which seventeen were flagged for inspection.",
    "Customs cleared the shipment after verifying the manifest against the original purchase order.",
    "The crane operator reported a delay of ninety minutes while the gantry was repositioned for the heavy lift.",
    "Warehouse staff recorded the inventory count at one hundred twenty-eight pallets stacked on the north rack.",
    "The freight supervisor noted that the vessel departed two hours ahead of the scheduled departure window.",
    "Insurance documents were filed listing the declared value of the cargo at nineteen thousand euros.",
    "The customs broker stamped the paperwork with reference number forty-four alpha before noon.",
    "Stevedores unloaded the grain sacks onto conveyor belts bound for the silo number three.",
    "The port authority issued a notice about dredging operations affecting the southern anchorage.",
    "A tally clerk verified that the container seal matched the number printed on the bill of lading.",
    "The logistics coordinator rescheduled the barge transport because of high water at the lock.",
    "Inspectors found a discrepancy of three crates between the warehouse receipt and the shipping manifest.",
    "The terminal operator updated the berth allocation for the afternoon shift in the dispatch system.",
    "Cold storage units reported a temperature excursion of two degrees above the set point for six hours.",
    "The freight forwarder emailed the consignee a tracking update citing weather delays over the strait.",
    "Auditors reviewed the ledger entries for the quarter and flagged two late postings for correction.",
    "The dockworkers completed the lashings on the deck cargo before the vessel left for the southern route.",
    "A supervisor logged the refueling of the terminal tractor at forty-two liters of diesel.",
    "The shipping clerk filed the export declaration under reference eleven bravo for the quarterly report.",
    "Port sensors recorded a draft of nine point four meters on the inbound vessel at the entrance buoy.",
    "The yard clerk moved the empty containers to the stacking area behind the rail line for later pickup.",
    "A telegram arrived from the agent in the north listing new berths effective from the first of the month.",
    "The quality checker weighed a sample batch of five crates and found the average within tolerance.",
    "Terminal radios carried a maintenance request for the number two gantry reported by the night shift.",
    "The freight agent confirmed that the consignment would clear the customs desk before the weekend.",
    "A clerk in the records office archived the voyage report under the folio number for the winter season.",
    "The harbor pilot guided the loaded vessel through the channel at a speed of six knots.",
    "Stocktake revealed one pallet missing from the west rack which was later located in the inspection bay.",
    "The terminal logged a power fluctuation that briefly dimmed the quay lights during the storm.",
    "Dispatch sent a notice to all tenants about the temporary closure of the east gate for repairs.",
]


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def find_strata_pid():
    try:
        out = subprocess.run(["pgrep", "-f", "strata --serve"],
                             capture_output=True, text=True, timeout=5)
        pids = out.stdout.split()
        return int(pids[0]) if pids else None
    except Exception:
        return None


def _read_proc_stat():
    with open("/proc/stat") as f:
        line = f.readline()
    parts = line.split()
    vals = [int(x) for x in parts[1:]]
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    total = sum(vals)
    return total, idle


class Sampler(threading.Thread):
    """1 Hz telemetry thread: GPU, CPU, system memory, strata RSS/CPU -> JSONL."""

    def __init__(self, name):
        super().__init__(daemon=True)
        self.name = name
        self.path = DATA / f"sampler-{name}.jsonl"
        self._stop = threading.Event()
        self.samples = []
        self._lock = threading.Lock()

    def _read_stat(self):
        with open("/proc/stat") as f:
            line = f.readline()
        parts = line.split()
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        return sum(vals), idle

    def run(self):
        prev_stat = self._read_stat()
        prev_t = time.monotonic()
        pid = find_strata_pid()
        clk = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        prev_j = None
        with open(self.path, "w") as out_f:
            while not self._stop.is_set():
                time.sleep(1.0)
                t = time.monotonic()
                s = {"t": round(t, 3), "wall": round(time.time(), 3), "iso": now_iso()}
                try:
                    q = subprocess.run(
                        ["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,"
                         "temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
                        capture_output=True, text=True, timeout=5)
                    v = q.stdout.strip().split(", ")
                    if len(v) >= 4:
                        s["gpu_util"] = int(v[0])
                        s["gpu_mem_mib"] = int(v[1])
                        s["gpu_temp_c"] = int(v[2])
                        s["gpu_power_w"] = float(v[3])
                except Exception:
                    pass
                stat = self._read_stat()
                dt = t - prev_t
                if prev_stat[0] > 0 and dt > 0:
                    d_tot = stat[0] - prev_stat[0]
                    d_idle = stat[1] - prev_stat[1]
                    s["cpu_pct"] = round(100.0 * (1 - d_idle / d_tot), 1) if d_tot > 0 else None
                prev_stat = stat
                prev_t = t
                try:
                    mi = {}
                    with open("/proc/meminfo") as mf:
                        for line in mf:
                            k, _, v = line.partition(":")
                            mi[k.strip()] = int(v.split()[0])
                    s["mem_available_mib"] = mi.get("MemAvailable", 0) // 1024
                    s["swap_free_mib"] = mi.get("SwapFree", 0) // 1024
                except Exception:
                    pass
                if pid:
                    try:
                        with open(f"/proc/{pid}/status") as sf:
                            for line in sf:
                                if line.startswith("VmRSS"):
                                    s["strata_rss_mib"] = int(line.split()[1]) // 1024
                                    break
                        raw = open(f"/proc/{pid}/stat").read()
                        parts = raw[raw.rindex(")") + 2:].split()
                        j = int(parts[11]) + int(parts[12])
                        if prev_j is not None and dt > 0:
                            s["strata_cpu_pct"] = round(100.0 * (j - prev_j) / (clk * dt), 1)
                        prev_j = j
                    except Exception:
                        pass
                with self._lock:
                    self.samples.append(s)
                try:
                    out_f.write(json.dumps(s) + "\n")
                    out_f.flush()
                except Exception:
                    pass

    def stop(self):
        self._stop.set()
        self.join(timeout=5)

    def window(self, w0, w1):
        """Samples whose wall-clock timestamp falls in [w0, w1]."""
        with self._lock:
            return [s for s in self.samples if w0 <= s.get("wall", s["t"]) <= w1]

    def summarize(self, samples=None):
        samples = samples or self.samples
        out = {"n": len(samples)}
        for k in ("gpu_util", "gpu_mem_mib", "gpu_temp_c", "gpu_power_w",
                  "cpu_pct", "strata_cpu_pct", "strata_rss_mib",
                  "mem_available_mib", "swap_free_mib"):
            vals = [s[k] for s in samples if isinstance(s.get(k), (int, float))]
            if vals:
                out[k + "_min"] = min(vals)
                out[k + "_max"] = max(vals)
                out[k + "_mean"] = round(sum(vals) / len(vals), 2)
        return out


ENGINE_PATTERNS = {
    "expert_cache": r"decode expert cache hit rate: ([\d.]+)% \((\d+) hits / (\d+) lookups\)",
    "kv_stream": r"KV streaming: ([\d.]+)% of (\d+) block reads hit VRAM, ([\d.]+) MiB read from RAM",
    "request": (r"prompt (\d+) tokens = (\d+) reused \+ (\d+) read in (\d+) ms "
                r"\(([\d.]+) tok/s\), (\d+) generated in (\d+) ms "
                r"\(([\d.]+) tok/s\), drafts accepted (\d+) of (\d+)"),
    "restore": r"conversation cache: restored (\d+) tokens \(live\) in ([\d.]+) ms",
    "park": r"conversation cache: parked (\d+) tokens in ([\d.]+) ms",
    "suffix_drafts": r"suffix drafts: (\d+) windows, (\d+) of (\d+) drafts accepted",
}


def _log_offset():
    try:
        return ENGINE_LOG.stat().st_size
    except OSError:
        return 0


def engine_window(start_off, prompt_tokens=None):
    """Parse engine-log lines written since start_off; attribute the request line."""
    try:
        size = ENGINE_LOG.stat().st_size
        off = start_off if size >= start_off else 0
        with open(ENGINE_LOG, "rb") as f:
            f.seek(off)
            new = f.read().decode("utf-8", errors="replace")
    except OSError:
        return {}
    res = {}
    for k, pat in ENGINE_PATTERNS.items():
        ms = re.findall(pat, new)
        if not ms:
            continue
        if k == "request":
            # prefer the line whose prompt-token count matches this request
            best = None
            for m in ms:
                if prompt_tokens is not None and int(m[0]) == int(prompt_tokens):
                    best = m
            if best is None:
                best = ms[-1]
            res["request"] = {
                "prompt_tokens": int(best[0]), "reused_tokens": int(best[1]),
                "read_tokens": int(best[2]), "prefill_ms": int(best[3]),
                "prefill_tok_s": float(best[4]), "gen_tokens": int(best[5]),
                "gen_ms": int(best[6]), "gen_tok_s": float(best[7]),
                "drafts_accepted": int(best[8]), "drafts_total": int(best[9]),
            }
        elif k == "expert_cache":
            m = ms[-1]
            res["expert_cache"] = {"hit_rate_pct": float(m[0]),
                                   "hits": int(m[1]), "lookups": int(m[2])}
        elif k == "kv_stream":
            m = ms[-1]
            res["kv_stream"] = {"vram_hit_pct": float(m[0]), "block_reads": int(m[1]),
                                "ram_read_mib": float(m[2])}
        elif k in ("restore", "park"):
            res[k] = {"tokens": int(ms[-1][0]), "ms": float(ms[-1][1])}
        elif k == "suffix_drafts":
            res["suffix_drafts"] = {"windows": int(ms[-1][0]),
                                    "accepted": int(ms[-1][1]), "total": int(ms[-1][2])}
    return res


def measure(messages, max_tokens=256, temperature=0.0, timeout=600,
            system=None, label="", stream=True, extra_meta=None):
    """One chat-completions call with full telemetry. Returns a result dict."""
    msgs = messages
    if system:
        msgs = [{"role": "system", "content": system}] + msgs
    payload = {"model": MODEL, "messages": msgs, "max_tokens": max_tokens,
               "temperature": temperature, "stream": stream}
    if stream:
        payload["stream_options"] = {"include_usage": True}
    log_off = _log_offset()
    wall0 = time.time()
    t0 = time.monotonic()
    ttft = None
    first_chunk = None
    text = ""
    usage = None
    finish = None
    err = None
    used_stream = stream
    try:
        r = requests.post(BASE_URL + "/chat/completions", json=payload,
                          stream=True, timeout=(20, timeout))
        if r.status_code >= 400:
            err = f"HTTP {r.status_code}: {r.text[:200]}"
            r.close()
        else:
            for raw in r.iter_lines():
                if time.monotonic() - t0 > timeout:
                    err = "client timeout"
                    break
                if not raw or not raw.startswith(b"data: "):
                    continue
                if first_chunk is None:
                    first_chunk = time.monotonic()
                body = raw[6:]
                if body == b"[DONE]":
                    break
                try:
                    chunk = json.loads(body)
                except json.JSONDecodeError:
                    continue
                for ch in chunk.get("choices") or []:
                    delta = ch.get("delta") or {}
                    c = delta.get("content") or ""
                    if c and ttft is None:
                        ttft = time.monotonic()
                    text += c
                    if ch.get("finish_reason"):
                        finish = ch["finish_reason"]
                if chunk.get("usage"):
                    usage = chunk["usage"]
            r.close()
            if usage is None and stream:
                # usage missing in stream; fall back to one non-streamed call
                payload["stream"] = False
                payload.pop("stream_options", None)
                try:
                    r2 = requests.post(BASE_URL + "/chat/completions", json=payload,
                                       timeout=(20, timeout))
                    if r2.status_code < 400:
                        d = r2.json()
                        usage = d.get("usage")
                        used_stream = False
                except Exception:
                    pass
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    t1 = time.monotonic()
    total_s = t1 - t0
    prompt_tokens = (usage or {}).get("prompt_tokens")
    completion_tokens = (usage or {}).get("completion_tokens")
    res = {
        "label": label,
        "started_wall": wall0, "started_iso": now_iso(),
        "total_s": round(total_s, 3),
        "ttft_s": round(ttft - t0, 3) if ttft else None,
        "first_chunk_s": round(first_chunk - t0, 3) if first_chunk else None,
        "decode_wall_s": round(total_s - (ttft - t0), 3) if ttft else None,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "cached_tokens": (usage or {}).get("cached_tokens"),
        "server_timings": None,
        "finish_reason": finish,
        "text_head": text[:400],
        "text_tail": text[-200:],
        "text_full": text[:2000],
        "text_len": len(text),
        "error": err,
        "streamed": used_stream,
    }
    if usage and usage.get("timings"):
        res["server_timings"] = usage["timings"]
    if prompt_tokens and res["ttft_s"]:
        res["client_prefill_tok_s"] = round(prompt_tokens / res["ttft_s"], 1)
    if completion_tokens and res["decode_wall_s"] and res["decode_wall_s"] > 0.05:
        res["client_decode_tok_s"] = round(completion_tokens / res["decode_wall_s"], 1)
    if prompt_tokens and completion_tokens and total_s > 0:
        res["client_e2e_tok_s"] = round((prompt_tokens + completion_tokens) / total_s, 1)
    res["engine"] = engine_window(log_off, prompt_tokens)
    if extra_meta:
        res["meta"] = extra_meta
    return res


def stats(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    if not vals:
        return None
    out = {"n": len(vals), "mean": round(sum(vals) / len(vals), 3),
           "min": round(min(vals), 3), "max": round(max(vals), 3)}
    out["median"] = round(statistics.median(vals), 3)
    out["stdev"] = round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0
    return out


def stat_block(name, metric_keys, records):
    """Build mean/median/min/max/stddev for each metric key over records."""
    out = {}
    for k in metric_keys:
        vals = [r.get(k) for r in records if isinstance(r.get(k), (int, float))]
        st = stats(vals)
        if st:
            out[k] = st
    out["_label"] = name
    out["_runs"] = len(records)
    return out


def prose(target_tokens, seed=0, pool=None):
    """Deterministic filler prose of roughly target_tokens tokens (~4 chars/token)."""
    import random
    rng = random.Random(seed)
    pool = pool or TECH_SENTENCES
    target_chars = int(target_tokens * 4)
    parts = []
    n = 0
    while n < target_chars:
        parts.append(rng.choice(pool))
        n += 60
    return " ".join(parts)[:target_chars + 200]

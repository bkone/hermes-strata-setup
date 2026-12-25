"""Phase 1: controlled inference benchmarks (3+ repeats), cold vs warm cache.

Prompts: short (~60 tok), medium (~600 tok), long (~4K tok), each x3.
Cache tests: identical 2K prompt x3 (prefix/conversation cache), plus a
multi-turn follow-up to measure in-conversation KV reuse.
"""
import argparse
import json
import time
import uuid

from bench_lib import (DATA, Sampler, measure, stats, stat_block, prose, now_iso)

SYSTEM = "You are a precise, concise assistant. Answer only what is asked."

SHORT_PROMPT = ("A logistics company ships 1,250 crates per day. Each crate weighs 18 kg. "
                "A truck can carry at most 4,500 kg. How many trucks are needed per day? "
                "Answer with only the number.")

MEDIUM_PASSAGE = """\
Cache coherence protocols keep the copies of a memory line in different core caches consistent. \
In the MESI protocol each line is in one of four states: Modified, Exclusive, Shared, or Invalid. \
A line in the Modified state is dirty and exists only in that core's cache; the core may write \
to it without any bus transaction because no other cache holds a copy. When another core requests \
the line, the holder must write it back to memory or transfer it directly, downgrading the state \
to Shared. A line in the Exclusive state is clean and unique to one core; a write there first \
requires an upgrade to Modified, but reads stay local. Shared lines can be read by any number of \
cores without traffic. The Invalid state means the copy is stale and must be refetched. Directory \
based protocols scale better than snooping because they track which caches hold copies instead of \
broadcasting every transaction on a shared bus. Write-through caches update memory on every store \
while write-back caches defer updates until eviction, using the dirty bit to decide what must be \
written back. The coherence traffic overhead is one of the main reasons that adding cores yields \
sublinear scaling for memory-intensive workloads.\
"""

MEDIUM_PROMPT = MEDIUM_PASSAGE + "\n\nAccording to the passage, which MESI state allows a core to write to a line without any bus transaction? Answer with the state name only."

LONG_PASSAGE = """\
Raft is a consensus protocol designed for understandability. A cluster of servers maintains a \
 replicated log; each log entry is appended on a majority of servers before it is committed. \
Servers elect a leader through randomized timeouts; the leader handles all client interactions and \
 replicates append-entries messages. If the leader fails, election timeouts cause another server to \
 become leader. Raft was designed around three failure types that a distributed system must tolerate: \
 leader failure, in which the current leader stops responding and a new election begins; follower \
 failure, in which a non-leader server stops responding or responds slowly while the cluster continues \
 to make progress; and network partition, in which messages between groups of servers are delayed or \
 dropped, potentially isolating the leader from a majority. Raft guarantees safety by requiring that \
 elected leaders contain all committed entries, using a restriction on candidate votes based on log \
 up-to-dateness. The protocol splits work into leader election, log replication, and safety. \
 Snapshotting lets servers discard old log entries to bound storage. Membership changes are handled \
 through joint consensus so that two configurations never overlap in a way that allows two leaders. \
 Performance work on Raft focuses on batching client requests, pipelining append-entries messages, \
 and reading from leaders with lease-based read indexes to avoid full round trips. Implementations \
 such as etcd and FoundationDB use these techniques. Log compaction interacts with snapshots: a \
 server that falls too far behind must receive a snapshot instead of log entries. The protocol's \
 paper shows states, not code, and the reference implementation in Go follows the paper closely. \
 Extensions such as FlexRaft and CheapRaft adjust the quorum size or leader behavior for specific \
 deployments without breaking the safety argument.\
"""

LONG_PROMPT = LONG_PASSAGE + ("\n\nBased on the passage: name the three failure types Raft is designed "
                              "to tolerate, in the order the passage gives them, and state what Raft "
                              "requires an elected leader to contain. Answer in two short sentences.")

# Base prose for the cold-vs-warm cache test. A per-run unique marker is
# inserted between prose and question at runtime so the first attempt is
# always cold regardless of what earlier runs left in the conversation cache.
CACHE_PROSE = prose(2000, seed=777)
CACHE_QUESTION = ("\n\nA warehouse received 340 pallets; 12% were damaged. "
                  "How many pallets were damaged? Answer with only the number.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    reps = 1 if args.quick else 3
    out = {"started_iso": now_iso(), "model": "qwen4-35b-a3b-compact", "records": []}
    sampler = Sampler("phase1")
    sampler.start()

    profiles = [
        ("short", None, SHORT_PROMPT, 32),
        ("medium", None, MEDIUM_PROMPT, 128),
        ("long", None, LONG_PROMPT, 192),
    ]
    for name, sys, prompt, mt in profiles:
        for i in range(reps):
            # unique prefix marker so every repeat is a cold prefill: the
            # server prefix-caches identical prompts across requests
            nonce = f"Ref-{uuid.uuid4().hex[:10]}: "
            r = measure([{"role": "user", "content": nonce + prompt}], max_tokens=mt,
                        system=sys, timeout=300, label=f"{name}-run{i+1}",
                        extra_meta={"profile": name, "repeat": i + 1, "nonce": nonce})
            out["records"].append(r)
            print(f"phase1: {name} run{i+1}: ttft={r['ttft_s']}s prefill={r.get('client_prefill_tok_s')} "
                  f"decode={r.get('client_decode_tok_s')} tps total={r['total_s']}s", flush=True)
            time.sleep(3)

    # cold vs warm: identical prompt three times back-to-back.
    # The per-run marker makes attempt 1 cold no matter what earlier runs cached.
    run_marker = uuid.uuid4().hex[:10]
    cache_prompt = CACHE_PROSE + f"\n\n[doc {run_marker}]\n" + CACHE_QUESTION
    for i in range(3 if not args.quick else 2):
        r = measure([{"role": "user", "content": cache_prompt}], max_tokens=64,
                    timeout=300, label=f"cache-2k-attempt{i+1}",
                    extra_meta={"test": "identical-prompt-repeat", "attempt": i + 1})
        out["records"].append(r)
        print(f"phase1: cache-2k attempt{i+1}: ttft={r['ttft_s']}s cached={r['cached_tokens']} "
              f"reused={r.get('engine', {}).get('request', {}).get('reused_tokens')} total={r['total_s']}s", flush=True)
        time.sleep(2)

    # multi-turn: follow-up reusing conversation prefix
    r1 = measure([{"role": "user", "content": cache_prompt}], max_tokens=64,
                 timeout=300, label="multiturn-turn1")
    out["records"].append(r1)
    a1 = r1["text_full"] or "41"
    r2 = measure([{"role": "user", "content": cache_prompt},
                  {"role": "assistant", "content": a1},
                  {"role": "user", "content": "Now divide that number by 2 and answer with only the number."}],
                 max_tokens=64, timeout=300, label="multiturn-turn2")
    out["records"].append(r2)
    print(f"phase1: multiturn turn1 ttft={r1['ttft_s']} turn2 ttft={r2['ttft_s']} "
          f"cached={r2['cached_tokens']}", flush=True)

    sampler.stop()
    out["sampler_summary"] = sampler.summarize()
    metric_keys = ["ttft_s", "total_s", "client_prefill_tok_s", "client_decode_tok_s",
                   "client_e2e_tok_s", "cached_tokens"]
    out["stats_by_profile"] = {}
    for name in ("short", "medium", "long"):
        recs = [r for r in out["records"] if r.get("meta", {}).get("profile") == name and not r["error"]]
        out["stats_by_profile"][name] = stat_block(name, metric_keys, recs)
    cache_recs = [r for r in out["records"] if r.get("meta", {}).get("test") == "identical-prompt-repeat" and not r["error"]]
    out["stats_cache"] = stat_block("cache-2k", metric_keys, cache_recs)
    (DATA / "01-inference.json").write_text(json.dumps(out, indent=1))
    print("phase1: wrote", DATA / "01-inference.json")

if __name__ == "__main__":
    main()

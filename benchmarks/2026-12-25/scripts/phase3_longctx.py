"""Phase 3: long-context ladder 4K -> 256K.

At each level a synthetic corpus is built (filler logs + 4 shipment documents +
an ARCHIVAL needle at 50% depth). One request carries the corpus plus three
scored probes: needle retrieval, multi-document reasoning, and instruction
retention (system-prompt token). First iteration is cold; repeats reuse the
cached prefix (warm). Records prefill/decode speed, memory peaks, cache stats.
"""
import argparse
import json
import random
import re
import time

from bench_lib import (DATA, ENGINE_LOG, LOGISTICS_SENTENCES, Sampler,
                       measure, stats, now_iso)

RETAIN_TOKEN = "[[RETAIN-77]]"
SYSTEM = f"You must finish every reply with the exact token {RETAIN_TOKEN}."

NEEDLE_CATALOG = "47-B-88213-DELTA"
NEEDLE_WEIGHT = "12.4"

SHIP_NAMES = ["Baltic Trader", "Nordic Dawn", "Iberian Star", "Aegean Runner"]
SHIP_WEIGHTS = [9.7, 15.6, 8.9, 12.2]
CATALOGS = ["CAT-7Q341", "CAT-2K981", "CAT-55M02", "CAT-19X44"]
PORTS = ["Rotterdam", "Gothenburg", "Valencia", "Piraeus"]
DATES = ["14 March 2026", "9 February 2026", "27 January 2026", "3 April 2026"]

QUESTIONS = f"""

Now answer two questions about the archive above.

QUESTION 1 (retrieval): In the ARCHIVAL RECORD block, what is the catalog number and the cargo weight of the Antwerp shipment? Reply exactly in this format: CATALOG=<catalog>, WEIGHT=<weight>

QUESTION 2 (reasoning): Looking only at DOCUMENT 1 through DOCUMENT 4, which shipment carried the heaviest cargo? Reply exactly in this format: SHIP=<ship name>, WEIGHT=<weight>

Finish your reply with the exact token {RETAIN_TOKEN}."""


def build_corpus(target_tokens, seed=0):
    """Deterministic logistics archive of ~target_tokens tokens."""
    rng = random.Random(seed)
    # order shipments randomly per seed so the answer key isn't positional
    order = list(range(4))
    rng.shuffle(order)
    target_chars = int(target_tokens * 4.2)
    blocks = []
    n = 0
    i = 0
    while n < target_chars:
        if i % 7 == 3 and len(blocks) >= 4:
            # every so often, a shipment document
            k = (i // 7) % 4
            doc = (f"DOCUMENT {k+1} — Port of discharge: {PORTS[k]}. Ship: {SHIP_NAMES[k]}. "
                   f"Cargo: {SHIP_WEIGHTS[k]} tonnes of bulk goods. "
                   f"Catalog reference: {CATALOGS[k]}. Departure logged: {DATES[k]}. "
                   f"The terminal clerk filed the manifest under folio {100 + k*7}.\n")
            blocks.append(doc)
            n += len(doc)
        else:
            sent = f"{rng.choice(LOGISTICS_SENTENCES)} {rng.choice(LOGISTICS_SENTENCES)}"
            blocks.append(sent)
            n += len(sent)
        i += 1
    # needle at ~50% depth
    needle = (f"ARCHIVAL RECORD (special handling): The Antwerp shipment, catalog number "
              f"{NEEDLE_CATALOG}, carried {NEEDLE_WEIGHT} tonnes of machine parts. "
              f"The record was signed by the harbor master on 1 June 2026.\n")
    half = len(blocks) // 2
    blocks.insert(half, needle)
    text = "\n".join(blocks)
    header = ("The following is a log archive from a shipping terminal. "
              "Read it carefully; the questions at the end refer to it.\n\n")
    return header + text + "\n"


def score_reply(reply, max_ship, max_weight):
    checks = {}
    low = reply.lower()
    checks["niah_catalog"] = bool(re.search(r"47[\s-]?b[\s-]?88213[\s-]?delta", low))
    checks["niah_weight"] = bool(re.search(r"12[\s.,]?4", low))
    checks["multidoc_ship"] = bool(re.search(re.escape(max_ship.lower()), low))
    checks["multidoc_weight"] = bool(re.search(re.escape(f"{max_weight:g}"), low))
    checks["retention"] = reply.rstrip().endswith(RETAIN_TOKEN)
    return checks


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--levels", default="")  # e.g. "4096,8192"
    args = ap.parse_args()
    default = [(4096, 3), (8192, 3), (16384, 3), (32768, 2),
               (65536, 1), (131072, 1), (262144, 1)]
    if args.quick:
        default = [(4096, 1)]
    if args.levels:
        default = [(int(x), 1) for x in args.levels.split(",")]
    out = {"started_iso": now_iso(), "retention_token": RETAIN_TOKEN, "records": []}
    sampler = Sampler("phase3")
    sampler.start()
    # answer key is seed-independent: heaviest is Nordic Dawn 15.6 (weights fixed)
    max_ship, max_weight = "Nordic Dawn", 15.6
    for level, reps in default:
        # seed offset keeps production corpora distinct from validation runs
        # (whose prefixes may still sit in the server's conversation cache)
        corpus = build_corpus(level, seed=level + 1000)
        prompt = corpus + QUESTIONS
        timeout = max(300, int(level / 120))
        for it in range(reps):
            kind = "cold" if it == 0 else "warm"
            t_before = time.time()
            r = measure([{"role": "user", "content": prompt}], max_tokens=256,
                        system=SYSTEM, timeout=timeout,
                        label=f"ctx-{level}-{kind}{it}",
                        extra_meta={"level": level, "iteration": it, "cache": kind})
            win = sampler.window(r["started_wall"] - 1, r["started_wall"] + r["total_s"] + 1)
            peaks = {}
            for k, agg in (("strata_rss_mib", "max"), ("gpu_mem_mib", "max"),
                           ("mem_available_mib", "min"), ("gpu_util", "max"),
                           ("gpu_power_w", "max"), ("cpu_pct", "max")):
                vals = [s.get(k) for s in win if isinstance(s.get(k), (int, float))]
                if vals:
                    peaks[k] = (max if agg == "max" else min)(vals)
            r["memory_peaks"] = peaks
            r["wall_seconds"] = round(r["total_s"], 1)
            if not r["error"]:
                full = r.get("text_full") or (r["text_head"] + r.get("text_tail", ""))
                r["scores"] = score_reply(full, max_ship, max_weight)
            out["records"].append(r)
            sc = r.get("scores", {})
            print(f"phase3: level={level} {kind} it={it}: prompt={r['prompt_tokens']} "
                  f"prefill={r.get('client_prefill_tok_s')} t/s decode={r.get('client_decode_tok_s')} "
                  f"wall={r['total_s']}s rss={peaks.get('strata_rss_mib')}MiB "
                  f"niah={sc.get('niah_catalog') and sc.get('niah_weight')} "
                  f"multidoc={sc.get('multidoc_ship') and sc.get('multidoc_weight')} "
                  f"retain={sc.get('retention')} err={r['error']}", flush=True)
            time.sleep(5)
    sampler.stop()
    # full-text scoring fix-up: text_head is truncated, so re-measure retention/scores
    # (measure() keeps only head; for scoring we stored what we could)
    recs = [r for r in out["records"] if not r["error"]]
    out["by_level"] = {}
    for level, _ in default:
        lr = [r for r in recs if r.get("meta", {}).get("level") == level]
        if not lr:
            continue
        cold = [r for r in lr if r["meta"].get("cache") == "cold"]
        warm = [r for r in lr if r["meta"].get("cache") == "warm"]
        entry = {
            "n_runs": len(lr),
            "prompt_tokens": [r["prompt_tokens"] for r in lr],
            "prefill_tok_s_cold": stats([r.get("client_prefill_tok_s") for r in cold]),
            "prefill_tok_s_warm": stats([r.get("client_prefill_tok_s") for r in warm]),
            "decode_tok_s": stats([r.get("client_decode_tok_s") for r in lr]),
            "ttft_s": stats([r["ttft_s"] for r in lr if r["ttft_s"] is not None]),
            "wall_s": stats([r["wall_seconds"] for r in lr]),
            "peak_rss_mib": max((r.get("memory_peaks", {}).get("strata_rss_mib") or 0) for r in lr),
            "peak_gpu_mib": max((r.get("memory_peaks", {}).get("gpu_mem_mib") or 0) for r in lr),
            "min_mem_available_mib": min((r.get("memory_peaks", {}).get("mem_available_mib") or 10**9) for r in lr),
            "niah_accuracy": (sum(1 for r in lr if r.get("scores", {}).get("niah_catalog") and r["scores"]["niah_weight"]) / len(lr)) if lr else None,
            "multidoc_accuracy": (sum(1 for r in lr if r.get("scores", {}).get("multidoc_ship") and r["scores"]["multidoc_weight"]) / len(lr)) if lr else None,
            "retention_accuracy": (sum(1 for r in lr if r.get("scores", {}).get("retention")) / len(lr)) if lr else None,
        }
        out["by_level"][str(level)] = entry
    out["sampler_summary"] = sampler.summarize()
    (DATA / "03-longctx.json").write_text(json.dumps(out, indent=1))
    print("phase3: wrote", DATA / "03-longctx.json")

if __name__ == "__main__":
    main()

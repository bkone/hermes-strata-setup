"""Phase 2: sustained 30-minute workload.

Cycles short/medium/long requests continuously for the duration, sampling
system telemetry at 1 Hz. Reports throughput stability over 5-minute buckets.
"""
import argparse
import json
import time

from bench_lib import DATA, Sampler, measure, stats, now_iso
from phase1_inference import SYSTEM, SHORT_PROMPT, MEDIUM_PROMPT, LONG_PROMPT


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=float, default=30.0)
    ap.add_argument("--quick", action="store_true")
    args = ap.parse_args()
    minutes = 0.5 if args.quick else args.minutes
    out = {"started_iso": now_iso(), "planned_minutes": minutes, "records": []}
    sampler = Sampler("phase2")
    sampler.start()
    t_end = time.monotonic() + minutes * 60
    profiles = [
        ("short", None, SHORT_PROMPT, 32),
        ("medium", None, MEDIUM_PROMPT, 128),
        ("long", None, LONG_PROMPT, 192),
    ]
    i = 0
    while time.monotonic() < t_end:
        name, sys, prompt, mt = profiles[i % len(profiles)]
        r = measure([{"role": "user", "content": prompt}], max_tokens=mt, system=sys,
                    timeout=600, label=f"sustained-{i}", extra_meta={"profile": name})
        out["records"].append(r)
        if i % 5 == 0:
            print(f"phase2: req {i} ({name}) total={r['total_s']}s err={r['error']}", flush=True)
        i += 1
        time.sleep(1)
    sampler.stop()
    recs = [r for r in out["records"] if not r["error"]]
    out["n_requests"] = len(out["records"])
    out["n_errors"] = len(out["records"]) - len(recs)
    out["total_prompt_tokens"] = sum(r.get("prompt_tokens") or 0 for r in recs)
    out["total_completion_tokens"] = sum(r.get("completion_tokens") or 0 for r in recs)
    dur = out["records"][-1]["started_wall"] + out["records"][-1]["total_s"] - out["records"][0]["started_wall"]
    out["wall_seconds"] = round(dur, 1)
    out["req_per_min"] = round(len(recs) / (dur / 60), 2) if dur else None
    # 5-minute buckets: mean decode tps + prefill tps per bucket
    buckets = []
    bw = 300.0
    t0 = out["records"][0]["started_wall"]
    b = int((t0) // bw)
    groups = {}
    for r in recs:
        key = int(r["started_wall"] // bw)
        groups.setdefault(key, []).append(r)
    for key in sorted(groups):
        g = groups[key]
        buckets.append({
            "bucket": key,
            "n": len(g),
            "decode_tps_mean": stats([r.get("client_decode_tok_s") for r in g]),
            "prefill_tps_mean": stats([r.get("client_prefill_tok_s") for r in g]),
            "total_s_mean": stats([r["total_s"] for r in g]),
        })
    out["buckets"] = buckets
    out["stats"] = {
        "decode_tps": stats([r.get("client_decode_tok_s") for r in recs]),
        "prefill_tps": stats([r.get("client_prefill_tok_s") for r in recs]),
        "ttft_s": stats([r["ttft_s"] for r in recs if r["ttft_s"] is not None]),
        "total_s": stats([r["total_s"] for r in recs]),
    }
    out["sampler_summary"] = sampler.summarize()
    (DATA / "02-sustained.json").write_text(json.dumps(out, indent=1))
    print(f"phase2: wrote {DATA / '02-sustained.json'} "
          f"({len(recs)} reqs, {out['req_per_min']}/min, errors={out['n_errors']})")

if __name__ == "__main__":
    main()

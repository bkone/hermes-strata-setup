"""Aggregate all phase results -> data/summary.json + data/summary-tables.md."""
import json
from pathlib import Path

from bench_lib import DATA

def load(name):
    p = DATA / name
    return json.loads(p.read_text()) if p.exists() else None

def fmt(v, nd=1):
    if v is None:
        return "-"
    return f"{v:.{nd}f}" if isinstance(v, float) else str(v)

def main():
    summary = {}
    tables = []

    # Phase 1
    p1 = load("01-inference.json")
    if p1:
        summary["inference"] = p1.get("stats_by_profile", {})
        summary["cache"] = p1.get("stats_cache")
        rows = ["| profile | runs | TTFT s (mean) | prefill t/s | decode t/s | e2e s |",
                "|---|---|---|---|---|---|"]
        for name in ("short", "medium", "long"):
            st = p1.get("stats_by_profile", {}).get(name, {})
            if st:
                rows.append(f"| {name} | {st.get('_runs', '-')} | {fmt(st.get('ttft_s', {}).get('mean'))} "
                            f"| {fmt(st.get('client_prefill_tok_s', {}).get('mean'))} "
                            f"| {fmt(st.get('client_decode_tok_s', {}).get('mean'))} "
                            f"| {fmt(st.get('total_s', {}).get('mean'))} |")
        tables.append(("Inference by profile", "\n".join(rows)))
        cr = [r for r in p1["records"] if r.get("meta", {}).get("test") == "identical-prompt-repeat" and not r["error"]]
        if cr:
            rows = ["| attempt | TTFT s | cached tokens | reused (engine) | total s |", "|---|---|---|---|---|"]
            for r in cr:
                rows.append(f"| {r['meta']['attempt']} | {fmt(r['ttft_s'])} | {r['cached_tokens']} "
                            f"| {r.get('engine', {}).get('request', {}).get('reused_tokens')} | {fmt(r['total_s'])} |")
            tables.append(("Cold vs warm (identical 2K prompt)", "\n".join(rows)))

    # Phase 2
    p2 = load("02-sustained.json")
    if p2:
        summary["sustained"] = {k: p2.get(k) for k in
                                ("planned_minutes", "n_requests", "n_errors", "wall_seconds",
                                 "req_per_min", "total_prompt_tokens", "total_completion_tokens")}
        summary["sustained_stats"] = p2.get("stats", {})
        summary["sustained_sampler"] = p2.get("sampler_summary")
        rows = ["| metric | mean | median | min | max | stdev |", "|---|---|---|---|---|---|"]
        for k, st in (p2.get("stats") or {}).items():
            rows.append(f"| {k} | {fmt(st['mean'],2)} | {fmt(st['median'],2)} | {fmt(st['min'],2)} | {fmt(st['max'],2)} | {fmt(st['stdev'],2)} |")
        tables.append(("Sustained 30-min workload", "\n".join(rows)))

    # Phase 3
    p3 = load("03-longctx.json")
    if p3:
        summary["longctx"] = p3.get("by_level", {})
        rows = ["| ctx | prompt tok | prefill t/s (cold) | prefill t/s (warm) | decode t/s | TTFT s | wall s | peak RSS MiB | peak VRAM MiB | NIAH | multi-doc | retain |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for lvl, e in p3.get("by_level", {}).items():
            rows.append(f"| {lvl} | {e['prompt_tokens'][0]} "
                        f"| {fmt((e.get('prefill_tok_s_cold') or {}).get('mean'))} "
                        f"| {fmt((e.get('prefill_tok_s_warm') or {}).get('mean'))} "
                        f"| {fmt((e.get('decode_tok_s') or {}).get('mean'))} "
                        f"| {fmt((e.get('ttft_s') or {}).get('mean'))} "
                        f"| {fmt((e.get('wall_s') or {}).get('mean'))} "
                        f"| {e.get('peak_rss_mib')} | {e.get('peak_gpu_mib')} "
                        f"| {fmt(e.get('niah_accuracy'),2)} | {fmt(e.get('multidoc_accuracy'),2)} "
                        f"| {fmt(e.get('retention_accuracy'),2)} |")
        tables.append(("Long-context ladder", "\n".join(rows)))

    # Phase 4
    p4 = load("04-reasoning.json")
    if p4:
        summary["reasoning"] = {"n_questions": p4.get("n_questions"),
                                "accuracy_overall": p4.get("accuracy_overall"),
                                "accuracy_by_category": p4.get("accuracy_by_category"),
                                "latency": p4.get("latency_stats")}
        rows = ["| category | accuracy |", "|---|---|"]
        for cat, acc in (p4.get("accuracy_by_category") or {}).items():
            rows.append(f"| {cat} | {fmt(acc, 2)} |")
        rows.append(f"| **overall** | **{fmt(p4.get('accuracy_overall'), 2)}** |")
        tables.append(("Reasoning quality (temperature 0)", "\n".join(rows)))

    # Phase 5
    p5 = load("05-swe.json")
    if p5:
        summary["swe"] = p5.get("summary")
        rows = ["| task | tests passed | guard files intact | wall s | hermes exit |", "|---|---|---|---|---|"]
        for t in p5.get("tasks", []):
            rows.append(f"| {t['name']} | {'YES' if t['tests_passed'] else 'no'} "
                        f"| {'yes' if t['guard_files_intact'] else 'NO'} | {fmt(t['wall_seconds'])} | {t['hermes_exit']} |")
        tables.append(("Autonomous SWE tasks (headless Hermes agent)", "\n".join(rows)))

    (DATA / "summary.json").write_text(json.dumps(summary, indent=1, default=str))
    md = "# Benchmark summary tables\n\n"
    for title, tbl in tables:
        md += f"## {title}\n\n{tbl}\n\n"
    (DATA / "summary-tables.md").write_text(md)
    print("aggregate: wrote", DATA / "summary.json", "and", DATA / "summary-tables.md")

if __name__ == "__main__":
    main()

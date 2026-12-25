"""Phase 0: system + software baseline snapshot -> data/00-baseline.json."""
import json
import subprocess
import time
from pathlib import Path

from bench_lib import DATA, ENGINE_LOG, now_iso, ROOT, MODEL

def run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return {"cmd": cmd, "exit": p.returncode, "out": p.stdout[-20000:], "err": p.stderr[-2000:]}
    except subprocess.TimeoutExpired:
        return {"cmd": cmd, "exit": -1, "out": "", "err": "timeout"}

SERVICES = Path("/home/bk/.config/strata/qwen4-compact-1m.service.json")

def main():
    res = {"started_iso": now_iso(), "host": "omarchy-rz"}
    res["os_release"] = run("cat /etc/os-release")
    res["uname"] = run("uname -a")
    res["lscpu"] = run("lscpu")
    res["meminfo_head"] = run("head -5 /proc/meminfo")
    res["free"] = run("free -h")
    res["swap"] = run("swapon --show")
    res["disk"] = run("df -h / /home")
    res["gpu_full"] = run("nvidia-smi")
    res["gpu_query"] = run("nvidia-smi --query-gpu=name,driver_version,memory.total,power.limit,compute_cap --format=csv")
    res["gpu_procs"] = run("nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv")
    res["cuda"] = run("nvcc --version")
    res["strata_version"] = run("strata --version")
    res["strata_components"] = run("strata components", 90)
    res["strata_models_list"] = run("strata models list", 60)
    res["hermes_version"] = run("hermes --version")
    res["python"] = run("python3 --version")
    res["service_config"] = {"path": str(SERVICES),
                             "json": json.loads(SERVICES.read_text()) if SERVICES.exists() else None}
    res["model_files"] = run("ls -la /home/bk/.local/share/strata/Strata-data/models/qwen4-35b-a3b/ "
                             "/home/bk/.local/share/strata/Strata-data/models/qwen4-35b-a3b/main/compact/")
    res["model_sizes"] = run("du -sh /home/bk/.local/share/strata/Strata-data/models/qwen4-35b-a3b/*", 60)
    res["engine_log_stats"] = run(f"grep -cE 'expert cache|KV streaming' {ENGINE_LOG}")
    res["engine_log_tail"] = run(f"tail -c 2000 {ENGINE_LOG}")
    res["api_models"] = run("curl -s -m 15 http://127.0.0.1:18924/v1/models")
    res["proc_cmdline"] = run("ps -o pid,pcpu,pmem,rss,etime,args -p $(pgrep -f 'strata --serve' | head -1)")
    res["finished_iso"] = now_iso()
    (DATA / "00-baseline.json").write_text(json.dumps(res, indent=1))
    print("phase0: wrote", DATA / "00-baseline.json")

if __name__ == "__main__":
    main()

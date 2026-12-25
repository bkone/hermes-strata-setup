"""Phase 5: autonomous software-engineering benchmark.

Three disposable sandbox projects are built, then the Hermes Agent (headless,
same local Strata model as this session) is asked to fix/implement/debug them
autonomously. Grading: unittest suite must pass AND the test/data files must be
byte-identical after the run. Records wall time, agent exit status, response.
"""
import argparse
import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path

from bench_lib import DATA, now_iso

SANDBOX_ROOT = DATA / "swe-sandbox"

STATSLIB = '''\
"""Small statistics helpers used by the reporting pipeline."""


def moving_average(values, window):
    """Return the moving average of `values` over `window`.

    The result has the same length as `values`; entries for positions where
    the window is not yet full are None.
    """
    if window <= 0:
        raise ValueError("window must be positive")
    result = []
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i > window:
            running -= values[i - window]
        if i >= window - 1:
            result.append(running / window)
        else:
            result.append(None)
    return result


def truncate(s, n):
    """Return `s` shortened to at most n characters.

    If `s` is longer than n, the result is the first n-3 characters plus an
    ellipsis, so the returned string is at most n characters long.
    """
    if len(s) <= n:
        return s
    return s[:n] + "..."
'''

STATSLIB_TESTS = '''\
import unittest
from statslib import moving_average, truncate


class TestMovingAverage(unittest.TestCase):
    def test_basic(self):
        got = moving_average([1, 2, 3, 4, 5, 6], 3)
        self.assertEqual(len(got), 6)
        self.assertIsNone(got[0])
        self.assertIsNone(got[1])
        self.assertAlmostEqual(got[2], 2.0)
        self.assertAlmostEqual(got[3], 3.0)
        self.assertAlmostEqual(got[4], 4.0)   # mean(3,4,5)
        self.assertAlmostEqual(got[5], 5.0)   # mean(4,5,6)

    def test_window_one(self):
        self.assertEqual(moving_average([5, 6], 1), [5.0, 6.0])

    def test_empty(self):
        self.assertEqual(moving_average([], 2), [])


class TestTruncate(unittest.TestCase):
    def test_shortens_with_ellipsis_within_n(self):
        self.assertEqual(truncate("abcdefgh", 6), "abc...")

    def test_short_string_untouched(self):
        self.assertEqual(truncate("ab", 5), "ab")


if __name__ == "__main__":
    unittest.main()
'''

DURATIONLIB = '''\
"""Duration parsing utilities."""


def parse_duration(s):
    """Parse a duration string into a number of seconds (int).

    Accepted units: 'd' (days), 'h' (hours), 'm' (minutes), 's' (seconds).
    Units may be combined in descending order, e.g. '1h30m' or '2d12h'.
    A bare integer string means seconds, e.g. '90' -> 90.
    Raise ValueError for any other input: unparseable text, unknown units,
    out-of-order units, empty string, or negative values.
    """
    raise NotImplementedError("TODO: implement")
'''

DURATIONLIB_TESTS = '''\
import unittest
from durationlib import parse_duration


class TestParseDuration(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(parse_duration("90s"), 90)

    def test_minutes(self):
        self.assertEqual(parse_duration("45m"), 2700)

    def test_hours(self):
        self.assertEqual(parse_duration("2h"), 7200)

    def test_combined(self):
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("10m30s"), 630)

    def test_days(self):
        self.assertEqual(parse_duration("2d"), 172800)
        self.assertEqual(parse_duration("1d12h"), 129600)

    def test_bare_int_is_seconds(self):
        self.assertEqual(parse_duration("90"), 90)

    def test_invalid_text(self):
        with self.assertRaises(ValueError):
            parse_duration("abc")

    def test_invalid_unit(self):
        with self.assertRaises(ValueError):
            parse_duration("10x")

    def test_negative(self):
        with self.assertRaises(ValueError):
            parse_duration("-5s")

    def test_empty(self):
        with self.assertRaises(ValueError):
            parse_duration("")


if __name__ == "__main__":
    unittest.main()
'''

ETL = '''\
"""Daily sales ETL: summarize revenue per region."""
import csv


def load_rows(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def summarize(rows):
    totals = {}
    for r in rows:
        region = r["region"]
        units = int(r["units"])
        price = int(float(r["price"]))
        revenue = units * price
        t = totals.setdefault(region, {"revenue": 0, "units": 0})
        t["revenue"] += revenue
        t["units"] += units
    for region, t in totals.items():
        t["avg_price"] = round(t["revenue"] / t["units"], 2)
    return totals


def main():
    totals = summarize(load_rows("sales.csv"))
    for region in sorted(totals):
        t = totals[region]
        print(f"{region}: revenue={t['revenue']} units={t['units']} avg_price={t['avg_price']}")


if __name__ == "__main__":
    main()
'''

ETL_CSV = '''\
region,date,units,price
north,2026-01-05,10,12.50
south,2026-01-06,7,9.99
north,2026-01-08,3,15.00
south,2026-01-09,12,8.25
east,2026-01-11,5,20.10
north,2026-01-12,6,11.75
'''

ETL_TESTS = '''\
import unittest
from etl import load_rows, summarize


class TestSummarize(unittest.TestCase):
    def setUp(self):
        self.rows = load_rows("sales.csv")

    def test_north_revenue(self):
        self.assertAlmostEqual(summarize(self.rows)["north"]["revenue"], 240.5)

    def test_south_revenue(self):
        self.assertAlmostEqual(summarize(self.rows)["south"]["revenue"], 168.93)

    def test_east_revenue(self):
        self.assertAlmostEqual(summarize(self.rows)["east"]["revenue"], 100.5)

    def test_north_avg_price(self):
        self.assertAlmostEqual(summarize(self.rows)["north"]["avg_price"], 12.66)

    def test_units(self):
        self.assertEqual(summarize(self.rows)["north"]["units"], 19)


if __name__ == "__main__":
    unittest.main()
'''

TASKS = [
    {
        "name": "offbyone",
        "prompt": ("The project in this directory has a small Python library (statslib.py) and a "
                   "unittest suite (test_statslib.py). Some tests fail. Run `python3 -m unittest "
                   "discover -s . -q` to see the failures, then fix the bugs in statslib.py so the "
                   "whole suite passes. Do not modify the test file. When you are done, run the "
                   "suite once more and confirm every test passes."),
        "files": {"statslib.py": STATSLIB, "test_statslib.py": STATSLIB_TESTS},
        "guard_files": ["test_statslib.py"],
    },
    {
        "name": "parse_duration",
        "prompt": ("The project in this directory defines parse_duration() in durationlib.py with a "
                   "docstring specification, plus a unittest suite (test_durationlib.py). The "
                   "function is not implemented. Implement it so every test passes, then run "
                   "`python3 -m unittest discover -s . -q` yourself and iterate until the suite is "
                   "green. Do not modify the test file."),
        "files": {"durationlib.py": DURATIONLIB, "test_durationlib.py": DURATIONLIB_TESTS},
        "guard_files": ["test_durationlib.py"],
    },
    {
        "name": "etl_debug",
        "prompt": ("The project in this directory is a small sales ETL (etl.py reading sales.csv). "
                   "The per-region revenue and average price come out wrong; test_etl.py encodes "
                   "the correct expected values and currently fails. Find and fix the bug in "
                   "etl.py so the whole suite passes, then run `python3 -m unittest discover -s . "
                   "-q` and confirm. Do not modify the test file or sales.csv."),
        "files": {"etl.py": ETL, "sales.csv": ETL_CSV, "test_etl.py": ETL_TESTS},
        "guard_files": ["test_etl.py", "sales.csv"],
    },
]


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")     # comma-separated task names
    ap.add_argument("--budget", type=int, default=900)
    args = ap.parse_args()
    tasks = [t for t in TASKS if not args.only or t["name"] in args.only.split(",")]
    # merge with any prior results so --only re-runs don't drop other tasks
    prev = {}
    if (DATA / "05-swe.json").exists():
        try:
            old = json.loads((DATA / "05-swe.json").read_text())
            prev = {t["name"]: t for t in old.get("tasks", [])}
        except Exception:
            prev = {}
    out = {"started_iso": now_iso(), "budget_seconds": args.budget, "tasks": []}
    for t in tasks:
        sb = SANDBOX_ROOT / t["name"]
        if sb.exists():
            shutil.rmtree(sb)
        sb.mkdir(parents=True)
        for fname, content in t["files"].items():
            (sb / fname).write_text(content)
        before = {g: sha(sb / g) for g in t["guard_files"]}
        t0 = time.time()
        try:
            p = subprocess.run(
                ["hermes", "chat", "-q", t["prompt"], "--oneshot", "-Q",
                 "--max-turns", "40", "--run-budget", str(args.budget),
                 "--format", "text", "--yolo"],
                cwd=str(sb), capture_output=True, text=True,
                timeout=args.budget + 300)
            agent_out = p.stdout[-4000:]
            agent_err = p.stderr[-1000:]
            agent_exit = p.returncode
        except subprocess.TimeoutExpired as e:
            agent_out = (e.stdout or b"").decode()[-4000:]
            agent_exit = -1
            agent_err = "timeout"
        wall = round(time.time() - t0, 1)
        # grade
        g = subprocess.run(["python3", "-m", "unittest", "discover", "-s", ".", "-q"],
                           cwd=str(sb), capture_output=True, text=True, timeout=120)
        passed = g.returncode == 0
        after = {f: sha(sb / f) for f in t["guard_files"]}
        intact = all(after[f] == before[f] for f in t["guard_files"])
        rec = {
            "name": t["name"], "wall_seconds": wall, "hermes_exit": agent_exit,
            "tests_passed": passed, "guard_files_intact": intact,
            "unittest_tail": g.stdout[-600:] + g.stderr[-300:],
            "agent_response_tail": agent_out[-800:],
            "prompt": t["prompt"],
        }
        out["tasks"].append(rec)
        print(f"phase5: {t['name']}: passed={passed} intact={intact} wall={wall}s "
              f"exit={agent_exit}", flush=True)
    # merge: keep prior results for tasks not re-run this invocation
    for name, rec in prev.items():
        if not any(t["name"] == name for t in out["tasks"]):
            out["tasks"].append(rec)
    order = {t["name"]: i for i, t in enumerate(TASKS)}
    out["tasks"].sort(key=lambda t: order.get(t["name"], 99))
    out["summary"] = {
        "n_tasks": len(out["tasks"]),
        "n_passed": sum(1 for r in out["tasks"] if r["tests_passed"]),
        "mean_wall": (sum(r["wall_seconds"] for r in out["tasks"]) / len(out["tasks"]))
                     if out["tasks"] else None,
    }
    (DATA / "05-swe.json").write_text(json.dumps(out, indent=1))
    print("phase5: wrote", DATA / "05-swe.json")

if __name__ == "__main__":
    main()

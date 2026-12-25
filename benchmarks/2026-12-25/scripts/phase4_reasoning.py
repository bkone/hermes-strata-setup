"""Phase 4: reasoning quality — 24 deterministic problems (temperature 0).

Categories: arithmetic/word problems, deductive logic, code reading, sequences.
Exact-match scoring after light normalization; raw replies kept for review.
"""
import argparse
import json
import re
import time

from bench_lib import DATA, measure, stats, now_iso

SYSTEM = "You are a precise assistant. Give the final answer exactly as the question asks. " \
         "If a number is requested, reply with only the number."

QUESTIONS = [
    # (category, prompt, accepted answers)
    ("math", "A shop buys mops for $12 each and sells them for $18 each. One day it sells 60 mops. "
             "What is the shop's gross profit from those sales? Answer with only the number.", ["360"]),
    ("math", "Three machines working at the same per-machine rate produce 39 widgets in 3 hours. "
             "How many hours do 5 such machines need to produce 130 widgets? Answer with only the number.", ["6"]),
    ("math", "$2,000 earns 5% simple interest per year. How much interest is earned after 3 years? "
             "Answer with only the number.", ["300"]),
    ("math", "A train covers 240 km in 3 hours at constant speed. How many km does it cover in 5 hours? "
             "Answer with only the number.", ["400"]),
    ("math", "X is twice Y. X plus Y equals 72. What is X? Answer with only the number.", ["48"]),
    ("math", "A shirt sells for $40 after a 20% discount. What was the original price? "
             "Answer with only the number.", ["50"]),
    ("math", "What is the volume of a cube with side length 4? Answer with only the number.", ["64"]),
    ("math", "What is 2 to the power of 10? Answer with only the number.", ["1024"]),
    ("math", "A bag contains 5 red, 3 blue and 2 green balls. One ball is drawn at random. "
             "What is the probability it is red? Give the answer as a fraction in lowest terms, like 1/2.", ["1/2"]),
    ("math", "How many distinct ways can the letters of the word CAT be arranged? "
             "Answer with only the number.", ["6"]),
    ("logic", "All bloops are razzies. All razzies are lazzies. Does it follow that all bloops are "
              "lazzies? Answer yes or no.", ["yes"]),
    ("logic", "Some A are B. No B are C. Must some A be C? Answer yes or no.", ["no"]),
    ("logic", "No fish are mammals. Salmon are fish. Are salmon mammals? Answer yes or no.", ["no"]),
    ("logic", "Three boxes: one contains only apples, one only oranges, one a mix of both. Every label "
              "is wrong. You may draw one fruit from one box, unseen. Which box should you draw from to "
              "guarantee identifying all three boxes? Answer with one word: apples, oranges, or mixed.", ["mixed"]),
    ("logic", "A bat and a ball together cost $1.10. The bat costs $1.00 more than the ball. "
              "How many cents does the ball cost? Answer with only the number.", ["5"]),
    ("logic", "What is the next number in the sequence 2, 6, 12, 20, 30? Answer with only the number.", ["42"]),
    ("code", "What exactly does this Python print? x = [1, 2, 3]; print(x[1:]) — "
             "Answer with the printed text only.", ["[2, 3]"]),
    ("code", "def f(n): return n if n <= 1 else f(n-1) + f(n-2). What is f(6)? "
             "Answer with only the number.", ["8"]),
    ("code", "What exactly does this print? for i in range(3): print(i, end='') — "
             "Answer with the printed text only.", ["012"]),
    ("code", "What does len('hello') evaluate to? Answer with only the number.", ["5"]),
    ("pattern", "What is the next number? 1, 1, 2, 3, 5, 8. Answer with only the number.", ["13"]),
    ("pattern", "What is the next number? 3, 9, 27, 81. Answer with only the number.", ["243"]),
    ("pattern", "What pair comes next? A1, C3, E5, G7. Answer in the form X#.", ["I9"]),
    ("pattern", "What is the next number? 2, 4, 8, 16, 32. Answer with only the number.", ["64"]),
]


def clean(s):
    s = s.strip().lower()
    s = s.replace("**", "").replace("`", "").replace("*", "")
    s = re.sub(r"^\s*answer\s*:?\s*", "", s)
    s = s.rstrip(".!?")
    return re.sub(r"\s+", " ", s).strip()


def grade(reply, expected):
    """Tiered scoring: exact -> first line -> last line -> last number.

    Case-insensitive; markdown stripped. The first-line tier covers answers
    that lead with the answer then explain; last-number only for numeric
    expectations.
    """
    c = clean(reply)
    for a in expected:
        if clean(a) == c:
            return True, "exact"
    lines = [clean(l) for l in reply.splitlines() if l.strip()]
    if lines:
        for a in expected:
            if clean(a) == lines[0]:
                return True, "first-line"
        for a in expected:
            if clean(a) == lines[-1]:
                return True, "last-line"
    nums = re.findall(r"-?\d+(?:\.\d+)?", reply)
    if nums and all(re.fullmatch(r"-?\d+(?:\.\d+)?", clean(a)) for a in expected):
        if float(nums[-1]) == float(clean(expected[0])):
            return True, "last-number"
    return False, "none"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    qs = QUESTIONS[:args.limit] if args.limit else QUESTIONS
    out = {"started_iso": now_iso(), "n_questions": len(qs), "records": []}
    for i, (cat, prompt, answers) in enumerate(qs):
        r = measure([{"role": "user", "content": prompt}], max_tokens=256,
                    system=SYSTEM, timeout=180, label=f"reasoning-{i+1}",
                    extra_meta={"category": cat, "expected": answers})
        reply = r.get("text_full") or (r["text_head"] + r.get("text_tail", ""))
        ok, method = grade(reply, answers)
        r["cleaned"] = clean(reply)
        r["correct"] = ok
        r["match_method"] = method
        out["records"].append(r)
        print(f"phase4: q{i+1} ({cat}) correct={r['correct']} reply={reply[:60]!r} "
              f"tok/s={r.get('client_decode_tok_s')} err={r['error']}", flush=True)
        time.sleep(1)
    recs = [r for r in out["records"] if not r["error"]]
    out["accuracy_overall"] = sum(1 for r in recs if r["correct"]) / len(recs) if recs else None
    out["accuracy_by_category"] = {}
    for cat in ("math", "logic", "code", "pattern"):
        cr = [r for r in recs if r.get("meta", {}).get("category") == cat]
        if cr:
            out["accuracy_by_category"][cat] = sum(1 for r in cr if r["correct"]) / len(cr)
    out["latency_stats"] = {
        "total_s": stats([r["total_s"] for r in recs]),
        "decode_tok_s": stats([r.get("client_decode_tok_s") for r in recs]),
    }
    (DATA / "04-reasoning.json").write_text(json.dumps(out, indent=1))
    print(f"phase4: wrote {DATA / '04-reasoning.json'} overall={out['accuracy_overall']}")

if __name__ == "__main__":
    main()

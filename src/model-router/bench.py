"""Score the labelled routing benchmark offline (no model calls).

python bench.py [--split dev|seen|fresh|generated|all|sealed] [--show-errors]

Tuning splits are in tests/benchmark.json and tests/benchmark_generated.json. The sealed split lives in
tests/benchmark_sealed.json, is never part of "all", is never used by a test and never shows errors.
Every split is compared with two constant routers: always Haiku and always Sonnet.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import router

TIERS = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 4}
TUNING = ["dev", "seen", "fresh", "generated"]
HERE = Path(__file__).resolve().parent / "tests"


def evaluate(cases: list) -> dict:
    cfg, reg = router.load_config(), router.load_registry()
    r = {"n": len(cases), "exact": 0, "under": 0, "over": 0, "flag_false_positive": 0, "flag_missed": 0, "errors": []}
    for case in cases:
        c = router.classify(case["text"])
        got = router.select_model(c, reg, cfg)["selected"]
        diff = TIERS[got] - TIERS[case["tier"]]
        r["exact" if diff == 0 else ("under" if diff < 0 else "over")] += 1
        extra = set(c["risk_flags"]) - set(case["flags"])
        missed = set(case["flags"]) - set(c["risk_flags"])
        r["flag_false_positive"] += bool(extra)
        r["flag_missed"] += bool(missed)
        if diff or extra or missed:
            r["errors"].append({"id": case["id"], "want": case["tier"], "got": got, "score": c["score"],
                                "category": c["category"], "extra_flags": sorted(extra), "missed_flags": sorted(missed),
                                "text": case["text"][:110]})
    return r


def constant(cases: list, tier: str) -> str:
    d = [TIERS[tier] - TIERS[c["tier"]] for c in cases]
    return f"always-{tier}: exact {d.count(0)} under {sum(x < 0 for x in d)} over {sum(x > 0 for x in d)}"


def load_cases(split: str) -> list:
    cases = []
    sealed = {"sealed": "benchmark_sealed.json", "sealed2": "benchmark_sealed2.json"}
    for name in ([sealed[split]] if split in sealed else ["benchmark.json", "benchmark_generated.json"]):
        p = HERE / name
        if p.is_file():
            cases += json.loads(p.read_text(encoding="utf-8"))["cases"]
    return [c for c in cases if split in ("all", "sealed", "sealed2") or c["split"] == split]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=TUNING + ["all", "sealed", "sealed2"], default="all")
    ap.add_argument("--show-errors", action="store_true", help="tuning splits only")
    a = ap.parse_args(argv)
    for split in (TUNING if a.split == "all" else [a.split]):
        cases = load_cases(split)
        if not cases:
            continue
        r = evaluate(cases)
        errors = r.pop("errors")
        print(f"{split}: " + json.dumps(r) + f" exact_rate={r['exact'] / r['n']:.3f}")
        print(f"    {constant(cases, 'haiku')} | {constant(cases, 'sonnet')}")
        for tier in ("haiku", "sonnet", "opus"):  # counts only: sealed cases are never shown
            n = sum(c["tier"] == tier for c in cases)
            miss = sum(e["want"] == tier and e["got"] != tier for e in errors)
            print(f"    {tier}: {n - miss}/{n} correct")
        if a.show_errors and not split.startswith("sealed"):
            for e in errors:
                print("   ", json.dumps(e, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Recipe 4 as a standing tool: pass@k, Wilson CI, two-proportion minimum
sample size, and the multiple-comparisons false-positive count for a given
number of tasks. Stdlib only. Read-only / pure computation -- no DB access
(for DB-measured pass rates, use bench-diagnostics-and-tooling's scripts and
feed the resulting n/c counts into this tool).

Formulas:
  pass@k  = 1 - C(n-c, k) / C(n, k)     (unbiased estimator, Codex-paper convention)
  wilson  = Wilson score interval for a binomial proportion (safer than the
            naive normal approximation near p=0 or p=1)
  minn    = per-group sample size for a two-proportion z-test (normal
            approximation, equal group sizes)
  mcomp   = expected false positives / P(>=1 false positive) / Bonferroni
            alpha when scanning `--tasks` independent per-task tests at
            `--alpha`

Examples (all verified against this script's own output):
    python3 stats_for_pass_rates.py passk --n 10 --c 3 --k 1 5
    python3 stats_for_pass_rates.py wilson --successes 76 --n 152
    python3 stats_for_pass_rates.py minn --p1 0.50 --p2 0.60
    python3 stats_for_pass_rates.py mcomp --tasks 152 --alpha 0.05
"""
from __future__ import annotations

import argparse
import math
from math import comb


def pass_at_k(n: int, c: int, k: int) -> float:
    if n - c < k:
        return 1.0
    return 1.0 - comb(n - c, k) / comb(n, k)


def wilson_ci(successes: int, n: int, z: float = 1.96):
    if n == 0:
        return (0.0, 1.0)
    p = successes / n
    denom = 1 + z**2 / n
    center = p + z**2 / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))
    return ((center - margin) / denom, (center + margin) / denom)


def min_n_two_proportion(p1: float, p2: float, alpha: float = 0.05, power: float = 0.8) -> int:
    z_alpha = 1.959963985  # two-sided alpha=0.05
    z_beta = 0.8416212336  # power=0.80
    p_bar = (p1 + p2) / 2
    numerator = (z_alpha * math.sqrt(2 * p_bar * (1 - p_bar)) +
                 z_beta * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2
    denom = (p1 - p2) ** 2
    return math.ceil(numerator / denom)


def multiple_comparisons(n_tasks: int, alpha: float = 0.05) -> dict:
    return {
        "n_tasks": n_tasks,
        "alpha": alpha,
        "expected_false_positives": n_tasks * alpha,
        "prob_at_least_one_false_positive": 1 - (1 - alpha) ** n_tasks,
        "bonferroni_alpha": alpha / n_tasks,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_passk = sub.add_parser("passk", help="unbiased pass@k estimator")
    p_passk.add_argument("--n", type=int, required=True, help="attempts sampled per task")
    p_passk.add_argument("--c", type=int, required=True, help="attempts that passed")
    p_passk.add_argument("--k", type=int, nargs="+", required=True, help="one or more k budgets")

    p_wilson = sub.add_parser("wilson", help="Wilson score CI for a pass rate")
    p_wilson.add_argument("--successes", type=int, required=True)
    p_wilson.add_argument("--n", type=int, required=True)
    p_wilson.add_argument("--z", type=float, default=1.96, help="z-score (default 1.96 = 95%%)")

    p_minn = sub.add_parser("minn", help="min per-group N to detect p1 vs p2")
    p_minn.add_argument("--p1", type=float, required=True)
    p_minn.add_argument("--p2", type=float, required=True)
    p_minn.add_argument("--alpha", type=float, default=0.05)
    p_minn.add_argument("--power", type=float, default=0.8)

    p_mcomp = sub.add_parser("mcomp", help="multiple-comparisons false-positive arithmetic")
    p_mcomp.add_argument("--tasks", type=int, required=True)
    p_mcomp.add_argument("--alpha", type=float, default=0.05)

    args = ap.parse_args()

    if args.cmd == "passk":
        for k in args.k:
            print(f"pass@{k} (n={args.n}, c={args.c}) = {pass_at_k(args.n, args.c, k):.4f}")
    elif args.cmd == "wilson":
        lo, hi = wilson_ci(args.successes, args.n, args.z)
        p = args.successes / args.n if args.n else 0.0
        print(f"{args.successes}/{args.n} -> observed {p:.4f}, "
              f"Wilson CI [{lo:.4f}, {hi:.4f}] (z={args.z})")
    elif args.cmd == "minn":
        n = min_n_two_proportion(args.p1, args.p2, args.alpha, args.power)
        print(f"p1={args.p1}, p2={args.p2}, alpha={args.alpha}, power={args.power} "
              f"-> minimum N per group = {n}")
    elif args.cmd == "mcomp":
        r = multiple_comparisons(args.tasks, args.alpha)
        print(f"tasks={r['n_tasks']}, alpha={r['alpha']}")
        print(f"expected false positives: {r['expected_false_positives']:.2f}")
        print(f"P(>=1 false positive): {r['prob_at_least_one_false_positive']:.6f}")
        print(f"Bonferroni-corrected per-task alpha: {r['bonferroni_alpha']:.6e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Tasks whose attempts within one run disagree (some pass, some fail/error).

This is the within-run variance signal: same model, same task source,
different verdicts. High disagreement means the task grade is noisy — treat
single-attempt comparisons on these tasks as suspect.

Read-only: opens the DB with file:...?mode=ro.

Usage:
    python3 flaky_tasks.py --run RUN_ID [--db results/bench.db] [--json]
    python3 flaky_tasks.py --run RUN_ID --fail-only   # ignore 'error' attempts,
                                                      # only passed-vs-failed splits
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys


def connect_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", type=int, required=True, help="runs.id")
    ap.add_argument("--db", default="results/bench.db")
    ap.add_argument("--fail-only", action="store_true",
                    help="only report passed-vs-failed splits; ignore error attempts")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        conn = connect_ro(args.db)
    except sqlite3.OperationalError as e:
        print(f"error: cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 2

    rows = conn.execute(
        "SELECT task,"
        " SUM(status='passed') AS passed,"
        " SUM(status='failed') AS failed,"
        " SUM(status='error')  AS errors,"
        " SUM(status IN ('passed','failed','error')) AS decided,"
        " COUNT(*) AS total,"
        " COUNT(DISTINCT fingerprint) AS fingerprints"
        " FROM attempts WHERE run_id=? GROUP BY task ORDER BY task",
        (args.run,)).fetchall()
    if not rows:
        print(f"error: run {args.run} has no attempts", file=sys.stderr)
        return 2

    flaky = []
    for r in rows:
        nonpass = (r["failed"] if args.fail_only else r["failed"] + r["errors"])
        if r["passed"] > 0 and nonpass > 0:
            flaky.append({
                "task": r["task"], "passed": r["passed"], "failed": r["failed"],
                "errors": r["errors"], "decided": r["decided"], "total": r["total"],
                "distinct_fingerprints": r["fingerprints"],
            })
    # most contested first: closest to a 50/50 split
    flaky.sort(key=lambda t: abs(t["passed"] / t["decided"] - 0.5))

    if args.json:
        print(json.dumps({"run": args.run, "flaky": flaky,
                          "tasks_total": len(rows)}, indent=2))
        return 0

    print(f"run {args.run}: {len(flaky)}/{len(rows)} tasks have disagreeing attempts")
    hdr = f"{'task':<55} {'passed':>6} {'failed':>6} {'errors':>6} {'decided':>7}"
    print(hdr)
    print("-" * len(hdr))
    for t in flaky:
        print(f"{t['task'][:55]:<55} {t['passed']:>6} {t['failed']:>6} "
              f"{t['errors']:>6} {t['decided']:>7}")
        if t["distinct_fingerprints"] > 1:
            print(f"  ! attempts span {t['distinct_fingerprints']} task fingerprints —"
                  " task source changed mid-run, not true flakiness")
    if not flaky:
        print("(none — every task's attempts agree)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

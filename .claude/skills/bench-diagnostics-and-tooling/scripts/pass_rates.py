#!/usr/bin/env python3
"""Per-task pass/fail matrix for one run, plus pass@k aggregation.

Semantics (verified against bench source):
  - An attempt "passes" iff its pipeline yielded a truthy result
    (bench/core/nodes.py:run_pipeline) -> attempts.status = 'passed'.
  - "pass@k" here is what the bench UI itself reports as "passed tasks":
    a task counts as passed if ANY of its k attempts passed
    (bench/store.py:list_runs uses COUNT(DISTINCT task) ... status='passed').

Read-only: opens the DB with file:...?mode=ro.

Usage:
    python3 pass_rates.py --run RUN_ID [--db results/bench.db] [--json]
    python3 pass_rates.py --run RUN_ID --sort rate     # worst tasks first
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys

STATUS_CHAR = {"passed": "P", "failed": "F", "error": "E", "skipped": "S",
               "queued": ".", "interrupted": "i", "running": "r"}


def connect_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--run", type=int, required=True, help="runs.id")
    ap.add_argument("--db", default="results/bench.db")
    ap.add_argument("--sort", choices=["task", "rate"], default="task")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        conn = connect_ro(args.db)
    except sqlite3.OperationalError as e:
        print(f"error: cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 2

    run = conn.execute("SELECT * FROM runs WHERE id=?", (args.run,)).fetchone()
    if run is None:
        print(f"error: run {args.run} not found", file=sys.stderr)
        return 2

    rows = conn.execute(
        "SELECT task, idx, status FROM attempts WHERE run_id=? ORDER BY task, idx",
        (args.run,)).fetchall()

    tasks: dict = {}
    for r in rows:
        tasks.setdefault(r["task"], []).append(r["status"])

    out = []
    for name, st in tasks.items():
        passed = sum(s == "passed" for s in st)
        decided = sum(s in ("passed", "failed", "error") for s in st)
        out.append({
            "task": name,
            "matrix": "".join(STATUS_CHAR.get(s, "?") for s in st),
            "passed": passed,
            "decided": decided,
            "total": len(st),
            "pass_rate": (passed / decided) if decided else None,
            "pass_at_k": passed > 0,
        })

    if args.sort == "rate":
        out.sort(key=lambda t: (t["pass_rate"] if t["pass_rate"] is not None else 2.0,
                                t["task"]))

    if args.json:
        print(json.dumps({"run": args.run, "model": run["model"],
                          "k": run["attempts"], "tasks": out}, indent=2))
        return 0

    print(f"run {args.run} ({run['model']}, k={run['attempts']}, status={run['status']})")
    hdr = f"{'task':<55} {'matrix':<8} {'pass':>9} {'rate':>6} {'pass@k':>6}"
    print(hdr)
    print("-" * len(hdr))
    for t in out:
        rate = f"{100*t['pass_rate']:.0f}%" if t["pass_rate"] is not None else "-"
        print(f"{t['task'][:55]:<55} {t['matrix']:<8} {t['passed']:>4}/{t['decided']:<4} "
              f"{rate:>6} {'yes' if t['pass_at_k'] else 'no':>6}")

    n = len(out)
    n_passk = sum(t["pass_at_k"] for t in out)
    dec = sum(t["decided"] for t in out)
    p = sum(t["passed"] for t in out)
    print("-" * len(hdr))
    if n and dec:
        print(f"tasks pass@k: {n_passk}/{n} ({100*n_passk/n:.1f}%)   "
              f"attempt-level: {p}/{dec} ({100*p/dec:.1f}%)")
    else:
        print("(no decided attempts)")
    print("matrix legend: P=passed F=failed E=error S=skipped .=queued i=interrupted r=running")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Task-level verdict diff between two runs — prints only differing tasks.

Task verdict (same rule the bench UI uses for "passed tasks"):
  pass    >=1 attempt with status 'passed'
  fail    no pass, >=1 'failed'
  error   no pass/fail, >=1 'error'
  skipped every decided attempt skipped
  pending queued/interrupted/running attempts remain and nothing passed yet

Read-only: opens the DB with file:...?mode=ro.

Usage:
    python3 compare_runs.py RUN_A RUN_B [--db results/bench.db] [--all] [--json]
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


def verdicts(conn, run_id: int) -> dict[str, str]:
    out = {}
    for r in conn.execute(
            "SELECT task,"
            " SUM(status='passed') AS p, SUM(status='failed') AS f,"
            " SUM(status='error') AS e, SUM(status='skipped') AS s,"
            " SUM(status IN ('queued','interrupted','running')) AS open"
            " FROM attempts WHERE run_id=? GROUP BY task", (run_id,)):
        if r["p"]:
            out[r["task"]] = "pass"
        elif r["open"]:
            out[r["task"]] = "pending"
        elif r["f"]:
            out[r["task"]] = "fail"
        elif r["e"]:
            out[r["task"]] = "error"
        else:
            out[r["task"]] = "skipped"
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("run_a", type=int)
    ap.add_argument("run_b", type=int)
    ap.add_argument("--db", default="results/bench.db")
    ap.add_argument("--all", action="store_true", help="also list agreeing tasks")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        conn = connect_ro(args.db)
    except sqlite3.OperationalError as e:
        print(f"error: cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 2

    runs = {}
    for rid in (args.run_a, args.run_b):
        row = conn.execute("SELECT id, name, model FROM runs WHERE id=?", (rid,)).fetchone()
        if row is None:
            print(f"error: run {rid} not found", file=sys.stderr)
            return 2
        runs[rid] = dict(row)

    va, vb = verdicts(conn, args.run_a), verdicts(conn, args.run_b)
    tasks = sorted(set(va) | set(vb))
    diff, same = [], 0
    for t in tasks:
        a, b = va.get(t, "absent"), vb.get(t, "absent")
        if a == b:
            same += 1
            if not args.all:
                continue
        diff.append({"task": t, "a": a, "b": b})

    improved = sum(1 for d in diff if d["a"] != "pass" and d["b"] == "pass")
    regressed = sum(1 for d in diff if d["a"] == "pass" and d["b"] != "pass")

    if args.json:
        print(json.dumps({"run_a": runs[args.run_a], "run_b": runs[args.run_b],
                          "differing": diff, "agreeing": same,
                          "improved": improved, "regressed": regressed}, indent=2))
        return 0

    print(f"A = run {args.run_a} ({runs[args.run_a]['model']})   "
          f"B = run {args.run_b} ({runs[args.run_b]['model']})")
    print(f"{len(tasks)} tasks: {same} agree, {len(tasks)-same} differ "
          f"(B improved on {improved}, B regressed on {regressed})")
    if diff:
        hdr = f"{'task':<55} {'A':<8} {'B':<8}"
        print(hdr)
        print("-" * len(hdr))
        for d in diff:
            marker = " <- regression" if (d["a"] == "pass" and d["b"] != "pass") else ""
            print(f"{d['task'][:55]:<55} {d['a']:<8} {d['b']:<8}{marker}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

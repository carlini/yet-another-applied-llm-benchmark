#!/usr/bin/env python3
"""List benchmark runs with attempt progress and pass rates.

Read-only: opens the DB with file:...?mode=ro so it can never corrupt results.

Usage:
    python3 run_summary.py [--db results/bench.db] [--limit 20] [--json]

Columns:
    run      runs.id
    status   runs.status (created|running|pausing|paused|completed|stopped)
    tasks    distinct tasks in the run
    att      finished attempts / total attempts (finished = passed|failed|error|skipped)
    task%    tasks with >=1 passed attempt / total tasks  (the UI's "passed tasks",
             i.e. pass@k with k = runs.attempts)
    att%     passed attempts / decided attempts (decided = passed|failed|error)
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime


def connect_ro(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


QUERY = """
SELECT r.id, r.name, r.model, r.status, r.attempts, r.created_at,
  (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id) AS total_attempts,
  (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id
     AND a.status IN ('passed','failed','error','skipped')) AS done_attempts,
  (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id
     AND a.status = 'passed') AS passed_attempts,
  (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id
     AND a.status IN ('passed','failed','error')) AS decided_attempts,
  (SELECT COUNT(DISTINCT task) FROM attempts a WHERE a.run_id = r.id
     AND a.status = 'passed') AS passed_tasks,
  (SELECT COUNT(DISTINCT task) FROM attempts a WHERE a.run_id = r.id) AS total_tasks
FROM runs r ORDER BY r.id DESC LIMIT ?
"""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="results/bench.db")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = ap.parse_args()

    try:
        conn = connect_ro(args.db)
        rows = [dict(r) for r in conn.execute(QUERY, (args.limit,))]
    except sqlite3.OperationalError as e:
        print(f"error: cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 2

    for r in rows:
        r["created"] = datetime.fromtimestamp(r["created_at"]).strftime("%Y-%m-%d %H:%M")
        r["task_pass_rate"] = (r["passed_tasks"] / r["total_tasks"]) if r["total_tasks"] else None
        r["attempt_pass_rate"] = (r["passed_attempts"] / r["decided_attempts"]) if r["decided_attempts"] else None

    if args.json:
        print(json.dumps(rows, indent=2))
        return 0

    hdr = f"{'run':>4} {'model':<22} {'created':<16} {'status':<10} {'tasks':>5} {'att':>9} {'task%':>6} {'att%':>6}  name"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        tp = f"{100*r['task_pass_rate']:.0f}%" if r["task_pass_rate"] is not None else "-"
        apr = f"{100*r['attempt_pass_rate']:.0f}%" if r["attempt_pass_rate"] is not None else "-"
        print(f"{r['id']:>4} {r['model'][:22]:<22} {r['created']:<16} {r['status']:<10} "
              f"{r['total_tasks']:>5} {r['done_attempts']:>4}/{r['total_attempts']:<4} "
              f"{tp:>6} {apr:>6}  {r['name'][:40]}")
    if not rows:
        print("(no runs)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

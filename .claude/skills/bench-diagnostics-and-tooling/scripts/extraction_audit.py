#!/usr/bin/env python3
"""Audit code/JSON extraction steps: fallback usage and empty extractions.

How extraction is recorded (verified in bench/core/nodes.py):
  - ExtractCode/ExtractJSON first try heuristics on the raw model output.
    Success is recorded as kind='extract', node='ExtractCode'/'ExtractJSON',
    ok=NULL (informational), meta={"candidates": N}, output_text=best candidate.
  - If heuristics find nothing valid, an LLM is asked to isolate the code and a
    second step node='ExtractCode(fallback)'/'ExtractJSON(fallback)' is written
    with ok=1/0. ok=0 or empty output_text means NOTHING was extracted — the
    rest of the pipeline ran on garbage and the attempt verdict is about
    extraction, not model capability.

Limitation: a fully successful immediate extraction has ok=NULL, so you cannot
filter on ok alone; this script classifies by node name + output emptiness.

Read-only: opens the DB with file:...?mode=ro.

Usage:
    python3 extraction_audit.py [--run RUN_ID] [--db results/bench.db] [--json]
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
    ap.add_argument("--run", type=int, default=None, help="restrict to one runs.id")
    ap.add_argument("--db", default="results/bench.db")
    ap.add_argument("--limit", type=int, default=30, help="max problem rows to list")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    try:
        conn = connect_ro(args.db)
    except sqlite3.OperationalError as e:
        print(f"error: cannot open {args.db} read-only: {e}", file=sys.stderr)
        return 2

    where = "s.kind = 'extract'"
    params: list = []
    if args.run is not None:
        where += " AND a.run_id = ?"
        params.append(args.run)

    rows = conn.execute(
        f"SELECT s.id AS step_id, s.attempt_id, s.node, s.ok, s.output_text,"
        f" s.input_text, a.run_id, a.task, a.idx, a.status AS attempt_status"
        f" FROM steps s JOIN attempts a ON a.id = s.attempt_id WHERE {where}"
        f" ORDER BY s.id", params).fetchall()

    total = len(rows)
    fallback = [r for r in rows if r["node"].endswith("(fallback)")]
    failed = [r for r in rows if (r["ok"] == 0) or not (r["output_text"] or "").strip()]

    summary = {
        "extract_steps": total,
        "immediate_success": total - len(fallback),
        "fallback_used": len(fallback),
        "extraction_failed": len(failed),
    }
    problems = [{
        "run_id": r["run_id"], "task": r["task"], "attempt_idx": r["idx"],
        "attempt_id": r["attempt_id"], "node": r["node"],
        "attempt_status": r["attempt_status"],
        "model_output_preview": (r["input_text"] or "")[:160].replace("\n", " "),
    } for r in failed[: args.limit]]

    if args.json:
        print(json.dumps({"run": args.run, "summary": summary,
                          "failed_extractions": problems}, indent=2))
        return 0

    scope = f"run {args.run}" if args.run is not None else "all runs"
    print(f"extraction audit ({scope})")
    print(f"  extract steps:        {summary['extract_steps']}")
    print(f"  immediate success:    {summary['immediate_success']}")
    print(f"  LLM fallback used:    {summary['fallback_used']}")
    print(f"  extraction FAILED:    {summary['extraction_failed']}  (ok=0 or empty output)")
    if problems:
        print(f"\nfailed extractions (first {len(problems)}):")
        hdr = f"{'run':>4} {'task':<45} {'idx':>3} {'attempt':>8} {'verdict':<8} node"
        print(hdr)
        print("-" * len(hdr))
        for p in problems:
            print(f"{p['run_id']:>4} {p['task'][:45]:<45} {p['attempt_idx']:>3} "
                  f"{p['attempt_id']:>8} {p['attempt_status']:<8} {p['node']}")
            print(f"     model output: {p['model_output_preview']}")
    elif total == 0:
        print("\n(no extract steps recorded in scope)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Recipe 5 as a standing tool: static AST audit for the Node-immutability
invariant (bench/core/context.py: "Nodes are immutable configuration; all
mutable state lives [in Context]").

Flags `self.<attr> = ...` and `self.<attr> += ...` assignments found inside
any method OTHER than `__init__` of any class in the target file(s). Stdlib
only, read-only (never writes).

Known blind spots (see bench-analysis-toolkit SKILL.md Recipe 5 for the full
discussion) -- this is a first-order check, not a complete proof:
  - Mutating a mutable object already stored on self (e.g.
    `self.some_list.append(x)`) is NOT an Attribute-assignment target and
    will NOT be flagged.
  - State smuggled through a closure or module-level global is NOT flagged.
  - A flagged assignment may be a legitimate, reviewed exception -- this
    tool reports candidates for human review, it does not itself decide
    pass/fail.

Usage:
    python3 node_mutation_audit.py bench/core/nodes.py
    python3 node_mutation_audit.py bench/core/nodes.py --json
    python3 node_mutation_audit.py bench/core/*.py   # multiple files

Verified output on this repo's bench/core/nodes.py (2026-07-03): 0 findings
across 36 classes.
"""
from __future__ import annotations

import argparse
import ast
import json
import sys


def audit_file(path: str) -> list[dict]:
    with open(path) as f:
        source = f.read()
    tree = ast.parse(source, filename=path)
    findings = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if not isinstance(item, ast.FunctionDef) or item.name == "__init__":
                continue
            for sub in ast.walk(item):
                target = None
                kind = "assign"
                if isinstance(sub, ast.Assign):
                    targets = sub.targets
                elif isinstance(sub, ast.AugAssign):
                    targets = [sub.target]
                    kind = "augassign"
                else:
                    continue
                for t in targets:
                    if (isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name)
                            and t.value.id == "self"):
                        findings.append({
                            "file": path, "class": node.name, "method": item.name,
                            "line": sub.lineno, "attr": t.attr, "kind": kind,
                        })
    return findings


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__)
    ap.add_argument("files", nargs="+", help="Python file(s) to audit")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    args = ap.parse_args()

    all_findings = []
    classes_scanned = 0
    for path in args.files:
        tree = ast.parse(open(path).read(), filename=path)
        classes_scanned += sum(1 for n in ast.walk(tree) if isinstance(n, ast.ClassDef))
        all_findings.extend(audit_file(path))

    if args.json:
        print(json.dumps({"classes_scanned": classes_scanned, "findings": all_findings}, indent=2))
    else:
        print(f"Scanned {len(args.files)} file(s), {classes_scanned} class(es).")
        print(f"Findings (self.<attr> assigned outside __init__): {len(all_findings)}")
        for f in all_findings:
            print(f"  {f['file']}:{f['line']}  class {f['class']}.{f['method']}  "
                  f"self.{f['attr']} ({f['kind']})")
        if not all_findings:
            print("  (none)")
    return 1 if all_findings else 0


if __name__ == "__main__":
    sys.exit(main())

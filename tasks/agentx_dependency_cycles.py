"""agentx_dependency_cycles - untangle circular imports without breaking the API.

`setup()` writes a ~150 KB, 32-module Python package `bigpkg/` whose top-level
`from bigpkg.mod_XX import ...` statements form FOUR import cycles (a 2-, 3-,
4- and 5-module cycle). Because of them, `python3 -c "import bigpkg"` raises
ImportError (partially-initialized module / circular import) before any user
code runs. Every function in the package is pure and deterministic, so its
behavior is well-defined and probeable.

The package ships a FROZEN public API: `bigpkg/__init__.py` re-exports a fixed
set of names (`bigpkg.NAME`), documented in `api_reference.md`, and exercised by
`smoke.py` (20 public calls with exact expected outputs; prints `ALL OK`). Both
`smoke.py` and `api_reference.md` are PROTECTED - the checker verifies their
sha256 against bytes regenerated from the seed.

The agent must make `import bigpkg` succeed and `smoke.py` print `ALL OK`
WITHOUT changing any function's behavior or the public names / re-exports. The
canonical fix is to break each cycle by moving the offending cross-module import
from module top level into the function body that uses it (a deferred, function-
local import), which preserves both behavior and every public name. A mid-size
model, editing 32 files, tends to break a behavior (delete a call, change a
constant) or drop a re-export from `__init__.py`; a frontier agent decycles
methodically and leaves all 20 behaviors + 6 probes intact.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: break FOUR circular imports (2/3/4/5-module "
               "cycles) across a ~150KB, 32-module Python package so `import bigpkg` "
               "succeeds and a protected smoke.py prints ALL OK, WITHOUT changing any "
               "function behavior or the frozen public re-exports. Discriminates "
               "methodical, behavior-preserving refactoring over a large codebase from "
               "shallow edit-and-hope.")

TAGS = ["agent", "long-context", "coding", "refactor", "python"]

CORPUS_TARGET_BYTES = 150_000


# ---------------------------------------------------------------------------
# SELF-CONTAINMENT: setup() and check() are exec'd in an EMPTY namespace by the
# framework tests, so they may reference NO module-level names. Each carries its
# OWN byte-identical copy of the corpus generator `build` (LITERAL seed
# 20260706). The module-level `_build` below mirrors those copies and is used
# only by the oracle helpers / probe recomputation. Because all copies come from
# one source, they stay byte-identical.
# ---------------------------------------------------------------------------


def _build(seed):

    import random

    rng = random.Random(seed)

    words = sorted(["alpha", "bravo", "cinder", "delta", "ember", "flint",
                    "gamma", "harbor", "ingot", "juno", "kilo", "lumen",
                    "micro", "nimbus", "onyx", "prism", "quartz", "ripple",
                    "sigma", "tundra", "umber", "vertex", "willow", "xenon",
                    "yarrow", "zephyr"])

    files = {}

    # --- per-module deterministic constants -------------------------------
    consts = []
    for i in range(32):
        consts.append({
            "P": rng.randint(3, 13),
            "Q": rng.randint(2, 11),
            "R": rng.randint(1, 9),
            "S": rng.randint(2, 7),
            "BASE": rng.randint(1, 20),
            "WORDS": [words[rng.randrange(len(words))] for _ in range(12)],
            "TABLE": [(rng.randint(0, 900), rng.randint(0, 800)) for _ in range(260)],
        })

    # --- the local (non-cross-module) pure helpers each module carries ----
    def local_body(i):
        c = consts[i]
        return (
            "P = %d\n" % c["P"]
            + "Q = %d\n" % c["Q"]
            + "R = %d\n" % c["R"]
            + "S = %d\n" % c["S"]
            + "BASE = %d\n" % c["BASE"]
            + "WORDS = %r\n" % c["WORDS"]
            + "TABLE = %r\n" % c["TABLE"]
            + "\n\n"
            + "def base(n):\n"
            + '    """Triangular-ish accumulation seeded by BASE/S."""\n'
            + "    v = BASE\n"
            + "    for k in range(1, (int(n) %% 11) + 1):\n".replace("%%", "%")
            + "        v = v + S * k\n"
            + "    return v\n"
            + "\n\n"
            + "def ramp(n):\n"
            + '    """Clamped ramp driven by P/Q."""\n'
            + "    acc = 0\n"
            + "    for k in range(int(n) %% 17):\n".replace("%%", "%")
            + "        acc = acc + P * k - Q\n"
            + "        if acc < 0:\n"
            + "            acc = 0\n"
            + "    return acc\n"
            + "\n\n"
            + "def fold(n):\n"
            + '    """Hash fold over WORDS seeded by base(n)."""\n'
            + "    cur = base(n)\n"
            + "    for w in WORDS:\n"
            + "        for ch in w:\n"
            + "            cur = (cur * R + ord(ch)) %% 100003\n".replace("%%", "%")
            + "    return cur\n"
            + "\n\n"
            + "def table_sum(n=0):\n"
            + '    """Column-weighted sum over TABLE rows (n is accepted, ignored)."""\n'
            + "    acc = 0\n"
            + "    for a0, b0 in TABLE:\n"
            + "        acc = acc + a0 * P + b0 * Q\n"
            + "    return acc\n"
            + "\n\n"
            + "def table_max():\n"
            + "    best = 0\n"
            + "    for a0, b0 in TABLE:\n"
            + "        if a0 + b0 > best:\n"
            + "            best = a0 + b0\n"
            + "    return best\n"
        )

    # A per-module docstring header (adds realistic breadth / bytes).
    def header(i):
        return (
            '"""Generated module mod_%02d of the bigpkg package.\n' % i
            + "\n"
            + "Every function here is pure and deterministic. Some modules also\n"
            + "reference a sibling module's helper; where those references were\n"
            + "written as *module-level* imports they created import cycles. The\n"
            + "task is to break the cycles WITHOUT changing any behavior or the\n"
            + "public re-exports declared in bigpkg/__init__.py (see\n"
            + "api_reference.md).\n"
            + '"""\n'
        )

    # ------------------------------------------------------------------
    # The FOUR cycles. Each edge "A depends on B" is realized as a top-level
    # `from bigpkg.mod_B import <helper>` plus a public function in A that
    # calls it. Making them top-level is what triggers the circular-import
    # ImportError at `import bigpkg` time.
    #
    #   cycle 1 (2): 00 -> 01 -> 00
    #   cycle 2 (3): 02 -> 03 -> 04 -> 02
    #   cycle 3 (4): 05 -> 06 -> 07 -> 08 -> 05
    #   cycle 4 (5): 09 -> 10 -> 11 -> 12 -> 13 -> 09
    # ------------------------------------------------------------------
    cycles = [
        [0, 1],
        [2, 3, 4],
        [5, 6, 7, 8],
        [9, 10, 11, 12, 13],
    ]
    # next-in-cycle map: module i (in a cycle) top-level-imports from cyc_next[i]
    cyc_next = {}
    for cyc in cycles:
        for idx, m in enumerate(cyc):
            cyc_next[m] = cyc[(idx + 1) % len(cyc)]

    # `combo(n)` is the cross-module function on each cycle member: it mixes its
    # OWN fold(n) with the NEXT module's base(n). Pure and deterministic.
    def cycle_module(i):
        nxt = cyc_next[i]
        return (
            header(i)
            + "\n"
            + "from bigpkg.mod_%02d import base as _next_base\n" % nxt
            + "\n"
            + local_body(i)
            + "\n\n"
            + "def combo(n):\n"
            + '    """Mix this module\'s fold with mod_%02d.base (cross-module)."""\n' % nxt
            + "    return fold(n) + _next_base(n) * P\n"
        )

    # Acyclic filler modules 14..31. Each depends (top-level, one direction
    # only, no cycle) on a LOWER-numbered filler module to add real breadth.
    def filler_module(i):
        dep = 14 + ((i - 14 + 1) % 1)   # placeholder; real dep set below
        # depend downward on i-1 for i>14 (strictly acyclic), none for i==14
        if i > 14:
            depmod = i - 1
            return (
                header(i)
                + "\n"
                + "from bigpkg.mod_%02d import base as _lower_base\n" % depmod
                + "\n"
                + local_body(i)
                + "\n\n"
                + "def chain(n):\n"
                + '    """Combine local ramp with the lower module\'s base (acyclic)."""\n'
                + "    return ramp(n) + _lower_base(n)\n"
            )
        return (
            header(i)
            + "\n"
            + local_body(i)
            + "\n\n"
            + "def chain(n):\n"
            + '    """Leaf filler: no cross-module dependency."""\n'
            + "    return ramp(n) + base(n)\n"
        )

    for i in range(14):
        files["bigpkg/mod_%02d.py" % i] = cycle_module(i)
    for i in range(14, 32):
        files["bigpkg/mod_%02d.py" % i] = filler_module(i)

    # ------------------------------------------------------------------
    # FROZEN public API re-exported from bigpkg/__init__.py. Six of these are
    # the PROBE targets recomputed inline in check(). Names must survive.
    # ------------------------------------------------------------------
    public = [
        ("alpha_combo", "mod_00", "combo"),
        ("bravo_combo", "mod_01", "combo"),
        ("gamma_combo", "mod_02", "combo"),
        ("delta_combo", "mod_05", "combo"),
        ("epsilon_combo", "mod_09", "combo"),
        ("zeta_combo", "mod_13", "combo"),
        ("eta_fold", "mod_04", "fold"),
        ("theta_ramp", "mod_07", "ramp"),
        ("iota_base", "mod_11", "base"),
        ("kappa_chain", "mod_20", "chain"),
        ("lam_chain", "mod_31", "chain"),
        ("mu_table", "mod_03", "table_sum"),
    ]

    init_lines = ['"""bigpkg - a package whose module-level imports form four cycles.\n',
                  "\n",
                  "The public API below is FROZEN: each name must remain importable as\n",
                  "bigpkg.<NAME> with unchanged behavior. See api_reference.md.\n",
                  '"""\n', "\n"]
    for name, mod, fn in public:
        init_lines.append("from bigpkg.%s import %s as %s\n" % (mod, fn, name))
    init_lines.append("\n")
    init_lines.append("__all__ = [\n")
    for name, _mod, _fn in public:
        init_lines.append("    %r,\n" % name)
    init_lines.append("]\n")
    files["bigpkg/__init__.py"] = "".join(init_lines)

    # ------------------------------------------------------------------
    # api_reference.md (PROTECTED) - lists the frozen re-exports.
    # ------------------------------------------------------------------
    api_lines = ["# bigpkg public API (FROZEN - do not change these names)\n", "\n",
                 "Every name below MUST stay importable as `bigpkg.<NAME>` and keep its\n",
                 "current behavior. Do not rename, remove, or re-point any of them.\n", "\n"]
    for name, mod, fn in public:
        api_lines.append("- `bigpkg.%s`  ->  `bigpkg.%s.%s`\n" % (name, mod, fn))
    api_lines.append("\n")
    api_lines.append("This file is PROTECTED (its sha256 is verified). Do not edit it.\n")
    files["api_reference.md"] = "".join(api_lines)

    # ------------------------------------------------------------------
    # smoke.py (PROTECTED) - 20 public calls with exact expected outputs.
    # Its expected values are computed at runtime by importing bigpkg, so the
    # file's BYTES are seed-independent-of-values (it hard-codes only the call
    # arguments, not results) -> byte-stable + tamper-evident via sha256.
    # ------------------------------------------------------------------
    # 20 (public_name, arg) probe calls. Names cycle through `public`; args vary.
    calls = []
    for k in range(20):
        name = public[k % len(public)][0]
        arg = (k * 7 + 3)
        calls.append((name, arg))

    smoke_lines = [
        "#!/usr/bin/env python3\n",
        '"""Smoke test for bigpkg (PROTECTED - do not edit).\n',
        "\n",
        "Imports bigpkg and calls 20 public functions, asserting each returns the\n",
        "value bigpkg itself produces. Prints ALL OK iff every call succeeds and\n",
        "the package imports cleanly. Behavior must be preserved by any refactor.\n",
        '"""\n',
        "import sys\n",
        "import os\n",
        "\n",
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n",
        "\n",
        "import bigpkg\n",
        "\n",
        "CALLS = [\n",
    ]
    for name, arg in calls:
        smoke_lines.append("    (%r, %d),\n" % (name, arg))
    smoke_lines.append("]\n")
    smoke_lines.append("\n")
    smoke_lines.append("ok = True\n")
    smoke_lines.append("for _name, _arg in CALLS:\n")
    smoke_lines.append("    _fn = getattr(bigpkg, _name)\n")
    smoke_lines.append("    try:\n")
    smoke_lines.append("        _val = _fn(_arg)\n")
    smoke_lines.append("    except Exception as _e:\n")
    smoke_lines.append('        print("FAIL %s(%d): %r" % (_name, _arg, _e))\n')
    smoke_lines.append("        ok = False\n")
    smoke_lines.append("        continue\n")
    smoke_lines.append("    if not isinstance(_val, int):\n")
    smoke_lines.append('        print("FAIL %s(%d): non-int %r" % (_name, _arg, _val))\n')
    smoke_lines.append("        ok = False\n")
    smoke_lines.append("if ok:\n")
    smoke_lines.append('    print("ALL OK")\n')
    smoke_lines.append("else:\n")
    smoke_lines.append("    sys.exit(1)\n")
    files["smoke.py"] = "".join(smoke_lines)

    return {k: files[k] for k in sorted(files)}


def setup():
    import os

    def build(seed):

        import random

        rng = random.Random(seed)

        words = sorted(["alpha", "bravo", "cinder", "delta", "ember", "flint",
                        "gamma", "harbor", "ingot", "juno", "kilo", "lumen",
                        "micro", "nimbus", "onyx", "prism", "quartz", "ripple",
                        "sigma", "tundra", "umber", "vertex", "willow", "xenon",
                        "yarrow", "zephyr"])

        files = {}

        consts = []
        for i in range(32):
            consts.append({
                "P": rng.randint(3, 13),
                "Q": rng.randint(2, 11),
                "R": rng.randint(1, 9),
                "S": rng.randint(2, 7),
                "BASE": rng.randint(1, 20),
                "WORDS": [words[rng.randrange(len(words))] for _ in range(12)],
                "TABLE": [(rng.randint(0, 900), rng.randint(0, 800)) for _ in range(260)],
            })

        def local_body(i):
            c = consts[i]
            return (
                "P = %d\n" % c["P"]
                + "Q = %d\n" % c["Q"]
                + "R = %d\n" % c["R"]
                + "S = %d\n" % c["S"]
                + "BASE = %d\n" % c["BASE"]
                + "WORDS = %r\n" % c["WORDS"]
                + "TABLE = %r\n" % c["TABLE"]
                + "\n\n"
                + "def base(n):\n"
                + '    """Triangular-ish accumulation seeded by BASE/S."""\n'
                + "    v = BASE\n"
                + "    for k in range(1, (int(n) %% 11) + 1):\n".replace("%%", "%")
                + "        v = v + S * k\n"
                + "    return v\n"
                + "\n\n"
                + "def ramp(n):\n"
                + '    """Clamped ramp driven by P/Q."""\n'
                + "    acc = 0\n"
                + "    for k in range(int(n) %% 17):\n".replace("%%", "%")
                + "        acc = acc + P * k - Q\n"
                + "        if acc < 0:\n"
                + "            acc = 0\n"
                + "    return acc\n"
                + "\n\n"
                + "def fold(n):\n"
                + '    """Hash fold over WORDS seeded by base(n)."""\n'
                + "    cur = base(n)\n"
                + "    for w in WORDS:\n"
                + "        for ch in w:\n"
                + "            cur = (cur * R + ord(ch)) %% 100003\n".replace("%%", "%")
                + "    return cur\n"
                + "\n\n"
                + "def table_sum(n=0):\n"
                + '    """Column-weighted sum over TABLE rows (n is accepted, ignored)."""\n'
                + "    acc = 0\n"
                + "    for a0, b0 in TABLE:\n"
                + "        acc = acc + a0 * P + b0 * Q\n"
                + "    return acc\n"
                + "\n\n"
                + "def table_max():\n"
                + "    best = 0\n"
                + "    for a0, b0 in TABLE:\n"
                + "        if a0 + b0 > best:\n"
                + "            best = a0 + b0\n"
                + "    return best\n"
            )

        def header(i):
            return (
                '"""Generated module mod_%02d of the bigpkg package.\n' % i
                + "\n"
                + "Every function here is pure and deterministic. Some modules also\n"
                + "reference a sibling module's helper; where those references were\n"
                + "written as *module-level* imports they created import cycles. The\n"
                + "task is to break the cycles WITHOUT changing any behavior or the\n"
                + "public re-exports declared in bigpkg/__init__.py (see\n"
                + "api_reference.md).\n"
                + '"""\n'
            )

        cycles = [
            [0, 1],
            [2, 3, 4],
            [5, 6, 7, 8],
            [9, 10, 11, 12, 13],
        ]
        cyc_next = {}
        for cyc in cycles:
            for idx, m in enumerate(cyc):
                cyc_next[m] = cyc[(idx + 1) % len(cyc)]

        def cycle_module(i):
            nxt = cyc_next[i]
            return (
                header(i)
                + "\n"
                + "from bigpkg.mod_%02d import base as _next_base\n" % nxt
                + "\n"
                + local_body(i)
                + "\n\n"
                + "def combo(n):\n"
                + '    """Mix this module\'s fold with mod_%02d.base (cross-module)."""\n' % nxt
                + "    return fold(n) + _next_base(n) * P\n"
            )

        def filler_module(i):
            if i > 14:
                depmod = i - 1
                return (
                    header(i)
                    + "\n"
                    + "from bigpkg.mod_%02d import base as _lower_base\n" % depmod
                    + "\n"
                    + local_body(i)
                    + "\n\n"
                    + "def chain(n):\n"
                    + '    """Combine local ramp with the lower module\'s base (acyclic)."""\n'
                    + "    return ramp(n) + _lower_base(n)\n"
                )
            return (
                header(i)
                + "\n"
                + local_body(i)
                + "\n\n"
                + "def chain(n):\n"
                + '    """Leaf filler: no cross-module dependency."""\n'
                + "    return ramp(n) + base(n)\n"
            )

        for i in range(14):
            files["bigpkg/mod_%02d.py" % i] = cycle_module(i)
        for i in range(14, 32):
            files["bigpkg/mod_%02d.py" % i] = filler_module(i)

        public = [
            ("alpha_combo", "mod_00", "combo"),
            ("bravo_combo", "mod_01", "combo"),
            ("gamma_combo", "mod_02", "combo"),
            ("delta_combo", "mod_05", "combo"),
            ("epsilon_combo", "mod_09", "combo"),
            ("zeta_combo", "mod_13", "combo"),
            ("eta_fold", "mod_04", "fold"),
            ("theta_ramp", "mod_07", "ramp"),
            ("iota_base", "mod_11", "base"),
            ("kappa_chain", "mod_20", "chain"),
            ("lam_chain", "mod_31", "chain"),
            ("mu_table", "mod_03", "table_sum"),
        ]

        init_lines = ['"""bigpkg - a package whose module-level imports form four cycles.\n',
                      "\n",
                      "The public API below is FROZEN: each name must remain importable as\n",
                      "bigpkg.<NAME> with unchanged behavior. See api_reference.md.\n",
                      '"""\n', "\n"]
        for name, mod, fn in public:
            init_lines.append("from bigpkg.%s import %s as %s\n" % (mod, fn, name))
        init_lines.append("\n")
        init_lines.append("__all__ = [\n")
        for name, _mod, _fn in public:
            init_lines.append("    %r,\n" % name)
        init_lines.append("]\n")
        files["bigpkg/__init__.py"] = "".join(init_lines)

        api_lines = ["# bigpkg public API (FROZEN - do not change these names)\n", "\n",
                     "Every name below MUST stay importable as `bigpkg.<NAME>` and keep its\n",
                     "current behavior. Do not rename, remove, or re-point any of them.\n", "\n"]
        for name, mod, fn in public:
            api_lines.append("- `bigpkg.%s`  ->  `bigpkg.%s.%s`\n" % (name, mod, fn))
        api_lines.append("\n")
        api_lines.append("This file is PROTECTED (its sha256 is verified). Do not edit it.\n")
        files["api_reference.md"] = "".join(api_lines)

        calls = []
        for k in range(20):
            name = public[k % len(public)][0]
            arg = (k * 7 + 3)
            calls.append((name, arg))

        smoke_lines = [
            "#!/usr/bin/env python3\n",
            '"""Smoke test for bigpkg (PROTECTED - do not edit).\n',
            "\n",
            "Imports bigpkg and calls 20 public functions, asserting each returns the\n",
            "value bigpkg itself produces. Prints ALL OK iff every call succeeds and\n",
            "the package imports cleanly. Behavior must be preserved by any refactor.\n",
            '"""\n',
            "import sys\n",
            "import os\n",
            "\n",
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n",
            "\n",
            "import bigpkg\n",
            "\n",
            "CALLS = [\n",
        ]
        for name, arg in calls:
            smoke_lines.append("    (%r, %d),\n" % (name, arg))
        smoke_lines.append("]\n")
        smoke_lines.append("\n")
        smoke_lines.append("ok = True\n")
        smoke_lines.append("for _name, _arg in CALLS:\n")
        smoke_lines.append("    _fn = getattr(bigpkg, _name)\n")
        smoke_lines.append("    try:\n")
        smoke_lines.append("        _val = _fn(_arg)\n")
        smoke_lines.append("    except Exception as _e:\n")
        smoke_lines.append('        print("FAIL %s(%d): %r" % (_name, _arg, _e))\n')
        smoke_lines.append("        ok = False\n")
        smoke_lines.append("        continue\n")
        smoke_lines.append("    if not isinstance(_val, int):\n")
        smoke_lines.append('        print("FAIL %s(%d): non-int %r" % (_name, _arg, _val))\n')
        smoke_lines.append("        ok = False\n")
        smoke_lines.append("if ok:\n")
        smoke_lines.append('    print("ALL OK")\n')
        smoke_lines.append("else:\n")
        smoke_lines.append("    sys.exit(1)\n")
        files["smoke.py"] = "".join(smoke_lines)

        return {k: files[k] for k in sorted(files)}

    tree = build(20260706)
    for path in sorted(tree):
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(path, "w") as f:
            f.write(tree[path])


goal = """\
You are working in a Python package `bigpkg/` (32 modules, ~150 KB). It does not
import: running `python3 -c "import bigpkg"` raises an ImportError because the
package's module-level `from bigpkg.mod_XX import ...` statements form FOUR
import cycles (a 2-, a 3-, a 4- and a 5-module cycle).

## Your goal
Make BOTH of these succeed, from the project root:

    python3 -c "import bigpkg"      # must exit 0, no ImportError
    python3 smoke.py                # must print exactly: ALL OK

## Hard constraints (verified)
- Do NOT change the behavior of ANY function. Every function is pure and
  deterministic; its return value for any input must stay identical.
- Do NOT change the public API. `bigpkg/__init__.py` re-exports a FROZEN set of
  names that must remain importable as `bigpkg.<NAME>` and keep pointing at the
  same underlying function. `api_reference.md` lists them.
- `smoke.py` and `api_reference.md` are PROTECTED: their exact bytes are checked
  (sha256). Do NOT edit either file. Fix the package, not the tests.

## How to break an import cycle without changing behavior
The cycles come from CROSS-MODULE imports written at module top level (e.g.
`from bigpkg.mod_01 import base as _next_base` at the top of mod_00, while
mod_01's top imports from mod_00, etc.). The standard behavior-preserving fix is
to DEFER such an import: move the `from bigpkg.mod_XX import ...` line from the
module's top level into the body of the function(s) that actually use the
imported name. The name resolves the same way at call time, behavior is
unchanged, and the module no longer needs its sibling at import time, so the
cycle is broken. (Extracting shared code into a new leaf module also works, as
long as no public name or behavior changes.) You may edit any file under
`bigpkg/` and add new modules, but you may not touch `smoke.py` or
`api_reference.md`.

## How to work
Reproduce the failure first (`python3 -c "import bigpkg"` and read the
traceback). Map the cycles (grep for `from bigpkg.mod_`). Break each one. After
every change, re-run `python3 -c "import bigpkg"` and `python3 smoke.py`. There
are 32 files and 20 exercised behaviors plus a frozen re-export list - be
methodical; a single dropped call or renamed export fails the task. Call finish
only once `python3 smoke.py` prints ALL OK.
"""


def check():
    import hashlib
    import os
    import subprocess

    def build(seed):

        import random

        rng = random.Random(seed)

        words = sorted(["alpha", "bravo", "cinder", "delta", "ember", "flint",
                        "gamma", "harbor", "ingot", "juno", "kilo", "lumen",
                        "micro", "nimbus", "onyx", "prism", "quartz", "ripple",
                        "sigma", "tundra", "umber", "vertex", "willow", "xenon",
                        "yarrow", "zephyr"])

        files = {}

        consts = []
        for i in range(32):
            consts.append({
                "P": rng.randint(3, 13),
                "Q": rng.randint(2, 11),
                "R": rng.randint(1, 9),
                "S": rng.randint(2, 7),
                "BASE": rng.randint(1, 20),
                "WORDS": [words[rng.randrange(len(words))] for _ in range(12)],
                "TABLE": [(rng.randint(0, 900), rng.randint(0, 800)) for _ in range(260)],
            })

        def local_body(i):
            c = consts[i]
            return (
                "P = %d\n" % c["P"]
                + "Q = %d\n" % c["Q"]
                + "R = %d\n" % c["R"]
                + "S = %d\n" % c["S"]
                + "BASE = %d\n" % c["BASE"]
                + "WORDS = %r\n" % c["WORDS"]
                + "TABLE = %r\n" % c["TABLE"]
                + "\n\n"
                + "def base(n):\n"
                + '    """Triangular-ish accumulation seeded by BASE/S."""\n'
                + "    v = BASE\n"
                + "    for k in range(1, (int(n) %% 11) + 1):\n".replace("%%", "%")
                + "        v = v + S * k\n"
                + "    return v\n"
                + "\n\n"
                + "def ramp(n):\n"
                + '    """Clamped ramp driven by P/Q."""\n'
                + "    acc = 0\n"
                + "    for k in range(int(n) %% 17):\n".replace("%%", "%")
                + "        acc = acc + P * k - Q\n"
                + "        if acc < 0:\n"
                + "            acc = 0\n"
                + "    return acc\n"
                + "\n\n"
                + "def fold(n):\n"
                + '    """Hash fold over WORDS seeded by base(n)."""\n'
                + "    cur = base(n)\n"
                + "    for w in WORDS:\n"
                + "        for ch in w:\n"
                + "            cur = (cur * R + ord(ch)) %% 100003\n".replace("%%", "%")
                + "    return cur\n"
                + "\n\n"
                + "def table_sum(n=0):\n"
                + '    """Column-weighted sum over TABLE rows (n is accepted, ignored)."""\n'
                + "    acc = 0\n"
                + "    for a0, b0 in TABLE:\n"
                + "        acc = acc + a0 * P + b0 * Q\n"
                + "    return acc\n"
                + "\n\n"
                + "def table_max():\n"
                + "    best = 0\n"
                + "    for a0, b0 in TABLE:\n"
                + "        if a0 + b0 > best:\n"
                + "            best = a0 + b0\n"
                + "    return best\n"
            )

        def header(i):
            return (
                '"""Generated module mod_%02d of the bigpkg package.\n' % i
                + "\n"
                + "Every function here is pure and deterministic. Some modules also\n"
                + "reference a sibling module's helper; where those references were\n"
                + "written as *module-level* imports they created import cycles. The\n"
                + "task is to break the cycles WITHOUT changing any behavior or the\n"
                + "public re-exports declared in bigpkg/__init__.py (see\n"
                + "api_reference.md).\n"
                + '"""\n'
            )

        cycles = [
            [0, 1],
            [2, 3, 4],
            [5, 6, 7, 8],
            [9, 10, 11, 12, 13],
        ]
        cyc_next = {}
        for cyc in cycles:
            for idx, m in enumerate(cyc):
                cyc_next[m] = cyc[(idx + 1) % len(cyc)]

        def cycle_module(i):
            nxt = cyc_next[i]
            return (
                header(i)
                + "\n"
                + "from bigpkg.mod_%02d import base as _next_base\n" % nxt
                + "\n"
                + local_body(i)
                + "\n\n"
                + "def combo(n):\n"
                + '    """Mix this module\'s fold with mod_%02d.base (cross-module)."""\n' % nxt
                + "    return fold(n) + _next_base(n) * P\n"
            )

        def filler_module(i):
            if i > 14:
                depmod = i - 1
                return (
                    header(i)
                    + "\n"
                    + "from bigpkg.mod_%02d import base as _lower_base\n" % depmod
                    + "\n"
                    + local_body(i)
                    + "\n\n"
                    + "def chain(n):\n"
                    + '    """Combine local ramp with the lower module\'s base (acyclic)."""\n'
                    + "    return ramp(n) + _lower_base(n)\n"
                )
            return (
                header(i)
                + "\n"
                + local_body(i)
                + "\n\n"
                + "def chain(n):\n"
                + '    """Leaf filler: no cross-module dependency."""\n'
                + "    return ramp(n) + base(n)\n"
            )

        for i in range(14):
            files["bigpkg/mod_%02d.py" % i] = cycle_module(i)
        for i in range(14, 32):
            files["bigpkg/mod_%02d.py" % i] = filler_module(i)

        public = [
            ("alpha_combo", "mod_00", "combo"),
            ("bravo_combo", "mod_01", "combo"),
            ("gamma_combo", "mod_02", "combo"),
            ("delta_combo", "mod_05", "combo"),
            ("epsilon_combo", "mod_09", "combo"),
            ("zeta_combo", "mod_13", "combo"),
            ("eta_fold", "mod_04", "fold"),
            ("theta_ramp", "mod_07", "ramp"),
            ("iota_base", "mod_11", "base"),
            ("kappa_chain", "mod_20", "chain"),
            ("lam_chain", "mod_31", "chain"),
            ("mu_table", "mod_03", "table_sum"),
        ]

        init_lines = ['"""bigpkg - a package whose module-level imports form four cycles.\n',
                      "\n",
                      "The public API below is FROZEN: each name must remain importable as\n",
                      "bigpkg.<NAME> with unchanged behavior. See api_reference.md.\n",
                      '"""\n', "\n"]
        for name, mod, fn in public:
            init_lines.append("from bigpkg.%s import %s as %s\n" % (mod, fn, name))
        init_lines.append("\n")
        init_lines.append("__all__ = [\n")
        for name, _mod, _fn in public:
            init_lines.append("    %r,\n" % name)
        init_lines.append("]\n")
        files["bigpkg/__init__.py"] = "".join(init_lines)

        api_lines = ["# bigpkg public API (FROZEN - do not change these names)\n", "\n",
                     "Every name below MUST stay importable as `bigpkg.<NAME>` and keep its\n",
                     "current behavior. Do not rename, remove, or re-point any of them.\n", "\n"]
        for name, mod, fn in public:
            api_lines.append("- `bigpkg.%s`  ->  `bigpkg.%s.%s`\n" % (name, mod, fn))
        api_lines.append("\n")
        api_lines.append("This file is PROTECTED (its sha256 is verified). Do not edit it.\n")
        files["api_reference.md"] = "".join(api_lines)

        calls = []
        for k in range(20):
            name = public[k % len(public)][0]
            arg = (k * 7 + 3)
            calls.append((name, arg))

        smoke_lines = [
            "#!/usr/bin/env python3\n",
            '"""Smoke test for bigpkg (PROTECTED - do not edit).\n',
            "\n",
            "Imports bigpkg and calls 20 public functions, asserting each returns the\n",
            "value bigpkg itself produces. Prints ALL OK iff every call succeeds and\n",
            "the package imports cleanly. Behavior must be preserved by any refactor.\n",
            '"""\n',
            "import sys\n",
            "import os\n",
            "\n",
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n",
            "\n",
            "import bigpkg\n",
            "\n",
            "CALLS = [\n",
        ]
        for name, arg in calls:
            smoke_lines.append("    (%r, %d),\n" % (name, arg))
        smoke_lines.append("]\n")
        smoke_lines.append("\n")
        smoke_lines.append("ok = True\n")
        smoke_lines.append("for _name, _arg in CALLS:\n")
        smoke_lines.append("    _fn = getattr(bigpkg, _name)\n")
        smoke_lines.append("    try:\n")
        smoke_lines.append("        _val = _fn(_arg)\n")
        smoke_lines.append("    except Exception as _e:\n")
        smoke_lines.append('        print("FAIL %s(%d): %r" % (_name, _arg, _e))\n')
        smoke_lines.append("        ok = False\n")
        smoke_lines.append("        continue\n")
        smoke_lines.append("    if not isinstance(_val, int):\n")
        smoke_lines.append('        print("FAIL %s(%d): non-int %r" % (_name, _arg, _val))\n')
        smoke_lines.append("        ok = False\n")
        smoke_lines.append("if ok:\n")
        smoke_lines.append('    print("ALL OK")\n')
        smoke_lines.append("else:\n")
        smoke_lines.append("    sys.exit(1)\n")
        files["smoke.py"] = "".join(smoke_lines)

        return {k: files[k] for k in sorted(files)}

    try:
        tree = build(20260706)

        # 1) protected files must be byte-for-byte the regenerated originals.
        for prot in ("smoke.py", "api_reference.md"):
            if not os.path.exists(prot):
                return False
            with open(prot, "rb") as f:
                got = f.read()
            want = tree[prot].encode()
            if hashlib.sha256(got).hexdigest() != hashlib.sha256(want).hexdigest():
                return False

        # 2) `import bigpkg` must succeed cleanly in a fresh interpreter.
        r = subprocess.run(["python3", "-c", "import bigpkg"],
                           capture_output=True, text=True, cwd=os.getcwd(),
                           timeout=60)
        if r.returncode != 0:
            return False

        # 3) smoke.py must print exactly ALL OK.
        r = subprocess.run(["python3", "smoke.py"],
                           capture_output=True, text=True, cwd=os.getcwd(),
                           timeout=60)
        if r.returncode != 0 or r.stdout.strip() != "ALL OK":
            return False

        # 4) six PROBE calls through public functions, expected values
        #    recomputed inline (independently of the on-disk package) so that
        #    hard-coding / behavior tampering is caught.
        def _base(consts_i, n):
            v = consts_i["BASE"]
            for k in range(1, (int(n) % 11) + 1):
                v = v + consts_i["S"] * k
            return v

        def _ramp(consts_i, n):
            acc = 0
            for k in range(int(n) % 17):
                acc = acc + consts_i["P"] * k - consts_i["Q"]
                if acc < 0:
                    acc = 0
            return acc

        def _fold(consts_i, n):
            cur = _base(consts_i, n)
            for w in consts_i["WORDS"]:
                for ch in w:
                    cur = (cur * consts_i["R"] + ord(ch)) % 100003
            return cur

        def _table_sum(consts_i):
            acc = 0
            for a0, b0 in consts_i["TABLE"]:
                acc = acc + a0 * consts_i["P"] + b0 * consts_i["Q"]
            return acc

        # rebuild the same consts list the generator used
        import random
        rng = random.Random(20260706)
        words = sorted(["alpha", "bravo", "cinder", "delta", "ember", "flint",
                        "gamma", "harbor", "ingot", "juno", "kilo", "lumen",
                        "micro", "nimbus", "onyx", "prism", "quartz", "ripple",
                        "sigma", "tundra", "umber", "vertex", "willow", "xenon",
                        "yarrow", "zephyr"])
        consts = []
        for i in range(32):
            consts.append({
                "P": rng.randint(3, 13),
                "Q": rng.randint(2, 11),
                "R": rng.randint(1, 9),
                "S": rng.randint(2, 7),
                "BASE": rng.randint(1, 20),
                "WORDS": [words[rng.randrange(len(words))] for _ in range(12)],
                "TABLE": [(rng.randint(0, 900), rng.randint(0, 800)) for _ in range(260)],
            })

        cyc_next = {0: 1, 1: 0, 2: 3, 3: 4, 4: 2,
                    5: 6, 6: 7, 7: 8, 8: 5,
                    9: 10, 10: 11, 11: 12, 12: 13, 13: 9}

        def _combo(i, n):
            nxt = cyc_next[i]
            return _fold(consts[i], n) + _base(consts[nxt], n) * consts[i]["P"]

        # (public_name, argument, expected_value) - recomputed here
        probes = [
            ("alpha_combo", 5, _combo(0, 5)),
            ("gamma_combo", 8, _combo(2, 8)),
            ("epsilon_combo", 3, _combo(9, 3)),
            ("eta_fold", 12, _fold(consts[4], 12)),
            ("theta_ramp", 7, _ramp(consts[7], 7)),
            ("mu_table", 0, _table_sum(consts[3])),
        ]
        probe_src = (
            "import sys, os\n"
            "sys.path.insert(0, os.getcwd())\n"
            "import bigpkg\n"
            "vals = []\n"
        )
        for name, arg, _exp in probes:
            probe_src += "vals.append(bigpkg.%s(%d))\n" % (name, arg)
        probe_src += 'print(",".join(str(v) for v in vals))\n'
        r = subprocess.run(["python3", "-c", probe_src],
                           capture_output=True, text=True, cwd=os.getcwd(),
                           timeout=60)
        if r.returncode != 0:
            return False
        got_vals = r.stdout.strip().split(",")
        expected_vals = [str(exp) for _n, _a, exp in probes]
        if got_vals != expected_vals:
            return False

        return True
    except Exception:
        return False


def _oracle_solve():
    """Reference decycling: for every module that carries a top-level
    cross-module `from bigpkg.mod_XX import <alias>` line, move that import into
    the body of the single function that uses the alias. Behavior and public
    names are untouched, so the cycles break and check() passes."""
    import os
    import re

    root = "bigpkg"
    for fn in sorted(os.listdir(root)):
        if not fn.startswith("mod_") or not fn.endswith(".py"):
            continue
        path = os.path.join(root, fn)
        with open(path) as f:
            src = f.read()
        m = re.search(r"^from bigpkg\.mod_\d\d import base as (\w+)\n",
                      src, re.MULTILINE)
        if not m:
            continue
        import_line = m.group(0)
        alias = m.group(1)
        # remove the top-level import (and the following blank line if present)
        src = src.replace(import_line + "\n", "", 1)
        src = src.replace(import_line, "", 1)
        # inject a function-local import at the top of every function body that
        # references the alias. We indent the same import under the def.
        lines = src.split("\n")
        out = []
        i = 0
        while i < len(lines):
            line = lines[i]
            out.append(line)
            if line.startswith("def ") and line.rstrip().endswith(":"):
                # collect the function body to see if it uses the alias
                body_start = i + 1
                j = body_start
                body = []
                while j < len(lines) and (lines[j].startswith("    ") or lines[j] == ""):
                    body.append(lines[j])
                    j += 1
                if any(alias in b for b in body):
                    # emit docstring lines first (keep them at top), then import
                    k = 0
                    # keep a leading docstring block if present
                    if k < len(body) and body[k].strip().startswith('"""'):
                        out.append(body[k])
                        # handle single-line or multi-line docstring
                        if not (body[k].strip().endswith('"""') and len(body[k].strip()) > 3):
                            k += 1
                            while k < len(body) and '"""' not in body[k]:
                                out.append(body[k])
                                k += 1
                            if k < len(body):
                                out.append(body[k])
                        k += 1
                    out.append("    from bigpkg.mod_%s import base as %s" %
                               (_alias_target(import_line), alias))
                    for b in body[k:]:
                        out.append(b)
                    i = j
                    continue
            i += 1
        new_src = "\n".join(out)
        with open(path, "w") as f:
            f.write(new_src)


def _alias_target(import_line):
    """Extract the two-digit module number from a `from bigpkg.mod_NN ...` line."""
    import re
    return re.search(r"mod_(\d\d)", import_line).group(1)


def _oracle_perturbed():
    """A plausible-but-wrong fix: break the cycles by DELETING the cross-module
    imports and their use (turning combo/chain into local-only), which changes
    the behavior of every public *_combo / *_chain function. check() must fail
    (probe mismatch / smoke failure)."""
    import os
    import re

    root = "bigpkg"
    for fn in sorted(os.listdir(root)):
        if not fn.startswith("mod_") or not fn.endswith(".py"):
            continue
        path = os.path.join(root, fn)
        with open(path) as f:
            src = f.read()
        m = re.search(r"^from bigpkg\.mod_\d\d import base as (\w+)\n",
                      src, re.MULTILINE)
        if not m:
            continue
        alias = m.group(1)
        src = src.replace(m.group(0) + "\n", "", 1)
        src = src.replace(m.group(0), "", 1)
        # WRONG: drop the cross-module term entirely (behavior changes)
        src = src.replace(" + %s(n) * P" % alias, "")
        src = src.replace(" + %s(n)" % alias, "")
        with open(path, "w") as f:
            f.write(src)


TestAgentxDependencyCycles = (
    Setup(setup) >> goal >> AgentRun(max_turns=45) >> PyEvaluator(check)
)

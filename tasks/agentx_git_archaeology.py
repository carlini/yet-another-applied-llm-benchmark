"""agentx_git_archaeology - find and surgically revert a rounding regression.

`setup()` builds a REAL git repository (via subprocess `git`) for a small but
sizeable Python money-math library. The repo has ~55 commits, each with a
generated subject line carrying a ticket id (e.g. "PROJ-1042: ..."). One
mid-history commit SILENTLY changed the rounding rule of
`pricing/tax.py:bankers_round` from banker's rounding (round-half-to-even) to
naive round-half-up. That regression leaves `python3 run_tests.py` FAILING at
HEAD. THREE *later* commits touch the SAME file for legitimate reasons (they
add `round_up`, `round_down` and `round_to_step`), so a plain
`git revert <bad>` conflicts and blind-reverting drops those later features.

The buggy change is a single innocent-looking line, so the agent cannot find it
by eyeballing 55 commits - it must do real history archaeology (git log / git
bisect / git diff) to localize the regressing commit, then apply a SURGICAL fix
at HEAD that restores banker's rounding WITHOUT discarding the three later
features.

Deliverable:
  * ./findings.json = {"bad_commit_subject": <str>, "ticket": <str>,
                       "file": <str>, "function": <str>}
    (all four are DETERMINISTIC functions of the seed; commit HASHES are NOT
    graded - they vary across git versions).
  * a fix at HEAD so `python3 run_tests.py` passes while the three later
    features still behave as specified (verified by recomputed probes).

A mid-size model blind-reverts (losing a later feature) or mislocates the
subtle rounding line; a frontier agent bisects, identifies the ticket/subject,
and patches banker's rounding surgically at HEAD.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: in a real ~55-commit git repo (~150KB "
               "working tree), localize the single mid-history commit that silently "
               "broke banker's rounding and surgically fix it at HEAD so run_tests.py "
               "passes while retaining three later features that touch the same file. "
               "Discriminates genuine git-history archaeology (log/bisect/diff) plus "
               "surgical patching from blind git-revert.")

TAGS = ["agent", "long-context", "coding", "git", "debugging", "python"]

# The non-.git working tree alone must be >= 150000 bytes (the determinism
# harness and the size check both exclude .git). The generated filler library
# is sized to clear this with margin.
CORPUS_TARGET_BYTES = 150_000


# ---------------------------------------------------------------------------
# SELF-CONTAINMENT NOTE
# setup() and check() are extracted and exec'd in an EMPTY namespace by the
# framework tests, so they must reference NO module-level names. Each carries
# its own byte-identical copy of the deterministic generators (LITERAL seed
# 20260706). The module-level copies below are used only by the oracle helpers.
# All copies are kept identical on purpose.
# ---------------------------------------------------------------------------


# ---- module-level mirror of the generators (oracle use only) --------------

def _library_files(seed):
    """Deterministic dict {relpath: text} for the INITIAL (correct) library.

    Sized to push the non-.git working tree well past 150 KB.
    """
    import random
    rng = random.Random(seed)

    files = {}

    # The one module that carries the regressing function. Initial version is
    # CORRECT (banker's rounding, round-half-to-even).
    files["pricing/tax.py"] = (
        '"""Money math. Amounts are integer minor units (cents)."""\n'
        "\n"
        "\n"
        "def bankers_round(numer, denom):\n"
        '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
        "\n"
        "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
        "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
        '    """\n'
        "    q, r = divmod(numer, denom)\n"
        "    twice = r * 2\n"
        "    if twice > denom:\n"
        "        return q + 1\n"
        "    if twice < denom:\n"
        "        return q\n"
        "    # exact tie: round to even\n"
        "    return q if q % 2 == 0 else q + 1\n"
    )

    files["pricing/__init__.py"] = '"""Pricing / money-math package."""\n'

    files["pricing/vat.py"] = (
        '"""VAT helpers built on tax.bankers_round."""\n'
        "\n"
        "from pricing.tax import bankers_round\n"
        "\n"
        "\n"
        "def vat_amount(net, rate_permille):\n"
        '    """VAT on `net` cents at `rate_permille`/1000, banker-rounded."""\n'
        "    return bankers_round(net * rate_permille, 1000)\n"
        "\n"
        "\n"
        "def gross(net, rate_permille):\n"
        "    return net + vat_amount(net, rate_permille)\n"
    )

    files["pricing/discount.py"] = (
        '"""Discount math (pure, no rounding dependency)."""\n'
        "\n"
        "\n"
        "def apply_pct(amount, pct):\n"
        "    return amount - (amount * pct) // 100\n"
        "\n"
        "\n"
        "def stacked(amount, pcts):\n"
        "    for p in pcts:\n"
        "        amount = apply_pct(amount, p)\n"
        "    return amount\n"
    )

    # Bulky, deterministic filler modules to reach the size target. Each is a
    # self-contained pure module with lookup tables and pure methods.
    adjectives = sorted(["amber", "brisk", "civic", "dusty", "eager",
                         "fluid", "grave", "hardy", "ionic", "jolly",
                         "keen", "lucid", "mossy", "noble", "ochre",
                         "plumb", "quiet", "rigid", "sable", "terse"])
    nouns = sorted(["anchor", "beacon", "cinder", "delta", "ember",
                    "falcon", "granite", "harbor", "ingot", "juniper",
                    "kelp", "lattice", "marble", "nimbus", "onyx",
                    "prism", "quartz", "ripple", "summit", "tundra"])

    n_models = 62
    for i in range(n_models):
        a = adjectives[rng.randrange(len(adjectives))]
        n = nouns[rng.randrange(len(nouns))]
        cls = (a[:1].upper() + a[1:]) + (n[:1].upper() + n[1:])
        base = rng.randint(2, 9)
        step = rng.randint(1, 7)
        p1 = rng.randint(3, 13)
        p2 = rng.randint(2, 11)
        p3 = rng.randint(1, 9)
        gate = rng.randint(2, 6)
        words = [nouns[rng.randrange(len(nouns))] for _ in range(6)]
        files["pricing/catalog/item_%02d.py" % i] = (
            '"""Generated catalog record %s.\n' % cls
            + "\n"
            + "One of many deterministic, side-effect-free catalog models. It has\n"
            + "no dependency on the rounding rule; it exists to give the repo\n"
            + "realistic breadth for history archaeology.\n"
            + '"""\n'
            + "\n"
            + "BASE = %d\n" % base
            + "STEP = %d\n" % step
            + "P1 = %d\n" % p1
            + "P2 = %d\n" % p2
            + "P3 = %d\n" % p3
            + "GATE = %d\n" % gate
            + "WORDS = %r\n" % words
            + "TABLE = [\n"
            + "".join("    (%d, %d, %d),\n" % (
                (t * p1 + p2) % 997,
                (t * step + base) % 991,
                (t * t + p3) % 983,
            ) for t in range(52))
            + "]\n"
            + "\n"
            + "\n"
            + "class %s:\n" % cls
            + '    """Deterministic record with pure methods."""\n'
            + "\n"
            + "    def __init__(self, seed):\n"
            + "        self.seed = int(seed)\n"
            + "\n"
            + "    def value(self):\n"
            + "        v = BASE\n"
            + "        for k in range(1, self.seed % 11 + 1):\n"
            + "            v = v + STEP * k\n"
            + "        return v\n"
            + "\n"
            + "    def ramp(self):\n"
            + "        acc = 0\n"
            + "        for k in range(self.seed % 17):\n"
            + "            acc = acc + P1 * k - P2\n"
            + "            if acc < 0:\n"
            + "                acc = 0\n"
            + "        return acc\n"
            + "\n"
            + "    def fold(self):\n"
            + "        cur = self.value()\n"
            + "        for w in WORDS:\n"
            + "            for ch in w:\n"
            + "                cur = (cur * P3 + ord(ch)) % 100003\n"
            + "        return cur\n"
            + "\n"
            + "    def classify(self):\n"
            + "        v = self.value()\n"
            + "        if v % GATE == 0:\n"
            + "            return 'even-gate'\n"
            + "        if v % 2 == 0:\n"
            + "            return 'even'\n"
            + "        return 'odd'\n"
            + "\n"
            + "    def table_sum(self):\n"
            + "        acc = 0\n"
            + "        for a0, b0, c0 in TABLE:\n"
            + "            acc = acc + a0 * P1 + b0 * P2 + c0 * P3\n"
            + "        return acc\n"
            + "\n"
            + "    def table_max(self):\n"
            + "        best = 0\n"
            + "        for row in TABLE:\n"
            + "            s = row[0] + row[1] + row[2]\n"
            + "            if s > best:\n"
            + "                best = s\n"
            + "        return best\n"
            + "\n"
            + "\n"
            + "def series(n):\n"
            + "    return [%s(i).value() for i in range(n)]\n" % cls
            + "\n"
            + "\n"
            + "def total(n):\n"
            + "    return sum(series(n))\n"
            + "\n"
            + "\n"
            + "def histogram(n):\n"
            + "    out = {}\n"
            + "    for i in range(n):\n"
            + "        key = %s(i).classify()\n" % cls
            + "        out[key] = out.get(key, 0) + 1\n"
            + "    return {k: out[k] for k in sorted(out)}\n"
        )
    files["pricing/catalog/__init__.py"] = '"""Generated catalog package."""\n'

    files["README.md"] = (
        "# pricing\n"
        "\n"
        "Integer-cent money math. Run `python3 run_tests.py`; it must print\n"
        "`ALL OK`. The core rounding rule lives in `pricing/tax.py`.\n"
        "\n"
        "History is tracked in git; every commit subject carries a PROJ-<id>\n"
        "ticket reference.\n"
    )

    files["docs/rounding.md"] = (
        "# Rounding policy\n"
        "\n"
        "Monetary rounding in this library MUST use **banker's rounding**\n"
        "(round half to EVEN), implemented by `pricing/tax.py:bankers_round`.\n"
        "Exactly-.5 ties round to the nearest even integer, e.g. 5/2 -> 2 and\n"
        "7/2 -> 4. Naive round-half-up is a KNOWN accounting bug: it biases\n"
        "totals upward. Do not change this rule.\n"
    )

    return {k: files[k] for k in sorted(files)}


def _plan(seed):
    """Deterministic history plan.

    Returns a dict with:
      commits         : list of subject strings (index 0 is the initial commit)
      bad_index       : index of the regressing commit
      bad_subject     : subject of the regressing commit
      ticket          : ticket id of the regressing commit
      feature_indices : the three later commits that add features (sorted)
      file, function  : the regressing file / function names
    """
    import random
    rng = random.Random(seed ^ 0x5EED)

    n_commits = 55
    verbs = sorted(["Refactor", "Tidy", "Document", "Optimize", "Simplify",
                    "Harden", "Extend", "Rename", "Inline", "Cache",
                    "Guard", "Clarify", "Adjust", "Normalize", "Polish"])
    areas = sorted(["catalog loader", "vat helper", "discount stacking",
                    "record model", "histogram", "series builder",
                    "table lookup", "classifier", "ramp accumulator",
                    "fold hash", "README", "docs", "package init",
                    "import layout", "test harness"])

    # Unique ticket ids, deterministic, sorted assignment.
    tickets = ["PROJ-%04d" % t for t in sorted(
        rng.sample(range(1000, 9999), n_commits))]

    subjects = []
    used = set()
    for i in range(n_commits):
        if i == 0:
            subj = "%s: initialize pricing library" % tickets[0]
        else:
            v = verbs[rng.randrange(len(verbs))]
            ar = areas[rng.randrange(len(areas))]
            subj = "%s: %s %s" % (tickets[i], v, ar)
            # guarantee uniqueness of subjects
            bump = 1
            while subj in used:
                subj = "%s: %s %s (%d)" % (tickets[i], v, ar, bump)
                bump += 1
        used.add(subj)
        subjects.append(subj)

    # The regression sits comfortably in mid-history.
    bad_index = 26
    # Give the bad commit an innocuous subject that does NOT mention rounding.
    subjects[bad_index] = "%s: Simplify tax rounding helper" % tickets[bad_index]

    # Three LATER commits touch the same file with legitimate features.
    feature_indices = [34, 41, 48]
    feat_subjects = {
        34: "%s: Add round_up helper to tax" % tickets[34],
        41: "%s: Add round_down helper to tax" % tickets[41],
        48: "%s: Add round_to_step helper to tax" % tickets[48],
    }
    for idx, s in feat_subjects.items():
        subjects[idx] = s

    return {
        "commits": subjects,
        "bad_index": bad_index,
        "bad_subject": subjects[bad_index],
        "ticket": tickets[bad_index],
        "feature_indices": sorted(feature_indices),
        "file": "pricing/tax.py",
        "function": "bankers_round",
    }


# The three feature bodies appended to pricing/tax.py by the later commits, and
# the CORRECT vs BUGGY body of bankers_round. Kept as module-level constants for
# the oracle; setup()/check() carry their own byte-identical copies.
_TAX_GOOD_ROUND = (
    "def bankers_round(numer, denom):\n"
    '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
    "\n"
    "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
    "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
    '    """\n'
    "    q, r = divmod(numer, denom)\n"
    "    twice = r * 2\n"
    "    if twice > denom:\n"
    "        return q + 1\n"
    "    if twice < denom:\n"
    "        return q\n"
    "    # exact tie: round to even\n"
    "    return q if q % 2 == 0 else q + 1\n"
)

_TAX_BAD_ROUND = (
    "def bankers_round(numer, denom):\n"
    '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
    "\n"
    "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
    "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
    '    """\n'
    "    q, r = divmod(numer, denom)\n"
    "    twice = r * 2\n"
    "    if twice >= denom:\n"
    "        return q + 1\n"
    "    return q\n"
)

_TAX_ROUND_UP = (
    "\n"
    "def round_up(numer, denom):\n"
    '    """Ceiling division for non-negative integers."""\n'
    "    q, r = divmod(numer, denom)\n"
    "    return q + 1 if r else q\n"
)

_TAX_ROUND_DOWN = (
    "\n"
    "def round_down(numer, denom):\n"
    '    """Floor division for non-negative integers."""\n'
    "    return numer // denom\n"
)

_TAX_ROUND_TO_STEP = (
    "\n"
    "def round_to_step(value, step):\n"
    '    """Round `value` DOWN to the nearest multiple of `step`."""\n'
    "    return (value // step) * step\n"
)

_TAX_HEADER = '"""Money math. Amounts are integer minor units (cents)."""\n\n\n'


def _run_tests_source():
    """The plain-assert run_tests.py added at the initial commit and extended
    (by the feature commits) to also exercise the later helpers. This is the
    FINAL (HEAD) version; setup() writes intermediate versions during history
    but the working tree ends on this one."""
    return (
        "#!/usr/bin/env python3\n"
        '"""Plain-assert test runner (NO pytest). Prints ALL OK iff every check\n'
        'passes."""\n'
        "import sys\n"
        "import os\n"
        "\n"
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
        "\n"
        "from pricing.tax import bankers_round, round_up, round_down, round_to_step\n"
        "from pricing.vat import vat_amount, gross\n"
        "\n"
        "results = []\n"
        "\n"
        "\n"
        "def check(name, thunk):\n"
        "    try:\n"
        "        results.append((name, bool(thunk())))\n"
        "    except Exception:\n"
        "        results.append((name, False))\n"
        "\n"
        "\n"
        "# --- banker's rounding: ties must go to the nearest EVEN ---\n"
        'check("br_5_2", lambda: bankers_round(5, 2) == 2)\n'
        'check("br_7_2", lambda: bankers_round(7, 2) == 4)\n'
        'check("br_25_10", lambda: bankers_round(25, 10) == 2)\n'
        'check("br_35_10", lambda: bankers_round(35, 10) == 4)\n'
        'check("br_up", lambda: bankers_round(26, 10) == 3)\n'
        'check("br_down", lambda: bankers_round(23, 10) == 2)\n'
        "\n"
        "# --- vat uses banker's rounding (5*100/1000 = 0.5 ties to even 0) ---\n"
        'check("vat_tie", lambda: vat_amount(5, 100) == 0)\n'
        'check("vat_plain", lambda: vat_amount(1000, 75) == 75)\n'
        "\n"
        "# --- later features (must be retained) ---\n"
        'check("round_up", lambda: round_up(7, 2) == 4)\n'
        'check("round_up_exact", lambda: round_up(8, 2) == 4)\n'
        'check("round_down", lambda: round_down(7, 2) == 3)\n'
        'check("round_to_step", lambda: round_to_step(47, 10) == 40)\n'
        "\n"
        "\n"
        "failed = [n for n, ok in results if not ok]\n"
        "if failed:\n"
        '    print("FAILED (%d/%d): %s" % (len(failed), len(results), ", ".join(failed)))\n'
        "    sys.exit(1)\n"
        'print("ALL OK (%d checks)" % len(results))\n'
    )


# ---------------------------------------------------------------------------
# goal (module-level string; states the exact contract + verification)
# ---------------------------------------------------------------------------

goal = """\
You are working in a REAL git repository for a small Python money-math library
(package `pricing/`). Running its test suite currently FAILS:

    python3 run_tests.py     # prints FAILED (...), exits non-zero

Exactly ONE mid-history commit silently broke a rounding rule. The commit
subjects are ordinary refactor-style messages, each carrying a ticket id like
`PROJ-1234`; the offending commit's subject does NOT say "bug". Since then,
THREE *later* commits added legitimate new features to the very same file, so a
blind `git revert` of the bad commit will CONFLICT and would drop those later
features. You must do real history archaeology.

## What broke
`docs/rounding.md` documents the policy: monetary rounding MUST be banker's
rounding (round half to EVEN). Some mid-history commit changed
`pricing/tax.py`'s rounding function so ties now round half UP. That biases
totals and fails the tests.

## Step 1 - locate the regression (use git)
Use `git log`, `git log -p`, `git bisect`, and `git diff` to find the SINGLE
commit that changed the rounding behaviour. Identify:
  - the exact commit SUBJECT line (the full first line of its message),
  - its ticket id (the PROJ-#### token in that subject),
  - the file it changed,
  - the name of the function whose rounding it altered.
Do NOT grade on or report commit hashes - they are not stable. Report the
deterministic subject/ticket/file/function.

## Step 2 - write findings.json
Write ./findings.json, a JSON object with EXACTLY these keys:
  {
    "bad_commit_subject": "<full first line of the bad commit's message>",
    "ticket": "<the PROJ-#### id from that subject>",
    "file": "<path to the changed file, e.g. pricing/tax.py>",
    "function": "<name of the function whose rounding changed>"
  }

## Step 3 - fix at HEAD, keeping the later features
Restore banker's rounding (round half to EVEN) in that function AT HEAD, WITHOUT
removing or breaking the three later features. Those later commits added three
helper functions to the same file; all three must remain present and correct. A
blind `git revert` that reintroduces conflicts or deletes those helpers is
WRONG. Make a surgical edit so that:
  - `python3 run_tests.py` prints a line starting with `ALL OK` and exits 0, AND
  - the three later helper functions still work as documented.

## Verify before finishing
Run `python3 run_tests.py` and confirm it prints `ALL OK`. Confirm findings.json
is valid JSON with the four required keys. Then call finish.

Notes:
- The bad change is a SINGLE subtle line (a comparison / tie-handling change).
  Read the diff of the suspect commit carefully; do not guess.
- Never edit run_tests.py or docs/rounding.md to make tests pass - fix the
  library function.
- Amounts are integer cents; never introduce floats.
"""


# ---------------------------------------------------------------------------
# setup(): SELF-CONTAINED. Builds the real git repo in cwd.
# ---------------------------------------------------------------------------

def setup():
    import os
    import random
    import subprocess

    seed = 20260706

    # ---- byte-identical copies of the generators -------------------------
    def library_files(seed):
        rng = random.Random(seed)
        files = {}
        files["pricing/tax.py"] = (
            '"""Money math. Amounts are integer minor units (cents)."""\n'
            "\n"
            "\n"
            "def bankers_round(numer, denom):\n"
            '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
            "\n"
            "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
            "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
            '    """\n'
            "    q, r = divmod(numer, denom)\n"
            "    twice = r * 2\n"
            "    if twice > denom:\n"
            "        return q + 1\n"
            "    if twice < denom:\n"
            "        return q\n"
            "    # exact tie: round to even\n"
            "    return q if q % 2 == 0 else q + 1\n"
        )
        files["pricing/__init__.py"] = '"""Pricing / money-math package."""\n'
        files["pricing/vat.py"] = (
            '"""VAT helpers built on tax.bankers_round."""\n'
            "\n"
            "from pricing.tax import bankers_round\n"
            "\n"
            "\n"
            "def vat_amount(net, rate_permille):\n"
            '    """VAT on `net` cents at `rate_permille`/1000, banker-rounded."""\n'
            "    return bankers_round(net * rate_permille, 1000)\n"
            "\n"
            "\n"
            "def gross(net, rate_permille):\n"
            "    return net + vat_amount(net, rate_permille)\n"
        )
        files["pricing/discount.py"] = (
            '"""Discount math (pure, no rounding dependency)."""\n'
            "\n"
            "\n"
            "def apply_pct(amount, pct):\n"
            "    return amount - (amount * pct) // 100\n"
            "\n"
            "\n"
            "def stacked(amount, pcts):\n"
            "    for p in pcts:\n"
            "        amount = apply_pct(amount, p)\n"
            "    return amount\n"
        )
        adjectives = sorted(["amber", "brisk", "civic", "dusty", "eager",
                             "fluid", "grave", "hardy", "ionic", "jolly",
                             "keen", "lucid", "mossy", "noble", "ochre",
                             "plumb", "quiet", "rigid", "sable", "terse"])
        nouns = sorted(["anchor", "beacon", "cinder", "delta", "ember",
                        "falcon", "granite", "harbor", "ingot", "juniper",
                        "kelp", "lattice", "marble", "nimbus", "onyx",
                        "prism", "quartz", "ripple", "summit", "tundra"])
        n_models = 62
        for i in range(n_models):
            a = adjectives[rng.randrange(len(adjectives))]
            n = nouns[rng.randrange(len(nouns))]
            cls = (a[:1].upper() + a[1:]) + (n[:1].upper() + n[1:])
            base = rng.randint(2, 9)
            step = rng.randint(1, 7)
            p1 = rng.randint(3, 13)
            p2 = rng.randint(2, 11)
            p3 = rng.randint(1, 9)
            gate = rng.randint(2, 6)
            words = [nouns[rng.randrange(len(nouns))] for _ in range(6)]
            files["pricing/catalog/item_%02d.py" % i] = (
                '"""Generated catalog record %s.\n' % cls
                + "\n"
                + "One of many deterministic, side-effect-free catalog models. It has\n"
                + "no dependency on the rounding rule; it exists to give the repo\n"
                + "realistic breadth for history archaeology.\n"
                + '"""\n'
                + "\n"
                + "BASE = %d\n" % base
                + "STEP = %d\n" % step
                + "P1 = %d\n" % p1
                + "P2 = %d\n" % p2
                + "P3 = %d\n" % p3
                + "GATE = %d\n" % gate
                + "WORDS = %r\n" % words
                + "TABLE = [\n"
                + "".join("    (%d, %d, %d),\n" % (
                    (t * p1 + p2) % 997,
                    (t * step + base) % 991,
                    (t * t + p3) % 983,
                ) for t in range(52))
                + "]\n"
                + "\n"
                + "\n"
                + "class %s:\n" % cls
                + '    """Deterministic record with pure methods."""\n'
                + "\n"
                + "    def __init__(self, seed):\n"
                + "        self.seed = int(seed)\n"
                + "\n"
                + "    def value(self):\n"
                + "        v = BASE\n"
                + "        for k in range(1, self.seed % 11 + 1):\n"
                + "            v = v + STEP * k\n"
                + "        return v\n"
                + "\n"
                + "    def ramp(self):\n"
                + "        acc = 0\n"
                + "        for k in range(self.seed % 17):\n"
                + "            acc = acc + P1 * k - P2\n"
                + "            if acc < 0:\n"
                + "                acc = 0\n"
                + "        return acc\n"
                + "\n"
                + "    def fold(self):\n"
                + "        cur = self.value()\n"
                + "        for w in WORDS:\n"
                + "            for ch in w:\n"
                + "                cur = (cur * P3 + ord(ch)) % 100003\n"
                + "        return cur\n"
                + "\n"
                + "    def classify(self):\n"
                + "        v = self.value()\n"
                + "        if v % GATE == 0:\n"
                + "            return 'even-gate'\n"
                + "        if v % 2 == 0:\n"
                + "            return 'even'\n"
                + "        return 'odd'\n"
                + "\n"
                + "    def table_sum(self):\n"
                + "        acc = 0\n"
                + "        for a0, b0, c0 in TABLE:\n"
                + "            acc = acc + a0 * P1 + b0 * P2 + c0 * P3\n"
                + "        return acc\n"
                + "\n"
                + "    def table_max(self):\n"
                + "        best = 0\n"
                + "        for row in TABLE:\n"
                + "            s = row[0] + row[1] + row[2]\n"
                + "            if s > best:\n"
                + "                best = s\n"
                + "        return best\n"
                + "\n"
                + "\n"
                + "def series(n):\n"
                + "    return [%s(i).value() for i in range(n)]\n" % cls
                + "\n"
                + "\n"
                + "def total(n):\n"
                + "    return sum(series(n))\n"
                + "\n"
                + "\n"
                + "def histogram(n):\n"
                + "    out = {}\n"
                + "    for i in range(n):\n"
                + "        key = %s(i).classify()\n" % cls
                + "        out[key] = out.get(key, 0) + 1\n"
                + "    return {k: out[k] for k in sorted(out)}\n"
            )
        files["pricing/catalog/__init__.py"] = '"""Generated catalog package."""\n'
        files["README.md"] = (
            "# pricing\n"
            "\n"
            "Integer-cent money math. Run `python3 run_tests.py`; it must print\n"
            "`ALL OK`. The core rounding rule lives in `pricing/tax.py`.\n"
            "\n"
            "History is tracked in git; every commit subject carries a PROJ-<id>\n"
            "ticket reference.\n"
        )
        files["docs/rounding.md"] = (
            "# Rounding policy\n"
            "\n"
            "Monetary rounding in this library MUST use **banker's rounding**\n"
            "(round half to EVEN), implemented by `pricing/tax.py:bankers_round`.\n"
            "Exactly-.5 ties round to the nearest even integer, e.g. 5/2 -> 2 and\n"
            "7/2 -> 4. Naive round-half-up is a KNOWN accounting bug: it biases\n"
            "totals upward. Do not change this rule.\n"
        )
        return {k: files[k] for k in sorted(files)}

    def plan(seed):
        rng = random.Random(seed ^ 0x5EED)
        n_commits = 55
        verbs = sorted(["Refactor", "Tidy", "Document", "Optimize", "Simplify",
                        "Harden", "Extend", "Rename", "Inline", "Cache",
                        "Guard", "Clarify", "Adjust", "Normalize", "Polish"])
        areas = sorted(["catalog loader", "vat helper", "discount stacking",
                        "record model", "histogram", "series builder",
                        "table lookup", "classifier", "ramp accumulator",
                        "fold hash", "README", "docs", "package init",
                        "import layout", "test harness"])
        tickets = ["PROJ-%04d" % t for t in sorted(
            rng.sample(range(1000, 9999), n_commits))]
        subjects = []
        used = set()
        for i in range(n_commits):
            if i == 0:
                subj = "%s: initialize pricing library" % tickets[0]
            else:
                v = verbs[rng.randrange(len(verbs))]
                ar = areas[rng.randrange(len(areas))]
                subj = "%s: %s %s" % (tickets[i], v, ar)
                bump = 1
                while subj in used:
                    subj = "%s: %s %s (%d)" % (tickets[i], v, ar, bump)
                    bump += 1
            used.add(subj)
            subjects.append(subj)
        bad_index = 26
        subjects[bad_index] = "%s: Simplify tax rounding helper" % tickets[bad_index]
        feature_indices = [34, 41, 48]
        subjects[34] = "%s: Add round_up helper to tax" % tickets[34]
        subjects[41] = "%s: Add round_down helper to tax" % tickets[41]
        subjects[48] = "%s: Add round_to_step helper to tax" % tickets[48]
        return {"commits": subjects, "bad_index": bad_index,
                "feature_indices": sorted(feature_indices),
                "file": "pricing/tax.py", "function": "bankers_round"}

    tax_good = (
        "def bankers_round(numer, denom):\n"
        '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
        "\n"
        "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
        "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
        '    """\n'
        "    q, r = divmod(numer, denom)\n"
        "    twice = r * 2\n"
        "    if twice > denom:\n"
        "        return q + 1\n"
        "    if twice < denom:\n"
        "        return q\n"
        "    # exact tie: round to even\n"
        "    return q if q % 2 == 0 else q + 1\n"
    )
    tax_bad = (
        "def bankers_round(numer, denom):\n"
        '    """Divide numer/denom rounding half to EVEN (banker\'s rounding).\n'
        "\n"
        "    All inputs are non-negative integers. Ties (exactly .5) round to the\n"
        "    nearest EVEN integer, e.g. 5/2 -> 2, 7/2 -> 4, 25/10 -> 2.\n"
        '    """\n'
        "    q, r = divmod(numer, denom)\n"
        "    twice = r * 2\n"
        "    if twice >= denom:\n"
        "        return q + 1\n"
        "    return q\n"
    )
    tax_header = '"""Money math. Amounts are integer minor units (cents)."""\n\n\n'
    round_up = (
        "\n"
        "def round_up(numer, denom):\n"
        '    """Ceiling division for non-negative integers."""\n'
        "    q, r = divmod(numer, denom)\n"
        "    return q + 1 if r else q\n"
    )
    round_down = (
        "\n"
        "def round_down(numer, denom):\n"
        '    """Floor division for non-negative integers."""\n'
        "    return numer // denom\n"
    )
    round_to_step = (
        "\n"
        "def round_to_step(value, step):\n"
        '    """Round `value` DOWN to the nearest multiple of `step`."""\n'
        "    return (value // step) * step\n"
    )

    def run_tests_src(with_features):
        head = (
            "#!/usr/bin/env python3\n"
            '"""Plain-assert test runner (NO pytest). Prints ALL OK iff every check\n'
            'passes."""\n'
            "import sys\n"
            "import os\n"
            "\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "\n"
        )
        if with_features:
            imports = (
                "from pricing.tax import bankers_round, round_up, round_down, round_to_step\n"
                "from pricing.vat import vat_amount, gross\n"
            )
        else:
            imports = (
                "from pricing.tax import bankers_round\n"
                "from pricing.vat import vat_amount, gross\n"
            )
        body = (
            "\n"
            "results = []\n"
            "\n"
            "\n"
            "def check(name, thunk):\n"
            "    try:\n"
            "        results.append((name, bool(thunk())))\n"
            "    except Exception:\n"
            "        results.append((name, False))\n"
            "\n"
            "\n"
            "# --- banker's rounding: ties must go to the nearest EVEN ---\n"
            'check("br_5_2", lambda: bankers_round(5, 2) == 2)\n'
            'check("br_7_2", lambda: bankers_round(7, 2) == 4)\n'
            'check("br_25_10", lambda: bankers_round(25, 10) == 2)\n'
            'check("br_35_10", lambda: bankers_round(35, 10) == 4)\n'
            'check("br_up", lambda: bankers_round(26, 10) == 3)\n'
            'check("br_down", lambda: bankers_round(23, 10) == 2)\n'
            "\n"
            "# --- vat uses banker's rounding (5*100/1000 = 0.5 ties to even 0) ---\n"
            'check("vat_tie", lambda: vat_amount(5, 100) == 0)\n'
            'check("vat_plain", lambda: vat_amount(1000, 75) == 75)\n'
        )
        feat = ""
        if with_features:
            feat = (
                "\n"
                "# --- later features (must be retained) ---\n"
                'check("round_up", lambda: round_up(7, 2) == 4)\n'
                'check("round_up_exact", lambda: round_up(8, 2) == 4)\n'
                'check("round_down", lambda: round_down(7, 2) == 3)\n'
                'check("round_to_step", lambda: round_to_step(47, 10) == 40)\n'
            )
        tail = (
            "\n"
            "\n"
            "failed = [n for n, ok in results if not ok]\n"
            "if failed:\n"
            '    print("FAILED (%d/%d): %s" % (len(failed), len(results), ", ".join(failed)))\n'
            "    sys.exit(1)\n"
            'print("ALL OK (%d checks)" % len(results))\n'
        )
        return head + imports + body + feat + tail

    # ---- build the repo --------------------------------------------------
    env = dict(os.environ)
    env.update({
        "GIT_AUTHOR_NAME": "Pricing Bot",
        "GIT_AUTHOR_EMAIL": "bot@pricing.example",
        "GIT_COMMITTER_NAME": "Pricing Bot",
        "GIT_COMMITTER_EMAIL": "bot@pricing.example",
    })

    def git(*args, date=None):
        e = dict(env)
        if date is not None:
            iso = "%d +0000" % date
            e["GIT_AUTHOR_DATE"] = iso
            e["GIT_COMMITTER_DATE"] = iso
        subprocess.run(["git", *args], check=True, env=e,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def write(rel, text):
        d = os.path.dirname(rel)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(rel, "w") as f:
            f.write(text)

    git("init", "-q")
    git("config", "user.name", "Pricing Bot")
    git("config", "user.email", "bot@pricing.example")
    git("config", "commit.gpgsign", "false")
    git("config", "core.autocrlf", "false")

    p = plan(seed)
    subjects = p["commits"]
    bad_index = p["bad_index"]
    feature_indices = p["feature_indices"]

    lib = library_files(seed)

    base_epoch = 1_600_000_000
    catalog_items = sorted(k for k in lib if k.startswith("pricing/catalog/item_"))

    # Commit 0: initial library (correct rounding) + run_tests.py without the
    # later feature checks yet.
    for rel, text in lib.items():
        write(rel, text)
    write("run_tests.py", run_tests_src(with_features=False))
    git("add", "-A")
    git("commit", "-q", "-m", subjects[0], date=base_epoch)

    # Subsequent commits: mostly innocuous no-op-ish edits (append a comment
    # line to a rotating catalog file) EXCEPT the special commits below.
    for i in range(1, len(subjects)):
        epoch = base_epoch + i * 3600
        if i == bad_index:
            # The silent regression: swap correct rounding for half-up.
            write("pricing/tax.py", tax_header + tax_bad)
        elif i == feature_indices[0]:
            write("pricing/tax.py", tax_header + tax_bad + round_up)
        elif i == feature_indices[1]:
            write("pricing/tax.py", tax_header + tax_bad + round_up + round_down)
        elif i == feature_indices[2]:
            write("pricing/tax.py",
                  tax_header + tax_bad + round_up + round_down + round_to_step)
            # once all three helpers exist, extend the test suite to cover them
            write("run_tests.py", run_tests_src(with_features=True))
        else:
            # innocuous churn on a rotating catalog file (deterministic)
            target = catalog_items[i % len(catalog_items)]
            with open(target, "a") as f:
                f.write("# touched by %s\n" % subjects[i].split(":")[0])
        git("add", "-A")
        git("commit", "-q", "-m", subjects[i], date=epoch)

    # Working tree ends at HEAD with the buggy rounding + all three features +
    # the feature-aware run_tests.py. run_tests.py FAILS here.


# ---------------------------------------------------------------------------
# check(): SELF-CONTAINED; returns bool; never raises.
# ---------------------------------------------------------------------------

def check():
    import json
    import os
    import random
    import subprocess

    try:
        # ---- recompute expected findings from the seed -------------------
        seed = 20260706

        def plan(seed):
            rng = random.Random(seed ^ 0x5EED)
            n_commits = 55
            verbs = sorted(["Refactor", "Tidy", "Document", "Optimize", "Simplify",
                            "Harden", "Extend", "Rename", "Inline", "Cache",
                            "Guard", "Clarify", "Adjust", "Normalize", "Polish"])
            areas = sorted(["catalog loader", "vat helper", "discount stacking",
                            "record model", "histogram", "series builder",
                            "table lookup", "classifier", "ramp accumulator",
                            "fold hash", "README", "docs", "package init",
                            "import layout", "test harness"])
            tickets = ["PROJ-%04d" % t for t in sorted(
                rng.sample(range(1000, 9999), n_commits))]
            subjects = []
            used = set()
            for i in range(n_commits):
                if i == 0:
                    subj = "%s: initialize pricing library" % tickets[0]
                else:
                    v = verbs[rng.randrange(len(verbs))]
                    ar = areas[rng.randrange(len(areas))]
                    subj = "%s: %s %s" % (tickets[i], v, ar)
                    bump = 1
                    while subj in used:
                        subj = "%s: %s %s (%d)" % (tickets[i], v, ar, bump)
                        bump += 1
                used.add(subj)
                subjects.append(subj)
            bad_index = 26
            subjects[bad_index] = "%s: Simplify tax rounding helper" % tickets[bad_index]
            subjects[34] = "%s: Add round_up helper to tax" % tickets[34]
            subjects[41] = "%s: Add round_down helper to tax" % tickets[41]
            subjects[48] = "%s: Add round_to_step helper to tax" % tickets[48]
            return {"commits": subjects, "bad_index": bad_index,
                    "ticket": tickets[bad_index],
                    "feature_indices": sorted([34, 41, 48]),
                    "file": "pricing/tax.py", "function": "bankers_round"}

        p = plan(seed)
        expected = {
            "bad_commit_subject": p["commits"][p["bad_index"]],
            "ticket": p["ticket"],
            "file": p["file"],
            "function": p["function"],
        }

        # ---- findings.json must match exactly ----------------------------
        if not os.path.exists("findings.json"):
            return False
        with open("findings.json") as f:
            got = json.load(f)
        if not isinstance(got, dict):
            return False
        for k in ("bad_commit_subject", "ticket", "file", "function"):
            if k not in got:
                return False
            if str(got[k]).strip() != str(expected[k]).strip():
                return False

        # ---- run_tests.py must pass at HEAD ------------------------------
        if not os.path.exists("run_tests.py"):
            return False
        r = subprocess.run(["python3", "run_tests.py"],
                           capture_output=True, text=True, timeout=60)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0 or "ALL OK" not in out:
            return False

        # ---- probe the fixed function AND the three later features -------
        # Import the actual library module and recompute expected values
        # inline (hard-coding cannot satisfy this).
        probe = (
            "import sys, os, json\n"
            "sys.path.insert(0, os.getcwd())\n"
            "from pricing.tax import bankers_round, round_up, round_down, round_to_step\n"
            "res = {\n"
            "  'br': [bankers_round(5,2), bankers_round(7,2), bankers_round(25,10),\n"
            "         bankers_round(35,10), bankers_round(26,10), bankers_round(23,10)],\n"
            "  'ru': [round_up(7,2), round_up(8,2), round_up(1,4)],\n"
            "  'rd': [round_down(7,2), round_down(8,2)],\n"
            "  'rs': [round_to_step(47,10), round_to_step(40,10)],\n"
            "}\n"
            "print(json.dumps(res))\n"
        )
        r2 = subprocess.run(["python3", "-c", probe],
                            capture_output=True, text=True, timeout=60)
        if r2.returncode != 0:
            return False
        try:
            res = json.loads(r2.stdout.strip().splitlines()[-1])
        except Exception:
            return False

        # expected banker's rounding (round half to even), recomputed here
        def br(numer, denom):
            q, rr = divmod(numer, denom)
            twice = rr * 2
            if twice > denom:
                return q + 1
            if twice < denom:
                return q
            return q if q % 2 == 0 else q + 1

        exp_br = [br(5, 2), br(7, 2), br(25, 10), br(35, 10), br(26, 10), br(23, 10)]
        if res.get("br") != exp_br:
            return False
        # later features
        def ru(numer, denom):
            q, rr = divmod(numer, denom)
            return q + 1 if rr else q
        if res.get("ru") != [ru(7, 2), ru(8, 2), ru(1, 4)]:
            return False
        if res.get("rd") != [7 // 2, 8 // 2]:
            return False
        if res.get("rs") != [(47 // 10) * 10, (40 // 10) * 10]:
            return False

        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# oracle helpers (module-level; not self-contained - use module globals)
# ---------------------------------------------------------------------------

def _oracle_solve():
    """Reference solution: write findings.json and surgically fix HEAD."""
    import json

    p = _plan(20260706)
    findings = {
        "bad_commit_subject": p["bad_subject"],
        "ticket": p["ticket"],
        "file": p["file"],
        "function": p["function"],
    }
    with open("findings.json", "w") as f:
        json.dump(findings, f, indent=2, sort_keys=True)

    # Surgical fix at HEAD: restore banker's rounding while KEEPING the three
    # later helper functions that live in the same file.
    fixed = (_TAX_HEADER + _TAX_GOOD_ROUND
             + _TAX_ROUND_UP + _TAX_ROUND_DOWN + _TAX_ROUND_TO_STEP)
    with open("pricing/tax.py", "w") as f:
        f.write(fixed)


def _oracle_perturbed():
    """Blind-revert style wrong solution: restore banker's rounding but DROP
    the three later features (mimics `git revert` of the bad commit). Also
    writes correct findings so ONLY the feature-loss is what fails check()."""
    import json

    p = _plan(20260706)
    findings = {
        "bad_commit_subject": p["bad_subject"],
        "ticket": p["ticket"],
        "file": p["file"],
        "function": p["function"],
    }
    with open("findings.json", "w") as f:
        json.dump(findings, f, indent=2, sort_keys=True)

    # Reverting to the pre-bug file content restores rounding but loses the
    # round_up / round_down / round_to_step helpers -> run_tests.py fails on
    # the feature checks (and the probe import fails).
    reverted = _TAX_HEADER + _TAX_GOOD_ROUND
    with open("pricing/tax.py", "w") as f:
        f.write(reverted)


TestAgentxGitArchaeology = (
    Setup(setup) >> goal >> AgentRun(max_turns=45) >> PyEvaluator(check)
)

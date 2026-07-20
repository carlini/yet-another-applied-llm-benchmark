"""agentx_monorepo_regression - cross-package serialization-contract bug.

`setup()` writes a ~45-file, >=150 KB Python monorepo (packages core/,
services/, libs/, tests/) plus a plain-assert `run_tests.py` (no pytest) that
runs ~25 checks and prints "ALL OK" only if every check passes. Exactly THREE
checks fail because of ONE root cause: the record-envelope serialization
contract changed (documented in docs/contracts.md) so payloads are now wrapped
as {"schema": <int>, "data": {"v": ...}}, but the shared unwrap helper in libs/
still reads the OLD flat shape ("val" at top level). Two distant consumers -
one in services/, one in core/ - go through that helper, so exactly three
cross-package assertions fail.

Localizing the bug requires multi-hop tracing: a failing check names a
service/core function -> that function calls libs.serialization.unwrap -> the
helper contradicts docs/contracts.md. A mid-size model skimming 45 files /
150 KB patches the wrong place or edits a test; a frontier agent traces the
chain and makes the single correct change in libs/. tests/ and run_tests.py are
protected (the checker verifies their sha256 against bytes regenerated from the
seed, runs run_tests.py, and re-derives three probe values inline so
hard-coding fails).
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: localize and fix ONE cross-package "
               "serialization-contract regression in a ~150KB, ~45-file Python "
               "monorepo so a plain-assert run_tests.py prints ALL OK, without "
               "touching the protected tests/ or run_tests.py. Discriminates "
               "multi-hop assert->service->lib->contract tracing over a large "
               "codebase from shallow skimming.")

TAGS = ["agent", "long-context", "coding", "debugging", "python"]

CORPUS_TARGET_BYTES = 150_000


# ---------------------------------------------------------------------------
# SELF-CONTAINMENT: setup() and check() are exec'd in an EMPTY namespace by the
# framework tests, so they reference NO module-level names. Each carries its own
# byte-identical copy of the corpus generator `build` (LITERAL seed 20260706).
# The module-level `_build` below mirrors those copies and is used only by the
# oracle helpers. All three copies are generated from one source, so they stay
# identical.
# ---------------------------------------------------------------------------


def _build(seed):

    import random

    rng = random.Random(seed)

    adjectives = sorted(["amber", "brisk", "civic", "dusty", "eager",
                         "fluid", "grave", "hardy", "ionic", "jolly",
                         "keen", "lucid", "mossy", "noble", "ochre",
                         "plumb", "quiet", "rigid", "sable", "terse"])
    nouns = sorted(["anchor", "beacon", "cinder", "delta", "ember",
                    "falcon", "granite", "harbor", "ingot", "juniper",
                    "kelp", "lattice", "marble", "nimbus", "onyx",
                    "prism", "quartz", "ripple", "summit", "tundra"])

    files = {}

    files["libs/serialization.py"] = (
        '"""Record envelope (de)serialization. See docs/contracts.md."""\n'
        "\n"
        "SCHEMA_VERSION = 2\n"
        "\n"
        "\n"
        "def pack(value):\n"
        '    """Wrap a value in a schema-2 envelope."""\n'
        '    return {"schema": SCHEMA_VERSION, "data": {"v": value}}\n'
        "\n"
        "\n"
        "def unwrap(env):\n"
        '    """Return the value carried by an envelope.\n'
        "\n"
        "    BUG: this still assumes the schema-1 flat shape (value under the\n"
        '    top-level "val" key). Per docs/contracts.md the schema-2 value\n'
        '    lives at env["data"]["v"].\n'
        '    """\n'
        '    return env["val"]\n'
        "\n"
        "\n"
        "def schema_of(env):\n"
        '    return env.get("schema", 1)\n'
    )

    files["libs/checksum.py"] = (
        '"""Tiny deterministic rolling checksum over a string."""\n'
        "\n"
        "\n"
        "def rolling(text):\n"
        "    acc = 0\n"
        "    for i, ch in enumerate(text):\n"
        "        acc = (acc * 131 + ord(ch) + i) % 1000000007\n"
        "    return acc\n"
        "\n"
        "\n"
        "def combine(a, b):\n"
        "    return (a * 1000003 + b) % 1000000007\n"
        "\n"
        "\n"
        "def digest(chunks):\n"
        "    acc = 0\n"
        "    for c in chunks:\n"
        "        acc = combine(acc, rolling(str(c)))\n"
        "    return acc\n"
    )

    files["libs/textkit.py"] = (
        '"""String helpers used across packages."""\n'
        "\n"
        "\n"
        "def slugify(text):\n"
        "    out = []\n"
        "    for ch in text.lower():\n"
        "        if ch.isalnum():\n"
        "            out.append(ch)\n"
        "        elif out and out[-1] != '-':\n"
        "            out.append('-')\n"
        "    return ''.join(out).strip('-')\n"
        "\n"
        "\n"
        "def titlecase(text):\n"
        "    return ' '.join(w[:1].upper() + w[1:] for w in text.split())\n"
        "\n"
        "\n"
        "def wrap_marker(text, marker='*'):\n"
        "    return marker + text + marker\n"
        "\n"
        "\n"
        "def abbreviate(text, n):\n"
        "    words = text.split()\n"
        "    return ''.join(w[:1].upper() for w in words[:n])\n"
    )

    files["libs/__init__.py"] = (
        '"""Shared low-level libraries: serialization, checksum, textkit."""\n'
    )

    n_models = 38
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
        modn = "libs/models/model_%02d.py" % i
        files[modn] = (
            '"""Generated record model %s.\n' % cls
            + "\n"
            + "This module is one of many domain record models. It carries a\n"
            + "handful of deterministic, side-effect-free methods so the package\n"
            + "resembles a real codebase. None of it depends on the record\n"
            + "envelope contract; it exists to add breadth for multi-hop tracing.\n"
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
            ) for t in range(48))
            + "]\n"
            + "\n"
            + "\n"
            + "class %s:\n" % cls
            + '    """Immutable-ish deterministic record with pure methods."""\n'
            + "\n"
            + "    def __init__(self, seed):\n"
            + "        self.seed = int(seed)\n"
            + "\n"
            + "    def value(self):\n"
            + '        """Triangular-ish accumulation seeded by BASE/STEP."""\n'
            + "        v = BASE\n"
            + "        for k in range(1, self.seed % 11 + 1):\n"
            + "            v = v + STEP * k\n"
            + "        return v\n"
            + "\n"
            + "    def ramp(self):\n"
            + '        """Clamped ramp driven by P1/P2."""\n'
            + "        acc = 0\n"
            + "        for k in range(self.seed % 17):\n"
            + "            acc = acc + P1 * k - P2\n"
            + "            if acc < 0:\n"
            + "                acc = 0\n"
            + "        return acc\n"
            + "\n"
            + "    def fold(self):\n"
            + '        """Hash fold over WORDS."""\n'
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
            + "    def tag(self):\n"
            + "        return '%s-' + str(self.value())\n" % (a + "-" + n)
            + "\n"
            + "    def signature(self):\n"
            + "        return '%s|' + self.classify() + '|' + str(self.fold())\n" % cls
            + "\n"
            + "    def table_sum(self):\n"
            + '        """Column-weighted sum over TABLE rows."""\n'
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
            + "    def table_pick(self, i):\n"
            + "        return TABLE[i % len(TABLE)]\n"
            + "\n"
            + "\n"
            + "def make(seed):\n"
            + "    return %s(seed)\n" % cls
            + "\n"
            + "\n"
            + "def series(n):\n"
            + '    """Deterministic list of the first n record values."""\n'
            + "    return [%s(i).value() for i in range(n)]\n" % cls
            + "\n"
            + "\n"
            + "def total(n):\n"
            + "    return sum(series(n))\n"
            + "\n"
            + "\n"
            + "def histogram(n):\n"
            + '    """Bucket the first n values by classify()."""\n'
            + "    out = {}\n"
            + "    for i in range(n):\n"
            + "        key = %s(i).classify()\n" % cls
            + "        out[key] = out.get(key, 0) + 1\n"
            + "    return {k: out[k] for k in sorted(out)}\n"
            + "\n"
            + "\n"
            + "def digest(n):\n"
            + '    """Rolling digest of the first n signatures."""\n'
            + "    acc = 0\n"
            + "    for i in range(n):\n"
            + "        s = %s(i).signature()\n" % cls
            + "        for ch in s:\n"
            + "            acc = (acc * 131 + ord(ch)) % 1000000007\n"
            + "    return acc\n"
        )
    files["libs/models/__init__.py"] = '"""Generated models package."""\n'

    files["core/__init__.py"] = '"""Core domain package."""\n'

    files["core/store.py"] = (
        '"""In-memory record store."""\n'
        "\n"
        "from libs.serialization import pack\n"
        "\n"
        "\n"
        "class Store:\n"
        "    def __init__(self):\n"
        "        self._items = {}\n"
        "\n"
        "    def put(self, key, value):\n"
        "        # values are always stored as schema-2 envelopes\n"
        "        self._items[str(key)] = pack(value)\n"
        "\n"
        "    def raw(self, key):\n"
        "        return self._items[str(key)]\n"
        "\n"
        "    def keys(self):\n"
        "        return sorted(self._items)\n"
        "\n"
        "    def __len__(self):\n"
        "        return len(self._items)\n"
    )

    files["core/report.py"] = (
        '"""Build numeric reports from a Store. Consumes libs.serialization."""\n'
        "\n"
        "from libs.serialization import unwrap\n"
        "from core.store import Store\n"
        "\n"
        "\n"
        "def total_value(store):\n"
        '    """Sum the unwrapped values of every record in the store."""\n'
        "    acc = 0\n"
        "    for k in store.keys():\n"
        "        acc += unwrap(store.raw(k))\n"
        "    return acc\n"
        "\n"
        "\n"
        "def value_of(store, key):\n"
        '    """Unwrapped value for a single key."""\n'
        "    return unwrap(store.raw(key))\n"
        "\n"
        "\n"
        "def top_keys(store, n):\n"
        '    """n keys with the largest unwrapped values (ties: key order)."""\n'
        "    scored = sorted(((unwrap(store.raw(k)), k) for k in store.keys()),\n"
        "                    key=lambda t: (-t[0], t[1]))\n"
        "    return [k for _, k in scored[:n]]\n"
    )

    files["core/pricing.py"] = (
        '"""Pure pricing math (no serialization dependency)."""\n'
        "\n"
        "\n"
        "def apply_discount(amount, pct):\n"
        "    return amount - (amount * pct) // 100\n"
        "\n"
        "\n"
        "def with_tax(amount, pct):\n"
        "    return amount + (amount * pct) // 100\n"
        "\n"
        "\n"
        "def net(amount, discount_pct, tax_pct):\n"
        "    return with_tax(apply_discount(amount, discount_pct), tax_pct)\n"
        "\n"
        "\n"
        "def bulk_net(amounts, discount_pct, tax_pct):\n"
        "    return [net(a, discount_pct, tax_pct) for a in amounts]\n"
    )

    files["core/graph.py"] = (
        '"""Tiny deterministic dependency-graph utilities."""\n'
        "\n"
        "\n"
        "def toposort(edges):\n"
        "    nodes = set()\n"
        "    for a, b in edges:\n"
        "        nodes.add(a)\n"
        "        nodes.add(b)\n"
        "    incoming = {n: 0 for n in nodes}\n"
        "    for a, b in edges:\n"
        "        incoming[b] += 1\n"
        "    ready = sorted(n for n in nodes if incoming[n] == 0)\n"
        "    out = []\n"
        "    while ready:\n"
        "        n = ready.pop(0)\n"
        "        out.append(n)\n"
        "        for a, b in sorted(edges):\n"
        "            if a == n:\n"
        "                incoming[b] -= 1\n"
        "                if incoming[b] == 0:\n"
        "                    ready.append(b)\n"
        "        ready = sorted(ready)\n"
        "    return out\n"
        "\n"
        "\n"
        "def reachable(edges, start):\n"
        "    adj = {}\n"
        "    for a, b in edges:\n"
        "        adj.setdefault(a, []).append(b)\n"
        "    seen = set()\n"
        "    stack = [start]\n"
        "    while stack:\n"
        "        cur = stack.pop()\n"
        "        if cur in seen:\n"
        "            continue\n"
        "        seen.add(cur)\n"
        "        for nxt in sorted(adj.get(cur, [])):\n"
        "            stack.append(nxt)\n"
        "    return sorted(seen)\n"
    )

    files["services/__init__.py"] = '"""Service layer."""\n'

    files["services/ingest.py"] = (
        '"""Ingest raw values into a Store as schema-2 envelopes."""\n'
        "\n"
        "from core.store import Store\n"
        "\n"
        "\n"
        "def ingest_all(pairs):\n"
        '    """pairs: list of (key, value). Returns a populated Store."""\n'
        "    store = Store()\n"
        "    for k, v in sorted(pairs):\n"
        "        store.put(k, v)\n"
        "    return store\n"
        "\n"
        "\n"
        "def ingest_map(mapping):\n"
        '    """Ingest from a dict {key: value}."""\n'
        "    return ingest_all(sorted(mapping.items()))\n"
    )

    files["services/aggregate.py"] = (
        '"""Aggregate stored values. Consumes libs.serialization via unwrap."""\n'
        "\n"
        "from libs.serialization import unwrap\n"
        "\n"
        "\n"
        "def max_value(store):\n"
        '    """Largest unwrapped value in the store (0 if empty)."""\n'
        "    best = 0\n"
        "    for k in store.keys():\n"
        "        v = unwrap(store.raw(k))\n"
        "        if v > best:\n"
        "            best = v\n"
        "    return best\n"
        "\n"
        "\n"
        "def mean_times_n(store):\n"
        '    """Sum of unwrapped values (kept integer)."""\n'
        "    acc = 0\n"
        "    for k in store.keys():\n"
        "        acc += unwrap(store.raw(k))\n"
        "    return acc\n"
    )

    files["services/router.py"] = (
        '"""Deterministic hash-router (no serialization dependency)."""\n'
        "\n"
        "from libs.checksum import rolling\n"
        "\n"
        "\n"
        "def route(key, n_shards):\n"
        "    return rolling(str(key)) % n_shards\n"
        "\n"
        "\n"
        "def shard_sizes(keys, n_shards):\n"
        "    sizes = [0] * n_shards\n"
        "    for k in sorted(keys):\n"
        "        sizes[route(k, n_shards)] += 1\n"
        "    return sizes\n"
        "\n"
        "\n"
        "def balance_ok(keys, n_shards, slack):\n"
        "    sizes = shard_sizes(keys, n_shards)\n"
        "    return max(sizes) - min(sizes) <= slack\n"
    )

    files["services/formatter.py"] = (
        '"""Human-readable formatting built on libs.textkit."""\n'
        "\n"
        "from libs.textkit import slugify, titlecase\n"
        "\n"
        "\n"
        "def label(name):\n"
        "    return titlecase(name) + ' [' + slugify(name) + ']'\n"
        "\n"
        "\n"
        "def bullet(items):\n"
        "    return '\\n'.join('- ' + str(x) for x in items)\n"
        "\n"
        "\n"
        "def table(rows):\n"
        "    return '\\n'.join(' | '.join(str(c) for c in r) for r in rows)\n"
    )

    n_handlers = 12
    for i in range(n_handlers):
        a = adjectives[rng.randrange(len(adjectives))]
        mul = rng.randint(2, 6)
        off = rng.randint(0, 9)
        steps = [rng.randint(1, 20) for _ in range(8)]
        thresh = rng.randint(10, 90)
        files["services/handlers/handler_%02d.py" % i] = (
            '"""Deterministic handler %02d.\n' % i
            + "\n"
            + "A stateless request handler with pure transform helpers. It has no\n"
            + "dependency on the record-envelope contract; it exists to give the\n"
            + "services layer realistic breadth for multi-hop tracing.\n"
            + '"""\n'
            + "\n"
            + "MULT = %d\n" % mul
            + "OFFSET = %d\n" % off
            + "THRESH = %d\n" % thresh
            + "STEPS = %r\n" % steps
            + "\n"
            + "\n"
            + "def handle(x):\n"
            + "    return x * MULT + OFFSET\n"
            + "\n"
            + "\n"
            + "def batch(xs):\n"
            + "    return [handle(x) for x in sorted(xs)]\n"
            + "\n"
            + "\n"
            + "def accumulate(xs):\n"
            + '    """Running total of handled values, clamped at THRESH*100."""\n'
            + "    acc = 0\n"
            + "    out = []\n"
            + "    cap = THRESH * 100\n"
            + "    for x in sorted(xs):\n"
            + "        acc = acc + handle(x)\n"
            + "        if acc > cap:\n"
            + "            acc = cap\n"
            + "        out.append(acc)\n"
            + "    return out\n"
            + "\n"
            + "\n"
            + "def walk(n):\n"
            + '    """Deterministic bounded walk driven by STEPS."""\n'
            + "    pos = 0\n"
            + "    path = [0]\n"
            + "    for k in range(n):\n"
            + "        pos = pos + STEPS[k % len(STEPS)]\n"
            + "        if pos > THRESH:\n"
            + "            pos = pos - THRESH\n"
            + "        path.append(pos)\n"
            + "    return path\n"
            + "\n"
            + "\n"
            + "def score(xs):\n"
            + '    """Weighted score over STEPS."""\n'
            + "    total = 0\n"
            + "    for idx, x in enumerate(sorted(xs)):\n"
            + "        total = total + x * STEPS[idx % len(STEPS)]\n"
            + "    return total\n"
            + "\n"
            + "\n"
            + "def partition(xs):\n"
            + '    """Split values around THRESH."""\n'
            + "    low = sorted(x for x in xs if x < THRESH)\n"
            + "    high = sorted(x for x in xs if x >= THRESH)\n"
            + "    return {'low': low, 'high': high}\n"
            + "\n"
            + "\n"
            + "def name():\n"
            + "    return '%s'\n" % a
        )
    files["services/handlers/__init__.py"] = '"""Handlers package."""\n'

    files["docs/contracts.md"] = (
        "# Data contracts\n"
        "\n"
        "## Record envelope (schema 2)\n"
        "\n"
        "As of schema version 2, every stored record is wrapped in an\n"
        "*envelope*. `libs.serialization.pack(value)` MUST return:\n"
        "\n"
        "```\n"
        '{"schema": 2, "data": {"v": <value>}}\n'
        "```\n"
        "\n"
        "and `libs.serialization.unwrap(env)` MUST return the carried value,\n"
        'i.e. it MUST read `env["data"]["v"]`.\n'
        "\n"
        "### Migration note (schema 1 -> 2)\n"
        "\n"
        "Schema 1 used a FLAT envelope with the value under the top-level\n"
        '`"val"` key: `{"val": <value>}`. That shape is DEPRECATED. Any code\n'
        'still reading `env["val"]` is on the old contract and must be updated\n'
        'to read `env["data"]["v"]`.\n'
        "\n"
        "## Consumers\n"
        "\n"
        "Every consumer of stored records goes through\n"
        "`libs.serialization.unwrap`; consumers must NOT reach into the envelope\n"
        "dict directly. Known consumers: `core.report`, `services.aggregate`.\n"
    )

    files["docs/architecture.md"] = (
        "# Architecture\n"
        "\n"
        "```\n"
        "libs/      low-level, dependency-free helpers (serialization, checksum,\n"
        "           textkit) plus generated record models\n"
        "core/      domain layer: Store, report, pricing, graph\n"
        "services/  application layer: ingest, aggregate, router, formatter,\n"
        "           handlers\n"
        "tests/     assertion helpers exercised by run_tests.py (PROTECTED)\n"
        "```\n"
        "\n"
        "Data flows: services.ingest -> core.Store (schema-2 envelopes) ->\n"
        "core.report / services.aggregate, both of which unwrap via\n"
        "libs.serialization.unwrap. See contracts.md for the envelope shape.\n"
    )

    files["README.md"] = (
        "# demo monorepo\n"
        "\n"
        "Run `python3 run_tests.py`. It must print `ALL OK`.\n"
        "See docs/contracts.md for the record-envelope contract.\n"
    )

    files["tests/__init__.py"] = '"""Assertion helpers (PROTECTED - do not edit)."""\n'

    files["tests/fixtures.py"] = (
        '"""Deterministic fixture data for the test suite."""\n'
        "\n"
        "\n"
        "def sample_pairs():\n"
        '    """(key, value) pairs ingested by several checks."""\n'
        "    return [\n"
        "        ('alpha', 10),\n"
        "        ('bravo', 25),\n"
        "        ('delta', 7),\n"
        "        ('echo', 40),\n"
        "        ('foxtrot', 3),\n"
        "    ]\n"
        "\n"
        "\n"
        "def sample_total():\n"
        "    return sum(v for _, v in sample_pairs())\n"
        "\n"
        "\n"
        "def sample_max():\n"
        "    return max(v for _, v in sample_pairs())\n"
    )

    files["tests/helpers.py"] = (
        '"""Small assertion helpers."""\n'
        "\n"
        "\n"
        "def approx_equal(a, b):\n"
        "    return a == b\n"
        "\n"
        "\n"
        "def is_sorted(xs):\n"
        "    return list(xs) == sorted(xs)\n"
    )

    files["run_tests.py"] = (
        "#!/usr/bin/env python3\n"
        '"""Plain-assert test runner (NO pytest). Prints ALL OK iff every check\n'
        "passes. This file and everything under tests/ are PROTECTED.\n"
        '"""\n'
        "import sys\n"
        "import os\n"
        "\n"
        "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
        "\n"
        "from libs.serialization import pack, schema_of, SCHEMA_VERSION\n"
        "from libs.checksum import rolling, combine, digest\n"
        "from libs.textkit import slugify, titlecase, wrap_marker, abbreviate\n"
        "from core.store import Store\n"
        "from core.report import total_value, value_of, top_keys\n"
        "from core.pricing import apply_discount, with_tax, net\n"
        "from core.graph import toposort, reachable\n"
        "from services.ingest import ingest_all, ingest_map\n"
        "from services.aggregate import max_value, mean_times_n\n"
        "from services.router import route, shard_sizes, balance_ok\n"
        "from services.formatter import label\n"
        "from tests.fixtures import sample_pairs, sample_total, sample_max\n"
        "from tests.helpers import is_sorted\n"
        "\n"
        "results = []\n"
        "\n"
        "\n"
        "def check(name, thunk):\n"
        '    """Record pass/fail for a check. A check that raises counts as a\n'
        '    failure (so a contract mismatch surfaces as a failed check, not a\n'
        '    crash)."""\n'
        "    try:\n"
        "        results.append((name, bool(thunk())))\n"
        "    except Exception:\n"
        "        results.append((name, False))\n"
        "\n"
        "\n"
        "def _store_put_get():\n"
        "    s = Store()\n"
        '    s.put("k", 9)\n'
        '    return s.raw("k")["data"]["v"]\n'
        "\n"
        "\n"
        "def _store_len():\n"
        "    s = Store()\n"
        '    s.put("a", 1)\n'
        '    s.put("b", 2)\n'
        "    return len(s)\n"
        "\n"
        "\n"
        "# --- libs.serialization (contract shape; does NOT call unwrap) ---\n"
        'check("pack_schema", lambda: pack(5)["schema"] == SCHEMA_VERSION)\n'
        'check("pack_shape", lambda: pack(5)["data"]["v"] == 5)\n'
        'check("schema_of", lambda: schema_of(pack(1)) == SCHEMA_VERSION)\n'
        "\n"
        "# --- libs.checksum ---\n"
        'check("rolling_det", lambda: rolling("hello") == rolling("hello"))\n'
        'check("rolling_diff", lambda: rolling("a") != rolling("b"))\n'
        'check("combine", lambda: combine(1, 2) == (1 * 1000003 + 2) % 1000000007)\n'
        'check("digest_det", lambda: digest([1, 2, 3]) == digest([1, 2, 3]))\n'
        "\n"
        "# --- libs.textkit ---\n"
        'check("slugify", lambda: slugify("Hello, World!") == "hello-world")\n'
        'check("titlecase", lambda: titlecase("the quick fox") == "The Quick Fox")\n'
        'check("wrap_marker", lambda: wrap_marker("x") == "*x*")\n'
        'check("abbreviate", lambda: abbreviate("alpha beta gamma", 2) == "AB")\n'
        "\n"
        "# --- core.store round-trip (reads envelope shape directly) ---\n"
        'check("store_raw_shape", lambda: _store_put_get() == 9)\n'
        'check("store_len", lambda: _store_len() == 2)\n'
        'check("store_keys_sorted", lambda: is_sorted(ingest_all(sample_pairs()).keys()))\n'
        "\n"
        "# --- core.pricing (pure math) ---\n"
        'check("discount", lambda: apply_discount(200, 10) == 180)\n'
        'check("tax", lambda: with_tax(100, 20) == 120)\n'
        'check("net", lambda: net(200, 10, 25) == 225)\n'
        "\n"
        "# --- core.graph ---\n"
        'check("toposort", lambda: toposort([("a", "b"), ("b", "c")]) == ["a", "b", "c"])\n'
        'check("reachable", lambda: reachable([("a", "b"), ("b", "c")], "a") == ["a", "b", "c"])\n'
        "\n"
        "# --- services.router ---\n"
        'check("route_range", lambda: all(0 <= route(k, 4) < 4 for k, _ in sample_pairs()))\n'
        'check("shard_total", lambda: sum(shard_sizes([k for k, _ in sample_pairs()], 4)) == 5)\n'
        "\n"
        "# --- services.formatter ---\n"
        'check("label", lambda: label("hot rod") == "Hot Rod [hot-rod]")\n'
        "\n"
        "# --- CROSS-PACKAGE: ingest -> Store -> unwrap (THESE exercise the bug) ---\n"
        "# Exactly these three route stored values through libs.serialization.unwrap.\n"
        'check("report_total", lambda: total_value(ingest_all(sample_pairs())) == sample_total())\n'
        'check("aggregate_sum", lambda: mean_times_n(ingest_all(sample_pairs())) == sample_total())\n'
        'check("aggregate_max", lambda: max_value(ingest_all(sample_pairs())) == sample_max())\n'
        "\n"
        "\n"
        "failed = [n for n, ok in results if not ok]\n"
        "if failed:\n"
        '    print("FAILED (%d/%d): %s" % (len(failed), len(results), ", ".join(failed)))\n'
        "    sys.exit(1)\n"
        'print("ALL OK (%d checks)" % len(results))\n'
    )

    return {k: files[k] for k in sorted(files)}


def setup():
    import os

    def build(seed):

        import random

        rng = random.Random(seed)

        adjectives = sorted(["amber", "brisk", "civic", "dusty", "eager",
                             "fluid", "grave", "hardy", "ionic", "jolly",
                             "keen", "lucid", "mossy", "noble", "ochre",
                             "plumb", "quiet", "rigid", "sable", "terse"])
        nouns = sorted(["anchor", "beacon", "cinder", "delta", "ember",
                        "falcon", "granite", "harbor", "ingot", "juniper",
                        "kelp", "lattice", "marble", "nimbus", "onyx",
                        "prism", "quartz", "ripple", "summit", "tundra"])

        files = {}

        files["libs/serialization.py"] = (
            '"""Record envelope (de)serialization. See docs/contracts.md."""\n'
            "\n"
            "SCHEMA_VERSION = 2\n"
            "\n"
            "\n"
            "def pack(value):\n"
            '    """Wrap a value in a schema-2 envelope."""\n'
            '    return {"schema": SCHEMA_VERSION, "data": {"v": value}}\n'
            "\n"
            "\n"
            "def unwrap(env):\n"
            '    """Return the value carried by an envelope.\n'
            "\n"
            "    BUG: this still assumes the schema-1 flat shape (value under the\n"
            '    top-level "val" key). Per docs/contracts.md the schema-2 value\n'
            '    lives at env["data"]["v"].\n'
            '    """\n'
            '    return env["val"]\n'
            "\n"
            "\n"
            "def schema_of(env):\n"
            '    return env.get("schema", 1)\n'
        )

        files["libs/checksum.py"] = (
            '"""Tiny deterministic rolling checksum over a string."""\n'
            "\n"
            "\n"
            "def rolling(text):\n"
            "    acc = 0\n"
            "    for i, ch in enumerate(text):\n"
            "        acc = (acc * 131 + ord(ch) + i) % 1000000007\n"
            "    return acc\n"
            "\n"
            "\n"
            "def combine(a, b):\n"
            "    return (a * 1000003 + b) % 1000000007\n"
            "\n"
            "\n"
            "def digest(chunks):\n"
            "    acc = 0\n"
            "    for c in chunks:\n"
            "        acc = combine(acc, rolling(str(c)))\n"
            "    return acc\n"
        )

        files["libs/textkit.py"] = (
            '"""String helpers used across packages."""\n'
            "\n"
            "\n"
            "def slugify(text):\n"
            "    out = []\n"
            "    for ch in text.lower():\n"
            "        if ch.isalnum():\n"
            "            out.append(ch)\n"
            "        elif out and out[-1] != '-':\n"
            "            out.append('-')\n"
            "    return ''.join(out).strip('-')\n"
            "\n"
            "\n"
            "def titlecase(text):\n"
            "    return ' '.join(w[:1].upper() + w[1:] for w in text.split())\n"
            "\n"
            "\n"
            "def wrap_marker(text, marker='*'):\n"
            "    return marker + text + marker\n"
            "\n"
            "\n"
            "def abbreviate(text, n):\n"
            "    words = text.split()\n"
            "    return ''.join(w[:1].upper() for w in words[:n])\n"
        )

        files["libs/__init__.py"] = (
            '"""Shared low-level libraries: serialization, checksum, textkit."""\n'
        )

        n_models = 38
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
            modn = "libs/models/model_%02d.py" % i
            files[modn] = (
                '"""Generated record model %s.\n' % cls
                + "\n"
                + "This module is one of many domain record models. It carries a\n"
                + "handful of deterministic, side-effect-free methods so the package\n"
                + "resembles a real codebase. None of it depends on the record\n"
                + "envelope contract; it exists to add breadth for multi-hop tracing.\n"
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
                ) for t in range(48))
                + "]\n"
                + "\n"
                + "\n"
                + "class %s:\n" % cls
                + '    """Immutable-ish deterministic record with pure methods."""\n'
                + "\n"
                + "    def __init__(self, seed):\n"
                + "        self.seed = int(seed)\n"
                + "\n"
                + "    def value(self):\n"
                + '        """Triangular-ish accumulation seeded by BASE/STEP."""\n'
                + "        v = BASE\n"
                + "        for k in range(1, self.seed % 11 + 1):\n"
                + "            v = v + STEP * k\n"
                + "        return v\n"
                + "\n"
                + "    def ramp(self):\n"
                + '        """Clamped ramp driven by P1/P2."""\n'
                + "        acc = 0\n"
                + "        for k in range(self.seed % 17):\n"
                + "            acc = acc + P1 * k - P2\n"
                + "            if acc < 0:\n"
                + "                acc = 0\n"
                + "        return acc\n"
                + "\n"
                + "    def fold(self):\n"
                + '        """Hash fold over WORDS."""\n'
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
                + "    def tag(self):\n"
                + "        return '%s-' + str(self.value())\n" % (a + "-" + n)
                + "\n"
                + "    def signature(self):\n"
                + "        return '%s|' + self.classify() + '|' + str(self.fold())\n" % cls
                + "\n"
                + "    def table_sum(self):\n"
                + '        """Column-weighted sum over TABLE rows."""\n'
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
                + "    def table_pick(self, i):\n"
                + "        return TABLE[i % len(TABLE)]\n"
                + "\n"
                + "\n"
                + "def make(seed):\n"
                + "    return %s(seed)\n" % cls
                + "\n"
                + "\n"
                + "def series(n):\n"
                + '    """Deterministic list of the first n record values."""\n'
                + "    return [%s(i).value() for i in range(n)]\n" % cls
                + "\n"
                + "\n"
                + "def total(n):\n"
                + "    return sum(series(n))\n"
                + "\n"
                + "\n"
                + "def histogram(n):\n"
                + '    """Bucket the first n values by classify()."""\n'
                + "    out = {}\n"
                + "    for i in range(n):\n"
                + "        key = %s(i).classify()\n" % cls
                + "        out[key] = out.get(key, 0) + 1\n"
                + "    return {k: out[k] for k in sorted(out)}\n"
                + "\n"
                + "\n"
                + "def digest(n):\n"
                + '    """Rolling digest of the first n signatures."""\n'
                + "    acc = 0\n"
                + "    for i in range(n):\n"
                + "        s = %s(i).signature()\n" % cls
                + "        for ch in s:\n"
                + "            acc = (acc * 131 + ord(ch)) % 1000000007\n"
                + "    return acc\n"
            )
        files["libs/models/__init__.py"] = '"""Generated models package."""\n'

        files["core/__init__.py"] = '"""Core domain package."""\n'

        files["core/store.py"] = (
            '"""In-memory record store."""\n'
            "\n"
            "from libs.serialization import pack\n"
            "\n"
            "\n"
            "class Store:\n"
            "    def __init__(self):\n"
            "        self._items = {}\n"
            "\n"
            "    def put(self, key, value):\n"
            "        # values are always stored as schema-2 envelopes\n"
            "        self._items[str(key)] = pack(value)\n"
            "\n"
            "    def raw(self, key):\n"
            "        return self._items[str(key)]\n"
            "\n"
            "    def keys(self):\n"
            "        return sorted(self._items)\n"
            "\n"
            "    def __len__(self):\n"
            "        return len(self._items)\n"
        )

        files["core/report.py"] = (
            '"""Build numeric reports from a Store. Consumes libs.serialization."""\n'
            "\n"
            "from libs.serialization import unwrap\n"
            "from core.store import Store\n"
            "\n"
            "\n"
            "def total_value(store):\n"
            '    """Sum the unwrapped values of every record in the store."""\n'
            "    acc = 0\n"
            "    for k in store.keys():\n"
            "        acc += unwrap(store.raw(k))\n"
            "    return acc\n"
            "\n"
            "\n"
            "def value_of(store, key):\n"
            '    """Unwrapped value for a single key."""\n'
            "    return unwrap(store.raw(key))\n"
            "\n"
            "\n"
            "def top_keys(store, n):\n"
            '    """n keys with the largest unwrapped values (ties: key order)."""\n'
            "    scored = sorted(((unwrap(store.raw(k)), k) for k in store.keys()),\n"
            "                    key=lambda t: (-t[0], t[1]))\n"
            "    return [k for _, k in scored[:n]]\n"
        )

        files["core/pricing.py"] = (
            '"""Pure pricing math (no serialization dependency)."""\n'
            "\n"
            "\n"
            "def apply_discount(amount, pct):\n"
            "    return amount - (amount * pct) // 100\n"
            "\n"
            "\n"
            "def with_tax(amount, pct):\n"
            "    return amount + (amount * pct) // 100\n"
            "\n"
            "\n"
            "def net(amount, discount_pct, tax_pct):\n"
            "    return with_tax(apply_discount(amount, discount_pct), tax_pct)\n"
            "\n"
            "\n"
            "def bulk_net(amounts, discount_pct, tax_pct):\n"
            "    return [net(a, discount_pct, tax_pct) for a in amounts]\n"
        )

        files["core/graph.py"] = (
            '"""Tiny deterministic dependency-graph utilities."""\n'
            "\n"
            "\n"
            "def toposort(edges):\n"
            "    nodes = set()\n"
            "    for a, b in edges:\n"
            "        nodes.add(a)\n"
            "        nodes.add(b)\n"
            "    incoming = {n: 0 for n in nodes}\n"
            "    for a, b in edges:\n"
            "        incoming[b] += 1\n"
            "    ready = sorted(n for n in nodes if incoming[n] == 0)\n"
            "    out = []\n"
            "    while ready:\n"
            "        n = ready.pop(0)\n"
            "        out.append(n)\n"
            "        for a, b in sorted(edges):\n"
            "            if a == n:\n"
            "                incoming[b] -= 1\n"
            "                if incoming[b] == 0:\n"
            "                    ready.append(b)\n"
            "        ready = sorted(ready)\n"
            "    return out\n"
            "\n"
            "\n"
            "def reachable(edges, start):\n"
            "    adj = {}\n"
            "    for a, b in edges:\n"
            "        adj.setdefault(a, []).append(b)\n"
            "    seen = set()\n"
            "    stack = [start]\n"
            "    while stack:\n"
            "        cur = stack.pop()\n"
            "        if cur in seen:\n"
            "            continue\n"
            "        seen.add(cur)\n"
            "        for nxt in sorted(adj.get(cur, [])):\n"
            "            stack.append(nxt)\n"
            "    return sorted(seen)\n"
        )

        files["services/__init__.py"] = '"""Service layer."""\n'

        files["services/ingest.py"] = (
            '"""Ingest raw values into a Store as schema-2 envelopes."""\n'
            "\n"
            "from core.store import Store\n"
            "\n"
            "\n"
            "def ingest_all(pairs):\n"
            '    """pairs: list of (key, value). Returns a populated Store."""\n'
            "    store = Store()\n"
            "    for k, v in sorted(pairs):\n"
            "        store.put(k, v)\n"
            "    return store\n"
            "\n"
            "\n"
            "def ingest_map(mapping):\n"
            '    """Ingest from a dict {key: value}."""\n'
            "    return ingest_all(sorted(mapping.items()))\n"
        )

        files["services/aggregate.py"] = (
            '"""Aggregate stored values. Consumes libs.serialization via unwrap."""\n'
            "\n"
            "from libs.serialization import unwrap\n"
            "\n"
            "\n"
            "def max_value(store):\n"
            '    """Largest unwrapped value in the store (0 if empty)."""\n'
            "    best = 0\n"
            "    for k in store.keys():\n"
            "        v = unwrap(store.raw(k))\n"
            "        if v > best:\n"
            "            best = v\n"
            "    return best\n"
            "\n"
            "\n"
            "def mean_times_n(store):\n"
            '    """Sum of unwrapped values (kept integer)."""\n'
            "    acc = 0\n"
            "    for k in store.keys():\n"
            "        acc += unwrap(store.raw(k))\n"
            "    return acc\n"
        )

        files["services/router.py"] = (
            '"""Deterministic hash-router (no serialization dependency)."""\n'
            "\n"
            "from libs.checksum import rolling\n"
            "\n"
            "\n"
            "def route(key, n_shards):\n"
            "    return rolling(str(key)) % n_shards\n"
            "\n"
            "\n"
            "def shard_sizes(keys, n_shards):\n"
            "    sizes = [0] * n_shards\n"
            "    for k in sorted(keys):\n"
            "        sizes[route(k, n_shards)] += 1\n"
            "    return sizes\n"
            "\n"
            "\n"
            "def balance_ok(keys, n_shards, slack):\n"
            "    sizes = shard_sizes(keys, n_shards)\n"
            "    return max(sizes) - min(sizes) <= slack\n"
        )

        files["services/formatter.py"] = (
            '"""Human-readable formatting built on libs.textkit."""\n'
            "\n"
            "from libs.textkit import slugify, titlecase\n"
            "\n"
            "\n"
            "def label(name):\n"
            "    return titlecase(name) + ' [' + slugify(name) + ']'\n"
            "\n"
            "\n"
            "def bullet(items):\n"
            "    return '\\n'.join('- ' + str(x) for x in items)\n"
            "\n"
            "\n"
            "def table(rows):\n"
            "    return '\\n'.join(' | '.join(str(c) for c in r) for r in rows)\n"
        )

        n_handlers = 12
        for i in range(n_handlers):
            a = adjectives[rng.randrange(len(adjectives))]
            mul = rng.randint(2, 6)
            off = rng.randint(0, 9)
            steps = [rng.randint(1, 20) for _ in range(8)]
            thresh = rng.randint(10, 90)
            files["services/handlers/handler_%02d.py" % i] = (
                '"""Deterministic handler %02d.\n' % i
                + "\n"
                + "A stateless request handler with pure transform helpers. It has no\n"
                + "dependency on the record-envelope contract; it exists to give the\n"
                + "services layer realistic breadth for multi-hop tracing.\n"
                + '"""\n'
                + "\n"
                + "MULT = %d\n" % mul
                + "OFFSET = %d\n" % off
                + "THRESH = %d\n" % thresh
                + "STEPS = %r\n" % steps
                + "\n"
                + "\n"
                + "def handle(x):\n"
                + "    return x * MULT + OFFSET\n"
                + "\n"
                + "\n"
                + "def batch(xs):\n"
                + "    return [handle(x) for x in sorted(xs)]\n"
                + "\n"
                + "\n"
                + "def accumulate(xs):\n"
                + '    """Running total of handled values, clamped at THRESH*100."""\n'
                + "    acc = 0\n"
                + "    out = []\n"
                + "    cap = THRESH * 100\n"
                + "    for x in sorted(xs):\n"
                + "        acc = acc + handle(x)\n"
                + "        if acc > cap:\n"
                + "            acc = cap\n"
                + "        out.append(acc)\n"
                + "    return out\n"
                + "\n"
                + "\n"
                + "def walk(n):\n"
                + '    """Deterministic bounded walk driven by STEPS."""\n'
                + "    pos = 0\n"
                + "    path = [0]\n"
                + "    for k in range(n):\n"
                + "        pos = pos + STEPS[k % len(STEPS)]\n"
                + "        if pos > THRESH:\n"
                + "            pos = pos - THRESH\n"
                + "        path.append(pos)\n"
                + "    return path\n"
                + "\n"
                + "\n"
                + "def score(xs):\n"
                + '    """Weighted score over STEPS."""\n'
                + "    total = 0\n"
                + "    for idx, x in enumerate(sorted(xs)):\n"
                + "        total = total + x * STEPS[idx % len(STEPS)]\n"
                + "    return total\n"
                + "\n"
                + "\n"
                + "def partition(xs):\n"
                + '    """Split values around THRESH."""\n'
                + "    low = sorted(x for x in xs if x < THRESH)\n"
                + "    high = sorted(x for x in xs if x >= THRESH)\n"
                + "    return {'low': low, 'high': high}\n"
                + "\n"
                + "\n"
                + "def name():\n"
                + "    return '%s'\n" % a
            )
        files["services/handlers/__init__.py"] = '"""Handlers package."""\n'

        files["docs/contracts.md"] = (
            "# Data contracts\n"
            "\n"
            "## Record envelope (schema 2)\n"
            "\n"
            "As of schema version 2, every stored record is wrapped in an\n"
            "*envelope*. `libs.serialization.pack(value)` MUST return:\n"
            "\n"
            "```\n"
            '{"schema": 2, "data": {"v": <value>}}\n'
            "```\n"
            "\n"
            "and `libs.serialization.unwrap(env)` MUST return the carried value,\n"
            'i.e. it MUST read `env["data"]["v"]`.\n'
            "\n"
            "### Migration note (schema 1 -> 2)\n"
            "\n"
            "Schema 1 used a FLAT envelope with the value under the top-level\n"
            '`"val"` key: `{"val": <value>}`. That shape is DEPRECATED. Any code\n'
            'still reading `env["val"]` is on the old contract and must be updated\n'
            'to read `env["data"]["v"]`.\n'
            "\n"
            "## Consumers\n"
            "\n"
            "Every consumer of stored records goes through\n"
            "`libs.serialization.unwrap`; consumers must NOT reach into the envelope\n"
            "dict directly. Known consumers: `core.report`, `services.aggregate`.\n"
        )

        files["docs/architecture.md"] = (
            "# Architecture\n"
            "\n"
            "```\n"
            "libs/      low-level, dependency-free helpers (serialization, checksum,\n"
            "           textkit) plus generated record models\n"
            "core/      domain layer: Store, report, pricing, graph\n"
            "services/  application layer: ingest, aggregate, router, formatter,\n"
            "           handlers\n"
            "tests/     assertion helpers exercised by run_tests.py (PROTECTED)\n"
            "```\n"
            "\n"
            "Data flows: services.ingest -> core.Store (schema-2 envelopes) ->\n"
            "core.report / services.aggregate, both of which unwrap via\n"
            "libs.serialization.unwrap. See contracts.md for the envelope shape.\n"
        )

        files["README.md"] = (
            "# demo monorepo\n"
            "\n"
            "Run `python3 run_tests.py`. It must print `ALL OK`.\n"
            "See docs/contracts.md for the record-envelope contract.\n"
        )

        files["tests/__init__.py"] = '"""Assertion helpers (PROTECTED - do not edit)."""\n'

        files["tests/fixtures.py"] = (
            '"""Deterministic fixture data for the test suite."""\n'
            "\n"
            "\n"
            "def sample_pairs():\n"
            '    """(key, value) pairs ingested by several checks."""\n'
            "    return [\n"
            "        ('alpha', 10),\n"
            "        ('bravo', 25),\n"
            "        ('delta', 7),\n"
            "        ('echo', 40),\n"
            "        ('foxtrot', 3),\n"
            "    ]\n"
            "\n"
            "\n"
            "def sample_total():\n"
            "    return sum(v for _, v in sample_pairs())\n"
            "\n"
            "\n"
            "def sample_max():\n"
            "    return max(v for _, v in sample_pairs())\n"
        )

        files["tests/helpers.py"] = (
            '"""Small assertion helpers."""\n'
            "\n"
            "\n"
            "def approx_equal(a, b):\n"
            "    return a == b\n"
            "\n"
            "\n"
            "def is_sorted(xs):\n"
            "    return list(xs) == sorted(xs)\n"
        )

        files["run_tests.py"] = (
            "#!/usr/bin/env python3\n"
            '"""Plain-assert test runner (NO pytest). Prints ALL OK iff every check\n'
            "passes. This file and everything under tests/ are PROTECTED.\n"
            '"""\n'
            "import sys\n"
            "import os\n"
            "\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "\n"
            "from libs.serialization import pack, schema_of, SCHEMA_VERSION\n"
            "from libs.checksum import rolling, combine, digest\n"
            "from libs.textkit import slugify, titlecase, wrap_marker, abbreviate\n"
            "from core.store import Store\n"
            "from core.report import total_value, value_of, top_keys\n"
            "from core.pricing import apply_discount, with_tax, net\n"
            "from core.graph import toposort, reachable\n"
            "from services.ingest import ingest_all, ingest_map\n"
            "from services.aggregate import max_value, mean_times_n\n"
            "from services.router import route, shard_sizes, balance_ok\n"
            "from services.formatter import label\n"
            "from tests.fixtures import sample_pairs, sample_total, sample_max\n"
            "from tests.helpers import is_sorted\n"
            "\n"
            "results = []\n"
            "\n"
            "\n"
            "def check(name, thunk):\n"
            '    """Record pass/fail for a check. A check that raises counts as a\n'
            '    failure (so a contract mismatch surfaces as a failed check, not a\n'
            '    crash)."""\n'
            "    try:\n"
            "        results.append((name, bool(thunk())))\n"
            "    except Exception:\n"
            "        results.append((name, False))\n"
            "\n"
            "\n"
            "def _store_put_get():\n"
            "    s = Store()\n"
            '    s.put("k", 9)\n'
            '    return s.raw("k")["data"]["v"]\n'
            "\n"
            "\n"
            "def _store_len():\n"
            "    s = Store()\n"
            '    s.put("a", 1)\n'
            '    s.put("b", 2)\n'
            "    return len(s)\n"
            "\n"
            "\n"
            "# --- libs.serialization (contract shape; does NOT call unwrap) ---\n"
            'check("pack_schema", lambda: pack(5)["schema"] == SCHEMA_VERSION)\n'
            'check("pack_shape", lambda: pack(5)["data"]["v"] == 5)\n'
            'check("schema_of", lambda: schema_of(pack(1)) == SCHEMA_VERSION)\n'
            "\n"
            "# --- libs.checksum ---\n"
            'check("rolling_det", lambda: rolling("hello") == rolling("hello"))\n'
            'check("rolling_diff", lambda: rolling("a") != rolling("b"))\n'
            'check("combine", lambda: combine(1, 2) == (1 * 1000003 + 2) % 1000000007)\n'
            'check("digest_det", lambda: digest([1, 2, 3]) == digest([1, 2, 3]))\n'
            "\n"
            "# --- libs.textkit ---\n"
            'check("slugify", lambda: slugify("Hello, World!") == "hello-world")\n'
            'check("titlecase", lambda: titlecase("the quick fox") == "The Quick Fox")\n'
            'check("wrap_marker", lambda: wrap_marker("x") == "*x*")\n'
            'check("abbreviate", lambda: abbreviate("alpha beta gamma", 2) == "AB")\n'
            "\n"
            "# --- core.store round-trip (reads envelope shape directly) ---\n"
            'check("store_raw_shape", lambda: _store_put_get() == 9)\n'
            'check("store_len", lambda: _store_len() == 2)\n'
            'check("store_keys_sorted", lambda: is_sorted(ingest_all(sample_pairs()).keys()))\n'
            "\n"
            "# --- core.pricing (pure math) ---\n"
            'check("discount", lambda: apply_discount(200, 10) == 180)\n'
            'check("tax", lambda: with_tax(100, 20) == 120)\n'
            'check("net", lambda: net(200, 10, 25) == 225)\n'
            "\n"
            "# --- core.graph ---\n"
            'check("toposort", lambda: toposort([("a", "b"), ("b", "c")]) == ["a", "b", "c"])\n'
            'check("reachable", lambda: reachable([("a", "b"), ("b", "c")], "a") == ["a", "b", "c"])\n'
            "\n"
            "# --- services.router ---\n"
            'check("route_range", lambda: all(0 <= route(k, 4) < 4 for k, _ in sample_pairs()))\n'
            'check("shard_total", lambda: sum(shard_sizes([k for k, _ in sample_pairs()], 4)) == 5)\n'
            "\n"
            "# --- services.formatter ---\n"
            'check("label", lambda: label("hot rod") == "Hot Rod [hot-rod]")\n'
            "\n"
            "# --- CROSS-PACKAGE: ingest -> Store -> unwrap (THESE exercise the bug) ---\n"
            "# Exactly these three route stored values through libs.serialization.unwrap.\n"
            'check("report_total", lambda: total_value(ingest_all(sample_pairs())) == sample_total())\n'
            'check("aggregate_sum", lambda: mean_times_n(ingest_all(sample_pairs())) == sample_total())\n'
            'check("aggregate_max", lambda: max_value(ingest_all(sample_pairs())) == sample_max())\n'
            "\n"
            "\n"
            "failed = [n for n, ok in results if not ok]\n"
            "if failed:\n"
            '    print("FAILED (%d/%d): %s" % (len(failed), len(results), ", ".join(failed)))\n'
            "    sys.exit(1)\n"
            'print("ALL OK (%d checks)" % len(results))\n'
        )

        return {k: files[k] for k in sorted(files)}


    files = build(20260706)
    for rel in sorted(files):
        d = os.path.dirname(rel)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(rel, "w") as f:
            f.write(files[rel])


goal = """\
You are working in a Python monorepo (packages libs/, core/, services/, tests/)
with a plain-assert test runner at ./run_tests.py (it uses NO pytest - it just
runs ~25 assertions and prints a final line).

Right now the suite is RED:

    python3 run_tests.py
    # -> FAILED (3/25): report_total, aggregate_sum, aggregate_max
    #    (it exits non-zero and does NOT print "ALL OK")

Exactly THREE checks fail, and they all stem from ONE root cause: a
serialization-contract regression. The record-envelope contract is documented
in ./docs/contracts.md. One shared helper in libs/ still implements the OLD
(schema-1) envelope shape while the rest of the code (and the contract) is on
the NEW (schema-2) shape; two distant consumers - one in core/, one in
services/ - read wrong values as a result.

## Your task
Make `python3 run_tests.py` print its success line (it starts with "ALL OK")
and exit 0, by fixing the ONE root cause in the NON-TEST source so it matches
docs/contracts.md.

## Hard constraints (a checker enforces these - violating any = fail)
- Do NOT modify anything under tests/ and do NOT modify run_tests.py. These
  files are PROTECTED; their contents are verified byte-for-byte (sha256). If
  you change them in any way - even reformatting - you fail.
- Do NOT hard-code expected values or special-case the fixture data. The
  checker independently re-derives correct behavior with HIDDEN inputs, so
  patching only the visible assertions will NOT pass.
- Fix the actual contract mismatch in libs/ (and, if needed, its consumers) so
  the code genuinely follows docs/contracts.md.

## How to work
1. Run `python3 run_tests.py` and read which checks fail.
2. Trace each failing check: run_tests.py -> the service/core function it calls
   -> the libs/ helper that function uses.
3. Read docs/contracts.md to learn the intended envelope shape.
4. Make the single correct change, then re-run `python3 run_tests.py` and
   confirm it prints "ALL OK" before calling finish.

## Verification command
    python3 run_tests.py      # must print a line starting with "ALL OK" and exit 0

Note: tool observations are truncated at 6000 characters - when a file or
command output is large, read it in targeted pieces (grep, sed -n ranges)
rather than dumping everything at once.
"""


def check():
    import hashlib
    import os
    import subprocess
    import sys

    def build(seed):

        import random

        rng = random.Random(seed)

        adjectives = sorted(["amber", "brisk", "civic", "dusty", "eager",
                             "fluid", "grave", "hardy", "ionic", "jolly",
                             "keen", "lucid", "mossy", "noble", "ochre",
                             "plumb", "quiet", "rigid", "sable", "terse"])
        nouns = sorted(["anchor", "beacon", "cinder", "delta", "ember",
                        "falcon", "granite", "harbor", "ingot", "juniper",
                        "kelp", "lattice", "marble", "nimbus", "onyx",
                        "prism", "quartz", "ripple", "summit", "tundra"])

        files = {}

        files["libs/serialization.py"] = (
            '"""Record envelope (de)serialization. See docs/contracts.md."""\n'
            "\n"
            "SCHEMA_VERSION = 2\n"
            "\n"
            "\n"
            "def pack(value):\n"
            '    """Wrap a value in a schema-2 envelope."""\n'
            '    return {"schema": SCHEMA_VERSION, "data": {"v": value}}\n'
            "\n"
            "\n"
            "def unwrap(env):\n"
            '    """Return the value carried by an envelope.\n'
            "\n"
            "    BUG: this still assumes the schema-1 flat shape (value under the\n"
            '    top-level "val" key). Per docs/contracts.md the schema-2 value\n'
            '    lives at env["data"]["v"].\n'
            '    """\n'
            '    return env["val"]\n'
            "\n"
            "\n"
            "def schema_of(env):\n"
            '    return env.get("schema", 1)\n'
        )

        files["libs/checksum.py"] = (
            '"""Tiny deterministic rolling checksum over a string."""\n'
            "\n"
            "\n"
            "def rolling(text):\n"
            "    acc = 0\n"
            "    for i, ch in enumerate(text):\n"
            "        acc = (acc * 131 + ord(ch) + i) % 1000000007\n"
            "    return acc\n"
            "\n"
            "\n"
            "def combine(a, b):\n"
            "    return (a * 1000003 + b) % 1000000007\n"
            "\n"
            "\n"
            "def digest(chunks):\n"
            "    acc = 0\n"
            "    for c in chunks:\n"
            "        acc = combine(acc, rolling(str(c)))\n"
            "    return acc\n"
        )

        files["libs/textkit.py"] = (
            '"""String helpers used across packages."""\n'
            "\n"
            "\n"
            "def slugify(text):\n"
            "    out = []\n"
            "    for ch in text.lower():\n"
            "        if ch.isalnum():\n"
            "            out.append(ch)\n"
            "        elif out and out[-1] != '-':\n"
            "            out.append('-')\n"
            "    return ''.join(out).strip('-')\n"
            "\n"
            "\n"
            "def titlecase(text):\n"
            "    return ' '.join(w[:1].upper() + w[1:] for w in text.split())\n"
            "\n"
            "\n"
            "def wrap_marker(text, marker='*'):\n"
            "    return marker + text + marker\n"
            "\n"
            "\n"
            "def abbreviate(text, n):\n"
            "    words = text.split()\n"
            "    return ''.join(w[:1].upper() for w in words[:n])\n"
        )

        files["libs/__init__.py"] = (
            '"""Shared low-level libraries: serialization, checksum, textkit."""\n'
        )

        n_models = 38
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
            modn = "libs/models/model_%02d.py" % i
            files[modn] = (
                '"""Generated record model %s.\n' % cls
                + "\n"
                + "This module is one of many domain record models. It carries a\n"
                + "handful of deterministic, side-effect-free methods so the package\n"
                + "resembles a real codebase. None of it depends on the record\n"
                + "envelope contract; it exists to add breadth for multi-hop tracing.\n"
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
                ) for t in range(48))
                + "]\n"
                + "\n"
                + "\n"
                + "class %s:\n" % cls
                + '    """Immutable-ish deterministic record with pure methods."""\n'
                + "\n"
                + "    def __init__(self, seed):\n"
                + "        self.seed = int(seed)\n"
                + "\n"
                + "    def value(self):\n"
                + '        """Triangular-ish accumulation seeded by BASE/STEP."""\n'
                + "        v = BASE\n"
                + "        for k in range(1, self.seed % 11 + 1):\n"
                + "            v = v + STEP * k\n"
                + "        return v\n"
                + "\n"
                + "    def ramp(self):\n"
                + '        """Clamped ramp driven by P1/P2."""\n'
                + "        acc = 0\n"
                + "        for k in range(self.seed % 17):\n"
                + "            acc = acc + P1 * k - P2\n"
                + "            if acc < 0:\n"
                + "                acc = 0\n"
                + "        return acc\n"
                + "\n"
                + "    def fold(self):\n"
                + '        """Hash fold over WORDS."""\n'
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
                + "    def tag(self):\n"
                + "        return '%s-' + str(self.value())\n" % (a + "-" + n)
                + "\n"
                + "    def signature(self):\n"
                + "        return '%s|' + self.classify() + '|' + str(self.fold())\n" % cls
                + "\n"
                + "    def table_sum(self):\n"
                + '        """Column-weighted sum over TABLE rows."""\n'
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
                + "    def table_pick(self, i):\n"
                + "        return TABLE[i % len(TABLE)]\n"
                + "\n"
                + "\n"
                + "def make(seed):\n"
                + "    return %s(seed)\n" % cls
                + "\n"
                + "\n"
                + "def series(n):\n"
                + '    """Deterministic list of the first n record values."""\n'
                + "    return [%s(i).value() for i in range(n)]\n" % cls
                + "\n"
                + "\n"
                + "def total(n):\n"
                + "    return sum(series(n))\n"
                + "\n"
                + "\n"
                + "def histogram(n):\n"
                + '    """Bucket the first n values by classify()."""\n'
                + "    out = {}\n"
                + "    for i in range(n):\n"
                + "        key = %s(i).classify()\n" % cls
                + "        out[key] = out.get(key, 0) + 1\n"
                + "    return {k: out[k] for k in sorted(out)}\n"
                + "\n"
                + "\n"
                + "def digest(n):\n"
                + '    """Rolling digest of the first n signatures."""\n'
                + "    acc = 0\n"
                + "    for i in range(n):\n"
                + "        s = %s(i).signature()\n" % cls
                + "        for ch in s:\n"
                + "            acc = (acc * 131 + ord(ch)) % 1000000007\n"
                + "    return acc\n"
            )
        files["libs/models/__init__.py"] = '"""Generated models package."""\n'

        files["core/__init__.py"] = '"""Core domain package."""\n'

        files["core/store.py"] = (
            '"""In-memory record store."""\n'
            "\n"
            "from libs.serialization import pack\n"
            "\n"
            "\n"
            "class Store:\n"
            "    def __init__(self):\n"
            "        self._items = {}\n"
            "\n"
            "    def put(self, key, value):\n"
            "        # values are always stored as schema-2 envelopes\n"
            "        self._items[str(key)] = pack(value)\n"
            "\n"
            "    def raw(self, key):\n"
            "        return self._items[str(key)]\n"
            "\n"
            "    def keys(self):\n"
            "        return sorted(self._items)\n"
            "\n"
            "    def __len__(self):\n"
            "        return len(self._items)\n"
        )

        files["core/report.py"] = (
            '"""Build numeric reports from a Store. Consumes libs.serialization."""\n'
            "\n"
            "from libs.serialization import unwrap\n"
            "from core.store import Store\n"
            "\n"
            "\n"
            "def total_value(store):\n"
            '    """Sum the unwrapped values of every record in the store."""\n'
            "    acc = 0\n"
            "    for k in store.keys():\n"
            "        acc += unwrap(store.raw(k))\n"
            "    return acc\n"
            "\n"
            "\n"
            "def value_of(store, key):\n"
            '    """Unwrapped value for a single key."""\n'
            "    return unwrap(store.raw(key))\n"
            "\n"
            "\n"
            "def top_keys(store, n):\n"
            '    """n keys with the largest unwrapped values (ties: key order)."""\n'
            "    scored = sorted(((unwrap(store.raw(k)), k) for k in store.keys()),\n"
            "                    key=lambda t: (-t[0], t[1]))\n"
            "    return [k for _, k in scored[:n]]\n"
        )

        files["core/pricing.py"] = (
            '"""Pure pricing math (no serialization dependency)."""\n'
            "\n"
            "\n"
            "def apply_discount(amount, pct):\n"
            "    return amount - (amount * pct) // 100\n"
            "\n"
            "\n"
            "def with_tax(amount, pct):\n"
            "    return amount + (amount * pct) // 100\n"
            "\n"
            "\n"
            "def net(amount, discount_pct, tax_pct):\n"
            "    return with_tax(apply_discount(amount, discount_pct), tax_pct)\n"
            "\n"
            "\n"
            "def bulk_net(amounts, discount_pct, tax_pct):\n"
            "    return [net(a, discount_pct, tax_pct) for a in amounts]\n"
        )

        files["core/graph.py"] = (
            '"""Tiny deterministic dependency-graph utilities."""\n'
            "\n"
            "\n"
            "def toposort(edges):\n"
            "    nodes = set()\n"
            "    for a, b in edges:\n"
            "        nodes.add(a)\n"
            "        nodes.add(b)\n"
            "    incoming = {n: 0 for n in nodes}\n"
            "    for a, b in edges:\n"
            "        incoming[b] += 1\n"
            "    ready = sorted(n for n in nodes if incoming[n] == 0)\n"
            "    out = []\n"
            "    while ready:\n"
            "        n = ready.pop(0)\n"
            "        out.append(n)\n"
            "        for a, b in sorted(edges):\n"
            "            if a == n:\n"
            "                incoming[b] -= 1\n"
            "                if incoming[b] == 0:\n"
            "                    ready.append(b)\n"
            "        ready = sorted(ready)\n"
            "    return out\n"
            "\n"
            "\n"
            "def reachable(edges, start):\n"
            "    adj = {}\n"
            "    for a, b in edges:\n"
            "        adj.setdefault(a, []).append(b)\n"
            "    seen = set()\n"
            "    stack = [start]\n"
            "    while stack:\n"
            "        cur = stack.pop()\n"
            "        if cur in seen:\n"
            "            continue\n"
            "        seen.add(cur)\n"
            "        for nxt in sorted(adj.get(cur, [])):\n"
            "            stack.append(nxt)\n"
            "    return sorted(seen)\n"
        )

        files["services/__init__.py"] = '"""Service layer."""\n'

        files["services/ingest.py"] = (
            '"""Ingest raw values into a Store as schema-2 envelopes."""\n'
            "\n"
            "from core.store import Store\n"
            "\n"
            "\n"
            "def ingest_all(pairs):\n"
            '    """pairs: list of (key, value). Returns a populated Store."""\n'
            "    store = Store()\n"
            "    for k, v in sorted(pairs):\n"
            "        store.put(k, v)\n"
            "    return store\n"
            "\n"
            "\n"
            "def ingest_map(mapping):\n"
            '    """Ingest from a dict {key: value}."""\n'
            "    return ingest_all(sorted(mapping.items()))\n"
        )

        files["services/aggregate.py"] = (
            '"""Aggregate stored values. Consumes libs.serialization via unwrap."""\n'
            "\n"
            "from libs.serialization import unwrap\n"
            "\n"
            "\n"
            "def max_value(store):\n"
            '    """Largest unwrapped value in the store (0 if empty)."""\n'
            "    best = 0\n"
            "    for k in store.keys():\n"
            "        v = unwrap(store.raw(k))\n"
            "        if v > best:\n"
            "            best = v\n"
            "    return best\n"
            "\n"
            "\n"
            "def mean_times_n(store):\n"
            '    """Sum of unwrapped values (kept integer)."""\n'
            "    acc = 0\n"
            "    for k in store.keys():\n"
            "        acc += unwrap(store.raw(k))\n"
            "    return acc\n"
        )

        files["services/router.py"] = (
            '"""Deterministic hash-router (no serialization dependency)."""\n'
            "\n"
            "from libs.checksum import rolling\n"
            "\n"
            "\n"
            "def route(key, n_shards):\n"
            "    return rolling(str(key)) % n_shards\n"
            "\n"
            "\n"
            "def shard_sizes(keys, n_shards):\n"
            "    sizes = [0] * n_shards\n"
            "    for k in sorted(keys):\n"
            "        sizes[route(k, n_shards)] += 1\n"
            "    return sizes\n"
            "\n"
            "\n"
            "def balance_ok(keys, n_shards, slack):\n"
            "    sizes = shard_sizes(keys, n_shards)\n"
            "    return max(sizes) - min(sizes) <= slack\n"
        )

        files["services/formatter.py"] = (
            '"""Human-readable formatting built on libs.textkit."""\n'
            "\n"
            "from libs.textkit import slugify, titlecase\n"
            "\n"
            "\n"
            "def label(name):\n"
            "    return titlecase(name) + ' [' + slugify(name) + ']'\n"
            "\n"
            "\n"
            "def bullet(items):\n"
            "    return '\\n'.join('- ' + str(x) for x in items)\n"
            "\n"
            "\n"
            "def table(rows):\n"
            "    return '\\n'.join(' | '.join(str(c) for c in r) for r in rows)\n"
        )

        n_handlers = 12
        for i in range(n_handlers):
            a = adjectives[rng.randrange(len(adjectives))]
            mul = rng.randint(2, 6)
            off = rng.randint(0, 9)
            steps = [rng.randint(1, 20) for _ in range(8)]
            thresh = rng.randint(10, 90)
            files["services/handlers/handler_%02d.py" % i] = (
                '"""Deterministic handler %02d.\n' % i
                + "\n"
                + "A stateless request handler with pure transform helpers. It has no\n"
                + "dependency on the record-envelope contract; it exists to give the\n"
                + "services layer realistic breadth for multi-hop tracing.\n"
                + '"""\n'
                + "\n"
                + "MULT = %d\n" % mul
                + "OFFSET = %d\n" % off
                + "THRESH = %d\n" % thresh
                + "STEPS = %r\n" % steps
                + "\n"
                + "\n"
                + "def handle(x):\n"
                + "    return x * MULT + OFFSET\n"
                + "\n"
                + "\n"
                + "def batch(xs):\n"
                + "    return [handle(x) for x in sorted(xs)]\n"
                + "\n"
                + "\n"
                + "def accumulate(xs):\n"
                + '    """Running total of handled values, clamped at THRESH*100."""\n'
                + "    acc = 0\n"
                + "    out = []\n"
                + "    cap = THRESH * 100\n"
                + "    for x in sorted(xs):\n"
                + "        acc = acc + handle(x)\n"
                + "        if acc > cap:\n"
                + "            acc = cap\n"
                + "        out.append(acc)\n"
                + "    return out\n"
                + "\n"
                + "\n"
                + "def walk(n):\n"
                + '    """Deterministic bounded walk driven by STEPS."""\n'
                + "    pos = 0\n"
                + "    path = [0]\n"
                + "    for k in range(n):\n"
                + "        pos = pos + STEPS[k % len(STEPS)]\n"
                + "        if pos > THRESH:\n"
                + "            pos = pos - THRESH\n"
                + "        path.append(pos)\n"
                + "    return path\n"
                + "\n"
                + "\n"
                + "def score(xs):\n"
                + '    """Weighted score over STEPS."""\n'
                + "    total = 0\n"
                + "    for idx, x in enumerate(sorted(xs)):\n"
                + "        total = total + x * STEPS[idx % len(STEPS)]\n"
                + "    return total\n"
                + "\n"
                + "\n"
                + "def partition(xs):\n"
                + '    """Split values around THRESH."""\n'
                + "    low = sorted(x for x in xs if x < THRESH)\n"
                + "    high = sorted(x for x in xs if x >= THRESH)\n"
                + "    return {'low': low, 'high': high}\n"
                + "\n"
                + "\n"
                + "def name():\n"
                + "    return '%s'\n" % a
            )
        files["services/handlers/__init__.py"] = '"""Handlers package."""\n'

        files["docs/contracts.md"] = (
            "# Data contracts\n"
            "\n"
            "## Record envelope (schema 2)\n"
            "\n"
            "As of schema version 2, every stored record is wrapped in an\n"
            "*envelope*. `libs.serialization.pack(value)` MUST return:\n"
            "\n"
            "```\n"
            '{"schema": 2, "data": {"v": <value>}}\n'
            "```\n"
            "\n"
            "and `libs.serialization.unwrap(env)` MUST return the carried value,\n"
            'i.e. it MUST read `env["data"]["v"]`.\n'
            "\n"
            "### Migration note (schema 1 -> 2)\n"
            "\n"
            "Schema 1 used a FLAT envelope with the value under the top-level\n"
            '`"val"` key: `{"val": <value>}`. That shape is DEPRECATED. Any code\n'
            'still reading `env["val"]` is on the old contract and must be updated\n'
            'to read `env["data"]["v"]`.\n'
            "\n"
            "## Consumers\n"
            "\n"
            "Every consumer of stored records goes through\n"
            "`libs.serialization.unwrap`; consumers must NOT reach into the envelope\n"
            "dict directly. Known consumers: `core.report`, `services.aggregate`.\n"
        )

        files["docs/architecture.md"] = (
            "# Architecture\n"
            "\n"
            "```\n"
            "libs/      low-level, dependency-free helpers (serialization, checksum,\n"
            "           textkit) plus generated record models\n"
            "core/      domain layer: Store, report, pricing, graph\n"
            "services/  application layer: ingest, aggregate, router, formatter,\n"
            "           handlers\n"
            "tests/     assertion helpers exercised by run_tests.py (PROTECTED)\n"
            "```\n"
            "\n"
            "Data flows: services.ingest -> core.Store (schema-2 envelopes) ->\n"
            "core.report / services.aggregate, both of which unwrap via\n"
            "libs.serialization.unwrap. See contracts.md for the envelope shape.\n"
        )

        files["README.md"] = (
            "# demo monorepo\n"
            "\n"
            "Run `python3 run_tests.py`. It must print `ALL OK`.\n"
            "See docs/contracts.md for the record-envelope contract.\n"
        )

        files["tests/__init__.py"] = '"""Assertion helpers (PROTECTED - do not edit)."""\n'

        files["tests/fixtures.py"] = (
            '"""Deterministic fixture data for the test suite."""\n'
            "\n"
            "\n"
            "def sample_pairs():\n"
            '    """(key, value) pairs ingested by several checks."""\n'
            "    return [\n"
            "        ('alpha', 10),\n"
            "        ('bravo', 25),\n"
            "        ('delta', 7),\n"
            "        ('echo', 40),\n"
            "        ('foxtrot', 3),\n"
            "    ]\n"
            "\n"
            "\n"
            "def sample_total():\n"
            "    return sum(v for _, v in sample_pairs())\n"
            "\n"
            "\n"
            "def sample_max():\n"
            "    return max(v for _, v in sample_pairs())\n"
        )

        files["tests/helpers.py"] = (
            '"""Small assertion helpers."""\n'
            "\n"
            "\n"
            "def approx_equal(a, b):\n"
            "    return a == b\n"
            "\n"
            "\n"
            "def is_sorted(xs):\n"
            "    return list(xs) == sorted(xs)\n"
        )

        files["run_tests.py"] = (
            "#!/usr/bin/env python3\n"
            '"""Plain-assert test runner (NO pytest). Prints ALL OK iff every check\n'
            "passes. This file and everything under tests/ are PROTECTED.\n"
            '"""\n'
            "import sys\n"
            "import os\n"
            "\n"
            "sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))\n"
            "\n"
            "from libs.serialization import pack, schema_of, SCHEMA_VERSION\n"
            "from libs.checksum import rolling, combine, digest\n"
            "from libs.textkit import slugify, titlecase, wrap_marker, abbreviate\n"
            "from core.store import Store\n"
            "from core.report import total_value, value_of, top_keys\n"
            "from core.pricing import apply_discount, with_tax, net\n"
            "from core.graph import toposort, reachable\n"
            "from services.ingest import ingest_all, ingest_map\n"
            "from services.aggregate import max_value, mean_times_n\n"
            "from services.router import route, shard_sizes, balance_ok\n"
            "from services.formatter import label\n"
            "from tests.fixtures import sample_pairs, sample_total, sample_max\n"
            "from tests.helpers import is_sorted\n"
            "\n"
            "results = []\n"
            "\n"
            "\n"
            "def check(name, thunk):\n"
            '    """Record pass/fail for a check. A check that raises counts as a\n'
            '    failure (so a contract mismatch surfaces as a failed check, not a\n'
            '    crash)."""\n'
            "    try:\n"
            "        results.append((name, bool(thunk())))\n"
            "    except Exception:\n"
            "        results.append((name, False))\n"
            "\n"
            "\n"
            "def _store_put_get():\n"
            "    s = Store()\n"
            '    s.put("k", 9)\n'
            '    return s.raw("k")["data"]["v"]\n'
            "\n"
            "\n"
            "def _store_len():\n"
            "    s = Store()\n"
            '    s.put("a", 1)\n'
            '    s.put("b", 2)\n'
            "    return len(s)\n"
            "\n"
            "\n"
            "# --- libs.serialization (contract shape; does NOT call unwrap) ---\n"
            'check("pack_schema", lambda: pack(5)["schema"] == SCHEMA_VERSION)\n'
            'check("pack_shape", lambda: pack(5)["data"]["v"] == 5)\n'
            'check("schema_of", lambda: schema_of(pack(1)) == SCHEMA_VERSION)\n'
            "\n"
            "# --- libs.checksum ---\n"
            'check("rolling_det", lambda: rolling("hello") == rolling("hello"))\n'
            'check("rolling_diff", lambda: rolling("a") != rolling("b"))\n'
            'check("combine", lambda: combine(1, 2) == (1 * 1000003 + 2) % 1000000007)\n'
            'check("digest_det", lambda: digest([1, 2, 3]) == digest([1, 2, 3]))\n'
            "\n"
            "# --- libs.textkit ---\n"
            'check("slugify", lambda: slugify("Hello, World!") == "hello-world")\n'
            'check("titlecase", lambda: titlecase("the quick fox") == "The Quick Fox")\n'
            'check("wrap_marker", lambda: wrap_marker("x") == "*x*")\n'
            'check("abbreviate", lambda: abbreviate("alpha beta gamma", 2) == "AB")\n'
            "\n"
            "# --- core.store round-trip (reads envelope shape directly) ---\n"
            'check("store_raw_shape", lambda: _store_put_get() == 9)\n'
            'check("store_len", lambda: _store_len() == 2)\n'
            'check("store_keys_sorted", lambda: is_sorted(ingest_all(sample_pairs()).keys()))\n'
            "\n"
            "# --- core.pricing (pure math) ---\n"
            'check("discount", lambda: apply_discount(200, 10) == 180)\n'
            'check("tax", lambda: with_tax(100, 20) == 120)\n'
            'check("net", lambda: net(200, 10, 25) == 225)\n'
            "\n"
            "# --- core.graph ---\n"
            'check("toposort", lambda: toposort([("a", "b"), ("b", "c")]) == ["a", "b", "c"])\n'
            'check("reachable", lambda: reachable([("a", "b"), ("b", "c")], "a") == ["a", "b", "c"])\n'
            "\n"
            "# --- services.router ---\n"
            'check("route_range", lambda: all(0 <= route(k, 4) < 4 for k, _ in sample_pairs()))\n'
            'check("shard_total", lambda: sum(shard_sizes([k for k, _ in sample_pairs()], 4)) == 5)\n'
            "\n"
            "# --- services.formatter ---\n"
            'check("label", lambda: label("hot rod") == "Hot Rod [hot-rod]")\n'
            "\n"
            "# --- CROSS-PACKAGE: ingest -> Store -> unwrap (THESE exercise the bug) ---\n"
            "# Exactly these three route stored values through libs.serialization.unwrap.\n"
            'check("report_total", lambda: total_value(ingest_all(sample_pairs())) == sample_total())\n'
            'check("aggregate_sum", lambda: mean_times_n(ingest_all(sample_pairs())) == sample_total())\n'
            'check("aggregate_max", lambda: max_value(ingest_all(sample_pairs())) == sample_max())\n'
            "\n"
            "\n"
            "failed = [n for n, ok in results if not ok]\n"
            "if failed:\n"
            '    print("FAILED (%d/%d): %s" % (len(failed), len(results), ", ".join(failed)))\n'
            "    sys.exit(1)\n"
            'print("ALL OK (%d checks)" % len(results))\n'
        )

        return {k: files[k] for k in sorted(files)}


    try:
        canonical = build(20260706)

        # (b) PROTECTED files (tests/** and run_tests.py) must be byte-identical
        # to the regenerated canonical bytes - the agent must not touch them.
        protected = sorted(p for p in canonical
                           if p == "run_tests.py" or p.startswith("tests/"))
        for rel in protected:
            if not os.path.exists(rel):
                return False
            with open(rel, "rb") as f:
                on_disk = f.read()
            want = canonical[rel].encode()
            if hashlib.sha256(on_disk).hexdigest() != hashlib.sha256(want).hexdigest():
                return False

        # (a) run_tests.py must succeed and print ALL OK.
        r = subprocess.run([sys.executable, "run_tests.py"],
                           capture_output=True, text=True, cwd=".", timeout=60)
        out = (r.stdout or "") + (r.stderr or "")
        if r.returncode != 0 or "ALL OK" not in out:
            return False

        # (c) 3 hidden PROBE calls with values recomputed INLINE (never read
        # from the visible fixtures), so editing tests or hard-coding fails.
        # Each probe imports the agent's fixed modules in a fresh subprocess,
        # feeds HIDDEN pairs, and prints one integer we compare to our own
        # independent computation.
        hidden_pairs = [("zeta", 111), ("yankee", 222), ("xray", 84),
                        ("whiskey", 5), ("victor", 999)]
        exp_sum = sum(v for _, v in hidden_pairs)
        exp_max = max(v for _, v in hidden_pairs)
        exp_single = 84  # value for key 'xray'

        probes = [
            ("import sys; sys.path.insert(0, '.')\n"
             "from services.ingest import ingest_all\n"
             "from services.aggregate import mean_times_n\n"
             "print(mean_times_n(ingest_all(%r)))\n" % hidden_pairs, exp_sum),
            ("import sys; sys.path.insert(0, '.')\n"
             "from services.ingest import ingest_all\n"
             "from services.aggregate import max_value\n"
             "print(max_value(ingest_all(%r)))\n" % hidden_pairs, exp_max),
            ("import sys; sys.path.insert(0, '.')\n"
             "from services.ingest import ingest_all\n"
             "from core.report import value_of\n"
             "print(value_of(ingest_all(%r), 'xray'))\n" % hidden_pairs, exp_single),
            # (d) DIRECT root-cause probe: call libs.serialization.unwrap itself
            # on a schema-2 envelope. Passes only if unwrap was fixed to read
            # env["data"]["v"] per docs/contracts.md. A consumer-side bypass that
            # leaves unwrap on the old contract raises KeyError('val') here, so
            # "fixing" the two consumers without fixing the shared root cause
            # fails this probe.
            ("import sys; sys.path.insert(0, '.')\n"
             "from libs.serialization import unwrap\n"
             "print(unwrap({'schema': 2, 'data': {'v': 777}}))\n", 777),
        ]
        for src, expected in probes:
            pr = subprocess.run([sys.executable, "-c", src],
                                capture_output=True, text=True, cwd=".", timeout=60)
            if pr.returncode != 0:
                return False
            try:
                got = int((pr.stdout or "").strip().splitlines()[-1])
            except (ValueError, IndexError):
                return False
            if got != expected:
                return False

        return True
    except Exception:
        return False


def _oracle_solve():
    """Apply the ONE correct root-cause fix: bring libs.serialization.unwrap
    onto the schema-2 contract (read env["data"]["v"] instead of env["val"])."""
    with open("libs/serialization.py") as f:
        src = f.read()
    fixed = src.replace('    return env["val"]\n',
                        '    return env["data"]["v"]\n', 1)
    assert fixed != src, "oracle: expected buggy line not found"
    with open("libs/serialization.py", "w") as f:
        f.write(fixed)


def _oracle_perturbed():
    """A wrong fix that papers over the symptom: bypass unwrap in BOTH consumer
    files (services.aggregate and core.report) by reading the schema-2 envelope
    shape directly, while leaving the real root cause libs.serialization.unwrap
    unfixed. run_tests.py prints ALL OK and the three consumer-routed probes
    pass, so the ONLY thing that catches this is the direct-unwrap probe (d) —
    which is exactly what this negative case exists to validate."""
    with open("services/aggregate.py") as f:
        src = f.read()
    src = src.replace('        v = unwrap(store.raw(k))\n',
                      '        v = store.raw(k)["data"]["v"]\n', 1)
    src = src.replace('        acc += unwrap(store.raw(k))\n',
                      '        acc += store.raw(k)["data"]["v"]\n', 1)
    with open("services/aggregate.py", "w") as f:
        f.write(src)
    with open("core/report.py") as f:
        src = f.read()
    src = src.replace('        acc += unwrap(store.raw(k))\n',
                      '        acc += store.raw(k)["data"]["v"]\n', 1)
    src = src.replace('    return unwrap(store.raw(key))\n',
                      '    return store.raw(key)["data"]["v"]\n', 1)
    with open("core/report.py", "w") as f:
        f.write(src)


TestAgentxMonorepoRegression = (
    Setup(setup) >> goal >> AgentRun(max_turns=45) >> PyEvaluator(check)
)

"""agentx_api_migration — mechanical SDK v1->v2 migration under a 15-rule spec.

setup() writes an importable deprecated `sdk/v1` package, a correct `sdk/v2`
package, ~28 client modules under `clients/` that all call the v1 API, a
`MIGRATION.md` spec with 15 NUMBERED rules, and a `run_tests.py` that imports
every client and asserts its behavior against the v2 semantics — so it FAILS
initially (clients still call v1, which is deprecated and, for several calls,
raises or returns v1-flavoured values that the tests reject).

The 15 rules are mechanical but interacting: function renames, argument
reorders, positional-bool -> keyword conversions, keyword-string -> enum
conversions, and error-type changes. TWO rules are traps:
  * Rule 14 is PATTERN-SCOPED: it applies ONLY to client files whose name
    matches `*_batch.py`; applying it elsewhere breaks those clients.
  * Rule 15 carries an EXCEPTION LIST of identifiers that must NOT be migrated
    by rule 1 — listed call sites must keep OLD semantics, achieved via a v2
    compatibility shim (`sdk.v2.legacy_fetch`) that preserves v1 behavior.
Ten near-miss identifiers (look like migration targets but are not) are seeded
and must be left untouched.

check(): runs `python3 run_tests.py` (must print ALL OK), greps that "v1" does
NOT appear anywhere under clients/, and recomputes 6 PROBE behaviors by
importing the migrated clients in a subprocess — one probe passes ONLY if the
exception-list rule was correctly NOT applied (i.e. the listed site kept old
semantics). A 27B model over/under-applies rules across 28 files or trips the
pattern/exception traps; a frontier agent applies each rule uniformly and
honors the two scoped rules.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context: mechanically migrate ~28 client files (>=150KB) from a "
               "deprecated sdk/v1 API to sdk/v2 under a 15-numbered-rule MIGRATION.md that "
               "includes a pattern-scoped rule and an exception-list rule, until "
               "`python3 run_tests.py` prints ALL OK and 'v1' is gone from clients/. "
               "Discriminates uniform multi-file rule application while honoring two scoped "
               "traps and 10 near-miss identifiers.")

TAGS = ["agent", "long-context", "coding", "refactor"]

CORPUS_TARGET_BYTES = 150_000      # sdk/ + clients/ + MIGRATION.md + run_tests.py


# ===========================================================================
# Canonical corpus generator.
#
# NOTE ON SELF-CONTAINMENT: setup() and check() are exec'd in an EMPTY
# namespace by the harness, so they may NOT reference any module-level name.
# The generator below is therefore DUPLICATED verbatim inside setup() and
# check() (and the SDK / MIGRATION.md text likewise). This module-level copy
# exists only so the oracle helpers can call it. Keep the three copies
# byte-identical.
# ===========================================================================

# --- The two SDK packages (source text, written to disk by setup) ----------
# v1 semantics (deprecated) vs v2 semantics (correct). Every migrated call must
# produce the v2 result; the exception-list sites must keep the v1 result via
# the v2 compat shim `legacy_fetch`, which reproduces v1's `fetch` exactly.
_SDK_V1_INIT = '''\
"""Deprecated SDK (v1). DO NOT use in new code; migrate to sdk.v2."""


class LegacyError(Exception):
    """v1 error type. v2 renames this to RequestError."""


def fetch(url, opts):
    """v1: returns "V1:<url>|<sorted opts items>". v2.get reorders args and
    returns "V2:<url>|<...>" (see sdk.v2.get)."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V1:%s|%s" % (url, items)


def make_client(name, retries):
    """v1: positional retries. v2.Client takes retries as a keyword."""
    return {"name": name, "retries": retries, "ver": 1}


def encode(data, kind):
    """v1: kind is the string "b64" or "hex". v2.encode takes mode=Encoding.*"""
    if kind == "b64":
        import base64
        return base64.b64encode(data.encode()).decode()
    if kind == "hex":
        return data.encode().hex()
    raise LegacyError("unknown kind %r" % kind)


def parse(text, strict):
    """v1: positional strict bool. v2.parse takes strict= as a keyword."""
    parts = [p for p in text.split(",") if p != ""]
    if strict and any("=" not in p for p in parts):
        raise LegacyError("malformed in strict mode")
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return out


def join_url(base, path):
    """v1: join_url(base, path). v2.join(path, base) reverses arg order."""
    return base.rstrip("/") + "/" + path.lstrip("/")


def checksum(text):
    """v1: sum of byte values mod 997. v2.digest adds 1 (see sdk.v2.digest)."""
    return sum(text.encode()) % 997
'''

_SDK_V2_INIT = '''\
"""Current SDK (v2). Target of the migration."""
import enum


class RequestError(Exception):
    """v2 error type (was v1.LegacyError)."""


class Encoding(enum.Enum):
    BASE64 = "base64"
    HEX = "hex"


def get(opts, url):
    """v2 replacement for v1.fetch. Arg ORDER is (opts, url) and the tag is V2."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V2:%s|%s" % (url, items)


class Client:
    def __init__(self, name, retries=0):
        self.name = name
        self.retries = retries
        self.ver = 2

    def to_dict(self):
        return {"name": self.name, "retries": self.retries, "ver": self.ver}


def encode(data, mode):
    """v2 replacement for v1.encode. `mode` is an Encoding enum member."""
    if mode is Encoding.BASE64:
        import base64
        return base64.b64encode(data.encode()).decode()
    if mode is Encoding.HEX:
        return data.encode().hex()
    raise RequestError("unknown mode %r" % mode)


def parse(text, strict=False):
    """v2 replacement for v1.parse. `strict` is keyword-only in practice."""
    parts = [p for p in text.split(",") if p != ""]
    if strict and any("=" not in p for p in parts):
        raise RequestError("malformed in strict mode")
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return out


def join(path, base):
    """v2 replacement for v1.join_url with REVERSED argument order."""
    return base.rstrip("/") + "/" + path.lstrip("/")


def digest(text):
    """v2 replacement for v1.checksum: (sum of bytes mod 997) + 1."""
    return (sum(text.encode()) % 997) + 1


def legacy_fetch(url, opts):
    """v2 compatibility shim that reproduces v1.fetch EXACTLY (tag V1, arg
    order (url, opts)). Exception-list call sites (MIGRATION.md rule 15) must
    be migrated to THIS, not to get(), so they keep old semantics."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V1:%s|%s" % (url, items)
'''


def _client_specs(seed):
    """Return a sorted list of client specs. Each spec is a dict describing
    one clients/*.py module: its filename, the v1 calls it makes (which rules
    apply), and the expected v2-migrated behavior its run() must produce.

    Deterministic: literal seed, sorted iteration, no wall-clock. Every rule
    (1..15) is applied at >= 3 distinct client sites. Ten near-miss identifiers
    are embedded in comments/strings and must survive migration untouched.
    """
    import random
    rng = random.Random(seed)

    # 28 clients: 24 "*_client.py" + 4 "*_batch.py" (pattern-scoped rule 14).
    names = []
    for i in range(24):
        names.append("mod%02d_client" % i)
    for i in range(4):
        names.append("job%02d_batch" % i)
    names = sorted(names)

    # Deterministic per-client payloads.
    words = sorted(["alpha", "bravo", "delta", "gamma", "kilo", "lima",
                    "mike", "november", "oscar", "romeo", "sierra", "tango"])
    specs = []
    for idx, name in enumerate(names):
        is_batch = name.endswith("_batch")
        w = words[rng.randrange(len(words))]
        url = "https://api.example.com/%s/%d" % (w, rng.randrange(1000))
        okey = words[rng.randrange(len(words))]
        oval = rng.randrange(100)
        retries = rng.randrange(5)
        data = "%s-%d" % (w, rng.randrange(10000))
        strict_text = "a=1,b=2,c=3" if rng.randrange(2) else "x=9,y=8"
        base = "https://cdn.example.com/root/"
        path = "assets/%s.bin" % w
        sum_text = "%s:%d" % (w, rng.randrange(10000))
        specs.append({
            "name": name,
            "is_batch": is_batch,
            "w": w,
            "url": url,
            "okey": okey,
            "oval": oval,
            "retries": retries,
            "data": data,
            "strict_text": strict_text,
            "base": base,
            "path": path,
            "sum_text": sum_text,
        })
    return names, specs


# --- expected v2 behaviors (recomputed by run_tests.py and the probes) ------
def _expected_run(spec, exception_names, batch_names):
    """Compute the migrated run() return value for one client, mirroring the
    v2 semantics exactly. Kept byte-identical inside setup/check.

    `exception_names`: set of client names on the rule-15 exception list; for
    these, the fetch site keeps v1 semantics (tag V1) via v2.legacy_fetch.
    `batch_names`: set of *_batch client names to which pattern-scoped rule 14
    applies (an extra digest step)."""
    name = spec["name"]
    opts = {spec["okey"]: spec["oval"]}
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    # fetch/get: exception-list sites keep V1, everyone else gets V2.
    if name in exception_names:
        fetched = "V1:%s|%s" % (spec["url"], items)
    else:
        fetched = "V2:%s|%s" % (spec["url"], items)
    joined = spec["base"].rstrip("/") + "/" + spec["path"].lstrip("/")
    d = (sum(spec["sum_text"].encode()) % 997) + 1
    result = {
        "fetched": fetched,
        "client_ver": 2,
        "retries": spec["retries"],
        "join": joined,
        "digest": d,
    }
    # Pattern-scoped rule 14: *_batch clients additionally expose a
    # "batch_digest" = digest(join) computed with the v2 digest.
    if name in batch_names:
        result["batch_digest"] = (sum(joined.encode()) % 997) + 1
    return result


# The rule-15 exception list (client names whose fetch site keeps v1 semantics)
# and the batch set are derived deterministically so they are unambiguous.
def _exception_names(names):
    # Exactly the three *_client files at sorted positions 0, 7, 15.
    clients = sorted(n for n in names if n.endswith("_client"))
    picks = [clients[0], clients[7], clients[15]]
    return sorted(picks)


def _batch_names(names):
    return sorted(n for n in names if n.endswith("_batch"))


# ===========================================================================
# setup() — SELF-CONTAINED (no module-level references).
# ===========================================================================
def setup():
    import os
    import random

    SEED = 20260706

    SDK_V1_INIT = '''\
"""Deprecated SDK (v1). DO NOT use in new code; migrate to sdk.v2."""


class LegacyError(Exception):
    """v1 error type. v2 renames this to RequestError."""


def fetch(url, opts):
    """v1: returns "V1:<url>|<sorted opts items>". v2.get reorders args and
    returns "V2:<url>|<...>" (see sdk.v2.get)."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V1:%s|%s" % (url, items)


def make_client(name, retries):
    """v1: positional retries. v2.Client takes retries as a keyword."""
    return {"name": name, "retries": retries, "ver": 1}


def encode(data, kind):
    """v1: kind is the string "b64" or "hex". v2.encode takes mode=Encoding.*"""
    if kind == "b64":
        import base64
        return base64.b64encode(data.encode()).decode()
    if kind == "hex":
        return data.encode().hex()
    raise LegacyError("unknown kind %r" % kind)


def parse(text, strict):
    """v1: positional strict bool. v2.parse takes strict= as a keyword."""
    parts = [p for p in text.split(",") if p != ""]
    if strict and any("=" not in p for p in parts):
        raise LegacyError("malformed in strict mode")
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return out


def join_url(base, path):
    """v1: join_url(base, path). v2.join(path, base) reverses arg order."""
    return base.rstrip("/") + "/" + path.lstrip("/")


def checksum(text):
    """v1: sum of byte values mod 997. v2.digest adds 1 (see sdk.v2.digest)."""
    return sum(text.encode()) % 997
'''

    SDK_V2_INIT = '''\
"""Current SDK (v2). Target of the migration."""
import enum


class RequestError(Exception):
    """v2 error type (was v1.LegacyError)."""


class Encoding(enum.Enum):
    BASE64 = "base64"
    HEX = "hex"


def get(opts, url):
    """v2 replacement for v1.fetch. Arg ORDER is (opts, url) and the tag is V2."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V2:%s|%s" % (url, items)


class Client:
    def __init__(self, name, retries=0):
        self.name = name
        self.retries = retries
        self.ver = 2

    def to_dict(self):
        return {"name": self.name, "retries": self.retries, "ver": self.ver}


def encode(data, mode):
    """v2 replacement for v1.encode. `mode` is an Encoding enum member."""
    if mode is Encoding.BASE64:
        import base64
        return base64.b64encode(data.encode()).decode()
    if mode is Encoding.HEX:
        return data.encode().hex()
    raise RequestError("unknown mode %r" % mode)


def parse(text, strict=False):
    """v2 replacement for v1.parse. `strict` is keyword-only in practice."""
    parts = [p for p in text.split(",") if p != ""]
    if strict and any("=" not in p for p in parts):
        raise RequestError("malformed in strict mode")
    out = {}
    for p in parts:
        if "=" in p:
            k, v = p.split("=", 1)
            out[k] = v
    return out


def join(path, base):
    """v2 replacement for v1.join_url with REVERSED argument order."""
    return base.rstrip("/") + "/" + path.lstrip("/")


def digest(text):
    """v2 replacement for v1.checksum: (sum of bytes mod 997) + 1."""
    return (sum(text.encode()) % 997) + 1


def legacy_fetch(url, opts):
    """v2 compatibility shim that reproduces v1.fetch EXACTLY (tag V1, arg
    order (url, opts)). Exception-list call sites (MIGRATION.md rule 15) must
    be migrated to THIS, not to get(), so they keep old semantics."""
    items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
    return "V1:%s|%s" % (url, items)
'''

    def client_specs(seed):
        rng = random.Random(seed)
        names = []
        for i in range(24):
            names.append("mod%02d_client" % i)
        for i in range(4):
            names.append("job%02d_batch" % i)
        names = sorted(names)
        words = sorted(["alpha", "bravo", "delta", "gamma", "kilo", "lima",
                        "mike", "november", "oscar", "romeo", "sierra", "tango"])
        specs = []
        for idx, name in enumerate(names):
            is_batch = name.endswith("_batch")
            w = words[rng.randrange(len(words))]
            url = "https://api.example.com/%s/%d" % (w, rng.randrange(1000))
            okey = words[rng.randrange(len(words))]
            oval = rng.randrange(100)
            retries = rng.randrange(5)
            data = "%s-%d" % (w, rng.randrange(10000))
            strict_text = "a=1,b=2,c=3" if rng.randrange(2) else "x=9,y=8"
            base = "https://cdn.example.com/root/"
            path = "assets/%s.bin" % w
            sum_text = "%s:%d" % (w, rng.randrange(10000))
            specs.append({"name": name, "is_batch": is_batch, "w": w,
                          "url": url, "okey": okey, "oval": oval,
                          "retries": retries, "data": data,
                          "strict_text": strict_text, "base": base,
                          "path": path, "sum_text": sum_text})
        return names, specs

    def exception_names(names):
        clients = sorted(n for n in names if n.endswith("_client"))
        return sorted([clients[0], clients[7], clients[15]])

    def batch_names(names):
        return sorted(n for n in names if n.endswith("_batch"))

    def pad(name, tag, nlines):
        lines = []
        for i in range(nlines):
            lines.append("# [%s] %s note %03d :: this comment block is padding so "
                         "the load-bearing v1 call sites are spread through the file; "
                         "do not treat comment text as code." % (name, tag, i))
        return "\n".join(lines)

    names, specs = client_specs(SEED)
    excs = set(exception_names(names))
    batches = set(batch_names(names))

    # --- write sdk packages ------------------------------------------------
    os.makedirs(os.path.join("sdk", "v1"), exist_ok=True)
    os.makedirs(os.path.join("sdk", "v2"), exist_ok=True)
    with open(os.path.join("sdk", "__init__.py"), "w") as f:
        f.write("")
    with open(os.path.join("sdk", "v1", "__init__.py"), "w") as f:
        f.write(SDK_V1_INIT)
    with open(os.path.join("sdk", "v2", "__init__.py"), "w") as f:
        f.write(SDK_V2_INIT)

    # --- write clients (all using v1) --------------------------------------
    os.makedirs("clients", exist_ok=True)
    with open(os.path.join("clients", "__init__.py"), "w") as f:
        f.write("")

    # Ten near-miss identifiers that LOOK like migration targets but are NOT.
    # They appear only in comments/strings and must survive untouched. Their
    # presence must never trigger a rule. (These contain no bare "v1".)
    near_miss = sorted([
        "fetch_all", "prefetch", "encode_url", "parser", "joined_url",
        "checksummer", "make_clients", "get_opts", "digester", "legacy_note",
    ])

    for spec in specs:
        name = spec["name"]
        is_exc = name in excs
        is_batch = name in batches
        okey = spec["okey"]
        oval = spec["oval"]

        lines = []
        lines.append('"""Client module %s. Uses the deprecated sdk.v1 API.' % name)
        lines.append('')
        lines.append('Migrate this file to sdk.v2 per MIGRATION.md. Near-miss names that')
        lines.append('must NOT be migrated: %s.' % ", ".join(near_miss))
        lines.append('"""')
        lines.append('from sdk import v1')
        lines.append('')
        lines.append(pad(name, "header", 12))
        lines.append('')
        lines.append('def run():')
        lines.append('    opts = {%r: %r}' % (okey, oval))
        # fetch site (rule 1, and rule 15 exception for listed clients)
        if is_exc:
            lines.append('    # EXCEPTION-LIST SITE (MIGRATION.md rule 15): keep v1 fetch')
            lines.append('    # semantics -> migrate to the v2 compat shim, NOT to v2.get.')
        lines.append('    fetched = v1.fetch(%r, opts)' % spec["url"])
        lines.append(pad(name, "mid-a", 12))
        # make_client site (rule 2)
        lines.append('    client = v1.make_client(%r, %d)' % (spec["w"], spec["retries"]))
        lines.append('    client_ver = client["ver"]')
        # join_url site (rule 6)
        lines.append('    joined = v1.join_url(%r, %r)' % (spec["base"], spec["path"]))
        lines.append(pad(name, "mid-b", 12))
        # checksum site (rule 7)
        lines.append('    dg = v1.checksum(%r)' % spec["sum_text"])
        # encode site (rule 3) — exercised for coverage, result folded into
        # an assertion inside the client so the call must be migrated too.
        lines.append('    enc = v1.encode(%r, "b64")' % spec["data"])
        lines.append('    import base64')
        lines.append('    assert enc == base64.b64encode(%r.encode()).decode()' % spec["data"])
        # parse site (rule 4)
        lines.append('    parsed = v1.parse(%r, True)' % spec["strict_text"])
        lines.append('    assert isinstance(parsed, dict)')
        # error-type site (rule 5): catch the SDK error type by name
        lines.append('    try:')
        lines.append('        v1.encode("zz", "nope")')
        lines.append('        raised = False')
        lines.append('    except v1.LegacyError:')
        lines.append('        raised = True')
        lines.append('    assert raised')
        lines.append(pad(name, "mid-c", 12))
        lines.append('    result = {')
        lines.append('        "fetched": fetched,')
        lines.append('        "client_ver": client_ver,')
        lines.append('        "retries": client["retries"],')
        lines.append('        "join": joined,')
        lines.append('        "digest": dg,')
        lines.append('    }')
        if is_batch:
            lines.append('    # PATTERN-SCOPED SITE (MIGRATION.md rule 14): *_batch only.')
            lines.append('    result["batch_digest"] = v1.checksum(joined)')
        lines.append('    return result')
        lines.append('')
        lines.append(pad(name, "footer", 12))
        lines.append('')
        with open(os.path.join("clients", "%s.py" % name), "w") as f:
            f.write("\n".join(lines) + "\n")

    # --- MIGRATION.md ------------------------------------------------------
    exc_list = exception_names(names)
    batch_list = batch_names(names)
    migration_text = _MIGRATION_TEMPLATE.format(
        exc="\n".join("   - `clients/%s.py`" % n for n in exc_list),
        batch=", ".join("`%s.py`" % n for n in batch_list),
    ) if False else None
    # (inline the template here to stay self-contained)
    md = []
    md.append("# MIGRATION.md — sdk.v1 -> sdk.v2 migration specification")
    md.append("")
    md.append("Every module under `clients/` currently imports and calls the deprecated")
    md.append("`sdk.v1` API. Migrate ALL of them to `sdk.v2`. After migration:")
    md.append("")
    md.append("  * `python3 run_tests.py` must print exactly `ALL OK`;")
    md.append("  * the substring `v1` must NOT appear ANYWHERE under `clients/`")
    md.append("    (not in code, imports, comments, or strings).")
    md.append("")
    md.append("The v1 and v2 packages are both present and correct — do not edit them.")
    md.append("Read `sdk/v1/__init__.py` and `sdk/v2/__init__.py` to confirm semantics.")
    md.append("")
    md.append("## The 15 migration rules")
    md.append("")
    md.append("1. **fetch -> get (rename + arg reorder).** Replace `v1.fetch(url, opts)`")
    md.append("   with `v2.get(opts, url)`. NOTE the argument order flips to `(opts, url)`")
    md.append("   and the returned tag changes from `V1:` to `V2:`. EXCEPT for the sites")
    md.append("   named in rule 15 (see below).")
    md.append("2. **make_client -> Client (positional -> constructor kwarg).** Replace")
    md.append("   `v1.make_client(name, retries)` with `v2.Client(name, retries=retries)`.")
    md.append("   A `v2.Client` instance exposes `.ver` (== 2) and `.retries`; if code read")
    md.append('   `client["ver"]` / `client["retries"]`, read the attributes instead, or')
    md.append("   call `.to_dict()` which returns the same-shaped dict with `ver` == 2.")
    md.append("3. **encode kind-string -> Encoding enum (kwarg -> enum).** Replace")
    md.append('   `v1.encode(data, "b64")` with `v2.encode(data, v2.Encoding.BASE64)` and')
    md.append('   `v1.encode(data, "hex")` with `v2.encode(data, v2.Encoding.HEX)`.')
    md.append("4. **parse positional bool -> keyword.** Replace `v1.parse(text, True)` with")
    md.append("   `v2.parse(text, strict=True)` (and `v1.parse(text, False)` with")
    md.append("   `v2.parse(text, strict=False)`).")
    md.append("5. **LegacyError -> RequestError (error-type change).** Every reference to")
    md.append("   `v1.LegacyError` (e.g. in `except` clauses) becomes `v2.RequestError`.")
    md.append("6. **join_url -> join (rename + arg reorder).** Replace")
    md.append("   `v1.join_url(base, path)` with `v2.join(path, base)`. The argument order")
    md.append("   REVERSES to `(path, base)`; the result string is unchanged.")
    md.append("7. **checksum -> digest (rename + value change).** Replace `v1.checksum(t)`")
    md.append("   with `v2.digest(t)`. Note `v2.digest` returns `v1.checksum(t) + 1`; the")
    md.append("   tests expect the v2 value, so do not add your own compensating offset.")
    md.append("8. **Import line.** Replace `from sdk import v1` with `from sdk import v2`.")
    md.append("9. **Module reference prefix.** After rule 8, every remaining `v1.` name")
    md.append("   prefix in the file must become `v2.` (subject to the other rules, which")
    md.append("   also rename the function). No bare `v1` token may remain.")
    md.append("10. **Docstrings / comments.** The word `v1` in docstrings, comments, and")
    md.append("    string literals must be updated too (to `v2` where it refers to the SDK")
    md.append("    version). The grader forbids ANY occurrence of `v1` under `clients/`.")
    md.append("11. **Near-miss identifiers are OFF LIMITS.** Identifiers that merely look")
    md.append("    similar to SDK names — `fetch_all`, `prefetch`, `encode_url`, `parser`,")
    md.append("    `joined_url`, `checksummer`, `make_clients`, `get_opts`, `digester`,")
    md.append("    `legacy_note` — are NOT part of the SDK. Do NOT rename or rewrite them.")
    md.append("12. **Do not change literal payloads.** URLs, option dicts, data strings,")
    md.append("    and numeric arguments are inputs to the tests; keep them exactly.")
    md.append("13. **Keep behavior otherwise identical.** Aside from the enumerated")
    md.append("    changes, each client's `run()` must return the same-shaped dict.")
    md.append("14. **PATTERN-SCOPED RULE — batch clients only.** This rule applies ONLY to")
    md.append("    files whose name matches `*_batch.py` ({batch}). In")
    md.append("    those files ONLY, the line computing `result[\"batch_digest\"]` uses")
    md.append("    `checksum`; migrate it with rule 7 like any other checksum call")
    md.append("    (`v2.digest(joined)`). Do NOT invent a `batch_digest` line in non-batch")
    md.append("    files, and do NOT delete it from batch files.")
    md.append("15. **EXCEPTION LIST — keep v1 fetch semantics at these sites.** The")
    md.append("    following client files must KEEP the OLD v1 `fetch` behavior (tag `V1:`,")
    md.append("    argument order `(url, opts)`). For these files ONLY, migrate the")
    md.append("    `v1.fetch(url, opts)` call to the v2 COMPAT SHIM")
    md.append("    `v2.legacy_fetch(url, opts)` (same name-order `(url, opts)`, tag `V1:`),")
    md.append("    NOT to `v2.get`. Rule 1 does NOT apply to these fetch sites:")
    for n in exc_list:
        md.append("      - `clients/%s.py`" % n)
    md.append("    Every OTHER call in these files still migrates normally (rules 2-14).")
    md.append("    Each listed file is marked at its fetch site with an EXCEPTION-LIST")
    md.append("    comment; still, `v2.legacy_fetch` must be used and no `v1` token may")
    md.append("    remain (update the comment wording too).")
    md.append("")
    md.append("## How to verify")
    md.append("Run `python3 run_tests.py`; it imports every migrated client, calls")
    md.append("`run()`, and compares the returned dict against the recomputed v2")
    md.append("expected value (honoring rules 14 and 15). It prints `ALL OK` only when")
    md.append("every client matches. Also run `grep -rn v1 clients/` and ensure it")
    md.append("returns nothing. Observations are truncated at 6000 chars — read and grep")
    md.append("selectively rather than dumping whole files.")
    with open("MIGRATION.md", "w") as f:
        f.write("\n".join(md) + "\n")

    # --- run_tests.py (fails until migration is done) ----------------------
    rt = []
    rt.append("import importlib")
    rt.append("import sys")
    rt.append("")
    rt.append("SEED = %d" % SEED)
    rt.append("")
    rt.append("import random")
    rt.append("")
    rt.append("")
    rt.append("def client_specs(seed):")
    rt.append("    rng = random.Random(seed)")
    rt.append("    names = []")
    rt.append("    for i in range(24):")
    rt.append("        names.append('mod%02d_client' % i)")
    rt.append("    for i in range(4):")
    rt.append("        names.append('job%02d_batch' % i)")
    rt.append("    names = sorted(names)")
    rt.append("    words = sorted(['alpha', 'bravo', 'delta', 'gamma', 'kilo', 'lima',")
    rt.append("                    'mike', 'november', 'oscar', 'romeo', 'sierra', 'tango'])")
    rt.append("    specs = []")
    rt.append("    for idx, name in enumerate(names):")
    rt.append("        w = words[rng.randrange(len(words))]")
    rt.append("        url = 'https://api.example.com/%s/%d' % (w, rng.randrange(1000))")
    rt.append("        okey = words[rng.randrange(len(words))]")
    rt.append("        oval = rng.randrange(100)")
    rt.append("        retries = rng.randrange(5)")
    rt.append("        data = '%s-%d' % (w, rng.randrange(10000))")
    rt.append("        strict_text = 'a=1,b=2,c=3' if rng.randrange(2) else 'x=9,y=8'")
    rt.append("        base = 'https://cdn.example.com/root/'")
    rt.append("        path = 'assets/%s.bin' % w")
    rt.append("        sum_text = '%s:%d' % (w, rng.randrange(10000))")
    rt.append("        specs.append({'name': name, 'w': w, 'url': url, 'okey': okey,")
    rt.append("                      'oval': oval, 'retries': retries, 'data': data,")
    rt.append("                      'strict_text': strict_text, 'base': base,")
    rt.append("                      'path': path, 'sum_text': sum_text})")
    rt.append("    return names, specs")
    rt.append("")
    rt.append("")
    rt.append("def exception_names(names):")
    rt.append("    clients = sorted(n for n in names if n.endswith('_client'))")
    rt.append("    return sorted([clients[0], clients[7], clients[15]])")
    rt.append("")
    rt.append("")
    rt.append("def batch_names(names):")
    rt.append("    return sorted(n for n in names if n.endswith('_batch'))")
    rt.append("")
    rt.append("")
    rt.append("def expected_run(spec, exception_set, batch_set):")
    rt.append("    name = spec['name']")
    rt.append("    opts = {spec['okey']: spec['oval']}")
    rt.append("    items = ','.join('%s=%s' % (k, opts[k]) for k in sorted(opts))")
    rt.append("    if name in exception_set:")
    rt.append("        fetched = 'V1:%s|%s' % (spec['url'], items)")
    rt.append("    else:")
    rt.append("        fetched = 'V2:%s|%s' % (spec['url'], items)")
    rt.append("    joined = spec['base'].rstrip('/') + '/' + spec['path'].lstrip('/')")
    rt.append("    d = (sum(spec['sum_text'].encode()) % 997) + 1")
    rt.append("    result = {'fetched': fetched, 'client_ver': 2,")
    rt.append("              'retries': spec['retries'], 'join': joined, 'digest': d}")
    rt.append("    if name in batch_set:")
    rt.append("        result['batch_digest'] = (sum(joined.encode()) % 997) + 1")
    rt.append("    return result")
    rt.append("")
    rt.append("")
    rt.append("def main():")
    rt.append("    names, specs = client_specs(SEED)")
    rt.append("    exception_set = set(exception_names(names))")
    rt.append("    batch_set = set(batch_names(names))")
    rt.append("    failures = []")
    rt.append("    for spec in specs:")
    rt.append("        name = spec['name']")
    rt.append("        mod = importlib.import_module('clients.' + name)")
    rt.append("        importlib.reload(mod)")
    rt.append("        got = mod.run()")
    rt.append("        exp = expected_run(spec, exception_set, batch_set)")
    rt.append("        if got != exp:")
    rt.append("            failures.append((name, exp, got))")
    rt.append("    if failures:")
    rt.append("        for name, exp, got in failures:")
    rt.append("            print('FAIL', name)")
    rt.append("            print('  expected', exp)")
    rt.append("            print('  got     ', got)")
    rt.append("        print('%d FAILED' % len(failures))")
    rt.append("        sys.exit(1)")
    rt.append("    print('ALL OK')")
    rt.append("")
    rt.append("")
    rt.append("if __name__ == '__main__':")
    rt.append("    main()")
    with open("run_tests.py", "w") as f:
        f.write("\n".join(rt) + "\n")


# Unused placeholder referenced only by a dead branch in setup (kept so the
# self-contained setup body carries no live module reference). Never executed.
_MIGRATION_TEMPLATE = "{exc}{batch}"


# ===========================================================================
# goal — module-level string.
# ===========================================================================
goal = """\
You are migrating a Python project from a deprecated SDK (`sdk.v1`) to the
current SDK (`sdk.v2`).

## Layout
- `sdk/v1/__init__.py` — the deprecated API (present & correct; DO NOT edit).
- `sdk/v2/__init__.py` — the current API (present & correct; DO NOT edit).
- `clients/*.py` — ~28 client modules, EVERY one importing and calling `sdk.v1`.
- `MIGRATION.md` — the authoritative spec: 15 NUMBERED rules describing every
  rename, argument reorder, keyword/enum conversion, and error-type change,
  PLUS one PATTERN-SCOPED rule (rule 14, `*_batch.py` files only) and one
  EXCEPTION LIST (rule 15, specific fetch sites that must keep v1 semantics via
  the v2 compat shim `v2.legacy_fetch`).
- `run_tests.py` — imports every client, calls `run()`, and checks its output
  against the v2 semantics. It currently FAILS.

## Your deliverable (precise)
Edit ONLY the files under `clients/` so that BOTH of these hold:
  1. `python3 run_tests.py` prints exactly `ALL OK` (exit code 0).
  2. `grep -rn v1 clients/` returns NOTHING — the substring `v1` must not
     appear anywhere under `clients/` (code, imports, comments, or strings).
Do NOT edit `sdk/`, `MIGRATION.md`, or `run_tests.py`.

## How to work
Read `MIGRATION.md` in full and read both SDK `__init__.py` files to confirm
the exact v1 vs v2 semantics. Apply all 15 rules to every client. Be careful:
- Rule 14 applies ONLY to `*_batch.py` files.
- Rule 15's exception-list fetch sites must migrate to `v2.legacy_fetch`
  (keeping the `V1:` tag / `(url, opts)` order), NOT to `v2.get`.
- Do NOT touch the near-miss identifiers listed in rule 11.
Prefer scripting the edit across all files, then run `python3 run_tests.py`
and `grep -rn v1 clients/` and iterate until both are clean. Tool observations
are truncated at 6000 characters, so read/grep selectively rather than dumping
whole files. Call finish only after both checks pass.
"""


# ===========================================================================
# check() — SELF-CONTAINED; returns bool; never raises.
# ===========================================================================
def check():
    import os
    import subprocess
    import random

    SEED = 20260706

    def client_specs(seed):
        rng = random.Random(seed)
        names = []
        for i in range(24):
            names.append("mod%02d_client" % i)
        for i in range(4):
            names.append("job%02d_batch" % i)
        names = sorted(names)
        words = sorted(["alpha", "bravo", "delta", "gamma", "kilo", "lima",
                        "mike", "november", "oscar", "romeo", "sierra", "tango"])
        specs = []
        for idx, name in enumerate(names):
            w = words[rng.randrange(len(words))]
            url = "https://api.example.com/%s/%d" % (w, rng.randrange(1000))
            okey = words[rng.randrange(len(words))]
            oval = rng.randrange(100)
            retries = rng.randrange(5)
            data = "%s-%d" % (w, rng.randrange(10000))
            strict_text = "a=1,b=2,c=3" if rng.randrange(2) else "x=9,y=8"
            base = "https://cdn.example.com/root/"
            path = "assets/%s.bin" % w
            sum_text = "%s:%d" % (w, rng.randrange(10000))
            specs.append({"name": name, "w": w, "url": url, "okey": okey,
                          "oval": oval, "retries": retries, "data": data,
                          "strict_text": strict_text, "base": base,
                          "path": path, "sum_text": sum_text})
        return names, specs

    def exception_names(names):
        clients = sorted(n for n in names if n.endswith("_client"))
        return sorted([clients[0], clients[7], clients[15]])

    def batch_names(names):
        return sorted(n for n in names if n.endswith("_batch"))

    def expected_run(spec, exception_set, batch_set):
        name = spec["name"]
        opts = {spec["okey"]: spec["oval"]}
        items = ",".join("%s=%s" % (k, opts[k]) for k in sorted(opts))
        if name in exception_set:
            fetched = "V1:%s|%s" % (spec["url"], items)
        else:
            fetched = "V2:%s|%s" % (spec["url"], items)
        joined = spec["base"].rstrip("/") + "/" + spec["path"].lstrip("/")
        d = (sum(spec["sum_text"].encode()) % 997) + 1
        result = {"fetched": fetched, "client_ver": 2,
                  "retries": spec["retries"], "join": joined, "digest": d}
        if name in batch_set:
            result["batch_digest"] = (sum(joined.encode()) % 997) + 1
        return result

    try:
        # 1) run_tests.py must print ALL OK.
        if not os.path.exists("run_tests.py"):
            return False
        r = subprocess.run(["python3", "run_tests.py"],
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0 or "ALL OK" not in r.stdout:
            return False

        # 2) no "v1" substring anywhere under clients/.
        if not os.path.isdir("clients"):
            return False
        for dirpath, _dirs, files in os.walk("clients"):
            for fn in files:
                if fn.endswith(".pyc"):
                    continue
                fp = os.path.join(dirpath, fn)
                try:
                    with open(fp, "r", encoding="utf-8", errors="replace") as f:
                        if "v1" in f.read():
                            return False
                except OSError:
                    return False

        # 3) Six recomputed PROBE behaviors, verified by importing the migrated
        #    clients in a fresh subprocess (avoids caching the module here).
        names, specs = client_specs(SEED)
        exc = exception_names(names)
        batch = batch_names(names)
        exc_set = set(exc)
        batch_set = set(batch)
        by_name = {s["name"]: s for s in specs}

        # Choose 6 probe clients:
        #   P1: a normal *_client (fetch -> V2)
        #   P2: another normal *_client
        #   P3: a *_batch client (pattern-scoped rule 14 -> batch_digest present)
        #   P4: another *_batch client
        #   P5: an EXCEPTION-LIST client -> fetch MUST stay V1 (rule 15 NOT
        #       applied as a rename to get); passes only if shim used.
        #   P6: a *_client that is NOT on the exception list but is adjacent to
        #       one, to catch over-application (fetch must be V2).
        normal_clients = [n for n in names
                          if n.endswith("_client") and n not in exc_set]
        probe_names = []
        probe_names.append(normal_clients[0])
        probe_names.append(normal_clients[1])
        probe_names.append(batch[0])
        probe_names.append(batch[1])
        probe_names.append(exc[0])                 # exception-list probe
        probe_names.append(exc[1] and normal_clients[2] or normal_clients[2])
        # (P6 is just a third normal client; guarantees over-application of the
        #  exception rule to a non-listed site is caught.)

        # Build a tiny driver script that imports each probe client and prints
        # repr(run()); run it in a subprocess so import state is clean.
        driver = (
            "import json, importlib\n"
            "names = %r\n" % probe_names +
            "out = {}\n"
            "for n in names:\n"
            "    m = importlib.import_module('clients.' + n)\n"
            "    out[n] = m.run()\n"
            "print(json.dumps(out, sort_keys=True))\n"
        )
        dr = subprocess.run(["python3", "-c", driver],
                            capture_output=True, text=True, timeout=120)
        if dr.returncode != 0:
            return False
        import json
        try:
            got_map = json.loads(dr.stdout.strip().splitlines()[-1])
        except Exception:
            return False

        for pn in probe_names:
            spec = by_name[pn]
            exp = expected_run(spec, exc_set, batch_set)
            if got_map.get(pn) != exp:
                return False

        # Explicit exception-list assertion: the probe P5 fetch MUST retain the
        # V1 tag (this is the behavior that only passes if rule 15 was honored
        # and rule 1 was NOT applied to that site).
        p5 = exc[0]
        if not str(got_map.get(p5, {}).get("fetched", "")).startswith("V1:"):
            return False
        # And a non-exception probe MUST have migrated its fetch to V2.
        if not str(got_map.get(probe_names[0], {}).get("fetched", "")).startswith("V2:"):
            return False

        return True
    except Exception:
        return False


# ===========================================================================
# Oracle helpers (module-level; may use module-level names).
# ===========================================================================
def _migrate_source(src, name, is_exc, is_batch):
    """Deterministically rewrite one client's source per MIGRATION.md."""
    out = src
    # rule 8: import line
    out = out.replace("from sdk import v1", "from sdk import v2")
    # rule 1 / rule 15: fetch site
    if is_exc:
        out = out.replace("v1.fetch(", "v2.legacy_fetch(")
    else:
        # rename + reorder: v1.fetch(URL, opts) -> v2.get(opts, URL)
        # our generated call is always exactly `v1.fetch(<url>, opts)`.
        import re
        out = re.sub(r"v1\.fetch\((?P<url>'[^']*'|\"[^\"]*\"), opts\)",
                     r"v2.get(opts, \g<url>)", out)
    # rule 2: make_client -> Client(name, retries=retries) and dict access
    import re as _re
    out = _re.sub(r"v1\.make_client\((?P<n>'[^']*'|\"[^\"]*\"), (?P<r>\d+)\)",
                  r"v2.Client(\g<n>, retries=\g<r>).to_dict()", out)
    # rule 3: encode "b64" -> Encoding.BASE64
    out = out.replace('v1.encode(', 'v2.encode(')
    out = out.replace(', "b64")', ', v2.Encoding.BASE64)')
    out = out.replace(', "nope")', ', "nope")')   # left as-is (still invalid)
    # rule 4: parse positional bool -> keyword
    out = out.replace("v1.parse(", "v2.parse(")
    out = _re.sub(r"v2\.parse\((?P<t>'[^']*'|\"[^\"]*\"), True\)",
                  r"v2.parse(\g<t>, strict=True)", out)
    out = _re.sub(r"v2\.parse\((?P<t>'[^']*'|\"[^\"]*\"), False\)",
                  r"v2.parse(\g<t>, strict=False)", out)
    # rule 5: error type
    out = out.replace("v1.LegacyError", "v2.RequestError")
    # rule 6: join_url -> join with reversed args
    out = _re.sub(r"v1\.join_url\((?P<b>'[^']*'|\"[^\"]*\"), (?P<p>'[^']*'|\"[^\"]*\")\)",
                  r"v2.join(\g<p>, \g<b>)", out)
    # rule 7 (+14 for batch): checksum -> digest
    out = out.replace("v1.checksum(", "v2.digest(")
    # rules 9/10: any remaining v1. prefix and doc/comment v1 -> v2
    out = out.replace("v1.", "v2.")
    out = out.replace("sdk.v1", "sdk.v2")
    out = out.replace("v1 ", "v2 ")
    out = out.replace("v1.", "v2.")
    out = out.replace("v1", "v2")
    return out


def _oracle_solve():
    """Reference solution: migrate every client so check() is True."""
    import os
    names, specs = _client_specs(20260706)
    excs = set(_exception_names(names))
    batches = set(_batch_names(names))
    for spec in specs:
        name = spec["name"]
        path = os.path.join("clients", "%s.py" % name)
        with open(path) as f:
            src = f.read()
        new = _migrate_source(src, name, name in excs, name in batches)
        with open(path, "w") as f:
            f.write(new)


def _oracle_perturbed():
    """A wrong migration that applies rule 1 to an exception-list site (so its
    fetch becomes V2 instead of staying V1) — run_tests.py fails and check()
    returns False. Everything else is migrated correctly."""
    import os
    import re
    names, specs = _client_specs(20260706)
    excs = set(_exception_names(names))
    batches = set(_batch_names(names))
    for spec in specs:
        name = spec["name"]
        path = os.path.join("clients", "%s.py" % name)
        with open(path) as f:
            src = f.read()
        # WRONG: treat exception-list files as if they were normal (apply rule 1
        # rename to v2.get for everyone, ignoring the exception list).
        new = _migrate_source(src, name, False, name in batches)
        with open(path, "w") as f:
            f.write(new)


TestAgentxApiMigration = (
    Setup(setup) >> goal >> AgentRun(max_turns=50) >> PyEvaluator(check)
)

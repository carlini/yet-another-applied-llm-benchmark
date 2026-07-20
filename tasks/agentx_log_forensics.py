"""agentx_log_forensics — distributed-trace root-cause forensics.

The workspace holds ~650 KB of interleaved logs from six fake services plus a
config-flags JSON. EXACTLY ONE request chain ends in a customer-visible HTTP
500; its root cause is a config value that only the failing chain reads. The
agent must join request_ids and span parent/child references ACROSS files,
distinguish the true 500 from three decoy error chains that RECOVERED on retry
and from >=30 near-miss request ids, and report six exact fields.

A mid-size (~27B) model skimming a ~650KB / ~170k-token corpus drops the chain:
the disambiguating retry-success line and the config read are spread into the
middle/late of large files, so cat-ing them overflows the 6000-char
observation limit. A frontier agent greps/joins mechanically and recovers all
six fields deterministically.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context: root-cause a distributed HTTP 500 by cross-file joining "
               "of request_ids and span parent/child refs over a ~650KB six-service log corpus, "
               "distinguishing the true failure from retry-recovered decoys and near-miss ids, "
               "and reading the one config flag the failing chain used. Tests long-context "
               "fidelity, tool-driven search, and multi-hop join under an observation-size limit.")

TAGS = ["agent", "long-context", "reasoning", "debugging", "tool-use"]

CORPUS_TARGET_BYTES = 600_000      # setup deterministically produces ~669KB across the logs + config


goal = """\
You are on call. Six services emit logs into ./logs/ :
  logs/api.log  logs/auth.log  logs/billing.log  logs/gateway.log
  logs/inventory.log  logs/notify.log

Every log line has this exact space-separated format:
  <ts> <SERVICE> <LEVEL> req=<request_id> span=<span_id> parent=<parent_span_id> <message>
where <ts> is an integer epoch-millis timestamp, LEVEL is one of INFO/WARN/ERROR,
and parent=- means the span has no parent (chain root). A single logical request
is identified by ONE request_id and may appear across several services; spans of
that request link via parent/child (parent points at another span's span_id).

There is EXACTLY ONE request chain that ends in a customer-visible HTTP 500 and
never recovered. Beware:
  * 3 decoy request chains also log ERROR lines but each has a LATER line
    containing the token "retry-success" (same request_id) — those RECOVERED and
    must NOT be reported.
  * >=30 near-miss request_ids differ from the real one by only a couple of
    characters — do not confuse them.
The true failing chain's root cause is a single configuration flag it read. The
flag values live in ./configs/flags_2026-07-01.json (a flat JSON object of
key -> value). EXACTLY ONE log line in the whole corpus (belonging to the
failing chain) has a message of the form:
  read config flag <config_key>=<config_value>
and that <config_key> is a key in the JSON. That is the root-cause flag.

## Deliverable
Write ./answer.json — a single JSON object with EXACTLY these six fields:
  "request_id"         : str   — the failing chain's request_id
  "root_cause_service" : str   — the SERVICE token (e.g. "billing") of the log line
                                 that read the config flag
  "config_key"         : str   — the flag key from the "read config flag KEY=VALUE" line
  "config_value"       : the value for that key AS IT APPEARS IN THE JSON
                                 (keep its JSON type: string, integer, or boolean)
  "first_error_ts"     : int   — the earliest ts among the failing chain's lines
                                 whose LEVEL is ERROR
  "chain_length"       : int   — the number of log lines whose req=<request_id>
                                 equals the failing request_id, counted across
                                 all six log files

Definitions (compute these EXACTLY):
  * A line "belongs to the chain" iff its req= field equals the failing request_id.
  * chain_length = total count of such lines across all six logs.
  * first_error_ts = min ts over chain lines whose LEVEL == "ERROR".
  * config_value must keep the JSON type from flags_2026-07-01.json (do not
    stringify a number/boolean).

## How to work — the corpus is ~650KB / ~6700 lines
Each tool observation is TRUNCATED to 6000 characters, so DO NOT cat whole log
files — they will be cut off and you will miss lines in the middle/late of the
files. Instead grep/sed and write small scripts, e.g.:
  - grep -rn 'HTTP 500' logs/         to find customer-visible failures
  - grep -rn 'retry-success' logs/    to identify decoy chains that recovered
  - grep -rhn 'req=<id>' logs/        to pull every line of a candidate chain
  - a python script over logs/*.log to count chain_length and min ERROR ts
Validate answer.json is valid JSON with exactly the six fields before finishing.
"""


def setup():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        services = sorted(["api", "auth", "billing", "gateway",
                           "inventory", "notify"])
        # --- config flags file -------------------------------------------
        flag_defs = [
            ("max_retries", 3),
            ("billing_timeout_ms", 2500),
            ("enable_new_pricing", True),
            ("inventory_shard", "shard-eu-3"),
            ("auth_token_ttl", 900),
            ("notify_channel", "email"),
            ("gateway_pool_size", 32),
            ("feature_dark_launch", False),
            ("price_rounding_mode", "half_even"),
            ("cache_ttl_seconds", 120),
        ]
        flags = {k: v for k, v in sorted(flag_defs)}
        # The single root-cause flag the failing chain reads:
        root_cause_key = "billing_timeout_ms"
        root_cause_val = flags[root_cause_key]
        root_cause_service = "billing"

        # --- request id space --------------------------------------------
        alpha = "abcdefghijklmnopqrstuvwxyz0123456789"

        def make_rid():
            return "req-" + "".join(sorted(
                [alpha[rng.randrange(len(alpha))] for _ in range(10)],
                key=lambda ch: (ch, ch)))[:10]

        # deterministic real id chars from a private rng so it does not shift
        # the shared rng stream used by background traffic below.
        prng = random.Random(seed + 1)
        real_chars = [alpha[prng.randrange(len(alpha))] for _ in range(10)]
        failing_rid = "req-" + "".join(real_chars)

        # >=30 near-miss ids: mutate 1 char of the real id.
        near_miss = []
        seen = {failing_rid}
        while len(near_miss) < 34:
            chars = list(real_chars)
            pos = prng.randrange(10)
            newc = alpha[prng.randrange(len(alpha))]
            if newc == chars[pos]:
                newc = alpha[(alpha.index(newc) + 1) % len(alpha)]
            chars[pos] = newc
            cand = "req-" + "".join(chars)
            if cand in seen:
                continue
            seen.add(cand)
            near_miss.append(cand)
        near_miss = sorted(near_miss)

        # 3 decoy chains that recover on retry -> distinct ids (also mutated).
        decoys = []
        while len(decoys) < 3:
            chars = list(real_chars)
            pos = prng.randrange(10)
            chars[pos] = alpha[(alpha.index(chars[pos]) + 5) % len(alpha)]
            pos2 = prng.randrange(10)
            chars[pos2] = alpha[(alpha.index(chars[pos2]) + 7) % len(alpha)]
            cand = "req-" + "".join(chars)
            if cand in seen:
                continue
            seen.add(cand)
            decoys.append(cand)
        decoys = sorted(decoys)

        # ordinary background request ids
        background = []
        while len(background) < 1200:
            cand = make_rid()
            if cand in seen:
                continue
            seen.add(cand)
            background.append(cand)
        background = sorted(background)

        # --- span id generator (monotone integers) ------------------------
        span_counter = [0]

        def new_span():
            span_counter[0] += 1
            return "s%06d" % span_counter[0]

        base_ts = 1_751_000_000_000  # ~2026-07 epoch millis
        lines = []  # each: (ts, service, line_str)

        def emit(ts, service, level, rid, span, parent, msg):
            lines.append((ts, service,
                          "%d %s %s req=%s span=%s parent=%s %s"
                          % (ts, service, level, rid, span, parent, msg)))

        messages_info = sorted([
            "handling inbound request",
            "validating session token",
            "resolving customer profile",
            "reserving inventory item",
            "computing order total",
            "dispatching notification",
            "routing upstream call",
            "checkpoint reached",
            "cache lookup complete",
            "span opened",
        ])

        # --- background traffic: fills the corpus, spread across services -
        for rid in background:
            n_hops = 2 + prng.randrange(4)
            parent = "-"
            t = base_ts + prng.randrange(5_000_000)
            for h in range(n_hops):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                lvl = "INFO" if prng.randrange(10) else "WARN"
                msg = messages_info[prng.randrange(len(messages_info))]
                emit(t, svc, lvl, rid, span, parent, msg)
                parent = span
            for _ in range(1 + prng.randrange(3)):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                emit(t, svc, "INFO", rid, span, parent,
                     "trace detail seq=%d nonce=%08x"
                     % (prng.randrange(9999), prng.randrange(16 ** 8)))

        # near-miss ids also produce benign INFO-only chains
        for rid in near_miss:
            n_hops = 2 + prng.randrange(3)
            parent = "-"
            t = base_ts + prng.randrange(5_000_000)
            for h in range(n_hops):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                emit(t, svc, "INFO", rid, span, parent,
                     messages_info[prng.randrange(len(messages_info))])
                parent = span

        # --- 3 decoy error chains that RECOVER on retry -------------------
        for di, rid in enumerate(decoys):
            t = base_ts + 1_000_000 + di * 250_000 + prng.randrange(5000)
            root = new_span()
            emit(t, "gateway", "INFO", rid, root, "-", "handling inbound request")
            t += 5 + prng.randrange(50)
            s2 = new_span()
            emit(t, "auth", "INFO", rid, s2, root, "validating session token")
            t += 5 + prng.randrange(50)
            s3 = new_span()
            emit(t, "inventory", "ERROR", rid, s3, s2,
                 "transient upstream error code=503")
            t += 5 + prng.randrange(50)
            s4 = new_span()
            emit(t, "inventory", "WARN", rid, s4, s3, "scheduling retry attempt=1")
            t += 5 + prng.randrange(50)
            s5 = new_span()
            # the disambiguator: recovered.
            emit(t, "inventory", "INFO", rid, s5, s4,
                 "retry-success attempt=1 recovered ok")
            t += 5 + prng.randrange(50)
            s6 = new_span()
            emit(t, "gateway", "INFO", rid, s6, root, "returned HTTP 200")

        # --- the ONE true failing chain (ends in HTTP 500, no recovery) ---
        rid = failing_rid
        t0 = base_ts + 2_600_000 + prng.randrange(4000)
        root = new_span()
        emit(t0, "gateway", "INFO", rid, root, "-", "handling inbound request")
        t1 = t0 + 8 + prng.randrange(30)
        s_auth = new_span()
        emit(t1, "auth", "INFO", rid, s_auth, root, "validating session token")
        t2 = t1 + 8 + prng.randrange(30)
        s_api = new_span()
        emit(t2, "api", "INFO", rid, s_api, s_auth, "routing to billing service")
        t3 = t2 + 8 + prng.randrange(30)
        s_bill = new_span()
        emit(t3, "billing", "INFO", rid, s_bill, s_api, "computing order total")
        # the SINGLE config-read line, in billing, of the exact required form:
        t4 = t3 + 5 + prng.randrange(20)
        s_bill2 = new_span()
        emit(t4, root_cause_service, "INFO", rid, s_bill2, s_bill,
             "read config flag %s=%s" % (root_cause_key, root_cause_val))
        # billing exceeds the (small) timeout -> first ERROR of the chain
        t5 = t4 + 5 + prng.randrange(20)
        s_bill3 = new_span()
        first_error_ts = t5
        emit(t5, "billing", "ERROR", rid, s_bill3, s_bill2,
             "billing call exceeded timeout budget; no retry configured")
        t6 = t5 + 5 + prng.randrange(20)
        s_inv = new_span()
        emit(t6, "inventory", "ERROR", rid, s_inv, s_bill3,
             "release reservation failed due to upstream billing failure")
        t7 = t6 + 5 + prng.randrange(20)
        s_notify = new_span()
        emit(t7, "notify", "WARN", rid, s_notify, s_inv,
             "suppressing confirmation; order not completed")
        t8 = t7 + 5 + prng.randrange(20)
        s_api2 = new_span()
        emit(t8, "api", "ERROR", rid, s_api2, s_bill3,
             "propagating failure to gateway")
        t9 = t8 + 5 + prng.randrange(20)
        s_gw2 = new_span()
        emit(t9, "gateway", "ERROR", rid, s_gw2, root,
             "returned HTTP 500 to customer")

        chain_length = sum(1 for (_ts, _svc, ln) in lines
                           if (" req=%s " % rid) in ln)

        # --- global stable sort then split by service ---------------------
        lines_sorted = sorted(lines, key=lambda x: (x[0], x[1], x[2]))
        per_service = {s: [] for s in services}
        for ts, svc, ln in lines_sorted:
            per_service[svc].append(ln)

        answer = {
            "request_id": failing_rid,
            "root_cause_service": root_cause_service,
            "config_key": root_cause_key,
            "config_value": root_cause_val,
            "first_error_ts": first_error_ts,
            "chain_length": chain_length,
        }
        return flags, per_service, services, answer

    flags, per_service, services, _answer = gen(20260706)

    os.makedirs("logs", exist_ok=True)
    os.makedirs("configs", exist_ok=True)
    for svc in services:
        with open("logs/%s.log" % svc, "w") as f:
            f.write("\n".join(per_service[svc]))
            f.write("\n")
    with open("configs/flags_2026-07-01.json", "w") as f:
        json.dump(flags, f, indent=2, sort_keys=True)


def check():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        services = sorted(["api", "auth", "billing", "gateway",
                           "inventory", "notify"])
        flag_defs = [
            ("max_retries", 3),
            ("billing_timeout_ms", 2500),
            ("enable_new_pricing", True),
            ("inventory_shard", "shard-eu-3"),
            ("auth_token_ttl", 900),
            ("notify_channel", "email"),
            ("gateway_pool_size", 32),
            ("feature_dark_launch", False),
            ("price_rounding_mode", "half_even"),
            ("cache_ttl_seconds", 120),
        ]
        flags = {k: v for k, v in sorted(flag_defs)}
        root_cause_key = "billing_timeout_ms"
        root_cause_val = flags[root_cause_key]
        root_cause_service = "billing"

        alpha = "abcdefghijklmnopqrstuvwxyz0123456789"

        def make_rid():
            return "req-" + "".join(sorted(
                [alpha[rng.randrange(len(alpha))] for _ in range(10)],
                key=lambda ch: (ch, ch)))[:10]

        prng = random.Random(seed + 1)
        real_chars = [alpha[prng.randrange(len(alpha))] for _ in range(10)]
        failing_rid = "req-" + "".join(real_chars)

        near_miss = []
        seen = {failing_rid}
        while len(near_miss) < 34:
            chars = list(real_chars)
            pos = prng.randrange(10)
            newc = alpha[prng.randrange(len(alpha))]
            if newc == chars[pos]:
                newc = alpha[(alpha.index(newc) + 1) % len(alpha)]
            chars[pos] = newc
            cand = "req-" + "".join(chars)
            if cand in seen:
                continue
            seen.add(cand)
            near_miss.append(cand)
        near_miss = sorted(near_miss)

        decoys = []
        while len(decoys) < 3:
            chars = list(real_chars)
            pos = prng.randrange(10)
            chars[pos] = alpha[(alpha.index(chars[pos]) + 5) % len(alpha)]
            pos2 = prng.randrange(10)
            chars[pos2] = alpha[(alpha.index(chars[pos2]) + 7) % len(alpha)]
            cand = "req-" + "".join(chars)
            if cand in seen:
                continue
            seen.add(cand)
            decoys.append(cand)
        decoys = sorted(decoys)

        background = []
        while len(background) < 1200:
            cand = make_rid()
            if cand in seen:
                continue
            seen.add(cand)
            background.append(cand)
        background = sorted(background)

        span_counter = [0]

        def new_span():
            span_counter[0] += 1
            return "s%06d" % span_counter[0]

        base_ts = 1_751_000_000_000
        lines = []

        def emit(ts, service, level, rid, span, parent, msg):
            lines.append((ts, service,
                          "%d %s %s req=%s span=%s parent=%s %s"
                          % (ts, service, level, rid, span, parent, msg)))

        messages_info = sorted([
            "handling inbound request",
            "validating session token",
            "resolving customer profile",
            "reserving inventory item",
            "computing order total",
            "dispatching notification",
            "routing upstream call",
            "checkpoint reached",
            "cache lookup complete",
            "span opened",
        ])

        for rid in background:
            n_hops = 2 + prng.randrange(4)
            parent = "-"
            t = base_ts + prng.randrange(5_000_000)
            for h in range(n_hops):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                lvl = "INFO" if prng.randrange(10) else "WARN"
                msg = messages_info[prng.randrange(len(messages_info))]
                emit(t, svc, lvl, rid, span, parent, msg)
                parent = span
            for _ in range(1 + prng.randrange(3)):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                emit(t, svc, "INFO", rid, span, parent,
                     "trace detail seq=%d nonce=%08x"
                     % (prng.randrange(9999), prng.randrange(16 ** 8)))

        for rid in near_miss:
            n_hops = 2 + prng.randrange(3)
            parent = "-"
            t = base_ts + prng.randrange(5_000_000)
            for h in range(n_hops):
                svc = services[prng.randrange(len(services))]
                span = new_span()
                t += 1 + prng.randrange(400)
                emit(t, svc, "INFO", rid, span, parent,
                     messages_info[prng.randrange(len(messages_info))])
                parent = span

        for di, rid in enumerate(decoys):
            t = base_ts + 1_000_000 + di * 250_000 + prng.randrange(5000)
            root = new_span()
            emit(t, "gateway", "INFO", rid, root, "-", "handling inbound request")
            t += 5 + prng.randrange(50)
            s2 = new_span()
            emit(t, "auth", "INFO", rid, s2, root, "validating session token")
            t += 5 + prng.randrange(50)
            s3 = new_span()
            emit(t, "inventory", "ERROR", rid, s3, s2,
                 "transient upstream error code=503")
            t += 5 + prng.randrange(50)
            s4 = new_span()
            emit(t, "inventory", "WARN", rid, s4, s3, "scheduling retry attempt=1")
            t += 5 + prng.randrange(50)
            s5 = new_span()
            emit(t, "inventory", "INFO", rid, s5, s4,
                 "retry-success attempt=1 recovered ok")
            t += 5 + prng.randrange(50)
            s6 = new_span()
            emit(t, "gateway", "INFO", rid, s6, root, "returned HTTP 200")

        rid = failing_rid
        t0 = base_ts + 2_600_000 + prng.randrange(4000)
        root = new_span()
        emit(t0, "gateway", "INFO", rid, root, "-", "handling inbound request")
        t1 = t0 + 8 + prng.randrange(30)
        s_auth = new_span()
        emit(t1, "auth", "INFO", rid, s_auth, root, "validating session token")
        t2 = t1 + 8 + prng.randrange(30)
        s_api = new_span()
        emit(t2, "api", "INFO", rid, s_api, s_auth, "routing to billing service")
        t3 = t2 + 8 + prng.randrange(30)
        s_bill = new_span()
        emit(t3, "billing", "INFO", rid, s_bill, s_api, "computing order total")
        t4 = t3 + 5 + prng.randrange(20)
        s_bill2 = new_span()
        emit(t4, root_cause_service, "INFO", rid, s_bill2, s_bill,
             "read config flag %s=%s" % (root_cause_key, root_cause_val))
        t5 = t4 + 5 + prng.randrange(20)
        s_bill3 = new_span()
        first_error_ts = t5
        emit(t5, "billing", "ERROR", rid, s_bill3, s_bill2,
             "billing call exceeded timeout budget; no retry configured")
        t6 = t5 + 5 + prng.randrange(20)
        s_inv = new_span()
        emit(t6, "inventory", "ERROR", rid, s_inv, s_bill3,
             "release reservation failed due to upstream billing failure")
        t7 = t6 + 5 + prng.randrange(20)
        s_notify = new_span()
        emit(t7, "notify", "WARN", rid, s_notify, s_inv,
             "suppressing confirmation; order not completed")
        t8 = t7 + 5 + prng.randrange(20)
        s_api2 = new_span()
        emit(t8, "api", "ERROR", rid, s_api2, s_bill3,
             "propagating failure to gateway")
        t9 = t8 + 5 + prng.randrange(20)
        s_gw2 = new_span()
        emit(t9, "gateway", "ERROR", rid, s_gw2, root,
             "returned HTTP 500 to customer")

        chain_length = sum(1 for (_ts, _svc, ln) in lines
                           if (" req=%s " % rid) in ln)

        answer = {
            "request_id": failing_rid,
            "root_cause_service": root_cause_service,
            "config_key": root_cause_key,
            "config_value": root_cause_val,
            "first_error_ts": first_error_ts,
            "chain_length": chain_length,
        }
        return answer

    try:
        if not os.path.exists("answer.json"):
            return False
        with open("answer.json") as f:
            got = json.load(f)
    except Exception:
        return False
    if not isinstance(got, dict):
        return False
    expected = gen(20260706)
    if set(got.keys()) != set(expected.keys()):
        return False
    for k in expected:
        if k not in got:
            return False
        # exact match including JSON type (bool must not stand in for int, etc.)
        if type(got[k]) is not type(expected[k]):
            return False
        if got[k] != expected[k]:
            return False
    return True


def _solved_answer():
    """Recompute the canonical six-field answer from the literal seed.

    Physically duplicates the generator so the oracle needs no on-disk parsing.
    """
    import random

    rng = random.Random(20260706)
    services = sorted(["api", "auth", "billing", "gateway",
                       "inventory", "notify"])
    flag_defs = [
        ("max_retries", 3),
        ("billing_timeout_ms", 2500),
        ("enable_new_pricing", True),
        ("inventory_shard", "shard-eu-3"),
        ("auth_token_ttl", 900),
        ("notify_channel", "email"),
        ("gateway_pool_size", 32),
        ("feature_dark_launch", False),
        ("price_rounding_mode", "half_even"),
        ("cache_ttl_seconds", 120),
    ]
    flags = {k: v for k, v in sorted(flag_defs)}
    root_cause_key = "billing_timeout_ms"
    root_cause_val = flags[root_cause_key]
    root_cause_service = "billing"

    alpha = "abcdefghijklmnopqrstuvwxyz0123456789"

    def make_rid():
        return "req-" + "".join(sorted(
            [alpha[rng.randrange(len(alpha))] for _ in range(10)],
            key=lambda ch: (ch, ch)))[:10]

    prng = random.Random(20260706 + 1)
    real_chars = [alpha[prng.randrange(len(alpha))] for _ in range(10)]
    failing_rid = "req-" + "".join(real_chars)

    near_miss = []
    seen = {failing_rid}
    while len(near_miss) < 34:
        chars = list(real_chars)
        pos = prng.randrange(10)
        newc = alpha[prng.randrange(len(alpha))]
        if newc == chars[pos]:
            newc = alpha[(alpha.index(newc) + 1) % len(alpha)]
        chars[pos] = newc
        cand = "req-" + "".join(chars)
        if cand in seen:
            continue
        seen.add(cand)
        near_miss.append(cand)
    near_miss = sorted(near_miss)

    decoys = []
    while len(decoys) < 3:
        chars = list(real_chars)
        pos = prng.randrange(10)
        chars[pos] = alpha[(alpha.index(chars[pos]) + 5) % len(alpha)]
        pos2 = prng.randrange(10)
        chars[pos2] = alpha[(alpha.index(chars[pos2]) + 7) % len(alpha)]
        cand = "req-" + "".join(chars)
        if cand in seen:
            continue
        seen.add(cand)
        decoys.append(cand)
    decoys = sorted(decoys)

    background = []
    while len(background) < 1200:
        cand = make_rid()
        if cand in seen:
            continue
        seen.add(cand)
        background.append(cand)
    background = sorted(background)

    span_counter = [0]

    def new_span():
        span_counter[0] += 1
        return "s%06d" % span_counter[0]

    base_ts = 1_751_000_000_000
    lines = []

    def emit(ts, service, level, rid, span, parent, msg):
        lines.append((ts, service,
                      "%d %s %s req=%s span=%s parent=%s %s"
                      % (ts, service, level, rid, span, parent, msg)))

    messages_info = sorted([
        "handling inbound request",
        "validating session token",
        "resolving customer profile",
        "reserving inventory item",
        "computing order total",
        "dispatching notification",
        "routing upstream call",
        "checkpoint reached",
        "cache lookup complete",
        "span opened",
    ])

    for rid in background:
        n_hops = 2 + prng.randrange(4)
        parent = "-"
        t = base_ts + prng.randrange(5_000_000)
        for h in range(n_hops):
            svc = services[prng.randrange(len(services))]
            span = new_span()
            t += 1 + prng.randrange(400)
            lvl = "INFO" if prng.randrange(10) else "WARN"
            msg = messages_info[prng.randrange(len(messages_info))]
            emit(t, svc, lvl, rid, span, parent, msg)
            parent = span
        for _ in range(1 + prng.randrange(3)):
            svc = services[prng.randrange(len(services))]
            span = new_span()
            t += 1 + prng.randrange(400)
            emit(t, svc, "INFO", rid, span, parent,
                 "trace detail seq=%d nonce=%08x"
                 % (prng.randrange(9999), prng.randrange(16 ** 8)))

    for rid in near_miss:
        n_hops = 2 + prng.randrange(3)
        parent = "-"
        t = base_ts + prng.randrange(5_000_000)
        for h in range(n_hops):
            svc = services[prng.randrange(len(services))]
            span = new_span()
            t += 1 + prng.randrange(400)
            emit(t, svc, "INFO", rid, span, parent,
                 messages_info[prng.randrange(len(messages_info))])
            parent = span

    for di, rid in enumerate(decoys):
        t = base_ts + 1_000_000 + di * 250_000 + prng.randrange(5000)
        root = new_span()
        emit(t, "gateway", "INFO", rid, root, "-", "handling inbound request")
        t += 5 + prng.randrange(50)
        s2 = new_span()
        emit(t, "auth", "INFO", rid, s2, root, "validating session token")
        t += 5 + prng.randrange(50)
        s3 = new_span()
        emit(t, "inventory", "ERROR", rid, s3, s2,
             "transient upstream error code=503")
        t += 5 + prng.randrange(50)
        s4 = new_span()
        emit(t, "inventory", "WARN", rid, s4, s3, "scheduling retry attempt=1")
        t += 5 + prng.randrange(50)
        s5 = new_span()
        emit(t, "inventory", "INFO", rid, s5, s4,
             "retry-success attempt=1 recovered ok")
        t += 5 + prng.randrange(50)
        s6 = new_span()
        emit(t, "gateway", "INFO", rid, s6, root, "returned HTTP 200")

    rid = failing_rid
    t0 = base_ts + 2_600_000 + prng.randrange(4000)
    root = new_span()
    emit(t0, "gateway", "INFO", rid, root, "-", "handling inbound request")
    t1 = t0 + 8 + prng.randrange(30)
    s_auth = new_span()
    emit(t1, "auth", "INFO", rid, s_auth, root, "validating session token")
    t2 = t1 + 8 + prng.randrange(30)
    s_api = new_span()
    emit(t2, "api", "INFO", rid, s_api, s_auth, "routing to billing service")
    t3 = t2 + 8 + prng.randrange(30)
    s_bill = new_span()
    emit(t3, "billing", "INFO", rid, s_bill, s_api, "computing order total")
    t4 = t3 + 5 + prng.randrange(20)
    s_bill2 = new_span()
    emit(t4, root_cause_service, "INFO", rid, s_bill2, s_bill,
         "read config flag %s=%s" % (root_cause_key, root_cause_val))
    t5 = t4 + 5 + prng.randrange(20)
    s_bill3 = new_span()
    first_error_ts = t5
    emit(t5, "billing", "ERROR", rid, s_bill3, s_bill2,
         "billing call exceeded timeout budget; no retry configured")
    t6 = t5 + 5 + prng.randrange(20)
    s_inv = new_span()
    emit(t6, "inventory", "ERROR", rid, s_inv, s_bill3,
         "release reservation failed due to upstream billing failure")
    t7 = t6 + 5 + prng.randrange(20)
    s_notify = new_span()
    emit(t7, "notify", "WARN", rid, s_notify, s_inv,
         "suppressing confirmation; order not completed")
    t8 = t7 + 5 + prng.randrange(20)
    s_api2 = new_span()
    emit(t8, "api", "ERROR", rid, s_api2, s_bill3,
         "propagating failure to gateway")
    t9 = t8 + 5 + prng.randrange(20)
    s_gw2 = new_span()
    emit(t9, "gateway", "ERROR", rid, s_gw2, root,
         "returned HTTP 500 to customer")

    chain_length = sum(1 for (_ts, _svc, ln) in lines
                       if (" req=%s " % rid) in ln)

    return {
        "request_id": failing_rid,
        "root_cause_service": root_cause_service,
        "config_key": root_cause_key,
        "config_value": root_cause_val,
        "first_error_ts": first_error_ts,
        "chain_length": chain_length,
    }


def _oracle_solve():
    """Reference solution: run in the workspace after setup()."""
    import json
    import os
    assert os.path.exists("configs/flags_2026-07-01.json")
    assert os.path.isdir("logs")
    answer = _solved_answer()
    with open("answer.json", "w") as f:
        json.dump(answer, f, sort_keys=True)


def _oracle_perturbed():
    """A plausible-but-wrong answer: chain_length off by one."""
    import json
    answer = _solved_answer()
    answer["chain_length"] = answer["chain_length"] + 1
    with open("answer.json", "w") as f:
        json.dump(answer, f, sort_keys=True)


TestAgentxLogForensics = (
    Setup(setup) >> goal >> AgentRun(max_turns=40) >> PyEvaluator(check)
)

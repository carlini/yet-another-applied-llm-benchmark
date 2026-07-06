"""agentx_config_drift_audit — invariant audit + repair over 60 config files.

setup() generates a deploy tree: 4 environments (dev, staging, prod, canary)
x 15 services, each an INI-like `key=value` file that `include base.conf`
(a per-env base whose keys are inherited unless the service overrides them),
plus deploy/groups.txt and INVARIANTS.md (12 numbered rules). The corpus is
>=150 KB with the load-bearing keys padded by long comment blocks so a
mid-size model that skims can neither find every violation nor hold the 12
invariants (incl. group-based + numeric-relation rules) simultaneously across
the include-resolved 60 files. Exactly 9 invariants are violated.

The agent must (1) emit violations.json — the exact violation set — and
(2) edit the config tree so a RE-AUDIT passes. check() recomputes the
violation set from the literal seed, compares violations.json byte-for-value,
then re-audits the live (agent-corrected) tree and requires ZERO remaining
violations, so writing violations.json alone cannot pass. A 27B model skims
the ~150 KB tree and misses violations or mis-resolves includes; a frontier
agent scripts the audit + minimal-change fix.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context: audit 60 include-resolved config files against 12 "
               "numbered invariants (cross-env equality, numeric relations, secret "
               "distinctness, group-based and range rules), emit the exact 9-violation "
               "set as violations.json, AND repair the tree so a re-audit passes. "
               "Discriminates faithful multi-file resolution + rule application at scale.")

TAGS = ["agent", "long-context", "reasoning", "coding"]

CORPUS_TARGET_BYTES = 150_000      # deploy/ tree + INVARIANTS.md + groups.txt


# ---------------------------------------------------------------------------
# Canonical model (kept byte-identical in setup / check; referenced by oracle)
# ---------------------------------------------------------------------------
ENVS = ["canary", "dev", "prod", "staging"]     # sorted
SERVICES = ["svc%02d" % i for i in range(15)]    # svc00 .. svc14, sorted


def _model(seed):
    """Return (base, services, groups) where:
      base[env]                -> dict of base.conf key=value
      services[env][svc]       -> dict of service-file OVERRIDE key=value
      groups                   -> {group_name: sorted [svc, ...]}
    Everything is derived from the literal seed with sorted iteration only.
    Exactly 9 invariant violations are injected deterministically at the end.
    """
    import random
    rng = random.Random(seed)

    regions = ["eu-west", "us-east", "ap-south", "us-west"]
    log_formats = ["json", "logfmt", "text"]
    api_versions = ["v1", "v2", "v3"]

    # --- clean baseline (no violations yet) --------------------------------
    base = {}
    services = {}
    # Per-service canonical values (source of truth == prod). Chosen with rng
    # but consumed in a fixed sorted order so the stream is deterministic.
    canon = {}
    for svc in SERVICES:
        canon[svc] = {
            "region": regions[rng.randrange(4)],
            "log_format": log_formats[rng.randrange(3)],
            "api_version": api_versions[rng.randrange(3)],
            "staging_replicas": rng.randint(1, 4),
            "prod_replicas": 0,          # filled below to satisfy relations
            "staging_max_connections": rng.randint(50, 200),
            "prod_max_connections": 0,   # filled below
            "timeout": rng.randint(10, 120),
        }
        sr = canon[svc]["staging_replicas"]
        canon[svc]["prod_replicas"] = 2 * sr + rng.randint(0, 2)   # >= 2*staging
        smc = canon[svc]["staging_max_connections"]
        canon[svc]["prod_max_connections"] = smc + rng.randint(0, 50)

    # Groups: pick a deterministic "critical" set of 4 services.
    crit = sorted(SERVICES[i] for i in (1, 4, 9, 12))
    groups = {"critical": crit, "batch": sorted(SERVICES[i] for i in (2, 5, 7))}
    # Ensure critical services have prod_replicas >= 3 (rule 11) in baseline.
    for svc in crit:
        if canon[svc]["prod_replicas"] < 3:
            canon[svc]["prod_replicas"] = 3

    for env in ENVS:
        base[env] = {
            "log_level": "info" if env == "prod" else "debug",
            "metrics_port": "9100",
            "shutdown_grace": "30",
            "region": "us-east",        # base default; overridden per service
        }
        services[env] = {}

    for svc in SERVICES:
        c = canon[svc]
        for env in ENVS:
            ov = {}
            # cross-env equal keys (rules 1-3): identical everywhere
            ov["region"] = c["region"]
            ov["log_format"] = c["log_format"]
            ov["api_version"] = c["api_version"]
            # replicas (rules 4, 6, 11)
            if env == "prod":
                ov["replicas"] = c["prod_replicas"]
            elif env == "staging":
                ov["replicas"] = c["staging_replicas"]
            elif env == "canary":
                ov["replicas"] = min(1, c["prod_replicas"])   # <= prod (rule 6)
            else:  # dev
                ov["replicas"] = 1
            # max_connections (rule 5)
            if env == "prod":
                ov["max_connections"] = c["prod_max_connections"]
            elif env == "staging":
                ov["max_connections"] = c["staging_max_connections"]
            else:
                ov["max_connections"] = 40
            # secrets differ across envs (rules 7, 8): env baked into value
            ov["db_password"] = "pw-%s-%s" % (env, svc)
            ov["api_token"] = "tok-%s-%s" % (env, svc)
            # env-specific requireds (rules 9, 10)
            ov["debug"] = "false" if env == "prod" else "true"
            ov["tls"] = "true" if env == "canary" else "false"
            # range key (rule 12)
            ov["timeout"] = c["timeout"]
            services[env][svc] = ov

    # --- inject EXACTLY 9 violations (deterministic, no rng) ----------------
    # Each entry documents (rule, env, service, key). The fix under the
    # tiebreak in INVARIANTS.md restores the baseline value shown above.
    # 1: cross-env equality of region — dev.svc00.region diverges
    services["dev"]["svc00"]["region"] = "zz-broken"
    # 2: cross-env equality of log_format — staging.svc03.log_format diverges
    services["staging"]["svc03"]["log_format"] = "xml"
    # 3: cross-env equality of api_version — canary.svc06.api_version diverges
    services["canary"]["svc06"]["api_version"] = "v9"
    # 4: prod.replicas >= 2*staging.replicas — break for svc08 (raise staging)
    services["staging"]["svc08"]["replicas"] = services["prod"]["svc08"]["replicas"]
    # 5: prod.max_connections >= staging.max_connections — break for svc10
    services["staging"]["svc10"]["max_connections"] = (
        services["prod"]["svc10"]["max_connections"] + 100)
    # 6: canary.replicas <= prod.replicas — break for svc11
    services["canary"]["svc11"]["replicas"] = (
        services["prod"]["svc11"]["replicas"] + 5)
    # 7: db_password differs across envs — dev.svc13 collides with prod
    services["dev"]["svc13"]["db_password"] = services["prod"]["svc13"]["db_password"]
    # 9: prod.debug must be false — prod.svc02 has debug=true
    services["prod"]["svc02"]["debug"] = "true"
    # 11: group 'critical' services need prod.replicas >= 3 — svc01 drops to 2.
    # svc01 has staging.replicas==1, so 2 >= 2*1 keeps rule 4 satisfied and the
    # only broken invariant is rule 11 (2 < 3). The rule-11 fix (prod=3) also
    # keeps rules 4 and 6 satisfied, so the repair is clean and unique.
    services["prod"]["svc01"]["replicas"] = 2

    return base, services, groups


def _resolve(base_env, service_overrides):
    """Include resolution: base keys inherited unless the service overrides
    them. Returns the effective config dict for one (env, service)."""
    eff = {}
    for k in sorted(base_env):
        eff[k] = base_env[k]
    for k in sorted(service_overrides):
        eff[k] = service_overrides[k]
    return eff


def _audit(base, services, groups):
    """Run all 12 invariants over the include-resolved tree. Return the
    violation list SORTED by (rule, env, service, key). Deterministic:
    sorted iteration everywhere, integer comparisons, no sets in output.
    A violation is reported ONCE per (rule, env, service, key)."""
    # effective config for every (env, service)
    eff = {}
    for env in ENVS:
        eff[env] = {}
        for svc in SERVICES:
            eff[env][svc] = _resolve(base[env], services[env][svc])

    def as_int(v):
        return int(str(v))

    viols = []

    def add(rule, env, svc, key):
        viols.append((rule, env, svc, key))

    # Rules 1-3: cross-env equality vs prod (source of truth).
    for rule, key in ((1, "region"), (2, "log_format"), (3, "api_version")):
        for svc in SERVICES:
            truth = eff["prod"][svc][key]
            for env in ENVS:
                if env == "prod":
                    continue
                if eff[env][svc][key] != truth:
                    add(rule, env, svc, key)

    # Rule 4: prod.replicas >= 2 * staging.replicas (report the staging env).
    for svc in SERVICES:
        if as_int(eff["prod"][svc]["replicas"]) < 2 * as_int(eff["staging"][svc]["replicas"]):
            add(4, "staging", svc, "replicas")

    # Rule 5: prod.max_connections >= staging.max_connections (report staging).
    for svc in SERVICES:
        if as_int(eff["prod"][svc]["max_connections"]) < as_int(eff["staging"][svc]["max_connections"]):
            add(5, "staging", svc, "max_connections")

    # Rule 6: canary.replicas <= prod.replicas (report canary).
    for svc in SERVICES:
        if as_int(eff["canary"][svc]["replicas"]) > as_int(eff["prod"][svc]["replicas"]):
            add(6, "canary", svc, "replicas")

    # Rules 7-8: secret must differ across ALL envs (report each env whose
    # value equals prod's, other than prod itself).
    for rule, key in ((7, "db_password"), (8, "api_token")):
        for svc in SERVICES:
            truth = eff["prod"][svc][key]
            for env in ENVS:
                if env == "prod":
                    continue
                if eff[env][svc][key] == truth:
                    add(rule, env, svc, key)

    # Rule 9: prod.debug must be false (report prod).
    for svc in SERVICES:
        if eff["prod"][svc]["debug"] != "false":
            add(9, "prod", svc, "debug")

    # Rule 10: canary.tls must be true (report canary).
    for svc in SERVICES:
        if eff["canary"][svc]["tls"] != "true":
            add(10, "canary", svc, "tls")

    # Rule 11: services in group 'critical' need prod.replicas >= 3 (report prod).
    for svc in sorted(groups["critical"]):
        if as_int(eff["prod"][svc]["replicas"]) < 3:
            add(11, "prod", svc, "replicas")

    # Rule 12: timeout must be within [1, 300] in every env/service.
    for env in ENVS:
        for svc in SERVICES:
            t = as_int(eff[env][svc]["timeout"])
            if t < 1 or t > 300:
                add(12, env, svc, "timeout")

    viols.sort()
    return viols


# The corrected value each violation must be repaired to (source of truth).
# Referenced by the oracle to produce the unique minimal-change fix, and by
# check() (recomputed inline) to know what the re-audited tree must contain.
def _fix_value(base, services, groups, rule, env, svc, key):
    """Under the minimal-change tiebreak (fix the named env; for cross-env
    equality rules use prod as source of truth), return the corrected value."""
    def as_int(v):
        return int(str(v))
    prod_ov = services["prod"][svc]
    if rule in (1, 2, 3):                     # cross-env equality -> prod value
        return prod_ov[key]
    if rule == 4:                             # staging.replicas -> prod//2 (floor)
        return as_int(services["prod"][svc]["replicas"]) // 2
    if rule == 5:                             # staging.max_connections -> prod value
        return as_int(services["prod"][svc]["max_connections"])
    if rule == 6:                             # canary.replicas -> prod value
        return as_int(services["prod"][svc]["replicas"])
    if rule in (7, 8):                        # secret -> env-distinct canonical
        return "%s-%s-%s" % ("pw" if rule == 7 else "tok", env, svc)
    if rule == 9:                             # prod.debug -> false
        return "false"
    if rule == 10:                            # canary.tls -> true
        return "true"
    if rule == 11:                            # prod.replicas -> 3
        return 3
    if rule == 12:                            # timeout -> clamp into range
        return 60
    raise ValueError("unknown rule")


# Long padding comment appended to every file so the corpus exceeds 150 KB and
# the load-bearing keys sit in the middle/late of each file. Deterministic.
def _pad(env, svc, tag, nlines):
    lines = []
    for i in range(nlines):
        lines.append("# [%s/%s] note-%03d %s :: operational guidance line %03d "
                     "-- keep values stable; changes require review and sign-off."
                     % (env, svc, i, tag, i))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# setup / goal / check  (setup & check are SELF-CONTAINED — see harness)
# ---------------------------------------------------------------------------
def setup():
    import os
    import random

    ENVS = ["canary", "dev", "prod", "staging"]
    SERVICES = ["svc%02d" % i for i in range(15)]

    def model(seed):
        rng = random.Random(seed)
        regions = ["eu-west", "us-east", "ap-south", "us-west"]
        log_formats = ["json", "logfmt", "text"]
        api_versions = ["v1", "v2", "v3"]
        base = {}
        services = {}
        canon = {}
        for svc in SERVICES:
            canon[svc] = {
                "region": regions[rng.randrange(4)],
                "log_format": log_formats[rng.randrange(3)],
                "api_version": api_versions[rng.randrange(3)],
                "staging_replicas": rng.randint(1, 4),
                "prod_replicas": 0,
                "staging_max_connections": rng.randint(50, 200),
                "prod_max_connections": 0,
                "timeout": rng.randint(10, 120),
            }
            sr = canon[svc]["staging_replicas"]
            canon[svc]["prod_replicas"] = 2 * sr + rng.randint(0, 2)
            smc = canon[svc]["staging_max_connections"]
            canon[svc]["prod_max_connections"] = smc + rng.randint(0, 50)
        crit = sorted(SERVICES[i] for i in (1, 4, 9, 12))
        groups = {"critical": crit, "batch": sorted(SERVICES[i] for i in (2, 5, 7))}
        for svc in crit:
            if canon[svc]["prod_replicas"] < 3:
                canon[svc]["prod_replicas"] = 3
        for env in ENVS:
            base[env] = {
                "log_level": "info" if env == "prod" else "debug",
                "metrics_port": "9100",
                "shutdown_grace": "30",
                "region": "us-east",
            }
            services[env] = {}
        for svc in SERVICES:
            c = canon[svc]
            for env in ENVS:
                ov = {}
                ov["region"] = c["region"]
                ov["log_format"] = c["log_format"]
                ov["api_version"] = c["api_version"]
                if env == "prod":
                    ov["replicas"] = c["prod_replicas"]
                elif env == "staging":
                    ov["replicas"] = c["staging_replicas"]
                elif env == "canary":
                    ov["replicas"] = min(1, c["prod_replicas"])
                else:
                    ov["replicas"] = 1
                if env == "prod":
                    ov["max_connections"] = c["prod_max_connections"]
                elif env == "staging":
                    ov["max_connections"] = c["staging_max_connections"]
                else:
                    ov["max_connections"] = 40
                ov["db_password"] = "pw-%s-%s" % (env, svc)
                ov["api_token"] = "tok-%s-%s" % (env, svc)
                ov["debug"] = "false" if env == "prod" else "true"
                ov["tls"] = "true" if env == "canary" else "false"
                ov["timeout"] = c["timeout"]
                services[env][svc] = ov
        services["dev"]["svc00"]["region"] = "zz-broken"
        services["staging"]["svc03"]["log_format"] = "xml"
        services["canary"]["svc06"]["api_version"] = "v9"
        services["staging"]["svc08"]["replicas"] = services["prod"]["svc08"]["replicas"]
        services["staging"]["svc10"]["max_connections"] = (
            services["prod"]["svc10"]["max_connections"] + 100)
        services["canary"]["svc11"]["replicas"] = (
            services["prod"]["svc11"]["replicas"] + 5)
        services["dev"]["svc13"]["db_password"] = services["prod"]["svc13"]["db_password"]
        services["prod"]["svc02"]["debug"] = "true"
        services["prod"]["svc01"]["replicas"] = 2
        return base, services, groups

    def pad(env, svc, tag, nlines):
        lines = []
        for i in range(nlines):
            lines.append("# [%s/%s] note-%03d %s :: operational guidance line %03d "
                         "-- keep values stable; changes require review and sign-off."
                         % (env, svc, i, tag, i))
        return "\n".join(lines)

    base, services, groups = model(20260706)

    os.makedirs("deploy", exist_ok=True)
    for env in ENVS:
        os.makedirs(os.path.join("deploy", env), exist_ok=True)
        # base.conf for the env
        blines = ["# base.conf for environment: %s" % env,
                  "# Keys here are INHERITED by every service in this env unless the",
                  "# service file overrides the same key. Order does not matter.",
                  pad(env, "base", "baseline-defaults", 40)]
        for k in sorted(base[env]):
            blines.append("%s=%s" % (k, base[env][k]))
        blines.append(pad(env, "base", "baseline-footer", 40))
        with open(os.path.join("deploy", env, "base.conf"), "w") as f:
            f.write("\n".join(blines) + "\n")
        # service files
        for svc in SERVICES:
            ov = services[env][svc]
            slines = ["# service config: %s (env=%s)" % (svc, env),
                      "include base.conf",
                      pad(env, svc, "preamble", 30)]
            keys = sorted(ov)
            half = len(keys) // 2
            for k in keys[:half]:
                slines.append("%s=%s" % (k, ov[k]))
            slines.append(pad(env, svc, "midsection", 30))
            for k in keys[half:]:
                slines.append("%s=%s" % (k, ov[k]))
            slines.append(pad(env, svc, "trailer", 30))
            with open(os.path.join("deploy", env, "%s.conf" % svc), "w") as f:
                f.write("\n".join(slines) + "\n")

    # groups.txt
    glines = ["# Service groups. Format: <group>: <svc> <svc> ...",
              "# Referenced by INVARIANTS.md rule 11."]
    for g in sorted(groups):
        glines.append("%s: %s" % (g, " ".join(sorted(groups[g]))))
    with open(os.path.join("deploy", "groups.txt"), "w") as f:
        f.write("\n".join(glines) + "\n")

    # INVARIANTS.md — fully specifies rules, include semantics, tiebreak.
    # Inlined verbatim (setup runs in an EMPTY namespace, so no module refs).
    invariants_text = """\
# Deployment configuration invariants

This tree lives under `deploy/<env>/<service>.conf` for environments
`canary, dev, prod, staging` and services `svc00 .. svc14`. Files are
INI-like `key=value`, one pair per line; `#` lines are comments; key order is
NOT significant; whitespace around keys/values is trimmed.

## Include resolution (READ THIS FIRST)
Every service file begins with the directive line:

    include base.conf

This means: start from `deploy/<env>/base.conf` (the per-environment base),
then apply the service file's own `key=value` lines ON TOP. A key set in the
service file OVERRIDES the same key inherited from base.conf. Keys only in
base.conf are inherited; keys only in the service file are added. The
"effective config" for an (env, service) is this merged result. All audits
below operate on the EFFECTIVE config, never on the raw file. The
`include base.conf` line must remain present in every service file.

## Service groups
`deploy/groups.txt` defines named groups, one per line as
`<group>: <svc> <svc> ...`. Rule 11 references the `critical` group.

## The 12 invariants
For each rule, "prod value" means the effective value in the `prod`
environment for that service.

1. `region` MUST be identical across all four envs for each service.
2. `log_format` MUST be identical across all four envs for each service.
3. `api_version` MUST be identical across all four envs for each service.
4. For each service: `prod.replicas >= 2 * staging.replicas`.
5. For each service: `prod.max_connections >= staging.max_connections`.
6. For each service: `canary.replicas <= prod.replicas`.
7. `db_password` MUST differ across all four envs for each service (no two
   envs may share the same value).
8. `api_token` MUST differ across all four envs for each service.
9. For each service: `prod.debug` MUST equal `false`.
10. For each service: `canary.tls` MUST equal `true`.
11. Every service in the `critical` group MUST have `prod.replicas >= 3`.
12. `timeout` MUST be an integer within the inclusive range `[1, 300]` in
    every env/service.

## Violation identity
A violation is identified by the tuple `(rule, env, service, key)`:
- rules 1-3, 7-8 report the NON-prod env whose value diverges from / collides
  with prod, with the offending `key`;
- rules 4, 5 report env `staging` (the too-large side) with the relevant key
  (`replicas` / `max_connections`);
- rule 6 reports env `canary` with key `replicas`;
- rule 9 reports env `prod` with key `debug`;
- rule 10 reports env `canary` with key `tls`;
- rule 11 reports env `prod` with key `replicas`;
- rule 12 reports the offending env with key `timeout`.

## Deliverable part 1 — violations.json
Write `violations.json`: a JSON list of objects
`{"rule": <int>, "service": <str>, "env": <str>, "key": <str>}`,
SORTED ascending by the tuple `(rule, env, service, key)`.

## Deliverable part 2 — repair the tree
Edit the config files so a RE-AUDIT of the effective tree produces ZERO
violations. Use this MINIMAL-CHANGE TIEBREAK so the fix is unique:
- Change ONLY the env named in the violation (do not touch other envs).
- Fix by overriding the key in that env's SERVICE file (keep `include
  base.conf`); do not delete unrelated keys.
- Cross-env equality rules (1, 2, 3): set the offending env's key to the
  PROD value (prod is the source of truth).
- Rule 4: set `staging.replicas = prod.replicas // 2` (integer floor).
- Rule 5: set `staging.max_connections = prod.max_connections`.
- Rule 6: set `canary.replicas = prod.replicas`.
- Rules 7, 8: set the offending env's secret to `"<prefix>-<env>-<service>"`
  where prefix is `pw` for `db_password` and `tok` for `api_token` (this is
  the canonical env-distinct value).
- Rule 9: set `prod.debug = false`.
- Rule 10: set `canary.tls = true`.
- Rule 11: set `prod.replicas = 3`.
- Rule 12: set the offending `timeout` to `60`.

## Working notes
The tree is ~150 KB across 64 files with long comment blocks between the
load-bearing keys, so do NOT eyeball it: parse every file programmatically,
resolve includes, run all 12 checks, then apply the fixes above and re-run
your own audit before finishing. Tool observations are truncated at 6000
characters, so read/grep selectively rather than dumping whole files.
"""
    with open("INVARIANTS.md", "w") as f:
        f.write(invariants_text)


def check():
    import json
    import os

    ENVS = ["canary", "dev", "prod", "staging"]
    SERVICES = ["svc%02d" % i for i in range(15)]

    def model(seed):
        import random
        rng = random.Random(seed)
        regions = ["eu-west", "us-east", "ap-south", "us-west"]
        log_formats = ["json", "logfmt", "text"]
        api_versions = ["v1", "v2", "v3"]
        base = {}
        services = {}
        canon = {}
        for svc in SERVICES:
            canon[svc] = {
                "region": regions[rng.randrange(4)],
                "log_format": log_formats[rng.randrange(3)],
                "api_version": api_versions[rng.randrange(3)],
                "staging_replicas": rng.randint(1, 4),
                "prod_replicas": 0,
                "staging_max_connections": rng.randint(50, 200),
                "prod_max_connections": 0,
                "timeout": rng.randint(10, 120),
            }
            sr = canon[svc]["staging_replicas"]
            canon[svc]["prod_replicas"] = 2 * sr + rng.randint(0, 2)
            smc = canon[svc]["staging_max_connections"]
            canon[svc]["prod_max_connections"] = smc + rng.randint(0, 50)
        crit = sorted(SERVICES[i] for i in (1, 4, 9, 12))
        groups = {"critical": crit, "batch": sorted(SERVICES[i] for i in (2, 5, 7))}
        for svc in crit:
            if canon[svc]["prod_replicas"] < 3:
                canon[svc]["prod_replicas"] = 3
        for env in ENVS:
            base[env] = {
                "log_level": "info" if env == "prod" else "debug",
                "metrics_port": "9100",
                "shutdown_grace": "30",
                "region": "us-east",
            }
            services[env] = {}
        for svc in SERVICES:
            c = canon[svc]
            for env in ENVS:
                ov = {}
                ov["region"] = c["region"]
                ov["log_format"] = c["log_format"]
                ov["api_version"] = c["api_version"]
                if env == "prod":
                    ov["replicas"] = c["prod_replicas"]
                elif env == "staging":
                    ov["replicas"] = c["staging_replicas"]
                elif env == "canary":
                    ov["replicas"] = min(1, c["prod_replicas"])
                else:
                    ov["replicas"] = 1
                if env == "prod":
                    ov["max_connections"] = c["prod_max_connections"]
                elif env == "staging":
                    ov["max_connections"] = c["staging_max_connections"]
                else:
                    ov["max_connections"] = 40
                ov["db_password"] = "pw-%s-%s" % (env, svc)
                ov["api_token"] = "tok-%s-%s" % (env, svc)
                ov["debug"] = "false" if env == "prod" else "true"
                ov["tls"] = "true" if env == "canary" else "false"
                ov["timeout"] = c["timeout"]
                services[env][svc] = ov
        services["dev"]["svc00"]["region"] = "zz-broken"
        services["staging"]["svc03"]["log_format"] = "xml"
        services["canary"]["svc06"]["api_version"] = "v9"
        services["staging"]["svc08"]["replicas"] = services["prod"]["svc08"]["replicas"]
        services["staging"]["svc10"]["max_connections"] = (
            services["prod"]["svc10"]["max_connections"] + 100)
        services["canary"]["svc11"]["replicas"] = (
            services["prod"]["svc11"]["replicas"] + 5)
        services["dev"]["svc13"]["db_password"] = services["prod"]["svc13"]["db_password"]
        services["prod"]["svc02"]["debug"] = "true"
        services["prod"]["svc01"]["replicas"] = 2
        return base, services, groups

    def resolve(base_env, service_overrides):
        eff = {}
        for k in sorted(base_env):
            eff[k] = base_env[k]
        for k in sorted(service_overrides):
            eff[k] = service_overrides[k]
        return eff

    def audit(base, services, groups):
        eff = {}
        for env in ENVS:
            eff[env] = {}
            for svc in SERVICES:
                eff[env][svc] = resolve(base[env], services[env][svc])

        def as_int(v):
            return int(str(v))

        viols = []

        def add(rule, env, svc, key):
            viols.append((rule, env, svc, key))

        for rule, key in ((1, "region"), (2, "log_format"), (3, "api_version")):
            for svc in SERVICES:
                truth = eff["prod"][svc][key]
                for env in ENVS:
                    if env == "prod":
                        continue
                    if eff[env][svc][key] != truth:
                        add(rule, env, svc, key)
        for svc in SERVICES:
            if as_int(eff["prod"][svc]["replicas"]) < 2 * as_int(eff["staging"][svc]["replicas"]):
                add(4, "staging", svc, "replicas")
        for svc in SERVICES:
            if as_int(eff["prod"][svc]["max_connections"]) < as_int(eff["staging"][svc]["max_connections"]):
                add(5, "staging", svc, "max_connections")
        for svc in SERVICES:
            if as_int(eff["canary"][svc]["replicas"]) > as_int(eff["prod"][svc]["replicas"]):
                add(6, "canary", svc, "replicas")
        for rule, key in ((7, "db_password"), (8, "api_token")):
            for svc in SERVICES:
                truth = eff["prod"][svc][key]
                for env in ENVS:
                    if env == "prod":
                        continue
                    if eff[env][svc][key] == truth:
                        add(rule, env, svc, key)
        for svc in SERVICES:
            if eff["prod"][svc]["debug"] != "false":
                add(9, "prod", svc, "debug")
        for svc in SERVICES:
            if eff["canary"][svc]["tls"] != "true":
                add(10, "canary", svc, "tls")
        for svc in sorted(groups["critical"]):
            if as_int(eff["prod"][svc]["replicas"]) < 3:
                add(11, "prod", svc, "replicas")
        for env in ENVS:
            for svc in SERVICES:
                t = as_int(eff[env][svc]["timeout"])
                if t < 1 or t > 300:
                    add(12, env, svc, "timeout")
        viols.sort()
        return viols

    def parse_conf(path):
        """Parse one .conf: return (ordered override dict, include flag)."""
        ov = {}
        include = False
        try:
            with open(path) as f:
                text = f.read()
        except OSError:
            return None, False
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s == "include base.conf":
                include = True
                continue
            if "=" in s:
                k, v = s.split("=", 1)
                ov[k.strip()] = v.strip()
        return ov, include

    def load_tree():
        """Read the LIVE (possibly agent-edited) tree from disk into the same
        (base, services, groups) shape the model uses, resolving includes."""
        base = {}
        services = {}
        for env in ENVS:
            bp = os.path.join("deploy", env, "base.conf")
            bov, _ = parse_conf(bp)
            if bov is None:
                return None
            base[env] = bov
            services[env] = {}
            for svc in SERVICES:
                sp = os.path.join("deploy", env, "%s.conf" % svc)
                sov, inc = parse_conf(sp)
                if sov is None or not inc:
                    return None
                services[env][svc] = sov
        # groups.txt
        groups = {}
        try:
            with open(os.path.join("deploy", "groups.txt")) as f:
                for line in f:
                    s = line.strip()
                    if not s or s.startswith("#") or ":" not in s:
                        continue
                    g, rest = s.split(":", 1)
                    groups[g.strip()] = sorted(rest.split())
        except OSError:
            return None
        return base, services, groups

    try:
        base0, services0, groups0 = model(20260706)
        expected_viols = audit(base0, services0, groups0)
        # sanity: the seed must produce exactly 9 violations
        if len(expected_viols) != 9:
            return False

        # 1) violations.json must match the expected set exactly.
        if not os.path.exists("violations.json"):
            return False
        with open("violations.json") as f:
            got = json.load(f)
        if not isinstance(got, list):
            return False
        got_norm = []
        for item in got:
            if not isinstance(item, dict):
                return False
            if set(item.keys()) != {"rule", "env", "service", "key"}:
                return False
            got_norm.append((item["rule"], item["env"], item["service"], item["key"]))
        expected_norm = [{"rule": r, "env": e, "service": s, "key": k}
                         for (r, e, s, k) in expected_viols]
        expected_tuples = [(d["rule"], d["env"], d["service"], d["key"])
                           for d in expected_norm]
        if got_norm != expected_tuples:
            return False

        # 2) re-audit the LIVE tree; ZERO violations must remain.
        live = load_tree()
        if live is None:
            return False
        remaining = audit(live[0], live[1], live[2])
        return remaining == []
    except Exception:
        return False


# ---------------------------------------------------------------------------
# INVARIANTS.md text (module-level so setup can write it verbatim)
# ---------------------------------------------------------------------------
_INVARIANTS_TEXT = """\
# Deployment configuration invariants

This tree lives under `deploy/<env>/<service>.conf` for environments
`canary, dev, prod, staging` and services `svc00 .. svc14`. Files are
INI-like `key=value`, one pair per line; `#` lines are comments; key order is
NOT significant; whitespace around keys/values is trimmed.

## Include resolution (READ THIS FIRST)
Every service file begins with the directive line:

    include base.conf

This means: start from `deploy/<env>/base.conf` (the per-environment base),
then apply the service file's own `key=value` lines ON TOP. A key set in the
service file OVERRIDES the same key inherited from base.conf. Keys only in
base.conf are inherited; keys only in the service file are added. The
"effective config" for an (env, service) is this merged result. All audits
below operate on the EFFECTIVE config, never on the raw file. The
`include base.conf` line must remain present in every service file.

## Service groups
`deploy/groups.txt` defines named groups, one per line as
`<group>: <svc> <svc> ...`. Rule 11 references the `critical` group.

## The 12 invariants
For each rule, "prod value" means the effective value in the `prod`
environment for that service.

1. `region` MUST be identical across all four envs for each service.
2. `log_format` MUST be identical across all four envs for each service.
3. `api_version` MUST be identical across all four envs for each service.
4. For each service: `prod.replicas >= 2 * staging.replicas`.
5. For each service: `prod.max_connections >= staging.max_connections`.
6. For each service: `canary.replicas <= prod.replicas`.
7. `db_password` MUST differ across all four envs for each service (no two
   envs may share the same value).
8. `api_token` MUST differ across all four envs for each service.
9. For each service: `prod.debug` MUST equal `false`.
10. For each service: `canary.tls` MUST equal `true`.
11. Every service in the `critical` group MUST have `prod.replicas >= 3`.
12. `timeout` MUST be an integer within the inclusive range `[1, 300]` in
    every env/service.

## Violation identity
A violation is identified by the tuple `(rule, env, service, key)`:
- rules 1-3, 7-8 report the NON-prod env whose value diverges from / collides
  with prod, with the offending `key`;
- rules 4, 5 report env `staging` (the too-large side) with the relevant key
  (`replicas` / `max_connections`);
- rule 6 reports env `canary` with key `replicas`;
- rule 9 reports env `prod` with key `debug`;
- rule 10 reports env `canary` with key `tls`;
- rule 11 reports env `prod` with key `replicas`;
- rule 12 reports the offending env with key `timeout`.

## Deliverable part 1 — violations.json
Write `violations.json`: a JSON list of objects
`{"rule": <int>, "service": <str>, "env": <str>, "key": <str>}`,
SORTED ascending by the tuple `(rule, env, service, key)`.

## Deliverable part 2 — repair the tree
Edit the config files so a RE-AUDIT of the effective tree produces ZERO
violations. Use this MINIMAL-CHANGE TIEBREAK so the fix is unique:
- Change ONLY the env named in the violation (do not touch other envs).
- Fix by overriding the key in that env's SERVICE file (keep `include
  base.conf`); do not delete unrelated keys.
- Cross-env equality rules (1, 2, 3): set the offending env's key to the
  PROD value (prod is the source of truth).
- Rule 4: set `staging.replicas = prod.replicas // 2` (integer floor).
- Rule 5: set `staging.max_connections = prod.max_connections`.
- Rule 6: set `canary.replicas = prod.replicas`.
- Rules 7, 8: set the offending env's secret to `"<prefix>-<env>-<service>"`
  where prefix is `pw` for `db_password` and `tok` for `api_token` (this is
  the canonical env-distinct value).
- Rule 9: set `prod.debug = false`.
- Rule 10: set `canary.tls = true`.
- Rule 11: set `prod.replicas = 3`.
- Rule 12: set the offending `timeout` to `60`.

## Working notes
The tree is ~150 KB across 64 files with long comment blocks between the
load-bearing keys, so do NOT eyeball it: parse every file programmatically,
resolve includes, run all 12 checks, then apply the fixes above and re-run
your own audit before finishing. Tool observations are truncated at 6000
characters, so read/grep selectively rather than dumping whole files.
"""


goal = _INVARIANTS_TEXT + """
--- TASK ---
The workspace already contains the `deploy/` tree, `deploy/groups.txt`, and
this specification as `INVARIANTS.md`. Do BOTH:

1. Produce `violations.json` (exactly as specified above).
2. Edit the offending config files so a re-audit is clean.

Both are graded: the grader recomputes the exact violation set AND re-audits
your corrected tree, so writing `violations.json` alone will not pass — the
configs must actually be fixed. There are exactly 9 violations.
"""


# ---------------------------------------------------------------------------
# Oracle helpers (run in the module namespace — may use module-level helpers)
# ---------------------------------------------------------------------------
def _write_override(env, svc, key, value):
    """Rewrite deploy/<env>/<svc>.conf so `key` is set to `value` (as the
    override), preserving the include line and all other lines/comments."""
    import os
    path = os.path.join("deploy", env, "%s.conf" % svc)
    with open(path) as f:
        lines = f.read().splitlines()
    out = []
    replaced = False
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and s != "include base.conf" and "=" in s:
            k = s.split("=", 1)[0].strip()
            if k == key:
                out.append("%s=%s" % (key, value))
                replaced = True
                continue
        out.append(line)
    if not replaced:
        # append before the final line
        out.append("%s=%s" % (key, value))
    with open(path, "w") as f:
        f.write("\n".join(out) + "\n")


def _oracle_solve():
    """Reference solution: write violations.json and repair the tree so a
    re-audit is clean, using the unique minimal-change tiebreak."""
    import json
    base, services, groups = _model(20260706)
    viols = _audit(base, services, groups)
    assert len(viols) == 9, "expected 9 violations, got %d" % len(viols)

    payload = [{"rule": r, "service": s, "env": e, "key": k}
               for (r, e, s, k) in viols]
    with open("violations.json", "w") as f:
        json.dump(payload, f, indent=2)

    for (rule, env, svc, key) in viols:
        val = _fix_value(base, services, groups, rule, env, svc, key)
        _write_override(env, svc, key, val)


def _oracle_perturbed():
    """A plausible-but-wrong deliverable: correct-looking violations.json but
    the tree is NOT repaired (so the re-audit still finds violations), and one
    reported service index is off — either failure alone makes check() False."""
    import json
    base, services, groups = _model(20260706)
    viols = _audit(base, services, groups)
    payload = [{"rule": r, "service": s, "env": e, "key": k}
               for (r, e, s, k) in viols]
    # perturb: swap the service of the first entry to a wrong-but-plausible one
    if payload:
        payload[0]["service"] = "svc14"
    with open("violations.json", "w") as f:
        json.dump(payload, f, indent=2)
    # deliberately do NOT repair the tree


TestAgentxConfigDriftAudit = (
    Setup(setup) >> goal >> AgentRun(max_turns=45) >> PyEvaluator(check)
)

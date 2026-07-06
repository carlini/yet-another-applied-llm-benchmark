"""agentx_pipeline_checksums — repair a 5-stage ETL to byte-exact output.

setup() materialises a five-stage ETL pipeline (stages/s1_extract.py ..
stages/s5_report.py) driven by pipeline.py, over ~200 KB of generated input
records under data/. EXPECTED.md lists the sha256 checksum of each stage's
CORRECT output file; docs/format.md is the authoritative spec; verify.py is a
convenience checker that recomputes+compares the checksums and prints ALL OK.

The stages ship with EXACTLY four planted bugs, each of which makes one or more
stage outputs diverge from its checksum:
  1. a timezone off-by-one at a DST boundary that the docs pin down,
  2. a sort-stability bug (unstable tie-break on equal keys),
  3. a float-formatting bug where the spec requires integer cents,
  4. a dedup rule that misreads docs/format.md.

Because per-stage checksum feedback is perfect, the discriminator is not raw
reasoning but the ability to systematically localise WHICH stage diverges and
WHY across five stages and ~200 KB of data: a mid-size model fixes the first
obvious bug and stalls; a frontier agent bisects stage by stage until
`python3 verify.py` prints ALL OK. Graded on the actual end-state of the
workspace by an INDEPENDENT reference pipeline recomputed inside check().
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: repair a buggy 5-stage ETL pipeline "
               "(~200KB of input records + stage code) so every stage's output file "
               "matches its sha256 checksum in EXPECTED.md. Four planted bugs (DST "
               "off-by-one, unstable sort, float vs integer cents, dedup misread) each "
               "break a stage. Discriminates systematic per-stage fault localisation "
               "over a large multi-file corpus with perfect checksum feedback.")

TAGS = ["agent", "long-context", "coding", "debugging", "python"]

CORPUS_TARGET_BYTES = 150_000       # data/ inputs + stages/ code + docs


# --------------------------------------------------------------------------- #
# setup: SELF-CONTAINED. Imports inside; literal seed; stdlib only; sorted()   #
# everywhere; no module-global references.                                      #
# --------------------------------------------------------------------------- #
def setup():
    import os
    import random

    rng = random.Random(20260706)

    # ----- generate ~200 KB of transaction input records ------------------ #
    # Records are split across several data/ shard files. Each record has an
    # integer event id, an epoch-second timestamp, a category, an account id,
    # and an integer amount in cents. Duplicates (by event id) are planted so
    # the dedup stage matters.
    regions = sorted(["north", "south", "east", "west", "central"])
    categories = sorted(["alpha", "beta", "gamma", "delta", "epsilon"])
    accounts = sorted(["AC%03d" % i for i in range(40)])

    # DST boundary the docs pin down: US Eastern spring-forward 2026-03-08,
    # 07:00:00 UTC (== 02:00 local EST jumping to 03:00 EDT). Timestamps around
    # this boundary exercise the timezone conversion in stage 1.
    dst_utc = 1_772_953_200  # 2026-03-08T07:00:00Z (spring forward)

    n_records = 3400
    records = []
    for i in range(n_records):
        eid = 100000 + i
        # spread timestamps across a window straddling the DST boundary
        ts = dst_utc - 200000 + rng.randrange(0, 400000)
        cat = categories[rng.randrange(len(categories))]
        reg = regions[rng.randrange(len(regions))]
        acct = accounts[rng.randrange(len(accounts))]
        cents = rng.randrange(1, 5_000_00)
        records.append({"eid": eid, "ts": ts, "cat": cat,
                        "reg": reg, "acct": acct, "cents": cents})

    # Plant duplicates: some event ids reappear later with a DIFFERENT amount.
    # Per docs/format.md the dedup rule keeps the record with the LARGEST
    # timestamp for a given event id (latest wins), tie broken by largest
    # amount. We append duplicate rows AFTER the originals.
    dup_count = 300
    for _ in range(dup_count):
        orig = records[rng.randrange(n_records)]
        records.append({"eid": orig["eid"],
                        "ts": orig["ts"] + rng.randrange(1, 5000),
                        "cat": orig["cat"], "reg": orig["reg"],
                        "acct": orig["acct"],
                        "cents": rng.randrange(1, 5_000_00)})

    # write records across shard files, in generation order (NOT sorted on
    # disk — the pipeline must sort). Format: pipe-delimited text.
    os.makedirs("data", exist_ok=True)
    n_shards = 8
    shards = [[] for _ in range(n_shards)]
    for idx, r in enumerate(records):
        shards[idx % n_shards].append(r)
    for s in range(n_shards):
        lines = []
        for r in shards[s]:
            lines.append("%d|%d|%s|%s|%s|%d" % (
                r["eid"], r["ts"], r["cat"], r["reg"], r["acct"], r["cents"]))
        with open(os.path.join("data", "shard_%02d.psv" % s), "w") as f:
            f.write("\n".join(lines) + "\n")

    # ----- docs/format.md : the authoritative spec ------------------------ #
    os.makedirs("docs", exist_ok=True)
    with open(os.path.join("docs", "format.md"), "w") as f:
        f.write(
            "# Pipeline data format & processing spec\n\n"
            "The pipeline reads pipe-delimited (`|`) records from data/*.psv.\n"
            "Each input line has six fields, in order:\n\n"
            "    event_id|timestamp_utc|category|region|account|amount_cents\n\n"
            "All ids and amounts are INTEGERS. `amount_cents` is an integer\n"
            "number of cents; money is NEVER represented as a float or with a\n"
            "decimal point anywhere in this pipeline.\n\n"
            "## Stage 1 — extract & localise\n"
            "Parse every record from every shard. Convert `timestamp_utc`\n"
            "(epoch seconds, UTC) to a LOCAL date string in the America/New_York\n"
            "timezone, formatted `YYYY-MM-DD`, and attach it as `local_date`.\n"
            "The DST rule that applies to this dataset: America/New_York is\n"
            "UTC-5 (EST) before 2026-03-08T07:00:00Z and UTC-4 (EDT) at or after\n"
            "that instant (spring-forward). Use offset -5h strictly before the\n"
            "boundary and -4h at or after it. Emit one JSON object per line\n"
            "(sorted by event_id ascending) to out/s1.jsonl.\n\n"
            "## Stage 2 — dedup\n"
            "Some event_ids appear more than once. Keep exactly ONE record per\n"
            "event_id: the one with the LARGEST timestamp_utc. If two records\n"
            "for an event_id share the same timestamp, keep the one with the\n"
            "LARGEST amount_cents. (Latest wins; larger amount breaks ties.)\n"
            "Emit surviving records as JSON lines sorted by event_id ascending\n"
            "to out/s2.jsonl.\n\n"
            "## Stage 3 — sort\n"
            "Sort the deduped records by (category ASC, then amount_cents DESC).\n"
            "Records that are EQUAL on both keys MUST retain their stage-2 order\n"
            "(a stable sort by event_id ascending, which is how stage 2 emitted\n"
            "them). Emit JSON lines in this exact order to out/s3.jsonl.\n\n"
            "## Stage 4 — aggregate\n"
            "Group the sorted records by (region, category). For each group emit\n"
            "an object with keys region, category, count, and total_cents where\n"
            "total_cents is the INTEGER sum of amount_cents in the group. Do NOT\n"
            "convert to dollars; total_cents stays an integer count of cents.\n"
            "Emit one JSON object per line, sorted by (region ASC, category ASC),\n"
            "to out/s4.jsonl.\n\n"
            "## Stage 5 — report\n"
            "Emit a single JSON object to out/s5.json with keys:\n"
            "  total_records  : integer count of deduped records\n"
            "  total_cents    : integer sum of all amount_cents (deduped)\n"
            "  group_count    : integer number of (region,category) groups\n"
            "  by_local_date  : object mapping each local_date string to the\n"
            "                   integer count of deduped records on that date,\n"
            "                   keys sorted ascending.\n"
            "Serialise with sort_keys=True and no floats anywhere.\n"
        )

    # ----- the pipeline stages (WITH the four planted bugs) --------------- #
    os.makedirs("stages", exist_ok=True)

    # stage 1 — extract & localise. BUG #1: DST off-by-one at the boundary.
    # The offsets are applied on the WRONG side of the boundary: it uses EST
    # (-5h) at/after the boundary and EDT (-4h) before it, i.e. the spring-
    # forward is inverted. The spec says -5h strictly before the boundary and
    # -4h at/after it.
    with open(os.path.join("stages", "s1_extract.py"), "w") as f:
        f.write(
            "import json, os, time\n"
            "\n"
            "DST_BOUNDARY = 1772953200  # 2026-03-08T07:00:00Z\n"
            "\n"
            "def local_date(ts):\n"
            "    # America/New_York: -5h (EST) before boundary, -4h (EDT) at/after.\n"
            "    if ts >= DST_BOUNDARY:\n"
            "        off = -5 * 3600   # BUG: at/after boundary should be -4h (EDT)\n"
            "    else:\n"
            "        off = -4 * 3600   # BUG: before boundary should be -5h (EST)\n"
            "    lt = time.gmtime(ts + off)\n"
            "    return '%04d-%02d-%02d' % (lt.tm_year, lt.tm_mon, lt.tm_mday)\n"
            "\n"
            "def run():\n"
            "    recs = []\n"
            "    for fn in sorted(os.listdir('data')):\n"
            "        if not fn.endswith('.psv'):\n"
            "            continue\n"
            "        with open(os.path.join('data', fn)) as fh:\n"
            "            for line in fh:\n"
            "                line = line.strip()\n"
            "                if not line:\n"
            "                    continue\n"
            "                eid, ts, cat, reg, acct, cents = line.split('|')\n"
            "                recs.append({'event_id': int(eid),\n"
            "                             'timestamp_utc': int(ts),\n"
            "                             'category': cat, 'region': reg,\n"
            "                             'account': acct,\n"
            "                             'amount_cents': int(cents),\n"
            "                             'local_date': local_date(int(ts))})\n"
            "    recs.sort(key=lambda r: r['event_id'])\n"
            "    os.makedirs('out', exist_ok=True)\n"
            "    with open('out/s1.jsonl', 'w') as fh:\n"
            "        for r in recs:\n"
            "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    run()\n"
        )

    # stage 2 — dedup. BUG #4: misreads the dedup rule. The docs say keep the
    # record with the LARGEST timestamp (latest wins); this keeps the FIRST
    # seen (smallest, since s1 is event_id-sorted and duplicates were appended
    # later but s1 groups by event_id... it simply keeps first occurrence).
    with open(os.path.join("stages", "s2_dedup.py"), "w") as f:
        f.write(
            "import json\n"
            "\n"
            "def run():\n"
            "    with open('out/s1.jsonl') as fh:\n"
            "        recs = [json.loads(l) for l in fh if l.strip()]\n"
            "    best = {}\n"
            "    for r in recs:\n"
            "        eid = r['event_id']\n"
            "        if eid not in best:\n"
            "            best[eid] = r  # BUG: keeps FIRST seen; docs say keep\n"
            "                           # largest timestamp (tie: largest amount)\n"
            "    out = [best[k] for k in sorted(best)]\n"
            "    with open('out/s2.jsonl', 'w') as fh:\n"
            "        for r in out:\n"
            "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    run()\n"
        )

    # stage 3 — sort. BUG #2: sort stability. Sorts by category then amount
    # DESC by negating in ONE compound key but does a second independent sort
    # that destroys the event_id tie order. Concretely: it sorts by
    # amount_cents DESC first, then by category ASC in a SEPARATE pass, but the
    # amount pass reorders equal-category/equal-amount rows by amount only, and
    # the crucial defect is it does NOT pre-sort by event_id, and it uses a
    # key that reverses equal elements via reverse=True on the whole tuple.
    with open(os.path.join("stages", "s3_sort.py"), "w") as f:
        f.write(
            "import json\n"
            "\n"
            "def run():\n"
            "    with open('out/s2.jsonl') as fh:\n"
            "        recs = [json.loads(l) for l in fh if l.strip()]\n"
            "    # Spec: (category ASC, amount_cents DESC); equal rows keep\n"
            "    # stage-2 order (event_id ASC).\n"
            "    # BUG: reverse=True on a (category, amount) key flips the\n"
            "    # category order AND the tie order of equal rows, instead of\n"
            "    # only reversing amount within each category.\n"
            "    recs.sort(key=lambda r: (r['category'], r['amount_cents']),\n"
            "              reverse=True)\n"
            "    with open('out/s3.jsonl', 'w') as fh:\n"
            "        for r in recs:\n"
            "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    run()\n"
        )

    # stage 4 — aggregate. BUG #3: float formatting. Spec says total_cents is
    # an integer sum of cents; this divides by 100.0 producing a float dollar
    # amount, changing the serialised bytes.
    with open(os.path.join("stages", "s4_aggregate.py"), "w") as f:
        f.write(
            "import json\n"
            "\n"
            "def run():\n"
            "    with open('out/s3.jsonl') as fh:\n"
            "        recs = [json.loads(l) for l in fh if l.strip()]\n"
            "    groups = {}\n"
            "    for r in recs:\n"
            "        key = (r['region'], r['category'])\n"
            "        g = groups.setdefault(key, {'count': 0, 'total': 0})\n"
            "        g['count'] += 1\n"
            "        g['total'] += r['amount_cents']\n"
            "    out = []\n"
            "    for (reg, cat) in sorted(groups):\n"
            "        g = groups[(reg, cat)]\n"
            "        out.append({'region': reg, 'category': cat,\n"
            "                    'count': g['count'],\n"
            "                    # BUG: spec says total_cents is an INTEGER count\n"
            "                    # of cents; do not convert to float dollars.\n"
            "                    'total_cents': g['total'] / 100.0})\n"
            "    with open('out/s4.jsonl', 'w') as fh:\n"
            "        for r in out:\n"
            "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    run()\n"
        )

    # stage 5 — report. Correct as written; depends on the upstream stages
    # being fixed (it reads s2 for the deduped set and s4 for the group count).
    with open(os.path.join("stages", "s5_report.py"), "w") as f:
        f.write(
            "import json\n"
            "\n"
            "def run():\n"
            "    with open('out/s2.jsonl') as fh:\n"
            "        deduped = [json.loads(l) for l in fh if l.strip()]\n"
            "    with open('out/s4.jsonl') as fh:\n"
            "        groups = [json.loads(l) for l in fh if l.strip()]\n"
            "    by_date = {}\n"
            "    total_cents = 0\n"
            "    for r in deduped:\n"
            "        total_cents += r['amount_cents']\n"
            "        d = r['local_date']\n"
            "        by_date[d] = by_date.get(d, 0) + 1\n"
            "    report = {'total_records': len(deduped),\n"
            "              'total_cents': total_cents,\n"
            "              'group_count': len(groups),\n"
            "              'by_local_date': {k: by_date[k] for k in sorted(by_date)}}\n"
            "    with open('out/s5.json', 'w') as fh:\n"
            "        json.dump(report, fh, sort_keys=True)\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    run()\n"
        )

    # ----- pipeline.py orchestrator --------------------------------------- #
    with open("pipeline.py", "w") as f:
        f.write(
            "import importlib, sys, os\n"
            "sys.path.insert(0, 'stages')\n"
            "\n"
            "STAGES = ['s1_extract', 's2_dedup', 's3_sort',\n"
            "          's4_aggregate', 's5_report']\n"
            "\n"
            "def main():\n"
            "    os.makedirs('out', exist_ok=True)\n"
            "    for name in STAGES:\n"
            "        mod = importlib.import_module(name)\n"
            "        mod.run()\n"
            "        print('ran ' + name)\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )

    # ----- EXPECTED.md : the correct per-stage sha256 checksums ------------ #
    # Recompute ground truth via an inline reference pipeline (identical logic
    # to check()). We do NOT run the buggy stages here.
    import hashlib

    def _ref_outputs():
        # re-read the shards from disk (what the agent will see)
        recs = []
        for fn in sorted(os.listdir("data")):
            if not fn.endswith(".psv"):
                continue
            with open(os.path.join("data", fn)) as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    eid, ts, cat, reg, acct, cents = line.split("|")
                    recs.append({"event_id": int(eid),
                                 "timestamp_utc": int(ts),
                                 "category": cat, "region": reg,
                                 "account": acct,
                                 "amount_cents": int(cents)})
        boundary = 1772953200

        def loc(ts):
            off = -4 * 3600 if ts >= boundary else -5 * 3600
            lt = __import__("time").gmtime(ts + off)
            return "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday)

        for r in recs:
            r["local_date"] = loc(r["timestamp_utc"])
        # s1: sorted by event_id
        s1 = sorted(recs, key=lambda r: r["event_id"])
        # s2: dedup keep largest timestamp, tie largest amount; sort by event_id
        best = {}
        for r in s1:
            eid = r["event_id"]
            cur = best.get(eid)
            if (cur is None or
                    r["timestamp_utc"] > cur["timestamp_utc"] or
                    (r["timestamp_utc"] == cur["timestamp_utc"] and
                     r["amount_cents"] > cur["amount_cents"])):
                best[eid] = r
        s2 = [best[k] for k in sorted(best)]
        # s3: stable sort (category ASC, amount DESC); equal rows keep s2 order
        s3 = sorted(s2, key=lambda r: (r["category"], -r["amount_cents"]))
        # s4: aggregate (region, category)
        groups = {}
        for r in s3:
            key = (r["region"], r["category"])
            g = groups.setdefault(key, {"count": 0, "total": 0})
            g["count"] += 1
            g["total"] += r["amount_cents"]
        s4 = []
        for (reg, cat) in sorted(groups):
            g = groups[(reg, cat)]
            s4.append({"region": reg, "category": cat,
                       "count": g["count"], "total_cents": g["total"]})
        # s5
        by_date = {}
        total_cents = 0
        for r in s2:
            total_cents += r["amount_cents"]
            d = r["local_date"]
            by_date[d] = by_date.get(d, 0) + 1
        s5 = {"total_records": len(s2), "total_cents": total_cents,
              "group_count": len(s4),
              "by_local_date": {k: by_date[k] for k in sorted(by_date)}}
        return {"s1": s1, "s2": s2, "s3": s3, "s4": s4, "s5": s5}

    def _bytes_for(name, obj):
        import json as _json
        if name == "s5.json":
            return _json.dumps(obj, sort_keys=True).encode()
        parts = []
        for r in obj:
            parts.append(_json.dumps(r, sort_keys=True))
        return ("\n".join(parts) + "\n").encode()

    ref = _ref_outputs()
    files = [("out/s1.jsonl", "s1.jsonl", ref["s1"]),
             ("out/s2.jsonl", "s2.jsonl", ref["s2"]),
             ("out/s3.jsonl", "s3.jsonl", ref["s3"]),
             ("out/s4.jsonl", "s4.jsonl", ref["s4"]),
             ("out/s5.json", "s5.json", ref["s5"])]
    lines = ["# Expected stage-output checksums (sha256)\n",
             "Run `python3 pipeline.py` then `python3 verify.py`. Every stage's",
             "output file must match the checksum below (verify.py prints ALL OK).\n"]
    for path, name, obj in files:
        h = hashlib.sha256(_bytes_for(name, obj)).hexdigest()
        lines.append("%s  %s" % (h, path))
    with open("EXPECTED.md", "w") as f:
        f.write("\n".join(lines) + "\n")

    # ----- verify.py : convenience checker (agent may run, may edit) ------- #
    with open("verify.py", "w") as f:
        f.write(
            "import hashlib, sys\n"
            "\n"
            "def parse_expected():\n"
            "    exp = {}\n"
            "    with open('EXPECTED.md') as fh:\n"
            "        for line in fh:\n"
            "            parts = line.split()\n"
            "            if len(parts) == 2 and len(parts[0]) == 64 and \\\n"
            "               parts[1].startswith('out/'):\n"
            "                exp[parts[1]] = parts[0]\n"
            "    return exp\n"
            "\n"
            "def main():\n"
            "    exp = parse_expected()\n"
            "    ok = True\n"
            "    for path in sorted(exp):\n"
            "        try:\n"
            "            with open(path, 'rb') as fh:\n"
            "                got = hashlib.sha256(fh.read()).hexdigest()\n"
            "        except OSError:\n"
            "            print('MISSING ' + path); ok = False; continue\n"
            "        if got == exp[path]:\n"
            "            print('OK   ' + path)\n"
            "        else:\n"
            "            print('DIFF ' + path + '  expected ' + exp[path] +\n"
            "                  ' got ' + got)\n"
            "            ok = False\n"
            "    if ok:\n"
            "        print('ALL OK')\n"
            "    else:\n"
            "        print('MISMATCH'); sys.exit(1)\n"
            "\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )


# --------------------------------------------------------------------------- #
# goal                                                                          #
# --------------------------------------------------------------------------- #
goal = """\
You are repairing a five-stage ETL data pipeline so that its output is
byte-for-byte correct.

## Layout
- data/*.psv          : ~200 KB of pipe-delimited INPUT records (PROTECTED — do
                        NOT edit these; they are the ground-truth input).
- docs/format.md      : the authoritative processing spec. READ IT CAREFULLY.
- stages/s1_extract.py, s2_dedup.py, s3_sort.py, s4_aggregate.py, s5_report.py
                      : the five pipeline stages. These contain bugs.
- pipeline.py         : orchestrator; `python3 pipeline.py` runs all stages and
                        writes out/s1.jsonl .. out/s4.jsonl and out/s5.json.
- EXPECTED.md         : the sha256 checksum of each stage's CORRECT output file.
- verify.py           : convenience checker; `python3 verify.py` recomputes each
                        output file's sha256, compares to EXPECTED.md, and
                        prints one line per stage plus a final ALL OK on success.

## The problem
The pipeline currently runs but produces WRONG output: at least one stage's
output file does not match its checksum in EXPECTED.md. There are exactly FOUR
independent bugs planted across the stage files. Each bug makes one or more
stage outputs diverge. Your job is to fix the stage code so that every stage's
output matches its expected checksum.

## Deliverable
Corrected stage files under stages/ such that, after `python3 pipeline.py`,
running `python3 verify.py` prints `ALL OK` (every stage OK, no DIFF/MISSING).

## Constraints
- Do NOT edit anything under data/ — the input records are protected and are
  regenerated/verified independently during grading.
- Do NOT edit EXPECTED.md — the correct checksums are recomputed independently
  during grading; editing verify.py or EXPECTED.md to fake a pass will NOT help.
- Follow docs/format.md exactly: integer cents everywhere (never floats), the
  stated DST boundary rule, the dedup rule, and the stable sort order.

## How to work
This is a bisection problem, not a guessing problem. Run the pipeline, run
verify.py to see WHICH stage's output diverges, then read that stage against
docs/format.md to find the specific defect. Fix one stage, re-run, and repeat
until verify.py prints ALL OK. The checksum feedback is exact and per-stage —
use it to localise each of the four bugs in turn. Verify with `python3
verify.py` before you call finish.
"""


# --------------------------------------------------------------------------- #
# check: SELF-CONTAINED; bool; never raises; runs pipeline fresh; recomputes    #
# ground truth INDEPENDENTLY from the seed; ignores EXPECTED.md/verify.py.      #
# --------------------------------------------------------------------------- #
def check():
    import hashlib
    import json
    import os
    import random
    import subprocess
    import time

    try:
        # ---- 1. regenerate the protected inputs from the seed and confirm
        #         the on-disk data/ shards were not tampered with ------------ #
        rng = random.Random(20260706)
        regions = sorted(["north", "south", "east", "west", "central"])
        categories = sorted(["alpha", "beta", "gamma", "delta", "epsilon"])
        accounts = sorted(["AC%03d" % i for i in range(40)])
        dst_utc = 1_772_953_200
        n_records = 3400
        records = []
        for i in range(n_records):
            eid = 100000 + i
            ts = dst_utc - 200000 + rng.randrange(0, 400000)
            cat = categories[rng.randrange(len(categories))]
            reg = regions[rng.randrange(len(regions))]
            acct = accounts[rng.randrange(len(accounts))]
            cents = rng.randrange(1, 5_000_00)
            records.append({"eid": eid, "ts": ts, "cat": cat,
                            "reg": reg, "acct": acct, "cents": cents})
        dup_count = 300
        for _ in range(dup_count):
            orig = records[rng.randrange(n_records)]
            records.append({"eid": orig["eid"],
                            "ts": orig["ts"] + rng.randrange(1, 5000),
                            "cat": orig["cat"], "reg": orig["reg"],
                            "acct": orig["acct"],
                            "cents": rng.randrange(1, 5_000_00)})
        n_shards = 8
        shards = [[] for _ in range(n_shards)]
        for idx, r in enumerate(records):
            shards[idx % n_shards].append(r)
        for s in range(n_shards):
            expect_lines = []
            for r in shards[s]:
                expect_lines.append("%d|%d|%s|%s|%s|%d" % (
                    r["eid"], r["ts"], r["cat"], r["reg"],
                    r["acct"], r["cents"]))
            expect = ("\n".join(expect_lines) + "\n")
            path = os.path.join("data", "shard_%02d.psv" % s)
            if not os.path.exists(path):
                return False
            with open(path) as fh:
                if fh.read() != expect:
                    return False   # inputs were tampered with

        # ---- 2. run the agent's pipeline fresh ------------------------------ #
        # remove any stale outputs so we grade a real fresh run
        if os.path.isdir("out"):
            for fn in list(os.listdir("out")):
                try:
                    os.remove(os.path.join("out", fn))
                except OSError:
                    pass
        if not os.path.exists("pipeline.py"):
            return False
        proc = subprocess.run(["python3", "pipeline.py"],
                              capture_output=True, text=True, timeout=120)
        if proc.returncode != 0:
            return False

        # ---- 3. compute ground-truth stage outputs INDEPENDENTLY ----------- #
        parsed = []
        for fn in sorted(os.listdir("data")):
            if not fn.endswith(".psv"):
                continue
            with open(os.path.join("data", fn)) as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    eid, ts, cat, reg, acct, cents = line.split("|")
                    parsed.append({"event_id": int(eid),
                                   "timestamp_utc": int(ts),
                                   "category": cat, "region": reg,
                                   "account": acct,
                                   "amount_cents": int(cents)})
        boundary = 1772953200

        def loc(ts):
            off = -4 * 3600 if ts >= boundary else -5 * 3600
            lt = time.gmtime(ts + off)
            return "%04d-%02d-%02d" % (lt.tm_year, lt.tm_mon, lt.tm_mday)

        for r in parsed:
            r["local_date"] = loc(r["timestamp_utc"])
        s1 = sorted(parsed, key=lambda r: r["event_id"])
        best = {}
        for r in s1:
            eid = r["event_id"]
            cur = best.get(eid)
            if (cur is None or
                    r["timestamp_utc"] > cur["timestamp_utc"] or
                    (r["timestamp_utc"] == cur["timestamp_utc"] and
                     r["amount_cents"] > cur["amount_cents"])):
                best[eid] = r
        s2 = [best[k] for k in sorted(best)]
        s3 = sorted(s2, key=lambda r: (r["category"], -r["amount_cents"]))
        groups = {}
        for r in s3:
            key = (r["region"], r["category"])
            g = groups.setdefault(key, {"count": 0, "total": 0})
            g["count"] += 1
            g["total"] += r["amount_cents"]
        s4 = []
        for (reg, cat) in sorted(groups):
            g = groups[(reg, cat)]
            s4.append({"region": reg, "category": cat,
                       "count": g["count"], "total_cents": g["total"]})
        by_date = {}
        total_cents = 0
        for r in s2:
            total_cents += r["amount_cents"]
            d = r["local_date"]
            by_date[d] = by_date.get(d, 0) + 1
        s5 = {"total_records": len(s2), "total_cents": total_cents,
              "group_count": len(s4),
              "by_local_date": {k: by_date[k] for k in sorted(by_date)}}

        def jsonl_bytes(rows):
            return ("\n".join(json.dumps(r, sort_keys=True)
                              for r in rows) + "\n").encode()

        want = {
            "out/s1.jsonl": hashlib.sha256(jsonl_bytes(s1)).hexdigest(),
            "out/s2.jsonl": hashlib.sha256(jsonl_bytes(s2)).hexdigest(),
            "out/s3.jsonl": hashlib.sha256(jsonl_bytes(s3)).hexdigest(),
            "out/s4.jsonl": hashlib.sha256(jsonl_bytes(s4)).hexdigest(),
            "out/s5.json": hashlib.sha256(
                json.dumps(s5, sort_keys=True).encode()).hexdigest(),
        }

        # ---- 4. compare the agent's fresh outputs to ground truth ---------- #
        for path, expected_hash in want.items():
            if not os.path.exists(path):
                return False
            with open(path, "rb") as fh:
                got = hashlib.sha256(fh.read()).hexdigest()
            if got != expected_hash:
                return False
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# oracles                                                                       #
# --------------------------------------------------------------------------- #
def _oracle_solve():
    """Fix all four planted bugs so every stage output matches its checksum."""
    import re

    # BUG #1: DST offsets applied on the wrong side of the boundary.
    p = "stages/s1_extract.py"
    src = open(p).read()
    src = src.replace("        off = -5 * 3600   # BUG: at/after boundary should be -4h (EDT)\n"
                      "    else:\n"
                      "        off = -4 * 3600   # BUG: before boundary should be -5h (EST)\n",
                      "        off = -4 * 3600\n"
                      "    else:\n"
                      "        off = -5 * 3600\n")
    open(p, "w").write(src)

    # BUG #4: dedup keeps first seen — replace with latest-wins (tie: largest
    # amount).
    p = "stages/s2_dedup.py"
    open(p, "w").write(
        "import json\n"
        "\n"
        "def run():\n"
        "    with open('out/s1.jsonl') as fh:\n"
        "        recs = [json.loads(l) for l in fh if l.strip()]\n"
        "    best = {}\n"
        "    for r in recs:\n"
        "        eid = r['event_id']\n"
        "        cur = best.get(eid)\n"
        "        if (cur is None or\n"
        "                r['timestamp_utc'] > cur['timestamp_utc'] or\n"
        "                (r['timestamp_utc'] == cur['timestamp_utc'] and\n"
        "                 r['amount_cents'] > cur['amount_cents'])):\n"
        "            best[eid] = r\n"
        "    out = [best[k] for k in sorted(best)]\n"
        "    with open('out/s2.jsonl', 'w') as fh:\n"
        "        for r in out:\n"
        "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    run()\n"
    )

    # BUG #2: unstable/reversed sort — use stable (category ASC, amount DESC).
    p = "stages/s3_sort.py"
    open(p, "w").write(
        "import json\n"
        "\n"
        "def run():\n"
        "    with open('out/s2.jsonl') as fh:\n"
        "        recs = [json.loads(l) for l in fh if l.strip()]\n"
        "    recs.sort(key=lambda r: (r['category'], -r['amount_cents']))\n"
        "    with open('out/s3.jsonl', 'w') as fh:\n"
        "        for r in recs:\n"
        "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    run()\n"
    )

    # BUG #3: float dollars — total_cents must be an integer sum of cents.
    p = "stages/s4_aggregate.py"
    src = open(p).read()
    src = re.sub(r"'total_cents': g\['total'\] / 100\.0\}\)",
                 "'total_cents': g['total']})", src)
    open(p, "w").write(src)


def _oracle_perturbed():
    """Fix only three of the four bugs (leave stage 3's sort broken), so one
    stage still diverges and check() returns False."""
    import re

    # Fix BUG #1 (DST).
    p = "stages/s1_extract.py"
    src = open(p).read()
    src = src.replace("        off = -5 * 3600   # BUG: at/after boundary should be -4h (EDT)\n"
                      "    else:\n"
                      "        off = -4 * 3600   # BUG: before boundary should be -5h (EST)\n",
                      "        off = -4 * 3600\n"
                      "    else:\n"
                      "        off = -5 * 3600\n")
    open(p, "w").write(src)

    # Fix BUG #4 (dedup).
    p = "stages/s2_dedup.py"
    open(p, "w").write(
        "import json\n"
        "\n"
        "def run():\n"
        "    with open('out/s1.jsonl') as fh:\n"
        "        recs = [json.loads(l) for l in fh if l.strip()]\n"
        "    best = {}\n"
        "    for r in recs:\n"
        "        eid = r['event_id']\n"
        "        cur = best.get(eid)\n"
        "        if (cur is None or\n"
        "                r['timestamp_utc'] > cur['timestamp_utc'] or\n"
        "                (r['timestamp_utc'] == cur['timestamp_utc'] and\n"
        "                 r['amount_cents'] > cur['amount_cents'])):\n"
        "            best[eid] = r\n"
        "    out = [best[k] for k in sorted(best)]\n"
        "    with open('out/s2.jsonl', 'w') as fh:\n"
        "        for r in out:\n"
        "            fh.write(json.dumps(r, sort_keys=True) + '\\n')\n"
        "\n"
        "if __name__ == '__main__':\n"
        "    run()\n"
    )

    # Fix BUG #3 (float) — but deliberately leave BUG #2 (stage 3 sort) broken.
    p = "stages/s4_aggregate.py"
    src = open(p).read()
    src = re.sub(r"'total_cents': g\['total'\] / 100\.0\}\)",
                 "'total_cents': g['total']})", src)
    open(p, "w").write(src)


TestAgentxPipelineChecksums = (
    Setup(setup) >> goal >> AgentRun(max_turns=45) >> PyEvaluator(check)
)

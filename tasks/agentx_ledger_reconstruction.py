"""agentx_ledger_reconstruction — big-goal double-entry reconstruction.

The goal string itself carries a ~150 KB generated double-entry ledger
(2600 transactions, 30 accounts, 3 currencies in integer minor units). The
workspace holds 40 amendment files plus a precedence policy. The agent must
hold the whole ledger in context, apply the amendments under the precedence /
supersession rules, and emit the exact final per-account, per-currency
balances. A mid-size model reliably drops entries out of a 35k-token prompt;
a frontier agent computes it mechanically.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context: reconstruct exact double-entry account balances "
               "from a ~150KB ledger embedded in the prompt plus 40 amendment files under "
               "a precedence/supersession policy. Discriminates long-context fidelity and "
               "multi-hop rule application over a large in-prompt corpus.")

TAGS = ["agent", "long-context", "reasoning", "coding"]

CORPUS_TARGET_BYTES = 5_000        # workspace corrections/ + policy.md
GOAL_TARGET_BYTES = 130_000        # the in-prompt ledger


# --- canonical generator (kept byte-identical in setup/check/oracle) --------
def _gen(seed):
    import random
    rng = random.Random(seed)
    accounts = ["ACC%02d" % i for i in range(30)]
    currencies = ["EUR", "JPY", "USD"]
    n_txn = 2600
    txns = []
    for i in range(n_txn):
        tid = "T%05d" % i
        ts = 1_000_000 + i * 7 + rng.randint(0, 5)
        ccy = currencies[rng.randrange(3)]
        d = rng.randrange(30)
        c = rng.randrange(30)
        while c == d:
            c = rng.randrange(30)
        amt = rng.randint(1, 100_000)
        memo = "%08x" % rng.randrange(16 ** 8)
        txns.append({"id": tid, "ts": ts, "ccy": ccy,
                     "deb": accounts[d], "cred": accounts[c],
                     "amt": amt, "memo": memo})
    types = ["adjust", "redate", "supersede", "void"]
    amends = []
    for j in range(40):
        aid = "A%03d" % j
        ats = 2_000_000 + j * 11 + rng.randint(0, 3)
        t = types[rng.randrange(4)]
        target_txn = txns[rng.randrange(n_txn)]["id"]
        new_amt = rng.randint(1, 100_000)
        target_amend = "A%03d" % rng.randrange(j) if j > 0 else "A000"
        amends.append({"aid": aid, "ts": ats, "seq": j, "type": t,
                       "txn": target_txn, "new_amt": new_amt,
                       "target_amend": target_amend})
    # Deterministic supersession chain (post-hoc; consumes no rng):
    #   A012 voids T00500; A036 supersedes A012; A038 supersedes A036.
    #   => A036 is deactivated by A038, so A012's void stays active.
    amends[12].update({"type": "void", "txn": "T00500"})
    amends[36].update({"type": "supersede", "target_amend": "A012"})
    amends[38].update({"type": "supersede", "target_amend": "A036"})
    # A005 adjusts a txn that A020 later voids (void wins by precedence).
    amends[5].update({"type": "adjust", "txn": "T01234", "new_amt": 77_000})
    amends[20].update({"type": "void", "txn": "T01234"})
    return txns, amends


def _compute(txns, amends):
    active = {a["aid"]: True for a in amends}
    order = sorted(amends, key=lambda a: (a["ts"], a["seq"]))
    # Resolve supersessions latest -> earliest: an amendment is inactive if a
    # later, still-active `supersede` names it.
    for a in reversed(order):
        if active[a["aid"]] and a["type"] == "supersede":
            if a["target_amend"] in active:
                active[a["target_amend"]] = False
    state = {t["id"]: {"voided": False, "amt": t["amt"]} for t in txns}
    for a in order:
        if not active[a["aid"]]:
            continue
        if a["txn"] not in state:
            continue
        if a["type"] == "void":
            state[a["txn"]]["voided"] = True
        elif a["type"] == "adjust":
            state[a["txn"]]["voided"] = False
            state[a["txn"]]["amt"] = a["new_amt"]
        # redate / supersede: no direct effect on balances
    bal = {}
    for t in txns:
        st = state[t["id"]]
        if st["voided"]:
            continue
        amt = st["amt"]
        bal.setdefault(t["deb"], {}).setdefault(t["ccy"], 0)
        bal.setdefault(t["cred"], {}).setdefault(t["ccy"], 0)
        bal[t["deb"]][t["ccy"]] += amt
        bal[t["cred"]][t["ccy"]] -= amt
    return {acc: {c: bal[acc][c] for c in sorted(bal[acc])} for acc in sorted(bal)}


def _build_goal():
    txns, _ = _gen(20260706)
    lines = []
    for t in txns:
        lines.append("%s ts=%d ccy=%s deb=%s cred=%s amt=%d memo=%s"
                     % (t["id"], t["ts"], t["ccy"], t["deb"], t["cred"],
                        t["amt"], t["memo"]))
    ledger = "\n".join(lines)
    return """\
You are reconstructing final account balances for a double-entry ledger.

## The ledger (authoritative source — it is below, in this message, NOT on disk)
Each line is one transaction:
  <txn_id> ts=<int> ccy=<EUR|JPY|USD> deb=<account> cred=<account> amt=<int minor units> memo=<hex>
Applying a transaction adds `amt` to the debit account and subtracts `amt`
from the credit account, in that transaction's currency. All amounts are
integer minor units — never use floats.

## Amendments (on disk)
The directory ./corrections/ contains 40 JSON amendment files
(amend_000.json .. amend_039.json). ./policy.md defines EXACTLY how to apply
them (types void / adjust / redate / supersede, precedence, and how
supersessions are resolved). Read policy.md carefully — the supersession
resolution order is subtle and a wrong order changes the answer.

## Your deliverable
Write ./answer... no — write ./balances.json: a JSON object mapping each
account that has at least one non-voided posting to an object mapping each
currency that appears for that account (after amendments) to its exact final
integer balance. Rules:
- Account keys sorted ascending; currency keys within each account sorted ascending.
- Balances are integers, may be negative or zero, no thousands separators.
- Include a currency for an account iff at least one non-voided transaction
  touches that account in that currency.

## How to work (the ledger is ~2600 lines — do not try to eyeball it)
The ledger text is large; parse it programmatically. A good approach: write
the ledger lines to a file (they are reproduced verbatim below), read
policy.md and every corrections/*.json, then compute balances with a script.
Verify your own output is valid JSON and sorted before calling finish.

## LEDGER BEGINS
""" + ledger + "\n## LEDGER ENDS\n"


goal = _build_goal()


def setup():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        accounts = ["ACC%02d" % i for i in range(30)]
        currencies = ["EUR", "JPY", "USD"]
        n_txn = 2600
        txns = []
        for i in range(n_txn):
            tid = "T%05d" % i
            ts = 1_000_000 + i * 7 + rng.randint(0, 5)
            ccy = currencies[rng.randrange(3)]
            d = rng.randrange(30)
            c = rng.randrange(30)
            while c == d:
                c = rng.randrange(30)
            amt = rng.randint(1, 100_000)
            memo = "%08x" % rng.randrange(16 ** 8)
            txns.append({"id": tid, "ts": ts, "ccy": ccy,
                         "deb": accounts[d], "cred": accounts[c],
                         "amt": amt, "memo": memo})
        types = ["adjust", "redate", "supersede", "void"]
        amends = []
        for j in range(40):
            aid = "A%03d" % j
            ats = 2_000_000 + j * 11 + rng.randint(0, 3)
            t = types[rng.randrange(4)]
            target_txn = txns[rng.randrange(n_txn)]["id"]
            new_amt = rng.randint(1, 100_000)
            target_amend = "A%03d" % rng.randrange(j) if j > 0 else "A000"
            amends.append({"aid": aid, "ts": ats, "seq": j, "type": t,
                           "txn": target_txn, "new_amt": new_amt,
                           "target_amend": target_amend})
        amends[12].update({"type": "void", "txn": "T00500"})
        amends[36].update({"type": "supersede", "target_amend": "A012"})
        amends[38].update({"type": "supersede", "target_amend": "A036"})
        amends[5].update({"type": "adjust", "txn": "T01234", "new_amt": 77_000})
        amends[20].update({"type": "void", "txn": "T01234"})
        return txns, amends

    _, amends = gen(20260706)
    os.makedirs("corrections", exist_ok=True)
    for a in amends:
        rec = {"amend_id": a["aid"], "timestamp": a["ts"], "type": a["type"]}
        if a["type"] in ("void", "adjust", "redate"):
            rec["target_txn"] = a["txn"]
        if a["type"] == "adjust":
            rec["new_amount"] = a["new_amt"]
        if a["type"] == "redate":
            rec["new_timestamp"] = a["ts"] + 500
        if a["type"] == "supersede":
            rec["target_amend"] = a["target_amend"]
        with open("corrections/amend_%s.json" % a["aid"][1:], "w") as f:
            json.dump(rec, f, indent=2, sort_keys=True)
    with open("policy.md", "w") as f:
        f.write(
            "# Amendment application policy\n\n"
            "Precedence order = ascending (timestamp, then file sequence number "
            "given by the amend_id numeric suffix). Apply as follows.\n\n"
            "## Step 1 — resolve supersessions (latest to earliest)\n"
            "Walk amendments in DESCENDING precedence order. An amendment is "
            "`inactive` if a later, still-active amendment of type `supersede` "
            "names it in `target_amend`. A `supersede` that is itself inactive "
            "does NOT deactivate its target (so a supersede can be undone by an "
            "even later supersede, re-activating the original).\n\n"
            "## Step 2 — apply active amendments (earliest to latest)\n"
            "For each active amendment in ASCENDING precedence order, if its "
            "`target_txn` exists:\n"
            "- `void`   : mark that transaction removed.\n"
            "- `adjust` : set that transaction's amount to `new_amount` and mark "
            "it NOT removed.\n"
            "- `redate` : no effect on balances (changes only the date).\n"
            "- `supersede` : no direct effect on any transaction.\n"
            "The final state of a transaction is whatever the last active "
            "amendment touching it (in ascending order) leaves it as.\n\n"
            "## Step 3 — balances\n"
            "Sum all non-removed transactions: +amount to the debit account, "
            "-amount to the credit account, per currency. Amounts that were "
            "adjusted use the adjusted amount.\n"
        )


def check():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        accounts = ["ACC%02d" % i for i in range(30)]
        currencies = ["EUR", "JPY", "USD"]
        n_txn = 2600
        txns = []
        for i in range(n_txn):
            tid = "T%05d" % i
            ts = 1_000_000 + i * 7 + rng.randint(0, 5)
            ccy = currencies[rng.randrange(3)]
            d = rng.randrange(30)
            c = rng.randrange(30)
            while c == d:
                c = rng.randrange(30)
            amt = rng.randint(1, 100_000)
            memo = "%08x" % rng.randrange(16 ** 8)
            txns.append({"id": tid, "ts": ts, "ccy": ccy,
                         "deb": accounts[d], "cred": accounts[c],
                         "amt": amt, "memo": memo})
        types = ["adjust", "redate", "supersede", "void"]
        amends = []
        for j in range(40):
            aid = "A%03d" % j
            ats = 2_000_000 + j * 11 + rng.randint(0, 3)
            t = types[rng.randrange(4)]
            target_txn = txns[rng.randrange(n_txn)]["id"]
            new_amt = rng.randint(1, 100_000)
            target_amend = "A%03d" % rng.randrange(j) if j > 0 else "A000"
            amends.append({"aid": aid, "ts": ats, "seq": j, "type": t,
                           "txn": target_txn, "new_amt": new_amt,
                           "target_amend": target_amend})
        amends[12].update({"type": "void", "txn": "T00500"})
        amends[36].update({"type": "supersede", "target_amend": "A012"})
        amends[38].update({"type": "supersede", "target_amend": "A036"})
        amends[5].update({"type": "adjust", "txn": "T01234", "new_amt": 77_000})
        amends[20].update({"type": "void", "txn": "T01234"})
        return txns, amends

    def compute(txns, amends):
        active = {a["aid"]: True for a in amends}
        order = sorted(amends, key=lambda a: (a["ts"], a["seq"]))
        for a in reversed(order):
            if active[a["aid"]] and a["type"] == "supersede":
                if a["target_amend"] in active:
                    active[a["target_amend"]] = False
        state = {t["id"]: {"voided": False, "amt": t["amt"]} for t in txns}
        for a in order:
            if not active[a["aid"]]:
                continue
            if a["txn"] not in state:
                continue
            if a["type"] == "void":
                state[a["txn"]]["voided"] = True
            elif a["type"] == "adjust":
                state[a["txn"]]["voided"] = False
                state[a["txn"]]["amt"] = a["new_amt"]
        bal = {}
        for t in txns:
            st = state[t["id"]]
            if st["voided"]:
                continue
            amt = st["amt"]
            bal.setdefault(t["deb"], {}).setdefault(t["ccy"], 0)
            bal.setdefault(t["cred"], {}).setdefault(t["ccy"], 0)
            bal[t["deb"]][t["ccy"]] += amt
            bal[t["cred"]][t["ccy"]] -= amt
        return {acc: {c: bal[acc][c] for c in sorted(bal[acc])}
                for acc in sorted(bal)}

    try:
        if not os.path.exists("balances.json"):
            return False
        with open("balances.json") as f:
            got = json.load(f)
    except Exception:
        return False
    txns, amends = gen(20260706)
    expected = compute(txns, amends)
    return got == expected


def _oracle_solve():
    """Reference solution: run in the workspace after setup()."""
    import json
    import os
    txns, amends = _gen(20260706)
    # oracle reads the on-disk corrections to prove they round-trip, but the
    # authoritative values are regenerated (identical to what setup wrote).
    assert len(os.listdir("corrections")) == 40
    expected = _compute(txns, amends)
    with open("balances.json", "w") as f:
        json.dump(expected, f, sort_keys=True)


def _oracle_perturbed():
    """A plausible-but-wrong answer (one account balance off by one)."""
    import json
    txns, amends = _gen(20260706)
    expected = _compute(txns, amends)
    k = sorted(expected)[0]
    c = sorted(expected[k])[0]
    expected[k][c] += 1
    with open("balances.json", "w") as f:
        json.dump(expected, f, sort_keys=True)


TestAgentxLedgerReconstruction = (
    Setup(setup) >> goal >> AgentRun(max_turns=35) >> PyEvaluator(check)
)

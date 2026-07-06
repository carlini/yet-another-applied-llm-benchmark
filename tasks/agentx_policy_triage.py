"""agentx_policy_triage — layered support-ticket routing over a big corpus.

The workspace holds 150 individual JSON support tickets (~130 KB of free-text
symptom prose) plus a ~10 KB POLICY.md that fully specifies a layered routing
function: an ordered precedence of rules, a keyword table where multi-match
resolves by table order, and exception clauses that override the base rules in a
defined order. The agent must apply the WHOLE policy uniformly to every ticket
and emit triage.csv (ticket_id, queue, priority).

A 27B model reliably drops precedence/exception rules by the ~90th ticket across
a 130 KB corpus (it hand-labels and forgets the tie-breaks); a frontier agent
reads POLICY.md, writes one script that encodes the layered policy, and applies
it to all 150 tickets uniformly. max_turns=40. Observations truncate at 6000
chars, so the agent must grep/sed/script rather than eyeball the corpus.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context: triage 150 JSON support tickets (~130KB of free-text "
               "prose) under a layered POLICY.md (ordered rule precedence, keyword table "
               "resolved by table order, and exception clauses with defined precedence) and "
               "emit an exact triage.csv. Discriminates uniform multi-rule application over a "
               "large on-disk corpus where mid-size models drop rules partway through.")

TAGS = ["agent", "long-context", "reasoning", "coding"]

CORPUS_TARGET_BYTES = 150_000       # tickets/*.json + POLICY.md on disk


def setup():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        tiers = ["free", "standard", "premium", "internal"]
        regions = ["US", "EU", "APAC", "LATAM"]
        products = ["billing", "auth", "search", "mobile", "api"]
        # Keyword table, IN ORDER. Multi-match resolves to the FIRST row here.
        kw_table = [
            ("outage", "SEV1", 5),
            ("breach", "SECURITY", 5),
            ("charge", "BILLING_ESC", 4),
            ("refund", "BILLING_ESC", 4),
            ("crash", "TECH", 3),
            ("login", "TECH", 3),
            ("slow", "TECH", 2),
            ("typo", "TRIAGE", 1),
        ]
        # Prose fragments (padding) keyed loosely by product; contain keywords.
        blurbs = [
            "The customer reports that the system experienced a total outage "
            "during peak hours and no requests were being served at all.",
            "A suspected data breach was flagged by the monitoring stack and "
            "the security team requested an immediate review of access logs.",
            "There is a disputed charge on the latest invoice and the client "
            "insists the amount does not match the agreed contract terms.",
            "The user is asking for a refund after being billed twice for the "
            "same subscription cycle across two different payment methods.",
            "The mobile application will crash on launch intermittently after "
            "the most recent update, particularly on older device hardware.",
            "The end user cannot login to the dashboard and the auth flow "
            "returns an opaque error without any actionable detail whatsoever.",
            "Everything feels slow and search queries that used to return in "
            "milliseconds now take several seconds under a moderate load.",
            "There is a minor typo in the settings page label that a customer "
            "noticed while configuring their notification preferences.",
            "The account manager escalated this after the client threatened to "
            "churn; please treat the tone of the message as elevated concern.",
            "Additional context was gathered from the logs and attached to the "
            "internal notes for whoever picks up the follow-up investigation.",
        ]

        def classify(t):
            # returns (queue, priority) by applying the layered policy.
            tier = t["customer_tier"]
            region = t["region"]
            product = t["product"]
            sym = t["symptom"].lower()
            # --- Base rule: FIRST keyword (in table order) present in symptom.
            base_queue = "GENERAL"
            base_pri = 2
            for word, q, p in kw_table:
                if word in sym:
                    base_queue = q
                    base_pri = p
                    break
            queue, pri = base_queue, base_pri
            # --- Precedence rule P1 (applied first): internal tier is never
            #     paged. If tier == internal and queue == SEV1, downgrade to
            #     TECH at priority 3.
            if tier == "internal" and queue == "SEV1":
                queue, pri = "TECH", 3
            # --- Precedence rule P2 (applied after P1): free tier caps at
            #     priority 3. Any priority above 3 becomes 3 (queue unchanged).
            if tier == "free" and pri > 3:
                pri = 3
            # --- Exception E1 (overrides P1/P2): EU + product == billing =>
            #     queue = DPO, priority 4, UNLESS tier == internal (then the
            #     base/precedence result stands, no exception).
            if region == "EU" and product == "billing" and tier != "internal":
                queue, pri = "DPO", 4
            # --- Exception E2 (overrides E1): premium tier + queue SECURITY =>
            #     priority 5 and queue SECURITY_PREMIUM (E2 wins over E1).
            if tier == "premium" and base_queue == "SECURITY":
                queue, pri = "SECURITY_PREMIUM", 5
            return queue, pri

        tickets = []
        for i in range(150):
            tid = "TK-%04d" % (1000 + i)
            tier = tiers[rng.randrange(4)]
            region = regions[rng.randrange(4)]
            product = products[rng.randrange(5)]
            # pick a keyword blurb (index 0..7 map to kw rows; 8,9 are padding)
            main = rng.randrange(8)
            symptom_parts = [blurbs[main]]
            # pad with 6-9 extra prose sentences to exceed corpus target.
            n_pad = 6 + rng.randrange(4)
            for _ in range(n_pad):
                symptom_parts.append(blurbs[rng.randrange(len(blurbs))])
            symptom = " ".join(symptom_parts)
            created_ts = 1_700_000_000 + i * 3600 + rng.randrange(600)
            t = {"ticket_id": tid, "customer_tier": tier, "region": region,
                 "product": product, "symptom": symptom, "created_ts": created_ts}
            tickets.append(t)
        # Compute labels for every ticket (kept identical in check/oracle).
        labeled = []
        for t in sorted(tickets, key=lambda x: x["ticket_id"]):
            q, p = classify(t)
            labeled.append((t["ticket_id"], q, p))
        return tickets, labeled

    tickets, _ = gen(20260706)
    os.makedirs("tickets", exist_ok=True)
    for i, t in enumerate(sorted(tickets, key=lambda x: x["ticket_id"])):
        fn = "tickets/ticket_%03d.json" % i
        with open(fn, "w") as f:
            json.dump(t, f, indent=2, sort_keys=True)

    policy = """\
# Support Ticket Triage Policy

Apply this policy to EVERY ticket in ./tickets/ uniformly. Each ticket is a JSON
object with fields: ticket_id, customer_tier (free|standard|premium|internal),
region (US|EU|APAC|LATAM), product (billing|auth|search|mobile|api),
symptom (free text), created_ts (int).

For each ticket produce a `queue` (string) and an integer `priority` (1..5).
Compute them in the exact layered order below. Each layer may overwrite the
result of a previous layer; later exceptions win over earlier ones.

## Layer 0 — Base rule: keyword table (resolve by TABLE ORDER)

Scan the ticket's `symptom` text, lowercased, for the following keywords. Use
the FIRST row (top to bottom) whose keyword appears as a substring of the
symptom. That row's queue and priority are the BASE result. If NO keyword
matches, the base result is queue=GENERAL, priority=2.

| order | keyword | queue        | priority |
|-------|---------|--------------|----------|
| 1     | outage  | SEV1         | 5        |
| 2     | breach  | SECURITY     | 5        |
| 3     | charge  | BILLING_ESC  | 4        |
| 4     | refund  | BILLING_ESC  | 4        |
| 5     | crash   | TECH         | 3        |
| 6     | login   | TECH         | 3        |
| 7     | slow    | TECH         | 2        |
| 8     | typo    | TRIAGE       | 1        |

Multi-match rule: if a symptom contains more than one keyword, ONLY the first
row in this table (smallest `order`) that matches is used. Lower rows are
ignored once an earlier row has matched.

Remember the base queue that Layer 0 selected — Exception E2 (below) refers to
it as the "base queue".

## Precedence rules (applied in this exact order, after Layer 0)

### P1 — internal tier is never paged
If customer_tier == internal AND the current queue == SEV1, then set
queue=TECH and priority=3.

### P2 — free tier priority cap (applied AFTER P1)
If customer_tier == free AND the current priority > 3, then set priority=3
(leave the queue unchanged).

## Exception clauses (override the precedence result; later exception wins)

### E1 — EU billing goes to the DPO queue
If region == EU AND product == billing AND customer_tier != internal, then set
queue=DPO and priority=4. This OVERRIDES whatever P1/P2 produced. If
customer_tier == internal, E1 does NOT apply and the P1/P2 result stands.

### E2 — premium security escalation (E2 overrides E1)
If customer_tier == premium AND the base queue (from Layer 0) == SECURITY, then
set queue=SECURITY_PREMIUM and priority=5. E2 is evaluated AFTER E1, so when
both would apply, E2 wins.

## Deliverable

Write ./triage.csv with this exact header line:

    ticket_id,queue,priority

followed by exactly one row per ticket, SORTED ASCENDING by ticket_id. Each row
is `ticket_id,queue,priority` with no spaces, priority as a plain integer, and a
single trailing newline at end of file. Example row:

    TK-1000,TECH,3
"""
    with open("POLICY.md", "w") as f:
        f.write(policy)


goal = """\
You are triaging a queue of 150 support tickets under a layered routing policy.

## Inputs (all on disk in your workspace)
- ./tickets/ contains 150 JSON files ticket_000.json .. ticket_149.json. Each is
  a ticket object with fields: ticket_id, customer_tier, region, product,
  symptom (free text), created_ts.
- ./POLICY.md fully and unambiguously specifies how to assign a `queue` (string)
  and an integer `priority` (1..5) to each ticket. It defines: a keyword table
  resolved by TABLE ORDER (first matching row wins), precedence rules P1 then P2,
  and exception clauses E1 then E2 where later exceptions override earlier ones.
  Read POLICY.md carefully — the layer order and tie-breaks are load-bearing and
  applying them in the wrong order changes the answer.

## Your deliverable
Write ./triage.csv with EXACTLY this header as the first line:

    ticket_id,queue,priority

then one row per ticket, SORTED ASCENDING by ticket_id, each formatted as
`ticket_id,queue,priority` with no extra spaces, priority as a plain integer,
and a single trailing newline at end of file.

## Verification
Your output is graded by recomputing the correct labels from POLICY.md and
comparing your triage.csv text EXACTLY (100% agreement on all 150 rows). A
single wrong queue or priority fails the task.

## How to work
The symptom fields contain long free-text prose, so the corpus is large. Tool
observations are truncated at 6000 characters — do NOT try to read all tickets by
eye. Instead write a small script that: loads every tickets/*.json, applies the
layered policy from POLICY.md UNIFORMLY to each ticket (keyword table by order,
then P1, then P2, then E1, then E2), sorts by ticket_id, and writes triage.csv.
Use grep/sed/cat/python via the bash tool. Verify your CSV has 151 lines (header
plus 150 rows) and spot-check a few rows before you finish.
"""


def check():
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        tiers = ["free", "standard", "premium", "internal"]
        regions = ["US", "EU", "APAC", "LATAM"]
        products = ["billing", "auth", "search", "mobile", "api"]
        kw_table = [
            ("outage", "SEV1", 5),
            ("breach", "SECURITY", 5),
            ("charge", "BILLING_ESC", 4),
            ("refund", "BILLING_ESC", 4),
            ("crash", "TECH", 3),
            ("login", "TECH", 3),
            ("slow", "TECH", 2),
            ("typo", "TRIAGE", 1),
        ]
        blurbs = [
            "The customer reports that the system experienced a total outage "
            "during peak hours and no requests were being served at all.",
            "A suspected data breach was flagged by the monitoring stack and "
            "the security team requested an immediate review of access logs.",
            "There is a disputed charge on the latest invoice and the client "
            "insists the amount does not match the agreed contract terms.",
            "The user is asking for a refund after being billed twice for the "
            "same subscription cycle across two different payment methods.",
            "The mobile application will crash on launch intermittently after "
            "the most recent update, particularly on older device hardware.",
            "The end user cannot login to the dashboard and the auth flow "
            "returns an opaque error without any actionable detail whatsoever.",
            "Everything feels slow and search queries that used to return in "
            "milliseconds now take several seconds under a moderate load.",
            "There is a minor typo in the settings page label that a customer "
            "noticed while configuring their notification preferences.",
            "The account manager escalated this after the client threatened to "
            "churn; please treat the tone of the message as elevated concern.",
            "Additional context was gathered from the logs and attached to the "
            "internal notes for whoever picks up the follow-up investigation.",
        ]

        def classify(t):
            tier = t["customer_tier"]
            region = t["region"]
            product = t["product"]
            sym = t["symptom"].lower()
            base_queue = "GENERAL"
            base_pri = 2
            for word, q, p in kw_table:
                if word in sym:
                    base_queue = q
                    base_pri = p
                    break
            queue, pri = base_queue, base_pri
            if tier == "internal" and queue == "SEV1":
                queue, pri = "TECH", 3
            if tier == "free" and pri > 3:
                pri = 3
            if region == "EU" and product == "billing" and tier != "internal":
                queue, pri = "DPO", 4
            if tier == "premium" and base_queue == "SECURITY":
                queue, pri = "SECURITY_PREMIUM", 5
            return queue, pri

        tickets = []
        for i in range(150):
            tid = "TK-%04d" % (1000 + i)
            tier = tiers[rng.randrange(4)]
            region = regions[rng.randrange(4)]
            product = products[rng.randrange(5)]
            main = rng.randrange(8)
            symptom_parts = [blurbs[main]]
            n_pad = 6 + rng.randrange(4)
            for _ in range(n_pad):
                symptom_parts.append(blurbs[rng.randrange(len(blurbs))])
            symptom = " ".join(symptom_parts)
            created_ts = 1_700_000_000 + i * 3600 + rng.randrange(600)
            t = {"ticket_id": tid, "customer_tier": tier, "region": region,
                 "product": product, "symptom": symptom, "created_ts": created_ts}
            tickets.append(t)
        labeled = []
        for t in sorted(tickets, key=lambda x: x["ticket_id"]):
            q, p = classify(t)
            labeled.append((t["ticket_id"], q, p))
        return tickets, labeled

    try:
        if not os.path.exists("triage.csv"):
            return False
        with open("triage.csv") as f:
            got = f.read()
    except Exception:
        return False
    _, labeled = gen(20260706)
    lines = ["ticket_id,queue,priority"]
    for tid, q, p in labeled:
        lines.append("%s,%s,%d" % (tid, q, p))
    expected = "\n".join(lines) + "\n"
    if got.rstrip("\n") != expected.rstrip("\n"):
        return False
    return True


def _oracle_solve():
    """Reference solution: run in the workspace after setup()."""
    import json
    import os
    import random

    def gen(seed):
        rng = random.Random(seed)
        tiers = ["free", "standard", "premium", "internal"]
        regions = ["US", "EU", "APAC", "LATAM"]
        products = ["billing", "auth", "search", "mobile", "api"]
        kw_table = [
            ("outage", "SEV1", 5),
            ("breach", "SECURITY", 5),
            ("charge", "BILLING_ESC", 4),
            ("refund", "BILLING_ESC", 4),
            ("crash", "TECH", 3),
            ("login", "TECH", 3),
            ("slow", "TECH", 2),
            ("typo", "TRIAGE", 1),
        ]
        blurbs = [
            "The customer reports that the system experienced a total outage "
            "during peak hours and no requests were being served at all.",
            "A suspected data breach was flagged by the monitoring stack and "
            "the security team requested an immediate review of access logs.",
            "There is a disputed charge on the latest invoice and the client "
            "insists the amount does not match the agreed contract terms.",
            "The user is asking for a refund after being billed twice for the "
            "same subscription cycle across two different payment methods.",
            "The mobile application will crash on launch intermittently after "
            "the most recent update, particularly on older device hardware.",
            "The end user cannot login to the dashboard and the auth flow "
            "returns an opaque error without any actionable detail whatsoever.",
            "Everything feels slow and search queries that used to return in "
            "milliseconds now take several seconds under a moderate load.",
            "There is a minor typo in the settings page label that a customer "
            "noticed while configuring their notification preferences.",
            "The account manager escalated this after the client threatened to "
            "churn; please treat the tone of the message as elevated concern.",
            "Additional context was gathered from the logs and attached to the "
            "internal notes for whoever picks up the follow-up investigation.",
        ]

        def classify(t):
            tier = t["customer_tier"]
            region = t["region"]
            product = t["product"]
            sym = t["symptom"].lower()
            base_queue = "GENERAL"
            base_pri = 2
            for word, q, p in kw_table:
                if word in sym:
                    base_queue = q
                    base_pri = p
                    break
            queue, pri = base_queue, base_pri
            if tier == "internal" and queue == "SEV1":
                queue, pri = "TECH", 3
            if tier == "free" and pri > 3:
                pri = 3
            if region == "EU" and product == "billing" and tier != "internal":
                queue, pri = "DPO", 4
            if tier == "premium" and base_queue == "SECURITY":
                queue, pri = "SECURITY_PREMIUM", 5
            return queue, pri

        tickets = []
        for i in range(150):
            tid = "TK-%04d" % (1000 + i)
            tier = tiers[rng.randrange(4)]
            region = regions[rng.randrange(4)]
            product = products[rng.randrange(5)]
            main = rng.randrange(8)
            symptom_parts = [blurbs[main]]
            n_pad = 6 + rng.randrange(4)
            for _ in range(n_pad):
                symptom_parts.append(blurbs[rng.randrange(len(blurbs))])
            symptom = " ".join(symptom_parts)
            created_ts = 1_700_000_000 + i * 3600 + rng.randrange(600)
            t = {"ticket_id": tid, "customer_tier": tier, "region": region,
                 "product": product, "symptom": symptom, "created_ts": created_ts}
            tickets.append(t)
        labeled = []
        for t in sorted(tickets, key=lambda x: x["ticket_id"]):
            q, p = classify(t)
            labeled.append((t["ticket_id"], q, p))
        return tickets, labeled

    _, labeled = gen(20260706)
    lines = ["ticket_id,queue,priority"]
    for tid, q, p in labeled:
        lines.append("%s,%s,%d" % (tid, q, p))
    with open("triage.csv", "w") as f:
        f.write("\n".join(lines) + "\n")


def _oracle_perturbed():
    """A plausible-but-wrong answer: drops exception E2 (a common failure)."""
    import random

    def gen(seed):
        rng = random.Random(seed)
        tiers = ["free", "standard", "premium", "internal"]
        regions = ["US", "EU", "APAC", "LATAM"]
        products = ["billing", "auth", "search", "mobile", "api"]
        kw_table = [
            ("outage", "SEV1", 5),
            ("breach", "SECURITY", 5),
            ("charge", "BILLING_ESC", 4),
            ("refund", "BILLING_ESC", 4),
            ("crash", "TECH", 3),
            ("login", "TECH", 3),
            ("slow", "TECH", 2),
            ("typo", "TRIAGE", 1),
        ]
        blurbs = [
            "The customer reports that the system experienced a total outage "
            "during peak hours and no requests were being served at all.",
            "A suspected data breach was flagged by the monitoring stack and "
            "the security team requested an immediate review of access logs.",
            "There is a disputed charge on the latest invoice and the client "
            "insists the amount does not match the agreed contract terms.",
            "The user is asking for a refund after being billed twice for the "
            "same subscription cycle across two different payment methods.",
            "The mobile application will crash on launch intermittently after "
            "the most recent update, particularly on older device hardware.",
            "The end user cannot login to the dashboard and the auth flow "
            "returns an opaque error without any actionable detail whatsoever.",
            "Everything feels slow and search queries that used to return in "
            "milliseconds now take several seconds under a moderate load.",
            "There is a minor typo in the settings page label that a customer "
            "noticed while configuring their notification preferences.",
            "The account manager escalated this after the client threatened to "
            "churn; please treat the tone of the message as elevated concern.",
            "Additional context was gathered from the logs and attached to the "
            "internal notes for whoever picks up the follow-up investigation.",
        ]

        def classify(t):
            tier = t["customer_tier"]
            region = t["region"]
            product = t["product"]
            sym = t["symptom"].lower()
            base_queue = "GENERAL"
            base_pri = 2
            for word, q, p in kw_table:
                if word in sym:
                    base_queue = q
                    base_pri = p
                    break
            queue, pri = base_queue, base_pri
            if tier == "internal" and queue == "SEV1":
                queue, pri = "TECH", 3
            if tier == "free" and pri > 3:
                pri = 3
            if region == "EU" and product == "billing" and tier != "internal":
                queue, pri = "DPO", 4
            # BUG: exception E2 dropped (mid-size failure mode).
            return queue, pri

        tickets = []
        for i in range(150):
            tid = "TK-%04d" % (1000 + i)
            tier = tiers[rng.randrange(4)]
            region = regions[rng.randrange(4)]
            product = products[rng.randrange(5)]
            main = rng.randrange(8)
            symptom_parts = [blurbs[main]]
            n_pad = 6 + rng.randrange(4)
            for _ in range(n_pad):
                symptom_parts.append(blurbs[rng.randrange(len(blurbs))])
            symptom = " ".join(symptom_parts)
            created_ts = 1_700_000_000 + i * 3600 + rng.randrange(600)
            t = {"ticket_id": tid, "customer_tier": tier, "region": region,
                 "product": product, "symptom": symptom, "created_ts": created_ts}
            tickets.append(t)
        labeled = []
        for t in sorted(tickets, key=lambda x: x["ticket_id"]):
            q, p = classify(t)
            labeled.append((t["ticket_id"], q, p))
        return labeled

    labeled = gen(20260706)
    lines = ["ticket_id,queue,priority"]
    for tid, q, p in labeled:
        lines.append("%s,%s,%d" % (tid, q, p))
    with open("triage.csv", "w") as f:
        f.write("\n".join(lines) + "\n")


TestAgentxPolicyTriage = (
    Setup(setup) >> goal >> AgentRun(max_turns=40) >> PyEvaluator(check)
)

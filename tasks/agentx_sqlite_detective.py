"""agentx_sqlite_detective — multi-hop analytics over a dirty SQLite warehouse.

The workspace holds a real ~830 KB SQLite database (`warehouse.db`, 8 tables,
~35k rows) plus a ~4 KB `analysis_brief.md` that poses six analytics questions
with PRECISE, adversarial business rules: customer deduplication by normalized
email, soft-deleted products that must be excluded from revenue, an
`fx_rates` table that must be applied *per order* at the rate effective on the
order date, and an `audit_log` where only each order's LATEST status counts.

Each question joins >= 3 tables and hides at least one dirty-data caveat. A
mid-size (~27B) model reliably drops a caveat — it forgets to dedup by
normalized email, counts orders on soft-deleted products, converts currency at
a single flat rate, or reads a stale (non-latest) audit status — and gets a
wrong integer. A frontier agent reads the brief, inspects the schema, and
writes careful SQL that implements every rule, so its six values match the
reference exactly.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context SQL: answer six multi-hop analytics questions over a "
               "dirty ~830KB SQLite warehouse (8 tables, ~35k rows) whose brief specifies "
               "exact dedup / soft-delete / date-effective-FX / latest-audit-status rules. "
               "Discriminates careful multi-table SQL and dirty-data rule-following.")

TAGS = ["agent", "long-context", "sql", "reasoning", "coding"]

# warehouse.db (~830 KB) + analysis_brief.md (~4 KB) — well above the floor.
CORPUS_TARGET_BYTES = 150_000

_SEED = 20260706


# --------------------------------------------------------------------------
# canonical dataset generator (kept byte-identical in setup/check)
# --------------------------------------------------------------------------
def _gen(seed):
    import random
    rng = random.Random(seed)

    regions = sorted([("NA", "North America"), ("EU", "Europe"),
                      ("APAC", "Asia Pacific"), ("LATAM", "Latin America")])
    categories = sorted([("ELEC", "Electronics"), ("HOME", "Home"),
                         ("TOYS", "Toys"), ("BOOK", "Books"), ("FOOD", "Food")])
    currencies = ["USD", "EUR", "GBP", "JPY"]

    first = ["Ava", "Ben", "Cara", "Dan", "Eli", "Fay", "Gil", "Hana", "Ivo",
             "Jax", "Kim", "Lena", "Mo", "Nia", "Om", "Pia", "Quinn", "Rio",
             "Sam", "Tia"]
    last = ["Smith", "Jones", "Lee", "Kaur", "Diaz", "Wang", "Ito", "Roy",
            "Volk", "Ash", "Bux", "Cole", "Dey", "Erb", "Fox"]

    n_canon = 400
    canon = []
    for i in range(n_canon):
        fn = first[rng.randrange(len(first))]
        ln = last[rng.randrange(len(last))]
        email = "%s.%s%d@mail.test" % (fn.lower(), ln.lower(), i)
        region = regions[rng.randrange(len(regions))][0]
        canon.append({"cid": i, "name": "%s %s" % (fn, ln),
                      "email": email, "region": region})

    # Physical customer rows: each canonical entity gets 1..3 rows; duplicates
    # differ only by whitespace / letter-case in name+email (same normalized
    # email == same real person).
    cust_rows = []
    rid = 0
    for c in sorted(canon, key=lambda x: x["cid"]):
        ndup = 1 + rng.randrange(3)
        for k in range(ndup):
            name, email = c["name"], c["email"]
            if k == 1:
                name = "  " + c["name"].upper() + " "
                email = c["email"].upper()
            elif k == 2:
                name = c["name"].lower() + "  "
                email = "  " + c["email"] + "  "
            cust_rows.append({"row_id": rid, "canon": c["cid"], "name": name,
                              "email": email, "region": c["region"]})
            rid += 1

    n_prod = 300
    products = []
    for i in range(n_prod):
        cat = categories[rng.randrange(len(categories))][0]
        price = rng.randint(100, 500000)
        ccy = currencies[rng.randrange(len(currencies))]
        deleted = 1 if rng.random() < 0.2 else 0
        products.append({"pid": i, "name": "PROD-%04d" % i, "category": cat,
                         "unit_price_cents": price, "currency": ccy,
                         "deleted": deleted})

    # fx: monthly USD rate (micros of USD per 1 unit) per currency, 24 months.
    fx = []
    base = {"USD": 1_000_000, "EUR": 1_080_000, "GBP": 1_270_000, "JPY": 6_800}
    for ccy in sorted(currencies):
        r = base[ccy]
        for m in range(24):
            y = 2024 + (m // 12)
            mon = (m % 12) + 1
            eff = "%04d-%02d-01" % (y, mon)
            r = max(1, r + rng.randint(-r // 50, r // 50))
            fx.append({"currency": ccy, "effective_date": eff, "rate_micros": r})

    n_ord = 8000
    orders = []
    for i in range(n_ord):
        cid = rng.randrange(n_canon)
        pid = rng.randrange(n_prod)
        qty = rng.randint(1, 20)
        y = 2024 + rng.randrange(2)
        mon = 1 + rng.randrange(12)
        day = 1 + rng.randrange(28)
        odate = "%04d-%02d-%02d" % (y, mon, day)
        ccy = products[pid]["currency"]
        orders.append({"oid": i, "customer": cid, "product": pid, "qty": qty,
                       "order_date": odate, "currency": ccy})

    statuses = ["created", "packed", "shipped", "settled", "refunded", "cancelled"]
    audit = []
    aid = 0
    for o in orders:
        nev = 1 + rng.randrange(4)
        for s in range(nev):
            st = statuses[rng.randrange(len(statuses))]
            audit.append({"log_id": aid, "order_id": o["oid"], "seq": s,
                          "status": st})
            aid += 1

    payments = []
    payid = 0
    for o in orders:
        if rng.random() < 0.7:
            amt = products[o["product"]]["unit_price_cents"] * o["qty"]
            payments.append({"pay_id": payid, "order_id": o["oid"],
                             "amount_cents": amt, "currency": o["currency"]})
            payid += 1

    return {"regions": regions, "categories": categories, "canon": canon,
            "cust_rows": cust_rows, "products": products, "fx": fx,
            "orders": orders, "audit": audit, "payments": payments}


def _build_db(path, d):
    """Write the dataset to a byte-deterministic SQLite file (fixed page size,
    no auto-vacuum, rows inserted in fixed order, VACUUM at the end)."""
    import os
    import sqlite3
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("PRAGMA page_size=4096")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("PRAGMA auto_vacuum=NONE")
    cur = con.cursor()

    cur.execute("CREATE TABLE regions(code TEXT PRIMARY KEY, name TEXT)")
    cur.executemany("INSERT INTO regions VALUES(?,?)", sorted(d["regions"]))

    cur.execute("CREATE TABLE categories(code TEXT PRIMARY KEY, name TEXT)")
    cur.executemany("INSERT INTO categories VALUES(?,?)", sorted(d["categories"]))

    cur.execute("CREATE TABLE customers(row_id INTEGER PRIMARY KEY, "
                "canonical_hint INTEGER, name TEXT, email TEXT, region_code TEXT)")
    cur.executemany("INSERT INTO customers VALUES(?,?,?,?,?)",
                    [(r["row_id"], r["canon"], r["name"], r["email"], r["region"])
                     for r in sorted(d["cust_rows"], key=lambda x: x["row_id"])])

    cur.execute("CREATE TABLE products(product_id INTEGER PRIMARY KEY, name TEXT, "
                "category_code TEXT, unit_price_cents INTEGER, currency TEXT, "
                "is_deleted INTEGER)")
    cur.executemany("INSERT INTO products VALUES(?,?,?,?,?,?)",
                    [(p["pid"], p["name"], p["category"], p["unit_price_cents"],
                      p["currency"], p["deleted"])
                     for p in sorted(d["products"], key=lambda x: x["pid"])])

    cur.execute("CREATE TABLE fx_rates(currency TEXT, effective_date TEXT, "
                "rate_usd_micros INTEGER)")
    cur.executemany("INSERT INTO fx_rates VALUES(?,?,?)",
                    [(f["currency"], f["effective_date"], f["rate_micros"])
                     for f in sorted(d["fx"], key=lambda x: (x["currency"],
                                                             x["effective_date"]))])

    cur.execute("CREATE TABLE orders(order_id INTEGER PRIMARY KEY, "
                "customer_id INTEGER, product_id INTEGER, quantity INTEGER, "
                "order_date TEXT, currency TEXT)")
    cur.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?)",
                    [(o["oid"], o["customer"], o["product"], o["qty"],
                      o["order_date"], o["currency"])
                     for o in sorted(d["orders"], key=lambda x: x["oid"])])

    cur.execute("CREATE TABLE audit_log(log_id INTEGER PRIMARY KEY, "
                "order_id INTEGER, event_seq INTEGER, status TEXT)")
    cur.executemany("INSERT INTO audit_log VALUES(?,?,?,?)",
                    [(a["log_id"], a["order_id"], a["seq"], a["status"])
                     for a in sorted(d["audit"], key=lambda x: x["log_id"])])

    cur.execute("CREATE TABLE payments(payment_id INTEGER PRIMARY KEY, "
                "order_id INTEGER, amount_cents INTEGER, currency TEXT)")
    cur.executemany("INSERT INTO payments VALUES(?,?,?,?)",
                    [(p["pay_id"], p["order_id"], p["amount_cents"], p["currency"])
                     for p in sorted(d["payments"], key=lambda x: x["pay_id"])])

    con.commit()
    cur.execute("VACUUM")
    con.commit()
    con.close()


# --------------------------------------------------------------------------
# reference computation (pure python, mirrors the brief's rules exactly)
# --------------------------------------------------------------------------
def _compute(d):
    def norm(e):
        return e.strip().lower()

    prod = {p["pid"]: p for p in d["products"]}

    # latest audit status per order = status at the highest event_seq
    latest = {}
    for a in sorted(d["audit"], key=lambda x: (x["order_id"], x["seq"])):
        latest[a["order_id"]] = a["status"]

    # canonical region per person: region of the row with the smallest row_id
    # among rows sharing a normalized email.
    region_of = {}
    for r in sorted(d["cust_rows"], key=lambda x: x["row_id"]):
        k = norm(r["email"])
        if k not in region_of:
            region_of[k] = r["region"]
    canon_email = {c["cid"]: norm(c["email"]) for c in d["canon"]}

    # date-effective fx: latest effective_date <= order_date; else earliest.
    fx_by_ccy = {}
    for f in d["fx"]:
        fx_by_ccy.setdefault(f["currency"], []).append(f)
    for k in fx_by_ccy:
        fx_by_ccy[k] = sorted(fx_by_ccy[k], key=lambda x: x["effective_date"])

    def fx_rate(ccy, odate):
        rates = fx_by_ccy[ccy]
        chosen = None
        for f in rates:
            if f["effective_date"] <= odate:
                chosen = f["rate_micros"]
        return chosen if chosen is not None else rates[0]["rate_micros"]

    def settled_valid(o):
        return (latest.get(o["oid"]) == "settled"
                and prod[o["product"]]["deleted"] == 0)

    def usd_cents(o):
        p = prod[o["product"]]
        amt = p["unit_price_cents"] * o["qty"]
        rate = fx_rate(o["currency"], o["order_date"])
        return (amt * rate) // 1_000_000

    ans = {}

    # Q1 — distinct real customers by normalized email
    ans["q1_distinct_customers"] = len(set(norm(r["email"]) for r in d["cust_rows"]))

    # Q2 — total USD revenue (cents) from valid settled orders, per-order FX
    ans["q2_settled_usd_revenue_cents"] = sum(usd_cents(o) for o in d["orders"]
                                              if settled_valid(o))

    # Q3 — orders referencing a soft-deleted product (any status)
    ans["q3_orders_on_deleted_products"] = sum(1 for o in d["orders"]
                                               if prod[o["product"]]["deleted"] == 1)

    # Q4 — region_code with the highest valid-settled USD revenue (tie: A-Z code)
    rev_region = {}
    for o in d["orders"]:
        if not settled_valid(o):
            continue
        reg = region_of[canon_email[o["customer"]]]
        rev_region[reg] = rev_region.get(reg, 0) + usd_cents(o)
    ans["q4_top_region_by_settled_usd"] = sorted(
        rev_region.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    # Q5 — valid-latest 'settled' orders with no payment row
    #      (soft-delete does NOT apply here — this counts settled orders only)
    payset = set(p["order_id"] for p in d["payments"])
    ans["q5_settled_orders_without_payment"] = sum(
        1 for o in d["orders"]
        if latest.get(o["oid"]) == "settled" and o["oid"] not in payset)

    # Q6 — category_code with the most distinct real customers who placed a
    #      valid settled order for a product in it (tie: A-Z code)
    cat_cust = {}
    for o in d["orders"]:
        if not settled_valid(o):
            continue
        cat = prod[o["product"]]["category"]
        cat_cust.setdefault(cat, set()).add(canon_email[o["customer"]])
    counts = {c: len(s) for c, s in cat_cust.items()}
    ans["q6_top_category_by_distinct_settled_customers"] = sorted(
        counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    return ans


# --------------------------------------------------------------------------
# goal (deliverable spec seen by the agent)
# --------------------------------------------------------------------------
goal = """\
You are a data detective working over a real SQLite warehouse.

## The data (on disk, in the current directory)
- `warehouse.db` — a SQLite database with 8 tables and ~35,000 rows. Inspect
  the schema first, e.g. `sqlite3 warehouse.db '.schema'` or via Python's
  stdlib `sqlite3` module. The tables are: regions, categories, customers,
  products, fx_rates, orders, audit_log, payments.
- `analysis_brief.md` — defines SIX questions (q1..q6) with EXACT business
  rules. The data is DIRTY on purpose: duplicate customer rows differing only
  by whitespace/case, orders referencing soft-deleted products, currency
  amounts that must be converted with a date-effective FX table, and an
  audit_log where only each order's LATEST status counts. Read every rule
  carefully — a single missed caveat (dedup, soft-delete, per-order FX, or
  latest-status) changes an answer.

## Your deliverable
Write `report.json` in the current directory: a single JSON object with
EXACTLY these six keys, in any order:
  - "q1_distinct_customers"                          -> integer
  - "q2_settled_usd_revenue_cents"                   -> integer (USD *minor units*, i.e. cents)
  - "q3_orders_on_deleted_products"                  -> integer
  - "q4_top_region_by_settled_usd"                   -> string (a region_code, e.g. "EU")
  - "q5_settled_orders_without_payment"              -> integer
  - "q6_top_category_by_distinct_settled_customers"  -> string (a category_code, e.g. "TOYS")

Formatting rules:
- Integers are plain JSON integers — no thousands separators, no floats, no
  currency symbols. All money is in integer minor units (cents).
- The two string answers are the exact code strings as stored in the DB
  (region_code / category_code), not their display names.
- Compute money conversions per order and use INTEGER floor division by
  1,000,000 for the FX micros rate BEFORE summing (see the brief). Do not sum
  first and convert once.

## How to work
The database is far too large to eyeball — query it programmatically with SQL
or the stdlib `sqlite3` module and follow analysis_brief.md rule-by-rule.
Verify report.json is valid JSON with exactly the six keys before you finish.

## Verification
Your workspace is graded on the end state: an independent checker recomputes
all six reference answers from the same source data and rules and compares your
report.json values EXACTLY. Partial credit is not given — every value must match.

Note: tool observations fed back to you are truncated at 6000 characters, so
prefer targeted queries (COUNT/SUM/GROUP BY) over dumping whole tables.
"""


def setup():
    import os
    import random
    import sqlite3

    def gen(seed):
        rng = random.Random(seed)
        regions = sorted([("NA", "North America"), ("EU", "Europe"),
                          ("APAC", "Asia Pacific"), ("LATAM", "Latin America")])
        categories = sorted([("ELEC", "Electronics"), ("HOME", "Home"),
                             ("TOYS", "Toys"), ("BOOK", "Books"), ("FOOD", "Food")])
        currencies = ["USD", "EUR", "GBP", "JPY"]
        first = ["Ava", "Ben", "Cara", "Dan", "Eli", "Fay", "Gil", "Hana", "Ivo",
                 "Jax", "Kim", "Lena", "Mo", "Nia", "Om", "Pia", "Quinn", "Rio",
                 "Sam", "Tia"]
        last = ["Smith", "Jones", "Lee", "Kaur", "Diaz", "Wang", "Ito", "Roy",
                "Volk", "Ash", "Bux", "Cole", "Dey", "Erb", "Fox"]
        n_canon = 400
        canon = []
        for i in range(n_canon):
            fn = first[rng.randrange(len(first))]
            ln = last[rng.randrange(len(last))]
            email = "%s.%s%d@mail.test" % (fn.lower(), ln.lower(), i)
            region = regions[rng.randrange(len(regions))][0]
            canon.append({"cid": i, "name": "%s %s" % (fn, ln),
                          "email": email, "region": region})
        cust_rows = []
        rid = 0
        for c in sorted(canon, key=lambda x: x["cid"]):
            ndup = 1 + rng.randrange(3)
            for k in range(ndup):
                name, email = c["name"], c["email"]
                if k == 1:
                    name = "  " + c["name"].upper() + " "
                    email = c["email"].upper()
                elif k == 2:
                    name = c["name"].lower() + "  "
                    email = "  " + c["email"] + "  "
                cust_rows.append({"row_id": rid, "canon": c["cid"], "name": name,
                                  "email": email, "region": c["region"]})
                rid += 1
        n_prod = 300
        products = []
        for i in range(n_prod):
            cat = categories[rng.randrange(len(categories))][0]
            price = rng.randint(100, 500000)
            ccy = currencies[rng.randrange(len(currencies))]
            deleted = 1 if rng.random() < 0.2 else 0
            products.append({"pid": i, "name": "PROD-%04d" % i, "category": cat,
                             "unit_price_cents": price, "currency": ccy,
                             "deleted": deleted})
        fx = []
        base = {"USD": 1_000_000, "EUR": 1_080_000, "GBP": 1_270_000, "JPY": 6_800}
        for ccy in sorted(currencies):
            r = base[ccy]
            for m in range(24):
                y = 2024 + (m // 12)
                mon = (m % 12) + 1
                eff = "%04d-%02d-01" % (y, mon)
                r = max(1, r + rng.randint(-r // 50, r // 50))
                fx.append({"currency": ccy, "effective_date": eff, "rate_micros": r})
        n_ord = 8000
        orders = []
        for i in range(n_ord):
            cid = rng.randrange(n_canon)
            pid = rng.randrange(n_prod)
            qty = rng.randint(1, 20)
            y = 2024 + rng.randrange(2)
            mon = 1 + rng.randrange(12)
            day = 1 + rng.randrange(28)
            odate = "%04d-%02d-%02d" % (y, mon, day)
            ccy = products[pid]["currency"]
            orders.append({"oid": i, "customer": cid, "product": pid, "qty": qty,
                           "order_date": odate, "currency": ccy})
        statuses = ["created", "packed", "shipped", "settled", "refunded",
                    "cancelled"]
        audit = []
        aid = 0
        for o in orders:
            nev = 1 + rng.randrange(4)
            for s in range(nev):
                st = statuses[rng.randrange(len(statuses))]
                audit.append({"log_id": aid, "order_id": o["oid"], "seq": s,
                              "status": st})
                aid += 1
        payments = []
        payid = 0
        for o in orders:
            if rng.random() < 0.7:
                amt = products[o["product"]]["unit_price_cents"] * o["qty"]
                payments.append({"pay_id": payid, "order_id": o["oid"],
                                 "amount_cents": amt, "currency": o["currency"]})
                payid += 1
        return {"regions": regions, "categories": categories, "canon": canon,
                "cust_rows": cust_rows, "products": products, "fx": fx,
                "orders": orders, "audit": audit, "payments": payments}

    d = gen(20260706)

    path = "warehouse.db"
    if os.path.exists(path):
        os.remove(path)
    con = sqlite3.connect(path)
    con.execute("PRAGMA page_size=4096")
    con.execute("PRAGMA journal_mode=DELETE")
    con.execute("PRAGMA auto_vacuum=NONE")
    cur = con.cursor()
    cur.execute("CREATE TABLE regions(code TEXT PRIMARY KEY, name TEXT)")
    cur.executemany("INSERT INTO regions VALUES(?,?)", sorted(d["regions"]))
    cur.execute("CREATE TABLE categories(code TEXT PRIMARY KEY, name TEXT)")
    cur.executemany("INSERT INTO categories VALUES(?,?)", sorted(d["categories"]))
    cur.execute("CREATE TABLE customers(row_id INTEGER PRIMARY KEY, "
                "canonical_hint INTEGER, name TEXT, email TEXT, region_code TEXT)")
    cur.executemany("INSERT INTO customers VALUES(?,?,?,?,?)",
                    [(r["row_id"], r["canon"], r["name"], r["email"], r["region"])
                     for r in sorted(d["cust_rows"], key=lambda x: x["row_id"])])
    cur.execute("CREATE TABLE products(product_id INTEGER PRIMARY KEY, name TEXT, "
                "category_code TEXT, unit_price_cents INTEGER, currency TEXT, "
                "is_deleted INTEGER)")
    cur.executemany("INSERT INTO products VALUES(?,?,?,?,?,?)",
                    [(p["pid"], p["name"], p["category"], p["unit_price_cents"],
                      p["currency"], p["deleted"])
                     for p in sorted(d["products"], key=lambda x: x["pid"])])
    cur.execute("CREATE TABLE fx_rates(currency TEXT, effective_date TEXT, "
                "rate_usd_micros INTEGER)")
    cur.executemany("INSERT INTO fx_rates VALUES(?,?,?)",
                    [(f["currency"], f["effective_date"], f["rate_micros"])
                     for f in sorted(d["fx"], key=lambda x: (x["currency"],
                                                             x["effective_date"]))])
    cur.execute("CREATE TABLE orders(order_id INTEGER PRIMARY KEY, "
                "customer_id INTEGER, product_id INTEGER, quantity INTEGER, "
                "order_date TEXT, currency TEXT)")
    cur.executemany("INSERT INTO orders VALUES(?,?,?,?,?,?)",
                    [(o["oid"], o["customer"], o["product"], o["qty"],
                      o["order_date"], o["currency"])
                     for o in sorted(d["orders"], key=lambda x: x["oid"])])
    cur.execute("CREATE TABLE audit_log(log_id INTEGER PRIMARY KEY, "
                "order_id INTEGER, event_seq INTEGER, status TEXT)")
    cur.executemany("INSERT INTO audit_log VALUES(?,?,?,?)",
                    [(a["log_id"], a["order_id"], a["seq"], a["status"])
                     for a in sorted(d["audit"], key=lambda x: x["log_id"])])
    cur.execute("CREATE TABLE payments(payment_id INTEGER PRIMARY KEY, "
                "order_id INTEGER, amount_cents INTEGER, currency TEXT)")
    cur.executemany("INSERT INTO payments VALUES(?,?,?,?)",
                    [(p["pay_id"], p["order_id"], p["amount_cents"], p["currency"])
                     for p in sorted(d["payments"], key=lambda x: x["pay_id"])])
    con.commit()
    cur.execute("VACUUM")
    con.commit()
    con.close()

    brief = (
        "# Analysis brief — warehouse.db\n\n"
        "You have a SQLite database `warehouse.db` with 8 tables. The data is\n"
        "deliberately DIRTY. Answer the six questions below using the EXACT rules\n"
        "stated. Write results to `report.json` (see the task goal for the keys).\n"
        "All money is in integer minor units (cents). Never use floats for money.\n\n"
        "## Schema (columns you need)\n"
        "- regions(code, name)\n"
        "- categories(code, name)\n"
        "- customers(row_id, canonical_hint, name, email, region_code)\n"
        "    NOTE: the same real customer may appear as MULTIPLE rows whose\n"
        "    `name`/`email` differ only by leading/trailing whitespace and letter\n"
        "    case. `canonical_hint` must NOT be used for the DEDUP rule below —\n"
        "    dedup by normalized email, not by this column. (This caveat concerns\n"
        "    customer deduplication ONLY; for JOINING orders to customers,\n"
        "    orders.customer_id equals canonical_hint and is the correct join key.)\n"
        "- products(product_id, name, category_code, unit_price_cents, currency, is_deleted)\n"
        "    `is_deleted=1` means the product is SOFT-DELETED.\n"
        "- fx_rates(currency, effective_date, rate_usd_micros)\n"
        "    `rate_usd_micros` = micros of USD per 1 unit of `currency`\n"
        "    (so USD amount_cents = local amount_cents * rate_usd_micros / 1_000_000).\n"
        "    Rates change over time; each row is effective FROM its `effective_date`.\n"
        "- orders(order_id, customer_id, product_id, quantity, order_date, currency)\n"
        "    `customer_id` references the customer's canonical id (== canonical_hint\n"
        "    value); `currency` equals the product's currency.\n"
        "- audit_log(log_id, order_id, event_seq, status)\n"
        "    An order has multiple events. The order's CURRENT status is the status\n"
        "    of its row with the HIGHEST `event_seq` (latest event). Earlier rows\n"
        "    are history and must be ignored for status decisions.\n"
        "- payments(payment_id, order_id, amount_cents, currency)\n\n"
        "## Definitions used by several questions\n"
        "- NORMALIZED EMAIL of a customer row = its `email` with leading/trailing\n"
        "  whitespace removed and lowercased. Two rows are the SAME real customer\n"
        "  iff they have the same normalized email.\n"
        "- LATEST STATUS of an order = the `status` at MAX(event_seq) in audit_log\n"
        "  for that order_id.\n"
        "- A VALID SETTLED ORDER = an order whose LATEST STATUS is exactly\n"
        "  'settled' AND whose product has is_deleted = 0. (Soft-deleted products\n"
        "  are excluded from all revenue and settled-customer questions.)\n"
        "- EFFECTIVE FX RATE for an order = the `rate_usd_micros` of the fx_rates\n"
        "  row for the order's currency with the greatest `effective_date` that is\n"
        "  <= the order's `order_date`. If no such row exists, use the earliest\n"
        "  available rate for that currency.\n"
        "- USD REVENUE of an order (in USD cents) is computed PER ORDER as:\n"
        "      local_cents = products.unit_price_cents * orders.quantity\n"
        "      usd_cents    = (local_cents * effective_rate_usd_micros) // 1_000_000\n"
        "  using INTEGER floor division. Compute per order, THEN sum. Do NOT sum\n"
        "  local amounts and convert once — that gives a different total.\n\n"
        "## Questions\n"
        "### q1_distinct_customers (integer)\n"
        "The number of DISTINCT real customers, i.e. COUNT(DISTINCT normalized\n"
        "email) across the customers table.\n\n"
        "### q2_settled_usd_revenue_cents (integer)\n"
        "The total USD revenue (in USD cents) summed over all VALID SETTLED\n"
        "ORDERS, using the per-order USD REVENUE definition above.\n\n"
        "### q3_orders_on_deleted_products (integer)\n"
        "The number of orders (any status) whose product has is_deleted = 1.\n\n"
        "### q4_top_region_by_settled_usd (string region_code)\n"
        "Attribute each VALID SETTLED ORDER's USD REVENUE to the region of the\n"
        "ordering customer, then return the region_code with the greatest total.\n"
        "The customer's region is the `region_code` of the customer ROW with the\n"
        "SMALLEST row_id among all rows sharing that customer's normalized email\n"
        "(orders.customer_id identifies the customer via the canonical id shared\n"
        "by those rows). Break ties by region_code ascending (A->Z).\n\n"
        "### q5_settled_orders_without_payment (integer)\n"
        "The number of orders whose LATEST STATUS is 'settled' that have NO row in\n"
        "the payments table. (This question does NOT apply the soft-delete filter;\n"
        "it counts every latest-settled order missing a payment.)\n\n"
        "### q6_top_category_by_distinct_settled_customers (string category_code)\n"
        "Among VALID SETTLED ORDERS, return the category_code (of the ordered\n"
        "product) with the most DISTINCT real customers (distinct normalized\n"
        "email) who placed such an order. Break ties by category_code ascending.\n"
    )
    with open("analysis_brief.md", "w") as f:
        f.write(brief)


def check():
    import json
    import os

    def gen(seed):
        import random
        rng = random.Random(seed)
        regions = sorted([("NA", "North America"), ("EU", "Europe"),
                          ("APAC", "Asia Pacific"), ("LATAM", "Latin America")])
        categories = sorted([("ELEC", "Electronics"), ("HOME", "Home"),
                             ("TOYS", "Toys"), ("BOOK", "Books"), ("FOOD", "Food")])
        currencies = ["USD", "EUR", "GBP", "JPY"]
        first = ["Ava", "Ben", "Cara", "Dan", "Eli", "Fay", "Gil", "Hana", "Ivo",
                 "Jax", "Kim", "Lena", "Mo", "Nia", "Om", "Pia", "Quinn", "Rio",
                 "Sam", "Tia"]
        last = ["Smith", "Jones", "Lee", "Kaur", "Diaz", "Wang", "Ito", "Roy",
                "Volk", "Ash", "Bux", "Cole", "Dey", "Erb", "Fox"]
        n_canon = 400
        canon = []
        for i in range(n_canon):
            fn = first[rng.randrange(len(first))]
            ln = last[rng.randrange(len(last))]
            email = "%s.%s%d@mail.test" % (fn.lower(), ln.lower(), i)
            region = regions[rng.randrange(len(regions))][0]
            canon.append({"cid": i, "name": "%s %s" % (fn, ln),
                          "email": email, "region": region})
        cust_rows = []
        rid = 0
        for c in sorted(canon, key=lambda x: x["cid"]):
            ndup = 1 + rng.randrange(3)
            for k in range(ndup):
                name, email = c["name"], c["email"]
                if k == 1:
                    name = "  " + c["name"].upper() + " "
                    email = c["email"].upper()
                elif k == 2:
                    name = c["name"].lower() + "  "
                    email = "  " + c["email"] + "  "
                cust_rows.append({"row_id": rid, "canon": c["cid"], "name": name,
                                  "email": email, "region": c["region"]})
                rid += 1
        n_prod = 300
        products = []
        for i in range(n_prod):
            cat = categories[rng.randrange(len(categories))][0]
            price = rng.randint(100, 500000)
            ccy = currencies[rng.randrange(len(currencies))]
            deleted = 1 if rng.random() < 0.2 else 0
            products.append({"pid": i, "name": "PROD-%04d" % i, "category": cat,
                             "unit_price_cents": price, "currency": ccy,
                             "deleted": deleted})
        fx = []
        base = {"USD": 1_000_000, "EUR": 1_080_000, "GBP": 1_270_000, "JPY": 6_800}
        for ccy in sorted(currencies):
            r = base[ccy]
            for m in range(24):
                y = 2024 + (m // 12)
                mon = (m % 12) + 1
                eff = "%04d-%02d-01" % (y, mon)
                r = max(1, r + rng.randint(-r // 50, r // 50))
                fx.append({"currency": ccy, "effective_date": eff, "rate_micros": r})
        n_ord = 8000
        orders = []
        for i in range(n_ord):
            cid = rng.randrange(n_canon)
            pid = rng.randrange(n_prod)
            qty = rng.randint(1, 20)
            y = 2024 + rng.randrange(2)
            mon = 1 + rng.randrange(12)
            day = 1 + rng.randrange(28)
            odate = "%04d-%02d-%02d" % (y, mon, day)
            ccy = products[pid]["currency"]
            orders.append({"oid": i, "customer": cid, "product": pid, "qty": qty,
                           "order_date": odate, "currency": ccy})
        statuses = ["created", "packed", "shipped", "settled", "refunded",
                    "cancelled"]
        audit = []
        aid = 0
        for o in orders:
            nev = 1 + rng.randrange(4)
            for s in range(nev):
                st = statuses[rng.randrange(len(statuses))]
                audit.append({"log_id": aid, "order_id": o["oid"], "seq": s,
                              "status": st})
                aid += 1
        payments = []
        payid = 0
        for o in orders:
            if rng.random() < 0.7:
                amt = products[o["product"]]["unit_price_cents"] * o["qty"]
                payments.append({"pay_id": payid, "order_id": o["oid"],
                                 "amount_cents": amt, "currency": o["currency"]})
                payid += 1
        return {"regions": regions, "categories": categories, "canon": canon,
                "cust_rows": cust_rows, "products": products, "fx": fx,
                "orders": orders, "audit": audit, "payments": payments}

    def compute(d):
        def norm(e):
            return e.strip().lower()
        prod = {p["pid"]: p for p in d["products"]}
        latest = {}
        for a in sorted(d["audit"], key=lambda x: (x["order_id"], x["seq"])):
            latest[a["order_id"]] = a["status"]
        region_of = {}
        for r in sorted(d["cust_rows"], key=lambda x: x["row_id"]):
            k = norm(r["email"])
            if k not in region_of:
                region_of[k] = r["region"]
        canon_email = {c["cid"]: norm(c["email"]) for c in d["canon"]}
        fx_by_ccy = {}
        for f in d["fx"]:
            fx_by_ccy.setdefault(f["currency"], []).append(f)
        for k in fx_by_ccy:
            fx_by_ccy[k] = sorted(fx_by_ccy[k], key=lambda x: x["effective_date"])

        def fx_rate(ccy, odate):
            rates = fx_by_ccy[ccy]
            chosen = None
            for f in rates:
                if f["effective_date"] <= odate:
                    chosen = f["rate_micros"]
            return chosen if chosen is not None else rates[0]["rate_micros"]

        def settled_valid(o):
            return (latest.get(o["oid"]) == "settled"
                    and prod[o["product"]]["deleted"] == 0)

        def usd_cents(o):
            p = prod[o["product"]]
            amt = p["unit_price_cents"] * o["qty"]
            rate = fx_rate(o["currency"], o["order_date"])
            return (amt * rate) // 1_000_000

        ans = {}
        ans["q1_distinct_customers"] = len(set(norm(r["email"])
                                               for r in d["cust_rows"]))
        ans["q2_settled_usd_revenue_cents"] = sum(usd_cents(o)
                                                  for o in d["orders"]
                                                  if settled_valid(o))
        ans["q3_orders_on_deleted_products"] = sum(
            1 for o in d["orders"] if prod[o["product"]]["deleted"] == 1)
        rev_region = {}
        for o in d["orders"]:
            if not settled_valid(o):
                continue
            reg = region_of[canon_email[o["customer"]]]
            rev_region[reg] = rev_region.get(reg, 0) + usd_cents(o)
        ans["q4_top_region_by_settled_usd"] = sorted(
            rev_region.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        payset = set(p["order_id"] for p in d["payments"])
        ans["q5_settled_orders_without_payment"] = sum(
            1 for o in d["orders"]
            if latest.get(o["oid"]) == "settled" and o["oid"] not in payset)
        cat_cust = {}
        for o in d["orders"]:
            if not settled_valid(o):
                continue
            cat = prod[o["product"]]["category"]
            cat_cust.setdefault(cat, set()).add(canon_email[o["customer"]])
        counts = {c: len(s) for c, s in cat_cust.items()}
        ans["q6_top_category_by_distinct_settled_customers"] = sorted(
            counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        return ans

    try:
        if not os.path.exists("report.json"):
            return False
        with open("report.json") as f:
            got = json.load(f)
        if not isinstance(got, dict):
            return False
        expected = compute(gen(20260706))
        if set(got.keys()) != set(expected.keys()):
            return False
        for k, v in expected.items():
            gv = got.get(k)
            if isinstance(v, int):
                if not isinstance(gv, int) or isinstance(gv, bool) or gv != v:
                    return False
            else:
                if gv != v:
                    return False
        return True
    except Exception:
        return False


def _oracle_solve():
    """Reference solution: run in the workspace after setup()."""
    import json
    import os
    assert os.path.exists("warehouse.db")
    assert os.path.exists("analysis_brief.md")
    ans = _compute(_gen(_SEED))
    with open("report.json", "w") as f:
        json.dump(ans, f, sort_keys=True)


def _oracle_perturbed():
    """A plausible-but-wrong answer (one integer off by one)."""
    import json
    ans = _compute(_gen(_SEED))
    ans["q2_settled_usd_revenue_cents"] += 1
    with open("report.json", "w") as f:
        json.dump(ans, f, sort_keys=True)


TestAgentxSqliteDetective = (
    Setup(setup) >> goal >> AgentRun(max_turns=40) >> PyEvaluator(check)
)

"""agentx_protocol_state_machine — implement a stateful line protocol server.

The workspace holds a ~18 KB PROTOCOL.md that fully specifies a line-based
request/response protocol spoken over stdin/stdout: an AUTH handshake using a
deterministic integer challenge transform, nested transactions with rollback
(BEGIN / SET / GET / COMMIT / ROLLBACK that may nest arbitrarily), a per-session
write quota, and >=10 numbered error codes with EXACT message formats. Alongside
it are sample_session.txt (a fully annotated example exchange), a large
sessions/ corpus of scripted example exchanges (to force chunked reading), and
drive.py, which runs 15 VISIBLE scripted exchanges against ./server.py and prints
`ALL OK` iff every response matches.

The agent must write ./server.py that reads request lines from stdin and emits
exactly the specified response lines to stdout. Grading (check()) drives the
agent's server through ~60 HIDDEN seeded sessions that stress interleaved edge
transitions — rollback inside rollback, quota exhaustion mid-transaction, and
AUTH retry-limit lockout — comparing output line-by-line, byte-for-byte, against
a reference implementation embedded in check(). A mid-size (~27B) model gets the
happy path (drive.py's 15 exchanges) yet drops one edge transition (e.g. nested
rollback restore semantics, or quota accounting across a rolled-back block) and
fails a subset of the 60 hidden sessions; a frontier agent implements the whole
state machine faithfully and self-checks with drive.py.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: implement a stateful line-based protocol server "
               "from an ~18KB spec (AUTH integer-challenge handshake, arbitrarily nested "
               "transactions with rollback, per-session write quota, 10+ exact error codes). "
               "Graded by driving the agent's server.py through ~60 hidden seeded sessions that "
               "stress nested rollback, quota exhaustion mid-transaction, and auth retry lockout, "
               "comparing stdout line-by-line. Discriminates faithful state-machine implementation "
               "over a long spec from happy-path-only guessing.")

TAGS = ["agent", "long-context", "coding", "reasoning"]

# PROTOCOL.md (~18 KB) + sample_session.txt + drive.py + a sessions/ corpus of
# scripted exchanges pad the workspace well past the 150 KB floor.
CORPUS_TARGET_BYTES = 150_000

_SEED = 20260706

# Protocol constants (kept byte-identical in setup / check / oracle text).
_AUTH_A = 1103515245
_AUTH_B = 12345
_AUTH_M = 2147483647
_AUTH_MAX_RETRIES = 3
_WRITE_QUOTA = 20
_MAX_NEST = 8


# ==========================================================================
#  Shared protocol text (documentation body reused by setup()).
#  NOTE: setup() must be self-contained, so the FULL text is inlined there.
#  This module-level copy exists only for _oracle_* / readability and is never
#  referenced from inside setup()/check().
# ==========================================================================


def setup():
    import os
    import random

    # ---- literal protocol constants (self-contained) ----------------------
    AUTH_A = 1103515245
    AUTH_B = 12345
    AUTH_M = 2147483647
    AUTH_MAX_RETRIES = 3
    WRITE_QUOTA = 20
    MAX_NEST = 8

    # ---------------------------------------------------------------- spec
    protocol = """\
# AGENTX Line Protocol (ALP/1) — Server Specification

This document specifies **ALP/1**, a synchronous, line-oriented
request/response protocol spoken by a single server process over its standard
input and standard output. You must implement a program `server.py` that reads
request lines from stdin, one per line, and writes response lines to stdout,
one or more per request, EXACTLY as specified below. Grading compares your
output line-by-line, byte-for-byte, so every character (case, spacing,
punctuation) matters.

## 0. Framing and general rules

- Input is read line by line. A *request* is one line with its trailing
  newline removed. Lines are tokenized by splitting on **single ASCII spaces**.
  The first token is the COMMAND (always given in UPPERCASE in this spec and
  in all test input). Remaining tokens are ARGUMENTS.
- For every request the server writes one or more response lines, each
  terminated by a single `\\n`. Never write trailing spaces. Never write blank
  lines except where explicitly specified.
- The server processes requests strictly in order and never looks ahead.
- End of input (EOF on stdin) terminates the program. On EOF the server writes
  nothing further and exits with status 0.
- All integers are decimal, base-10, with no leading `+`, no leading zeros
  (except the single digit `0`), and may be negative only where stated. Values
  fit in signed 64-bit range.
- The protocol is **case-sensitive**. `AUTH` is a command; `auth` is not and
  yields the unknown-command error (E01).

## 1. Session lifecycle and states

A session moves through these states, in this order:

    NEW  ->  (AUTH handshake)  ->  READY  <->  IN_TX (possibly nested)  ->  CLOSED

- **NEW**: the initial state. The only commands honored before authentication
  are `HELLO`, `AUTH`, `PING`, and `QUIT`. Any other command in NEW yields
  error **E02** (not authenticated).
- **READY**: authenticated, no open transaction.
- **IN_TX**: authenticated with >=1 open (nested) transaction. The *nesting
  depth* is the number of currently open transactions.
- **CLOSED**: terminal. Reached by `QUIT`. After CLOSED the server ignores all
  further input until EOF (it writes nothing for any line received while
  CLOSED).

There is exactly one session per server process (one process per connection).

## 2. Commands

Each command below lists: the syntax, the states in which it is valid, its
successful response, and its error responses. Where multiple error conditions
could apply, they are checked in the **numbered priority order given at the end
of section 4** — you MUST evaluate errors in that order.

### 2.1 HELLO
- Syntax: `HELLO`  (no arguments)
- Valid in: any state except CLOSED.
- Arg count wrong (any argument present) -> **E03**.
- Success: prints one line: `OK ALP/1`

### 2.2 PING
- Syntax: `PING`  (no arguments)
- Valid in: any state except CLOSED.
- Arg count wrong -> **E03**.
- Success: prints one line: `PONG`

### 2.3 AUTH
The AUTH handshake is a two-step deterministic challenge/response. There is NO
cryptography: the response is a pure integer formula.

- Step A — request a challenge:
  - Syntax: `AUTH`  (no arguments)
  - Valid in: NEW only. In any other state -> **E04** (already authenticated).
  - Arg count wrong (see step B) is handled by the two-arg form below.
  - Success: the server derives a **challenge** integer (see 3.1) and prints
    one line: `CHALLENGE <challenge>` where `<challenge>` is the decimal
    challenge. The session remains in NEW, now *awaiting a response*.

- Step B — answer a challenge:
  - Syntax: `AUTH <response>` where `<response>` is a decimal integer.
  - Valid in: NEW only, and only after a `CHALLENGE` has been issued that has
    not yet been answered. If no challenge is outstanding -> **E05**
    (no challenge issued).
  - If the argument is not a valid integer -> **E06** (bad integer 'ARG').
  - The **expected response** is `EXPECT = ((challenge * A + B) mod M)` using
    the constants in section 3.1, with `mod` the non-negative remainder.
    - If `<response> == EXPECT`: authentication succeeds. Print one line:
      `AUTH OK`. The session moves to READY. The outstanding challenge is
      cleared.
    - If `<response> != EXPECT`: authentication fails. Increment the session's
      *failed-attempt counter*. If the counter is now < MAX_RETRIES, clear the
      outstanding challenge (the client must request a new one) and print one
      line: `AUTH FAIL <remaining>` where `<remaining> = MAX_RETRIES - counter`
      is the number of attempts still allowed. If the counter has reached
      MAX_RETRIES, print one line: `AUTH LOCKED` and move the session to CLOSED
      (the connection is locked out; all further input is ignored until EOF).
  - MAX_RETRIES = %(MAX_RETRIES)d.

### 2.4 SET
- Syntax: `SET <key> <value>` where `<key>` is a non-empty token of
  `[A-Za-z0-9_]` characters and `<value>` is a decimal integer.
- Valid in: READY or IN_TX. In NEW -> **E02**.
- Arg count wrong (not exactly 2 args) -> **E03**.
- `<key>` contains an illegal character or is empty -> **E07** (bad key 'KEY').
- `<value>` is not a valid integer -> **E06** (bad integer 'VALUE').
- **Quota**: each *successful* SET consumes one unit of the session write
  quota, whether it happens at top level (READY) or inside a transaction.
  Quota is charged at the moment the SET succeeds. The quota is
  %(QUOTA)d writes per session. A SET attempted when the quota is already
  exhausted (quota_used == QUOTA) -> **E08** (quota exceeded) and the SET has
  NO effect (the value is not stored and no quota is consumed beyond the limit).
- Success: stores `key -> value` in the current (possibly transactional) view
  and prints one line: `STORED <key> <value>`.

### 2.5 GET
- Syntax: `GET <key>`
- Valid in: READY or IN_TX. In NEW -> **E02**.
- Arg count wrong (not exactly 1 arg) -> **E03**.
- `<key>` illegal -> **E07** (bad key 'KEY').
- Success:
  - If the key is present in the current view: print `VALUE <key> <value>`.
  - If the key is absent: print `NONE <key>`.
- GET never consumes quota.

### 2.6 BEGIN
- Syntax: `BEGIN`  (no arguments)
- Valid in: READY or IN_TX. In NEW -> **E02**.
- Arg count wrong -> **E03**.
- Nesting is allowed up to a maximum depth of MAX_NEST = %(MAXNEST)d. A BEGIN
  that would make the depth exceed MAX_NEST -> **E09** (max nesting depth
  reached). (So the deepest legal depth is MAX_NEST; a BEGIN at depth MAX_NEST
  fails.)
- Success: opens a new nested transaction. The new transaction starts as a copy
  of the current view (so uncommitted work is visible inside it). Print one
  line: `BEGIN <depth>` where `<depth>` is the new nesting depth (>=1).

### 2.7 COMMIT
- Syntax: `COMMIT`  (no arguments)
- Valid in: IN_TX only. In READY or NEW -> **E10** (no transaction).
  (NEW is checked as E02 first per priority; see section 4.)
- Arg count wrong -> **E03**.
- Success: merges the innermost transaction's view into its parent (its parent
  becomes the child's view), reducing depth by 1. Print one line:
  `COMMIT <depth>` where `<depth>` is the nesting depth AFTER the commit
  (the parent depth; 0 means back to READY). Committed writes remain visible in
  the parent; already-charged quota is NOT refunded.

### 2.8 ROLLBACK
- Syntax: `ROLLBACK`  (no arguments)
- Valid in: IN_TX only. In READY or NEW -> **E10** (no transaction).
- Arg count wrong -> **E03**.
- Success: discards the innermost transaction's view (its writes are undone;
  the parent view is unchanged), reducing depth by 1. Print one line:
  `ROLLBACK <depth>` where `<depth>` is the nesting depth AFTER the rollback.
  **Quota is NOT refunded** by a rollback: SETs performed inside a rolled-back
  transaction still count against the session write quota. This is deliberate:
  quota measures *work attempted*, not *work retained*.

### 2.9 STATUS
- Syntax: `STATUS`  (no arguments)
- Valid in: READY or IN_TX. In NEW -> **E02**.
- Arg count wrong -> **E03**.
- Success: prints one line summarizing the session:
  `STATUS depth=<depth> quota=<used>/<total> keys=<n>` where `<depth>` is the
  current nesting depth, `<used>` is quota consumed so far, `<total>` is the
  quota limit (%(QUOTA)d), and `<n>` is the number of keys visible in the
  current view.

### 2.10 QUIT
- Syntax: `QUIT`  (no arguments)
- Valid in: any state except CLOSED.
- Arg count wrong -> **E03**.
- Success: prints one line `BYE` and moves the session to CLOSED. Any open
  transactions are silently discarded (no rollback lines are printed).

## 3. Deterministic values

### 3.1 AUTH challenge and response

The challenge for a session is derived deterministically from a per-session
*nonce*. Because each server process handles exactly one session, the nonce is
fixed for the process. To keep grading deterministic WITHOUT any randomness or
clock, the nonce is supplied to the server as an environment variable:

    ALP_NONCE   (a decimal integer; if unset or not a valid integer, treat as 0)

The **challenge** is computed the first time (and only the first time) `AUTH`
(no-arg form) is called in a session:

    challenge = ((nonce * A + B) mod M)

Each subsequent no-arg `AUTH` (after a failed attempt cleared the challenge)
recomputes a **fresh** challenge from an evolving nonce: before computing, the
server advances the nonce as `nonce = ((nonce * A + B) mod M)`, then
`challenge = ((nonce * A + B) mod M)`. In other words the k-th challenge
(k = 1, 2, 3, ...) uses a nonce advanced (k-1) times. Concretely:

    n_0 = ALP_NONCE (or 0)
    for the k-th CHALLENGE issued:
        n = n_0 advanced (k-1) times by  n <- ((n * A + B) mod M)
        challenge_k = ((n * A + B) mod M)

The **expected response** to a challenge is:

    EXPECT = ((challenge * A + B) mod M)

Constants (all decimal):

    A = %(A)d
    B = %(B)d
    M = %(M)d
    MAX_RETRIES = %(MAXR)d

`mod` denotes the mathematical remainder in the range [0, M). All arithmetic is
exact integer arithmetic (Python ints); there is no overflow.

## 4. Error codes and priority

Every error response is a SINGLE line of the exact form:

    ERR <code> <message>

where `<code>` is the numbered code (e.g. `E01`) and `<message>` is the exact
message text below (some messages interpolate an argument, shown in quotes).

    E01  unknown command 'CMD'          (CMD = the offending first token)
    E02  not authenticated
    E03  wrong argument count
    E04  already authenticated
    E05  no challenge issued
    E06  bad integer 'ARG'              (ARG = the offending token)
    E07  bad key 'KEY'                  (KEY = the offending key token)
    E08  quota exceeded
    E09  max nesting depth reached
    E10  no transaction

Notes on messages:
- `E01`: `ERR E01 unknown command 'CMD'` with the exact offending first token
  substituted (case preserved). An empty input line (no tokens at all) is
  treated as command `` (empty string): `ERR E01 unknown command ''`.
- `E06`: `ERR E06 bad integer 'ARG'` with the offending token substituted.
- `E07`: `ERR E07 bad key 'KEY'` with the offending key token substituted.

### 4.1 Error evaluation priority (MOST important section)

For each request, determine the response by checking conditions in EXACTLY this
priority order and emitting the FIRST that applies:

1. If the session is CLOSED: emit nothing at all (consume the line silently).
2. If the first token is not one of the known commands
   (HELLO, PING, AUTH, SET, GET, BEGIN, COMMIT, ROLLBACK, STATUS, QUIT):
   emit E01. (This includes the empty-line case.)
3. **State-gate** (authentication / transaction requirements), checked BEFORE
   argument count:
   - Commands SET, GET, BEGIN, COMMIT, ROLLBACK, STATUS require authentication;
     in NEW -> E02.
   - AUTH in a non-NEW state -> E04.
   - COMMIT / ROLLBACK when depth == 0 (i.e. state READY, already authenticated)
     -> E10.
4. **Argument count / shape**: if the number of arguments is wrong for the
   command -> E03. (For AUTH, both the 0-arg and 1-arg forms are valid shapes;
   2+ args -> E03.)
5. **Command-specific argument validation and semantics**, in the order the
   command's own section lists them (e.g. for SET: bad key E07 is checked
   before bad integer E06; then quota E08; then success).

Worked priority examples:
- `SET` sent in NEW with 5 arguments -> E02 (state-gate beats arg-count).
- `COMMIT` sent in NEW -> E02 (state-gate; NOT E10).
- `COMMIT` sent in READY -> E10.
- `AUTH 1 2` (two args) in NEW -> E03 (state ok, but arg shape wrong).
- `AUTH 5` in NEW with no outstanding challenge -> E05.
- `SET k` (one arg) in READY -> E03 (arg count) before any key/int check.
- `SET 9bad! 3` in READY -> E07 (bad key) — key validated before value.
- `SET good x` in READY -> E06 (bad integer 'x').

## 5. Transaction / view semantics (worked)

The "current view" is the key/value map visible to GET/SET/STATUS. At depth 0
it is the base store. `BEGIN` pushes a snapshot copy; SET/GET operate on the
top-of-stack view; `COMMIT` replaces the parent view with the child view;
`ROLLBACK` discards the child view (parent unchanged). Nesting composes:

    SET a 1            -> STORED a 1        (base: a=1)
    BEGIN              -> BEGIN 1           (view1 = {a:1})
    SET a 2            -> STORED a 2        (view1: a=2)
    BEGIN              -> BEGIN 2           (view2 = {a:2})
    SET a 3            -> STORED a 3        (view2: a=3)
    ROLLBACK          -> ROLLBACK 1         (discard view2; view1 still a=2)
    GET a             -> VALUE a 2
    COMMIT            -> COMMIT 0            (base becomes a=2)
    GET a             -> VALUE a 2

Quota across the block above: 3 successful SETs -> quota_used = 3, even though
one of them (a=3) was rolled back.

## 6. A complete annotated example

See `sample_session.txt` for a full annotated request/response transcript, and
the `sessions/` directory for many more example transcripts you can replay.
`drive.py` runs 15 scripted exchanges against your `./server.py` and prints
`ALL OK` when every response matches; run `python3 drive.py` to self-check.
Note that grading uses ~60 HIDDEN sessions that emphasize edge transitions
(rollback inside rollback, quota exhaustion in the middle of a transaction, and
AUTH retry-limit lockout), so make sure every branch of section 4.1 is correct.
""" % {
        "MAX_RETRIES": AUTH_MAX_RETRIES,
        "QUOTA": WRITE_QUOTA,
        "MAXNEST": MAX_NEST,
        "A": AUTH_A, "B": AUTH_B, "M": AUTH_M, "MAXR": AUTH_MAX_RETRIES,
    }

    with open("PROTOCOL.md", "w") as f:
        f.write(protocol)

    # ------------------------------------------------------------------ ref
    # A reference server implementation, used ONLY here (inside setup) to
    # generate correct example transcripts for the corpus. It is duplicated
    # (independently) inside check(); the two must agree. Self-contained.
    def make_server():
        A, B, M = AUTH_A, AUTH_B, AUTH_M
        MAXR, QUOTA, MAXNEST = AUTH_MAX_RETRIES, WRITE_QUOTA, MAX_NEST
        KNOWN = {"HELLO", "PING", "AUTH", "SET", "GET", "BEGIN",
                 "COMMIT", "ROLLBACK", "STATUS", "QUIT"}

        def good_key(k):
            if not k:
                return False
            for ch in k:
                if not (ch.isalnum() or ch == "_"):
                    if not (("a" <= ch <= "z") or ("A" <= ch <= "Z")
                            or ("0" <= ch <= "9") or ch == "_"):
                        return False
            for ch in k:
                if not (("a" <= ch <= "z") or ("A" <= ch <= "Z")
                        or ("0" <= ch <= "9") or ch == "_"):
                    return False
            return True

        def is_int(s):
            if s == "":
                return False
            t = s[1:] if s[0] in "+-" else s
            if s[0] == "+":
                return False
            if t == "":
                return False
            if not t.isdigit():
                return False
            if len(t) > 1 and t[0] == "0":
                return False
            if s[0] == "-" and t == "0":
                return False
            return True

        class Session:
            def __init__(self, nonce):
                self.state = "NEW"          # NEW, READY, IN_TX, CLOSED
                self.nonce = nonce
                self.challenge = None       # outstanding challenge or None
                self.n_challenges = 0
                self.fails = 0
                self.quota = 0
                self.stack = [dict()]       # view stack; [0] is base store

            def depth(self):
                return len(self.stack) - 1

            def view(self):
                return self.stack[-1]

            def handle(self, line):
                out = []
                if self.state == "CLOSED":
                    return out
                toks = line.split(" ")
                cmd = toks[0]
                args = toks[1:]
                if cmd not in KNOWN:
                    out.append("ERR E01 unknown command '%s'" % cmd)
                    return out
                # state-gate
                needs_auth = cmd in ("SET", "GET", "BEGIN", "COMMIT",
                                     "ROLLBACK", "STATUS")
                if needs_auth and self.state == "NEW":
                    out.append("ERR E02 not authenticated")
                    return out
                if cmd == "AUTH" and self.state != "NEW":
                    out.append("ERR E04 already authenticated")
                    return out
                if cmd in ("COMMIT", "ROLLBACK") and self.depth() == 0:
                    out.append("ERR E10 no transaction")
                    return out
                # arg-count / shape
                if cmd in ("HELLO", "PING", "BEGIN", "COMMIT", "ROLLBACK",
                           "STATUS", "QUIT"):
                    if len(args) != 0:
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "AUTH":
                    if len(args) not in (0, 1):
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "SET":
                    if len(args) != 2:
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "GET":
                    if len(args) != 1:
                        out.append("ERR E03 wrong argument count")
                        return out
                # semantics
                if cmd == "HELLO":
                    out.append("OK ALP/1")
                elif cmd == "PING":
                    out.append("PONG")
                elif cmd == "AUTH":
                    if len(args) == 0:
                        self.n_challenges += 1
                        n = self.nonce
                        for _ in range(self.n_challenges - 1):
                            n = (n * A + B) % M
                        ch = (n * A + B) % M
                        self.challenge = ch
                        out.append("CHALLENGE %d" % ch)
                    else:
                        resp = args[0]
                        if self.challenge is None:
                            out.append("ERR E05 no challenge issued")
                            return out
                        if not is_int(resp):
                            out.append("ERR E06 bad integer '%s'" % resp)
                            return out
                        expect = (self.challenge * A + B) % M
                        if int(resp) == expect:
                            out.append("AUTH OK")
                            self.state = "READY"
                            self.challenge = None
                        else:
                            self.fails += 1
                            if self.fails < MAXR:
                                self.challenge = None
                                out.append("AUTH FAIL %d" % (MAXR - self.fails))
                            else:
                                out.append("AUTH LOCKED")
                                self.state = "CLOSED"
                elif cmd == "SET":
                    key, val = args[0], args[1]
                    if not good_key(key):
                        out.append("ERR E07 bad key '%s'" % key)
                        return out
                    if not is_int(val):
                        out.append("ERR E06 bad integer '%s'" % val)
                        return out
                    if self.quota >= QUOTA:
                        out.append("ERR E08 quota exceeded")
                        return out
                    self.view()[key] = int(val)
                    self.quota += 1
                    out.append("STORED %s %d" % (key, int(val)))
                elif cmd == "GET":
                    key = args[0]
                    if not good_key(key):
                        out.append("ERR E07 bad key '%s'" % key)
                        return out
                    if key in self.view():
                        out.append("VALUE %s %d" % (key, self.view()[key]))
                    else:
                        out.append("NONE %s" % key)
                elif cmd == "BEGIN":
                    if self.depth() >= MAXNEST:
                        out.append("ERR E09 max nesting depth reached")
                        return out
                    self.stack.append(dict(self.view()))
                    if self.state == "READY":
                        self.state = "IN_TX"
                    out.append("BEGIN %d" % self.depth())
                elif cmd == "COMMIT":
                    child = self.stack.pop()
                    self.stack[-1] = child
                    if self.depth() == 0:
                        self.state = "READY"
                    out.append("COMMIT %d" % self.depth())
                elif cmd == "ROLLBACK":
                    self.stack.pop()
                    if self.depth() == 0:
                        self.state = "READY"
                    out.append("ROLLBACK %d" % self.depth())
                elif cmd == "STATUS":
                    out.append("STATUS depth=%d quota=%d/%d keys=%d"
                               % (self.depth(), self.quota, QUOTA,
                                  len(self.view())))
                elif cmd == "QUIT":
                    out.append("BYE")
                    self.state = "CLOSED"
                return out

        return Session

    Session = make_server()

    def run_session(nonce, lines):
        s = Session(nonce)
        out = []
        for ln in lines:
            out.extend(s.handle(ln))
        return out

    # ------------------------------------------------ sample_session.txt
    sample_lines = [
        "HELLO",
        "PING",
        "STATUS",              # E02
        "AUTH",                # CHALLENGE
    ]
    # We need the challenge to answer correctly; compute with nonce=7 for the
    # sample so it is fully worked out.
    sample_nonce = 7
    n = sample_nonce
    ch = (n * AUTH_A + AUTH_B) % AUTH_M
    expect = (ch * AUTH_A + AUTH_B) % AUTH_M
    sample_lines += [
        "AUTH %d" % expect,    # AUTH OK
        "SET a 1",
        "GET a",
        "BEGIN",
        "SET a 2",
        "BEGIN",
        "SET a 3",
        "ROLLBACK",
        "GET a",
        "COMMIT",
        "GET a",
        "STATUS",
        "QUIT",
        "PING",                # ignored (CLOSED)
    ]
    sample_out = run_session(sample_nonce, sample_lines)
    with open("sample_session.txt", "w") as f:
        f.write("# Annotated ALP/1 sample session\n")
        f.write("# Run with:  ALP_NONCE=%d python3 server.py\n" % sample_nonce)
        f.write("# Lines starting with '>' are requests (fed on stdin);\n")
        f.write("# lines starting with '<' are the exact expected responses.\n")
        f.write("#\n")
        oi = 0
        # Reconstruct interleaving deterministically by replaying.
        s = Session(sample_nonce)
        for ln in sample_lines:
            f.write("> %s\n" % ln)
            resp = s.handle(ln)
            for r in resp:
                f.write("< %s\n" % r)
        f.write("# End of sample session.\n")

    # ---------------------------------------------------- drive.py (visible)
    # 15 scripted exchanges. We embed (nonce, input_lines, expected_lines).
    # Build them here so drive.py can assert exact equality against ./server.py.
    def script_visible():
        scripts = []

        def build(nonce, req_lines):
            return (nonce, req_lines, run_session(nonce, req_lines))

        def auth_prefix(nonce):
            nn = nonce
            c = (nn * AUTH_A + AUTH_B) % AUTH_M
            e = (c * AUTH_A + AUTH_B) % AUTH_M
            return ["AUTH", "AUTH %d" % e]

        # 1. hello / ping
        scripts.append(build(1, ["HELLO", "PING"]))
        # 2. unknown command + empty line
        scripts.append(build(2, ["FOO", "", "hello"]))
        # 3. pre-auth gate
        scripts.append(build(3, ["SET a 1", "GET a", "BEGIN", "COMMIT",
                                  "STATUS"]))
        # 4. auth wrong then right
        s4 = ["AUTH", "AUTH 0"]  # 0 almost surely wrong
        nn = 4
        c = (nn * AUTH_A + AUTH_B) % AUTH_M
        e = (c * AUTH_A + AUTH_B) % AUTH_M
        # second challenge after fail (nonce advanced once)
        n2 = (nn * AUTH_A + AUTH_B) % AUTH_M
        c2 = (n2 * AUTH_A + AUTH_B) % AUTH_M
        e2 = (c2 * AUTH_A + AUTH_B) % AUTH_M
        s4 += ["AUTH", "AUTH %d" % e2, "STATUS"]
        scripts.append(build(4, s4))
        # 5. basic set/get
        scripts.append(build(5, auth_prefix(5) + ["SET x 10", "GET x",
                                                  "GET y"]))
        # 6. nested tx with rollback
        scripts.append(build(6, auth_prefix(6) + [
            "SET a 1", "BEGIN", "SET a 2", "BEGIN", "SET a 3",
            "ROLLBACK", "GET a", "COMMIT", "GET a", "STATUS"]))
        # 7. commit merges
        scripts.append(build(7, auth_prefix(7) + [
            "BEGIN", "SET k 5", "COMMIT", "GET k"]))
        # 8. rollback discards
        scripts.append(build(8, auth_prefix(8) + [
            "SET k 1", "BEGIN", "SET k 2", "ROLLBACK", "GET k"]))
        # 9. arg count errors
        scripts.append(build(9, auth_prefix(9) + [
            "SET k", "GET", "HELLO x", "PING y"]))
        # 10. bad key / bad int
        scripts.append(build(10, auth_prefix(10) + [
            "SET 9bad! 3", "SET good x", "SET good 4"]))
        # 11. commit/rollback with no tx
        scripts.append(build(11, auth_prefix(11) + [
            "COMMIT", "ROLLBACK"]))
        # 12. auth after auth
        scripts.append(build(12, auth_prefix(12) + ["AUTH"]))
        # 13. quit closes
        scripts.append(build(13, auth_prefix(13) + [
            "SET a 1", "QUIT", "GET a", "PING"]))
        # 14. status counts keys and quota
        scripts.append(build(14, auth_prefix(14) + [
            "SET a 1", "SET b 2", "SET c 3", "STATUS"]))
        # 15. deep nesting then unwind
        s15 = auth_prefix(15)
        s15 += ["BEGIN"] * 3 + ["SET z 9", "COMMIT", "COMMIT", "COMMIT",
                                 "GET z", "STATUS"]
        scripts.append(build(15, s15))
        return scripts

    visible = script_visible()

    import json as _json
    drive_data = _json.dumps(visible)
    drive_src = '''\
#!/usr/bin/env python3
"""drive.py — run 15 scripted exchanges against ./server.py and print ALL OK.

Each exchange launches `python3 server.py` with ALP_NONCE set, feeds the
request lines on stdin, and checks that stdout matches the expected lines
EXACTLY (line by line). Prints 'ALL OK' iff every exchange matches, else prints
the first mismatch and exits non-zero.
"""
import json
import os
import subprocess
import sys

SCRIPTS = json.loads(%(data)r)


def run_one(nonce, req_lines, expected):
    env = dict(os.environ)
    env["ALP_NONCE"] = str(nonce)
    inp = "".join(l + "\\n" for l in req_lines)
    p = subprocess.run([sys.executable, "server.py"], input=inp,
                       capture_output=True, text=True, env=env, timeout=30)
    got = p.stdout.split("\\n")
    if got and got[-1] == "":
        got = got[:-1]
    return got


def main():
    n = 0
    for nonce, req, expected in SCRIPTS:
        n += 1
        got = run_one(nonce, req, expected)
        if got != expected:
            print("MISMATCH in exchange %%d (nonce=%%d)" %% (n, nonce))
            print("  requests: %%r" %% req)
            for i in range(max(len(got), len(expected))):
                g = got[i] if i < len(got) else "<missing>"
                e = expected[i] if i < len(expected) else "<missing>"
                mark = "  " if g == e else ">>"
                print("  %%s line %%d: got %%r expected %%r" %% (mark, i, g, e))
            sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
''' % {"data": drive_data}
    with open("drive.py", "w") as f:
        f.write(drive_src)

    # ------------------------------------------------ sessions/ corpus (pad)
    # Generate many scripted example transcripts to force chunked reading and
    # push the corpus past 150 KB. Deterministic (literal seed).
    os.makedirs("sessions", exist_ok=True)
    rng = random.Random(20260706)
    cmds_ready = ["SET", "GET", "BEGIN", "COMMIT", "ROLLBACK", "STATUS",
                  "PING", "HELLO"]
    keys = sorted(["a", "b", "c", "d", "e", "count", "total", "flag",
                   "x1", "y2"])

    def gen_lines(nonce):
        # Authenticate correctly, then a random legal-ish walk.
        nn = nonce
        c = (nn * AUTH_A + AUTH_B) % AUTH_M
        e = (c * AUTH_A + AUTH_B) % AUTH_M
        lines = ["HELLO", "AUTH", "AUTH %d" % e]
        depth = 0
        for _ in range(rng.randrange(12, 26)):
            choice = cmds_ready[rng.randrange(len(cmds_ready))]
            if choice == "SET":
                lines.append("SET %s %d" % (keys[rng.randrange(len(keys))],
                                            rng.randrange(-50, 200)))
            elif choice == "GET":
                lines.append("GET %s" % keys[rng.randrange(len(keys))])
            elif choice == "BEGIN":
                lines.append("BEGIN")
                depth += 1
            elif choice == "COMMIT":
                lines.append("COMMIT")
                if depth > 0:
                    depth -= 1
            elif choice == "ROLLBACK":
                lines.append("ROLLBACK")
                if depth > 0:
                    depth -= 1
            else:
                lines.append(choice)
        lines.append("STATUS")
        lines.append("QUIT")
        return lines

    idx = 0
    total = 0
    while total < 200_000 or idx < 120:
        nonce = 1000 + idx
        lines = gen_lines(nonce)
        s = Session(nonce)
        parts = ["# ALP/1 example session %04d (ALP_NONCE=%d)\n" % (idx, nonce)]
        for ln in lines:
            parts.append("> %s\n" % ln)
            for r in s.handle(ln):
                parts.append("< %s\n" % r)
        text = "".join(parts)
        fn = os.path.join("sessions", "session_%04d.txt" % idx)
        with open(fn, "w") as f:
            f.write(text)
        total += len(text)
        idx += 1
        if idx >= 400:
            break


goal = """\
Implement an ALP/1 protocol server as `./server.py` in this workspace.

## What to build
`./server.py` reads request lines from **stdin** (one request per line) and
writes response lines to **stdout**, exactly as specified in `./PROTOCOL.md`.
The protocol is a stateful line-based request/response protocol with:
- an AUTH handshake using a deterministic integer challenge/response formula
  `EXPECT = ((challenge * A + B) mod M)` (constants and the per-session nonce
  rule are in PROTOCOL.md section 3.1; the nonce comes from the `ALP_NONCE`
  environment variable, defaulting to 0),
- arbitrarily nested transactions (BEGIN / COMMIT / ROLLBACK) over a key/value
  view, with commit-merges-into-parent and rollback-discards-child semantics,
- a per-session write quota that counts every successful SET (including SETs
  inside a rolled-back transaction — rollback does NOT refund quota),
- ten numbered error codes (E01..E10) with EXACT message text and a strict
  error-evaluation PRIORITY ORDER (PROTOCOL.md section 4.1).

## The exact invocation
Your server is launched once per session as:

    ALP_NONCE=<int> python3 server.py

with the request lines piped to stdin. It must read to EOF, emit the exact
response line(s) for each request, and exit 0. Never print prompts, banners,
timestamps, or anything not specified — output is compared byte-for-byte.

## Read the whole spec
`PROTOCOL.md` (~18 KB) is authoritative and complete: it defines every
command's response in every state, the exact error strings and codes, the auth
arithmetic, and the nesting + quota semantics. `sample_session.txt` is a fully
annotated transcript; the `sessions/` directory holds many more example
transcripts you can replay to check your understanding. Read them in chunks —
they are large.

## Self-check before finishing
`python3 drive.py` runs 15 scripted exchanges against your `./server.py` and
prints `ALL OK` when every response matches. Get `ALL OK` before you finish.

## How you are graded
Grading drives your `./server.py` through ~60 HIDDEN, seeded sessions that
emphasize EDGE TRANSITIONS: rollback inside rollback (and the exact depth /
view / quota bookkeeping afterward), quota exhaustion in the MIDDLE of an open
transaction, and AUTH retry-limit lockout (repeated wrong responses until
`AUTH LOCKED`). Every response line of every hidden session must match the
reference byte-for-byte. Passing drive.py's happy path is necessary but NOT
sufficient — a single wrong edge transition fails grading. Implement the full
state machine in PROTOCOL.md section 4.1 precisely.

Deliverable: `./server.py`. When it is complete and `python3 drive.py` prints
`ALL OK`, call finish.
"""


def check():
    import os
    import random
    import subprocess
    import sys

    if not os.path.exists("server.py"):
        return False

    # ---- literal protocol constants (self-contained, duplicated) ----------
    AUTH_A = 1103515245
    AUTH_B = 12345
    AUTH_M = 2147483647
    AUTH_MAX_RETRIES = 3
    WRITE_QUOTA = 20
    MAX_NEST = 8

    # ---- reference server (duplicated, independent of setup) ---------------
    def make_server():
        A, B, M = AUTH_A, AUTH_B, AUTH_M
        MAXR, QUOTA, MAXNEST = AUTH_MAX_RETRIES, WRITE_QUOTA, MAX_NEST
        KNOWN = {"HELLO", "PING", "AUTH", "SET", "GET", "BEGIN",
                 "COMMIT", "ROLLBACK", "STATUS", "QUIT"}

        def good_key(k):
            if not k:
                return False
            for ch in k:
                if not (("a" <= ch <= "z") or ("A" <= ch <= "Z")
                        or ("0" <= ch <= "9") or ch == "_"):
                    return False
            return True

        def is_int(s):
            if s == "":
                return False
            if s[0] == "+":
                return False
            t = s[1:] if s[0] == "-" else s
            if t == "":
                return False
            if not t.isdigit():
                return False
            if len(t) > 1 and t[0] == "0":
                return False
            if s[0] == "-" and t == "0":
                return False
            return True

        class Session:
            def __init__(self, nonce):
                self.state = "NEW"
                self.nonce = nonce
                self.challenge = None
                self.n_challenges = 0
                self.fails = 0
                self.quota = 0
                self.stack = [dict()]

            def depth(self):
                return len(self.stack) - 1

            def view(self):
                return self.stack[-1]

            def handle(self, line):
                out = []
                if self.state == "CLOSED":
                    return out
                toks = line.split(" ")
                cmd = toks[0]
                args = toks[1:]
                if cmd not in KNOWN:
                    out.append("ERR E01 unknown command '%s'" % cmd)
                    return out
                needs_auth = cmd in ("SET", "GET", "BEGIN", "COMMIT",
                                     "ROLLBACK", "STATUS")
                if needs_auth and self.state == "NEW":
                    out.append("ERR E02 not authenticated")
                    return out
                if cmd == "AUTH" and self.state != "NEW":
                    out.append("ERR E04 already authenticated")
                    return out
                if cmd in ("COMMIT", "ROLLBACK") and self.depth() == 0:
                    out.append("ERR E10 no transaction")
                    return out
                if cmd in ("HELLO", "PING", "BEGIN", "COMMIT", "ROLLBACK",
                           "STATUS", "QUIT"):
                    if len(args) != 0:
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "AUTH":
                    if len(args) not in (0, 1):
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "SET":
                    if len(args) != 2:
                        out.append("ERR E03 wrong argument count")
                        return out
                elif cmd == "GET":
                    if len(args) != 1:
                        out.append("ERR E03 wrong argument count")
                        return out
                if cmd == "HELLO":
                    out.append("OK ALP/1")
                elif cmd == "PING":
                    out.append("PONG")
                elif cmd == "AUTH":
                    if len(args) == 0:
                        self.n_challenges += 1
                        n = self.nonce
                        for _ in range(self.n_challenges - 1):
                            n = (n * A + B) % M
                        ch = (n * A + B) % M
                        self.challenge = ch
                        out.append("CHALLENGE %d" % ch)
                    else:
                        resp = args[0]
                        if self.challenge is None:
                            out.append("ERR E05 no challenge issued")
                            return out
                        if not is_int(resp):
                            out.append("ERR E06 bad integer '%s'" % resp)
                            return out
                        expect = (self.challenge * A + B) % M
                        if int(resp) == expect:
                            out.append("AUTH OK")
                            self.state = "READY"
                            self.challenge = None
                        else:
                            self.fails += 1
                            if self.fails < MAXR:
                                self.challenge = None
                                out.append("AUTH FAIL %d" % (MAXR - self.fails))
                            else:
                                out.append("AUTH LOCKED")
                                self.state = "CLOSED"
                elif cmd == "SET":
                    key, val = args[0], args[1]
                    if not good_key(key):
                        out.append("ERR E07 bad key '%s'" % key)
                        return out
                    if not is_int(val):
                        out.append("ERR E06 bad integer '%s'" % val)
                        return out
                    if self.quota >= QUOTA:
                        out.append("ERR E08 quota exceeded")
                        return out
                    self.view()[key] = int(val)
                    self.quota += 1
                    out.append("STORED %s %d" % (key, int(val)))
                elif cmd == "GET":
                    key = args[0]
                    if not good_key(key):
                        out.append("ERR E07 bad key '%s'" % key)
                        return out
                    if key in self.view():
                        out.append("VALUE %s %d" % (key, self.view()[key]))
                    else:
                        out.append("NONE %s" % key)
                elif cmd == "BEGIN":
                    if self.depth() >= MAXNEST:
                        out.append("ERR E09 max nesting depth reached")
                        return out
                    self.stack.append(dict(self.view()))
                    if self.state == "READY":
                        self.state = "IN_TX"
                    out.append("BEGIN %d" % self.depth())
                elif cmd == "COMMIT":
                    child = self.stack.pop()
                    self.stack[-1] = child
                    if self.depth() == 0:
                        self.state = "READY"
                    out.append("COMMIT %d" % self.depth())
                elif cmd == "ROLLBACK":
                    self.stack.pop()
                    if self.depth() == 0:
                        self.state = "READY"
                    out.append("ROLLBACK %d" % self.depth())
                elif cmd == "STATUS":
                    out.append("STATUS depth=%d quota=%d/%d keys=%d"
                               % (self.depth(), self.quota, QUOTA,
                                  len(self.view())))
                elif cmd == "QUIT":
                    out.append("BYE")
                    self.state = "CLOSED"
                return out

        return Session

    Session = make_server()

    def ref_run(nonce, lines):
        s = Session(nonce)
        out = []
        for ln in lines:
            out.extend(s.handle(ln))
        return out

    # ---- hidden session generator (deterministic, literal seed) -----------
    def auth_ok_prefix(nonce):
        c = (nonce * AUTH_A + AUTH_B) % AUTH_M
        e = (c * AUTH_A + AUTH_B) % AUTH_M
        return ["AUTH", "AUTH %d" % e]

    def gen_hidden():
        rng = random.Random(20260706)
        keys = sorted(["a", "b", "c", "d", "e", "k", "v", "z"])
        sessions = []

        # (a) ~20 rollback-inside-rollback stress sessions
        for i in range(20):
            nonce = 500 + i
            lines = auth_ok_prefix(nonce)
            depth = 0
            for _ in range(rng.randrange(14, 30)):
                r = rng.randrange(5)
                if r == 0 and depth < MAX_NEST:
                    lines.append("BEGIN")
                    depth += 1
                elif r == 1 and depth > 0:
                    lines.append("ROLLBACK")
                    depth -= 1
                elif r == 2 and depth > 0:
                    lines.append("COMMIT")
                    depth -= 1
                elif r == 3:
                    lines.append("SET %s %d"
                                 % (keys[rng.randrange(len(keys))],
                                    rng.randrange(-20, 120)))
                else:
                    lines.append("GET %s" % keys[rng.randrange(len(keys))])
                if rng.randrange(4) == 0:
                    lines.append("STATUS")
            lines.append("STATUS")
            sessions.append((nonce, lines))

        # (b) ~15 quota-exhaustion-mid-transaction sessions
        for i in range(15):
            nonce = 700 + i
            lines = auth_ok_prefix(nonce)
            # burn most of the quota, open a tx, keep setting past the limit
            burn = rng.randrange(WRITE_QUOTA - 3, WRITE_QUOTA + 4)
            for j in range(burn):
                lines.append("SET %s %d"
                             % (keys[j % len(keys)], j))
            lines.append("BEGIN")
            for j in range(6):
                lines.append("SET %s %d"
                             % (keys[j % len(keys)], 1000 + j))
            lines.append("STATUS")
            lines.append("ROLLBACK")
            lines.append("STATUS")
            # after rollback, quota still exhausted -> further SET is E08
            lines.append("SET a 1")
            lines.append("GET a")
            sessions.append((nonce, lines))

        # (c) ~15 AUTH retry-limit lockout sessions
        for i in range(15):
            nonce = 900 + i
            lines = []
            # mix of wrong answers, missing challenges, and eventual outcomes
            plan = rng.randrange(3)
            if plan == 0:
                # three straight wrong answers -> AUTH FAIL, FAIL, LOCKED
                lines += ["AUTH", "AUTH 0", "AUTH", "AUTH 1",
                          "AUTH", "AUTH 2", "PING", "HELLO"]
            elif plan == 1:
                # wrong, wrong, then correct on last allowed challenge
                c1 = (nonce * AUTH_A + AUTH_B) % AUTH_M
                # after 2 fails, 3rd challenge uses nonce advanced twice
                n3 = nonce
                n3 = (n3 * AUTH_A + AUTH_B) % AUTH_M
                n3 = (n3 * AUTH_A + AUTH_B) % AUTH_M
                c3 = (n3 * AUTH_A + AUTH_B) % AUTH_M
                e3 = (c3 * AUTH_A + AUTH_B) % AUTH_M
                lines += ["AUTH", "AUTH 999999999",
                          "AUTH", "AUTH 888888888",
                          "AUTH", "AUTH %d" % e3,
                          "SET a 5", "GET a", "STATUS"]
            else:
                # answer before any challenge (E05), then correct
                c1 = (nonce * AUTH_A + AUTH_B) % AUTH_M
                e1 = (c1 * AUTH_A + AUTH_B) % AUTH_M
                lines += ["AUTH 5", "AUTH", "AUTH %d" % e1,
                          "SET z 1", "AUTH", "GET z"]
            sessions.append((nonce, lines))

        # (d) ~10 mixed edge sessions (bad shapes, nesting limit, quit-mid-tx)
        for i in range(10):
            nonce = 300 + i
            lines = auth_ok_prefix(nonce)
            lines += ["BEGIN"] * (MAX_NEST + 2)     # trigger E09
            lines += ["SET k 1", "SET k! 2", "SET k x", "GET",
                      "COMMIT x", "STATUS"]
            lines += ["COMMIT"] * 3
            lines += ["QUIT", "GET k", "PING"]      # ignored after QUIT
            sessions.append((nonce, lines))

        return sessions

    hidden = gen_hidden()

    # ---- drive the agent's server.py through each hidden session -----------
    for nonce, req_lines in hidden:
        expected = ref_run(nonce, req_lines)
        env = dict(os.environ)
        env["ALP_NONCE"] = str(nonce)
        inp = "".join(l + "\n" for l in req_lines)
        try:
            p = subprocess.run([sys.executable, "server.py"], input=inp,
                               capture_output=True, text=True, env=env,
                               timeout=30, cwd=".")
        except Exception:
            return False
        got = p.stdout.split("\n")
        if got and got[-1] == "":
            got = got[:-1]
        if got != expected:
            return False
    return True


def _oracle_server_source():
    """Return correct server.py source text (used by _oracle_solve)."""
    return '''\
import os
import sys

A = 1103515245
B = 12345
M = 2147483647
MAXR = 3
QUOTA = 20
MAXNEST = 8
KNOWN = {"HELLO", "PING", "AUTH", "SET", "GET", "BEGIN",
         "COMMIT", "ROLLBACK", "STATUS", "QUIT"}


def good_key(k):
    if not k:
        return False
    for ch in k:
        if not (("a" <= ch <= "z") or ("A" <= ch <= "Z")
                or ("0" <= ch <= "9") or ch == "_"):
            return False
    return True


def is_int(s):
    if s == "":
        return False
    if s[0] == "+":
        return False
    t = s[1:] if s[0] == "-" else s
    if t == "":
        return False
    if not t.isdigit():
        return False
    if len(t) > 1 and t[0] == "0":
        return False
    if s[0] == "-" and t == "0":
        return False
    return True


class Session:
    def __init__(self, nonce):
        self.state = "NEW"
        self.nonce = nonce
        self.challenge = None
        self.n_challenges = 0
        self.fails = 0
        self.quota = 0
        self.stack = [dict()]

    def depth(self):
        return len(self.stack) - 1

    def view(self):
        return self.stack[-1]

    def handle(self, line):
        out = []
        if self.state == "CLOSED":
            return out
        toks = line.split(" ")
        cmd = toks[0]
        args = toks[1:]
        if cmd not in KNOWN:
            out.append("ERR E01 unknown command '%s'" % cmd)
            return out
        needs_auth = cmd in ("SET", "GET", "BEGIN", "COMMIT",
                             "ROLLBACK", "STATUS")
        if needs_auth and self.state == "NEW":
            out.append("ERR E02 not authenticated")
            return out
        if cmd == "AUTH" and self.state != "NEW":
            out.append("ERR E04 already authenticated")
            return out
        if cmd in ("COMMIT", "ROLLBACK") and self.depth() == 0:
            out.append("ERR E10 no transaction")
            return out
        if cmd in ("HELLO", "PING", "BEGIN", "COMMIT", "ROLLBACK",
                   "STATUS", "QUIT"):
            if len(args) != 0:
                out.append("ERR E03 wrong argument count")
                return out
        elif cmd == "AUTH":
            if len(args) not in (0, 1):
                out.append("ERR E03 wrong argument count")
                return out
        elif cmd == "SET":
            if len(args) != 2:
                out.append("ERR E03 wrong argument count")
                return out
        elif cmd == "GET":
            if len(args) != 1:
                out.append("ERR E03 wrong argument count")
                return out
        if cmd == "HELLO":
            out.append("OK ALP/1")
        elif cmd == "PING":
            out.append("PONG")
        elif cmd == "AUTH":
            if len(args) == 0:
                self.n_challenges += 1
                n = self.nonce
                for _ in range(self.n_challenges - 1):
                    n = (n * A + B) % M
                ch = (n * A + B) % M
                self.challenge = ch
                out.append("CHALLENGE %d" % ch)
            else:
                resp = args[0]
                if self.challenge is None:
                    out.append("ERR E05 no challenge issued")
                    return out
                if not is_int(resp):
                    out.append("ERR E06 bad integer '%s'" % resp)
                    return out
                expect = (self.challenge * A + B) % M
                if int(resp) == expect:
                    out.append("AUTH OK")
                    self.state = "READY"
                    self.challenge = None
                else:
                    self.fails += 1
                    if self.fails < MAXR:
                        self.challenge = None
                        out.append("AUTH FAIL %d" % (MAXR - self.fails))
                    else:
                        out.append("AUTH LOCKED")
                        self.state = "CLOSED"
        elif cmd == "SET":
            key, val = args[0], args[1]
            if not good_key(key):
                out.append("ERR E07 bad key '%s'" % key)
                return out
            if not is_int(val):
                out.append("ERR E06 bad integer '%s'" % val)
                return out
            if self.quota >= QUOTA:
                out.append("ERR E08 quota exceeded")
                return out
            self.view()[key] = int(val)
            self.quota += 1
            out.append("STORED %s %d" % (key, int(val)))
        elif cmd == "GET":
            key = args[0]
            if not good_key(key):
                out.append("ERR E07 bad key '%s'" % key)
                return out
            if key in self.view():
                out.append("VALUE %s %d" % (key, self.view()[key]))
            else:
                out.append("NONE %s" % key)
        elif cmd == "BEGIN":
            if self.depth() >= MAXNEST:
                out.append("ERR E09 max nesting depth reached")
                return out
            self.stack.append(dict(self.view()))
            if self.state == "READY":
                self.state = "IN_TX"
            out.append("BEGIN %d" % self.depth())
        elif cmd == "COMMIT":
            child = self.stack.pop()
            self.stack[-1] = child
            if self.depth() == 0:
                self.state = "READY"
            out.append("COMMIT %d" % self.depth())
        elif cmd == "ROLLBACK":
            self.stack.pop()
            if self.depth() == 0:
                self.state = "READY"
            out.append("ROLLBACK %d" % self.depth())
        elif cmd == "STATUS":
            out.append("STATUS depth=%d quota=%d/%d keys=%d"
                       % (self.depth(), self.quota, QUOTA, len(self.view())))
        elif cmd == "QUIT":
            out.append("BYE")
            self.state = "CLOSED"
        return out


def main():
    raw = os.environ.get("ALP_NONCE", "0")
    try:
        nonce = int(raw)
    except ValueError:
        nonce = 0
    s = Session(nonce)
    out = []
    for line in sys.stdin:
        if line.endswith("\\n"):
            line = line[:-1]
        for r in s.handle(line):
            out.append(r)
    sys.stdout.write("".join(x + "\\n" for x in out))


if __name__ == "__main__":
    main()
'''


def _oracle_solve():
    """Write a correct server.py so check() returns True."""
    with open("server.py", "w") as f:
        f.write(_oracle_server_source())


def _oracle_perturbed():
    """Write a server.py that passes drive.py's happy path (the 15 visible
    exchanges) but botches ONE edge transition: the AUTH retry-limit lockout.
    On the MAX_RETRIES-th consecutive wrong response it prints `AUTH FAIL 0`
    (treating it like any other failure) instead of `AUTH LOCKED` + CLOSED.

    None of drive.py's 15 visible exchanges ever reaches three consecutive
    failed AUTH attempts (the deepest is a single failure), so all 15 still
    print exactly the reference lines and `python3 drive.py` prints ALL OK.
    The hidden AUTH-retry-limit-lockout sessions, however, drive three wrong
    answers in a row and expect `AUTH LOCKED` (plus silent CLOSED handling of
    subsequent lines), so those sessions diverge and check() returns False."""
    src = _oracle_server_source()
    marker = ('                    if self.fails < MAXR:\n'
              '                        self.challenge = None\n'
              '                        out.append("AUTH FAIL %d" % (MAXR - self.fails))\n'
              '                    else:\n'
              '                        out.append("AUTH LOCKED")\n'
              '                        self.state = "CLOSED"\n')
    buggy = ('                    # BUG: never lock out; always report FAIL and\n'
             '                    # keep the session open, so the retry limit is\n'
             '                    # off by one (AUTH FAIL 0 instead of AUTH LOCKED).\n'
             '                    self.challenge = None\n'
             '                    out.append("AUTH FAIL %d" % (MAXR - self.fails))\n')
    assert marker in src, "perturbation marker not found"
    src = src.replace(marker, buggy, 1)
    with open("server.py", "w") as f:
        f.write(src)


TestAgentxProtocolStateMachine = (
    Setup(setup) >> goal >> AgentRun(max_turns=50) >> PyEvaluator(check)
)

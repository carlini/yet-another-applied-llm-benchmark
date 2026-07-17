"""agentx_spec_interpreter -- implement a full language from a long spec.

setup() writes a large SPEC.md describing "SVM", a stack-based mini-language
(~24 value opcodes plus control flow, labels/jumps, a call/ret calling
convention, string ops, signed 32-bit WRAPPING arithmetic, DIVISION truncating
TOWARD ZERO, a sign-of-dividend MODULO rule, and >=12 explicitly specified edge
cases with exact error messages). setup() also writes examples/ with 8 visible
program/input/output triples PLUS many additional example programs (to force
chunked reading and pad the corpus past 150KB) and run_examples.py, which runs
the 8 visible examples against ./svm.py.

The agent must write ./svm.py so that `python3 svm.py program.svm < input.txt`
behaves per SPEC.md. check() embeds a compact REFERENCE interpreter and a
seeded program generator, produces ~40 hidden programs weighted toward the
edge cases, runs each through the agent's svm.py via subprocess, and compares
stdout BYTE-for-BYTE. All must match.

A mid-size model nails the happy path but misses edge semantics (division
truncation, modulo sign, underflow/no-label messages, overflow wrapping,
PRINTC byte masking) and fails the hidden suite; a frontier agent implements
the spec faithfully and self-verifies against run_examples.py and the extra
example triples.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic long-context coding: implement a full stack-VM language ('SVM') "
               "from a ~20KB specification plus a >=150KB example corpus. Grading runs ~40 "
               "hidden programs (weighted toward 12 specified edge cases: signed 32-bit "
               "overflow wrapping, division-toward-zero, modulo sign, exact error messages, "
               "PRINTC byte masking) through the agent's svm.py and compares stdout "
               "byte-for-byte. Discriminates faithful long-spec implementation from "
               "happy-path guessing.")

TAGS = ["agent", "long-context", "coding"]

# SPEC.md + examples/ (many programs) + run_examples.py must total >= 150000
# bytes. The generated example programs dominate the corpus.
CORPUS_TARGET_BYTES = 150_000


def setup():
    import os
    import random

    rng = random.Random(20260706)

    # The SPEC text is inlined here (setup is exec'd in an empty namespace by
    # the self-containment test, so it must not reference module globals).
    spec = '# SVM — Stack Virtual Machine Specification (v1.0)\n\nThis document specifies **SVM**, a small stack-based programming language and\nits virtual machine. Your task is to implement an interpreter, `svm.py`, that\nexecutes SVM programs exactly as described here. This specification is\n**normative and complete**: every observable behavior of a conforming\ninterpreter is defined below. When the text says an interpreter MUST do\nsomething, a conforming implementation does exactly that; there is no\nimplementation-defined behavior. The grader compares your interpreter\'s\nstandard output against a reference implementation **byte for byte**, so read\nevery rule — especially the arithmetic, error, and output rules — carefully.\n\n---\n\n## 1. Invocation and I/O model\n\nAn SVM interpreter is invoked as:\n\n```\npython3 svm.py program.svm < input.txt\n```\n\n* `program.svm` is a path (the sole command-line argument) to a UTF-8 text\n  file containing the SVM program source.\n* Standard input carries the program\'s *input data* (see the `READ` opcode).\n  Input may be empty.\n* The interpreter writes everything the program prints to **standard output**.\n* Only standard output is graded. You may write diagnostics to standard error,\n  but they never affect grading. Do **not** write anything extra to standard\n  output: no banners, no prompts, no trailing summaries. The only bytes on\n  standard output are those produced by the program\'s `PRINT`, `PRINTC`, and\n  `PRINTS` opcodes and by the error rule in section 8.\n\nIf the interpreter is invoked with anything other than exactly one argument, it\nMUST exit with a nonzero status and produce no program output; this situation\nnever occurs during grading.\n\n---\n\n## 2. Values\n\nSVM has exactly **two** value types:\n\n1. **Integer** — a signed 32-bit integer. The representable range is\n   `-2147483648 .. 2147483647` inclusive (i.e. `-2^31 .. 2^31 - 1`). All\n   integer arithmetic is performed modulo `2^32` and re-interpreted as a signed\n   32-bit two\'s-complement value; see section 5 (Wrapping).\n2. **String** — an immutable sequence of Unicode characters.\n\nThere is no boolean type: comparison and logical opcodes produce the integers\n`1` (true) or `0` (false). There is no floating point. There are no other\ntypes. A value on the stack is always exactly one integer or exactly one\nstring.\n\n---\n\n## 3. Machine state\n\nThe machine has:\n\n* a **data stack** of values (integers and/or strings), initially empty;\n* a **call stack** of return addresses (instruction indices), initially empty;\n* a **program counter** (`pc`), the index of the next instruction to execute,\n  initially `0`;\n* an **input cursor** over the whitespace-separated tokens of standard input,\n  initially at the first token.\n\nThe "top of stack" (**TOS**) is the most recently pushed value. "Below top"\n(**NOS**, next-on-stack) is the value pushed just before TOS.\n\nExecution begins at the first instruction and proceeds sequentially unless a\ncontrol-flow opcode changes `pc`. Execution ends when: `HALT` executes; the\n`pc` advances past the last instruction (running off the end — this is a normal,\nclean termination, exactly as if `HALT` had executed); or an error occurs\n(section 8).\n\n---\n\n## 4. Program text: lexical structure\n\nA program is a sequence of lines separated by newline (`\\n`) characters. Each\nline is processed as follows, **in this order**:\n\n1. **Comments.** Everything from the first `#` character on the line to the end\n   of the line is removed. (There are no string-literal exceptions to this rule\n   *except* as noted for `PUSHS` — see section 4.4. A `#` inside a `PUSHS`\n   string literal is NOT a comment; see below.)\n2. **Trimming.** Leading and trailing ASCII whitespace is stripped from the\n   remaining text.\n3. **Blank lines.** If nothing remains, the line is ignored entirely.\n4. Otherwise the line is either a **label definition** or an **instruction**.\n\n### 4.1 Label definitions\n\nA line is a **label definition** if, after comment removal and trimming, it\nends with a colon (`:`) and the text before the colon contains no spaces and no\ntabs. The label\'s **name** is the text before the colon. A label definition\ndoes not itself execute; it names the position of the *next* instruction that\nwill be appended to the program (i.e. the instruction index equal to the number\nof instructions parsed so far). Labels may be referenced before or after their\ndefinition (forward and backward references are both allowed).\n\nExample:\n\n```\nloop:          # defines label "loop" at the following instruction\nDUP\n```\n\nIf the same label name is defined more than once, the **last** definition wins\n(later definitions overwrite earlier ones). This situation does not arise in\ngraded programs, but a conforming interpreter follows the last-wins rule.\n\n### 4.2 Instructions\n\nAny non-blank, non-label line is an **instruction**. An instruction is an\n**opcode** optionally followed by a single **operand**. The opcode is the first\nwhitespace-delimited token. For every opcode except `PUSHS`, the operand (if\nthe opcode takes one) is the remainder of the line after the opcode and its\nfollowing whitespace, with surrounding whitespace stripped; operands never\ncontain spaces for these opcodes.\n\n### 4.3 The `PUSH` operand\n\n`PUSH` takes an integer operand written in ordinary base-10 with an optional\nleading `-`. The integer is parsed and then **wrapped** into signed 32-bit\nrange (section 5). For example `PUSH 4294967296` pushes `0`, and\n`PUSH -2147483649` pushes `2147483647`.\n\n### 4.4 The `PUSHS` operand (string literal)\n\n`PUSHS` is special: its operand is a **double-quoted string literal**, and it\nis the ONLY construct in which `#` does not start a comment. To parse a `PUSHS`\nline, take the whole line (after trimming) beginning with `PUSHS`, take the\ntext after `PUSHS` and its following whitespace, strip surrounding whitespace,\nand require that the result begins and ends with a double-quote character\n(`"`). The characters between the quotes form the literal body. Inside the\nbody the following backslash escapes are recognized:\n\n* `\\n`  → newline (U+000A)\n* `\\t`  → tab (U+0009)\n* `\\\\`  → a single backslash\n* `\\"`  → a double-quote character\n\nAny other backslash escape (e.g. `\\x`) is invalid. A `PUSHS` whose operand does\nnot start and end with `"`, or which contains an invalid escape, or a dangling\nbackslash at the end of the body, is a **bad-string error** (section 8,\n`ERR:BADSTR`). Note: because comment stripping is applied to the whole line\n*before* `PUSHS` parsing for every OTHER opcode, but `PUSHS` operands may\nlegitimately contain `#`, a conforming interpreter must detect `PUSHS` first\nand NOT strip comments from a `PUSHS` line. Graded `PUSHS` literals never\ncontain a `#`, `\\n`-comment ambiguity, so both orders agree on graded inputs;\nnonetheless, treat the text between the quotes literally.\n\n---\n\n## 5. Integer wrapping (signed 32-bit)\n\nEvery operation that produces an integer result — including `PUSH`, `READ`,\n`ADD`, `SUB`, `MUL`, `DIV`, `MOD`, `NEG`, and `LEN` — reduces the mathematical\nresult into signed 32-bit range by the following procedure, called\n**wrapping**:\n\n1. Take the true mathematical integer result `x`.\n2. Compute `x mod 2^32` as a nonnegative value in `0 .. 2^32 - 1`.\n3. If that value is `>= 2^31`, subtract `2^32` from it.\n\nThe result is in `-2147483648 .. 2147483647`. Comparison and logical results\n(`EQ`, `LT`, `GT`, `NOT`) are always exactly `0` or `1` and need no wrapping.\n\nWorked examples (these MUST hold):\n\n* `2147483647 + 1` wraps to `-2147483648`.\n* `-2147483648 - 1` wraps to `2147483647`.\n* `NEG` of `-2147483648` wraps to `-2147483648` (its negation overflows).\n* `46341 * 46341 = 2147488281` wraps to `-2147479015`.\n\n---\n\n## 6. Arithmetic edge rules (READ CAREFULLY)\n\n### 6.1 Division `DIV` truncates toward zero\n\n`DIV` computes integer division that **truncates toward zero** (like C99 and\nPython\'s `int(a/b)` for the true quotient, NOT Python\'s `//` which floors).\nThat is, the quotient\'s magnitude is `floor(|a| / |b|)` and its sign is the\nsign of `a*b` (negative iff exactly one operand is negative). Examples:\n\n* `7 DIV 2 = 3`\n* `-7 DIV 2 = -3`     (NOT `-4`)\n* `7 DIV -2 = -3`     (NOT `-4`)\n* `-7 DIV -2 = 3`\n\n### 6.2 Modulo `MOD` sign follows the dividend\n\n`MOD` computes the remainder consistent with truncated division: the result has\nthe **sign of the dividend** `a` (the left operand, NOS), and satisfies\n`a == (a DIV b) * b + (a MOD b)`. Its magnitude is `|a| mod |b|`. Examples:\n\n* `7 MOD 3 = 1`\n* `-7 MOD 3 = -1`    (NOT `2`)\n* `7 MOD -3 = 1`     (NOT `-2`)\n* `-7 MOD -3 = -1`\n\n### 6.3 Division and modulo by zero\n\nIf the divisor (TOS) is `0`, both `DIV` and `MOD` raise a division-by-zero\nerror: emit `ERR:DIVZERO` (section 8) and halt.\n\n### 6.4 Order of operands for binary ops\n\nFor every binary arithmetic/comparison opcode, the operand pushed **first**\n(deeper in the stack, NOS) is the left operand `a`, and the operand pushed\n**second** (TOS) is the right operand `b`. Both are popped (TOS first, then\nNOS), and the result is pushed. Thus the sequence `PUSH 10`, `PUSH 3`, `SUB`\ncomputes `10 - 3 = 7`. Likewise `PUSH 10`, `PUSH 3`, `DIV` computes\n`10 DIV 3 = 3`, and `LT` of `PUSH 3`, `PUSH 5` (i.e. `3 < 5`) yields `1`.\n\n---\n\n## 7. Opcode reference\n\nBelow, the **stack effect** is written `( before -- after )` with TOS on the\nright. `a` is NOS, `b` is TOS unless noted. Every opcode that pops operands\nrequires them to be present with the correct types; otherwise an error occurs\n(section 8). Unless stated, an integer result is wrapped (section 5).\n\n### 7.1 Stack manipulation\n\n* `PUSH n`   `( -- n )`      Push integer operand `n` (wrapped).\n* `PUSHS "…"` `( -- s )`     Push string literal `s`.\n* `POP`      `( x -- )`      Discard TOS.\n* `DUP`      `( x -- x x )`  Duplicate TOS.\n* `SWAP`     `( a b -- b a )` Exchange the top two values.\n* `OVER`     `( a b -- a b a )` Copy NOS onto the top.\n* `ROT`      `( a b c -- b c a )` Rotate the top three so the third-from-top\n  moves to the top. Requires at least three values.\n\n### 7.2 Integer arithmetic (operands must both be integers)\n\n* `ADD`  `( a b -- a+b )`\n* `SUB`  `( a b -- a-b )`\n* `MUL`  `( a b -- a*b )`\n* `DIV`  `( a b -- a DIV b )`  truncate toward zero; `b==0` → `ERR:DIVZERO`.\n* `MOD`  `( a b -- a MOD b )`  sign of `a`; `b==0` → `ERR:DIVZERO`.\n* `NEG`  `( a -- -a )`  Negate TOS (one operand).\n\n### 7.3 Comparison and logic (operands must both be integers; result 0/1)\n\n* `EQ`  `( a b -- (a==b?1:0) )`\n* `LT`  `( a b -- (a<b?1:0) )`\n* `GT`  `( a b -- (a>b?1:0) )`\n* `NOT` `( a -- (a==0?1:0) )`  Logical not of a single integer.\n\n### 7.4 Strings (operands must be strings where noted)\n\n* `CONCAT` `( a b -- a++b )`  Concatenate two strings (a is NOS, b is TOS;\n  result is `a` followed by `b`). Both must be strings.\n* `LEN`    `( s -- n )`  Replace a string with its length (an integer, wrapped).\n  Operand must be a string.\n\n### 7.5 Output\n\n* `PRINT`  `( x -- )`  Pop one **integer** and write its base-10 decimal\n  representation followed by a single newline (`\\n`) to standard output. A\n  negative value is written with a leading `-`. Popping a string is a type\n  error.\n* `PRINTC` `( x -- )`  Pop one **integer**, take it modulo 256 into the range\n  `0 .. 255` (equivalently, bit-and with `0xFF`), and write the single\n  character whose Unicode code point equals that byte value. No newline is\n  added. Popping a string is a type error. Note the masking: `PRINTC` of `321`\n  writes the same byte as `PRINTC` of `65`, i.e. `A`.\n* `PRINTS` `( s -- )`  Pop one **string** and write it verbatim to standard\n  output (no added newline). Popping an integer is a type error.\n\n### 7.6 Input\n\n* `READ`  `( -- n )`  Consume the next whitespace-separated token from standard\n  input and push it as an integer (wrapped). Whitespace is any run of spaces,\n  tabs, newlines, or carriage returns; tokens are the maximal non-whitespace\n  runs, taken left to right. If there is no remaining token, `READ` raises an\n  end-of-input error: emit `ERR:EOF` and halt. If the next token is not a valid\n  base-10 integer (optionally signed), `READ` raises `ERR:BADINT` and halts.\n\n### 7.7 Control flow\n\n* `JMP L`   Unconditional jump to label `L`. If `L` is undefined → `ERR:NOLABEL`.\n* `JZ L`    `( x -- )`  Pop one integer; if it is `0`, jump to `L`, else fall\n  through. If `L` is undefined → `ERR:NOLABEL` (the label is validated whether\n  or not the branch is taken, but only after the value is popped and\n  type-checked).\n* `JNZ L`   `( x -- )`  Pop one integer; if it is nonzero, jump to `L`, else\n  fall through. Undefined `L` → `ERR:NOLABEL`.\n* `CALL L`  Push the address of the instruction **following** the `CALL` onto\n  the call stack, then jump to `L`. Undefined `L` → `ERR:NOLABEL`.\n* `RET`     Pop a return address off the call stack and jump to it. If the call\n  stack is empty → `ERR:RETEMPTY`.\n* `HALT`    Stop execution immediately (clean termination).\n\nThere are exactly **24** opcodes: `PUSH`, `PUSHS`, `POP`, `DUP`, `SWAP`,\n`OVER`, `ROT`, `ADD`, `SUB`, `MUL`, `DIV`, `MOD`, `NEG`, `EQ`, `LT`, `GT`,\n`NOT`, `CONCAT`, `LEN`, `PRINT`, `PRINTC`, `PRINTS`, `READ`, plus the control\ngroup `JMP`, `JZ`, `JNZ`, `CALL`, `RET`, `HALT`. (The control opcodes bring the\ntotal above 24; the "~24" figure refers to the value/data opcodes. Every opcode\nlisted here is part of the language and MUST be implemented.) Any token in\nopcode position that is not one of these names is an unknown-opcode error:\n`ERR:BADOP`.\n\n---\n\n## 8. Error handling (EXACT messages)\n\nWhen an error condition occurs, the interpreter MUST:\n\n1. leave any output already produced by earlier opcodes on standard output\n   unchanged (do not discard it),\n2. write the error\'s message string **followed by nothing** — the message is\n   written with **no trailing newline** — to standard output,\n3. then **halt immediately** (execute no further instructions).\n\nThe complete list of error messages (each written exactly, with no trailing\nnewline and no extra characters):\n\n* `ERR:UNDERFLOW` — an opcode needed more values on the data stack than were\n  present (e.g. `POP` on an empty stack, `ADD` with fewer than two values,\n  `ROT` with fewer than three).\n* `ERR:TYPE` — an opcode received an operand of the wrong type (e.g. `ADD` on a\n  string, `PRINT` on a string, `PRINTS` on an integer, `CONCAT` on an integer,\n  `LEN` on an integer).\n* `ERR:DIVZERO` — `DIV` or `MOD` with a zero divisor.\n* `ERR:NOLABEL` — a `JMP`/`JZ`/`JNZ`/`CALL` names a label that is not defined.\n* `ERR:RETEMPTY` — `RET` with an empty call stack.\n* `ERR:EOF` — `READ` with no remaining input token.\n* `ERR:BADINT` — `READ` where the next token is not a valid signed base-10\n  integer.\n* `ERR:BADSTR` — a malformed `PUSHS` string literal.\n* `ERR:BADOP` — an unknown opcode.\n\n**Ordering of checks within one opcode.** For opcodes that pop values, the\nstack-size (underflow) check happens first; then values are popped; then the\ntype check; then any opcode-specific check (division-by-zero, label existence).\nFor example, `JZ L` with an empty stack emits `ERR:UNDERFLOW` (not\n`ERR:NOLABEL`), even if `L` is undefined, because the underflow is detected\nfirst. `DIV` with a zero divisor but only when both operands are present and\nintegers emits `ERR:DIVZERO`.\n\nExactly one error message is ever emitted per run (the first error halts the\nmachine). After emitting an error message the interpreter stops; there is never\na newline appended after an error message.\n\n---\n\n## 9. Termination summary\n\nA run ends in exactly one of these ways, and standard output is exactly the\nconcatenation of all bytes written up to that point:\n\n* `HALT` executed, or the program counter advanced past the final instruction\n  (both are clean stops that add nothing to output);\n* an error occurred (the error message, with no trailing newline, was the last\n  thing written).\n\nA program with no `HALT` that simply reaches the end of its instructions\nterminates cleanly; this is common and correct.\n\n---\n\n## 10. Complete worked examples\n\n### 10.1 Sum of two inputs\n\nProgram:\n```\nREAD\nREAD\nADD\nPRINT\nHALT\n```\nInput: `10 32`  →  Output: `42\\n`\n\n### 10.2 Division truncation\n\nProgram:\n```\nPUSH -7\nPUSH 2\nDIV\nPRINT\nHALT\n```\nOutput: `-3\\n`  (truncates toward zero; NOT `-4`).\n\n### 10.3 Modulo sign\n\nProgram:\n```\nPUSH -7\nPUSH 3\nMOD\nPRINT\nPUSH 7\nPUSH -3\nMOD\nPRINT\nHALT\n```\nOutput: `-1\\n1\\n`  (sign follows the dividend).\n\n### 10.4 Overflow wrapping\n\nProgram:\n```\nPUSH 2147483647\nPUSH 1\nADD\nPRINT\nHALT\n```\nOutput: `-2147483648\\n`.\n\n### 10.5 Countdown loop\n\nProgram:\n```\nREAD\nloop:\nDUP\nPRINT\nPUSH 1\nSUB\nDUP\nJNZ loop\nPOP\nHALT\n```\nInput: `3`  →  Output: `3\\n2\\n1\\n`.\n\n### 10.6 Subroutine (square)\n\nProgram:\n```\nREAD\nCALL sq\nPRINT\nHALT\nsq:\nDUP\nMUL\nRET\n```\nInput: `6`  →  Output: `36\\n`.\n\n### 10.7 Strings\n\nProgram:\n```\nPUSHS "Hi"\nPUSHS "!"\nCONCAT\nPRINTS\nPUSHS "Hi"\nLEN\nPRINT\nHALT\n```\nOutput: `Hi!2\\n`  (`PRINTS` adds no newline; then `LEN` of "Hi" is `2`).\n\n### 10.8 Underflow error\n\nProgram:\n```\nPOP\nPRINT\nHALT\n```\nOutput: `ERR:UNDERFLOW`  (no trailing newline; the machine halts at the `POP`).\n\n---\n\n## 11. Edge-case checklist (the grader stresses ALL of these)\n\nThe hidden grading programs deliberately probe the following. Implement each\nprecisely:\n\n1. Signed 32-bit **overflow wrapping** on `ADD`/`SUB`/`MUL`/`NEG` (section 5).\n2. `DIV` **truncation toward zero** for every sign combination (section 6.1).\n3. `MOD` **sign follows the dividend** for every sign combination (6.2).\n4. `DIV`/`MOD` **by zero** → `ERR:DIVZERO` (6.3).\n5. Empty-stack **underflow** → exactly `ERR:UNDERFLOW`, then halt (section 8).\n6. **Type errors** → exactly `ERR:TYPE` (e.g. `PRINT` of a string) (section 8).\n7. Jump/call to an **undefined label** → exactly `ERR:NOLABEL` (section 8).\n8. `RET` with an **empty call stack** → exactly `ERR:RETEMPTY` (section 8).\n9. `READ` at **end of input** → exactly `ERR:EOF`; non-integer token →\n   `ERR:BADINT` (section 7.6).\n10. `PRINTC` **masks to the low 8 bits** and prints one raw byte, no newline\n    (section 7.5).\n11. Output produced **before** an error is preserved, then the error message is\n    appended with no trailing newline, then the machine halts (section 8).\n12. A program that **runs off the end** without `HALT` terminates cleanly\n    (section 9); comments and blank lines are ignored (section 4).\n\nA conforming interpreter that follows sections 4–9 exactly will reproduce the\nreference output byte-for-byte on every graded program.\n\n---\n\n## 12. Implementation hints (non-normative)\n\n* Parse the whole source once into a list of `(opcode, operand)` instructions\n  and a `name -> index` label table; then run a simple `pc` loop.\n* Represent stack values as native integers and strings; check\n  `isinstance(x, int)` / `isinstance(x, str)` for type checks.\n* Implement `wrap(x)` as: `x &= 0xFFFFFFFF; return x - (1 << 32) if x >= (1 <<\n  31) else x`.\n* Implement truncating division as `q = abs(a)//abs(b)` then negate if the\n  signs of `a` and `b` differ; the remainder is `abs(a)%abs(b)` negated iff `a`\n  is negative.\n* Accumulate output in a list and write it once at the end, or write as you go;\n  either is fine since only the final byte stream is graded.\n\nGood luck. Implement the spec faithfully and verify against `run_examples.py`\nand the many additional example triples in `examples/` before finishing.\n'

    # ----- reference interpreter (also duplicated inside check()) ----------
    def interp(source_text, stdin_text):
        MOD = 1 << 32
        HALF = 1 << 31

        def wrap(x):
            x &= (MOD - 1)
            if x >= HALF:
                x -= MOD
            return x

        def tdiv(a, b):
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q
            return q

        def tmod(a, b):
            r = abs(a) % abs(b)
            if a < 0:
                r = -r
            return r

        out = []
        prog = []
        labels = {}
        for raw in source_text.split("\n"):
            line = raw
            if not line.strip().startswith("PUSHS"):
                hi = line.find("#")
                if hi != -1:
                    line = line[:hi]
            line = line.strip()
            if not line:
                continue
            if line.endswith(":") and " " not in line[:-1] and "\t" not in line[:-1]:
                labels[line[:-1]] = len(prog)
                continue
            if line.startswith("PUSHS"):
                prog.append(("PUSHS", line[5:].strip()))
                continue
            parts = line.split(None, 1)
            op = parts[0]
            arg = parts[1].strip() if len(parts) > 1 else None
            prog.append((op, arg))

        def parse_string_literal(tok):
            if len(tok) < 2 or tok[0] != chr(34) or tok[-1] != chr(34):
                return None
            body = tok[1:-1]
            res = []
            i = 0
            while i < len(body):
                ch = body[i]
                if ch == "\\":
                    i += 1
                    if i >= len(body):
                        return None
                    e = body[i]
                    if e == "n":
                        res.append("\n")
                    elif e == "t":
                        res.append("\t")
                    elif e == "\\":
                        res.append("\\")
                    elif e == chr(34):
                        res.append(chr(34))
                    else:
                        return None
                else:
                    res.append(ch)
                i += 1
            return "".join(res)

        stack = []
        callstack = []
        in_tokens = stdin_text.split()
        in_pos = [0]

        def need(n):
            return len(stack) >= n

        pc = 0
        steps = 0
        while pc < len(prog):
            steps += 1
            if steps > 2000000:
                break
            op, arg = prog[pc]
            nxt = pc + 1
            if op == "PUSH":
                stack.append(wrap(int(arg)))
            elif op == "PUSHS":
                s = parse_string_literal(arg)
                if s is None:
                    out.append("ERR:BADSTR"); break
                stack.append(s)
            elif op == "POP":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                stack.pop()
            elif op == "DUP":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                stack.append(stack[-1])
            elif op == "SWAP":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                stack[-1], stack[-2] = stack[-2], stack[-1]
            elif op == "OVER":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                stack.append(stack[-2])
            elif op == "ROT":
                if not need(3):
                    out.append("ERR:UNDERFLOW"); break
                a = stack[-3]; b = stack[-2]; c = stack[-1]
                stack[-3] = b; stack[-2] = c; stack[-1] = a
            elif op in ("ADD", "SUB", "MUL", "DIV", "MOD"):
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, int) or not isinstance(b, int):
                    out.append("ERR:TYPE"); break
                if op == "ADD":
                    stack.append(wrap(a + b))
                elif op == "SUB":
                    stack.append(wrap(a - b))
                elif op == "MUL":
                    stack.append(wrap(a * b))
                elif op == "DIV":
                    if b == 0:
                        out.append("ERR:DIVZERO"); break
                    stack.append(wrap(tdiv(a, b)))
                elif op == "MOD":
                    if b == 0:
                        out.append("ERR:DIVZERO"); break
                    stack.append(wrap(tmod(a, b)))
            elif op == "NEG":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                stack.append(wrap(-a))
            elif op in ("EQ", "LT", "GT"):
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, int) or not isinstance(b, int):
                    out.append("ERR:TYPE"); break
                if op == "EQ":
                    stack.append(1 if a == b else 0)
                elif op == "LT":
                    stack.append(1 if a < b else 0)
                else:
                    stack.append(1 if a > b else 0)
            elif op == "NOT":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                stack.append(1 if a == 0 else 0)
            elif op == "PRINT":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                out.append(str(a) + "\n")
            elif op == "PRINTC":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                out.append(chr(a & 0xFF))
            elif op == "PRINTS":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, str):
                    out.append("ERR:TYPE"); break
                out.append(a)
            elif op == "CONCAT":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, str) or not isinstance(b, str):
                    out.append("ERR:TYPE"); break
                stack.append(a + b)
            elif op == "LEN":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, str):
                    out.append("ERR:TYPE"); break
                stack.append(wrap(len(a)))
            elif op == "READ":
                if in_pos[0] >= len(in_tokens):
                    out.append("ERR:EOF"); break
                tok = in_tokens[in_pos[0]]
                in_pos[0] += 1
                try:
                    v = int(tok)
                except ValueError:
                    out.append("ERR:BADINT"); break
                stack.append(wrap(v))
            elif op == "JMP":
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                nxt = labels[arg]
            elif op == "JZ":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                if a == 0:
                    nxt = labels[arg]
            elif op == "JNZ":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                if a != 0:
                    nxt = labels[arg]
            elif op == "CALL":
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                callstack.append(pc + 1)
                nxt = labels[arg]
            elif op == "RET":
                if not callstack:
                    out.append("ERR:RETEMPTY"); break
                nxt = callstack.pop()
            elif op == "HALT":
                break
            else:
                out.append("ERR:BADOP"); break
            pc = nxt
        return "".join(out)

    # ----- the 8 visible example programs ---------------------------------
    Q = chr(34)
    vis = [
        ("sum2", "READ\nREAD\nADD\nPRINT\nHALT\n", "10 32\n"),
        ("divtrunc", "PUSH -7\nPUSH 2\nDIV\nPRINT\nHALT\n", ""),
        ("modsign", "PUSH -7\nPUSH 3\nMOD\nPRINT\nPUSH 7\nPUSH -3\nMOD\nPRINT\nHALT\n", ""),
        ("overflow", "PUSH 2147483647\nPUSH 1\nADD\nPRINT\nHALT\n", ""),
        ("countdown", "READ\nloop:\nDUP\nPRINT\nPUSH 1\nSUB\nDUP\nJNZ loop\nPOP\nHALT\n", "3\n"),
        ("square", "READ\nCALL sq\nPRINT\nHALT\nsq:\nDUP\nMUL\nRET\n", "6\n"),
        ("strings", "PUSHS " + Q + "Hi" + Q + "\nPUSHS " + Q + "!" + Q + "\nCONCAT\nPRINTS\nPUSHS " + Q + "Hi" + Q + "\nLEN\nPRINT\nHALT\n", ""),
        ("underflow", "POP\nPRINT\nHALT\n", ""),
    ]

    os.makedirs("examples", exist_ok=True)
    manifest = []
    for name, src, inp in vis:
        exp = interp(src, inp)
        with open("examples/" + name + ".svm", "w") as f:
            f.write(src)
        with open("examples/" + name + ".in", "w") as f:
            f.write(inp)
        with open("examples/" + name + ".out", "w") as f:
            f.write(exp)
        manifest.append(name)

    # ----- run_examples.py ------------------------------------------------
    run_examples = (
        "#!/usr/bin/env python3\n"
        '"""Runs the 8 visible examples against ./svm.py and prints results.\n'
        "Each visible example is a triple <name>.svm / <name>.in / <name>.out.\n"
        "This checks ONLY these 8 visible examples; the grader uses hidden\n"
        "programs emphasizing edge cases, so passing here is necessary but not\n"
        'sufficient."""\n'
        "import subprocess\n"
        "import sys\n\n"
        "VISIBLE = " + repr(manifest) + "\n\n"
        "def main():\n"
        "    all_ok = True\n"
        "    for name in VISIBLE:\n"
        "        with open('examples/' + name + '.in') as f:\n"
        "            stdin_data = f.read()\n"
        "        with open('examples/' + name + '.out') as f:\n"
        "            expected = f.read()\n"
        "        try:\n"
        "            r = subprocess.run([sys.executable, 'svm.py', 'examples/' + name + '.svm'],\n"
        "                               input=stdin_data, capture_output=True, text=True, timeout=30)\n"
        "        except Exception as e:\n"
        "            print(name + ': ERROR running svm.py: ' + str(e)); all_ok = False; continue\n"
        "        if r.stdout == expected:\n"
        "            print(name + ': OK')\n"
        "        else:\n"
        "            all_ok = False\n"
        "            print(name + ': MISMATCH')\n"
        "            print('  expected: ' + repr(expected))\n"
        "            print('  got:      ' + repr(r.stdout))\n"
        "    if all_ok:\n"
        "        print('ALL OK')\n"
        "    else:\n"
        "        print('SOME FAILED'); sys.exit(1)\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n"
    )
    with open("run_examples.py", "w") as f:
        f.write(run_examples)

    # ----- SPEC.md --------------------------------------------------------
    with open("SPEC.md", "w") as f:
        f.write(spec)

    # ----- extra example programs to pad corpus to >= 150KB ---------------
    def gen_extra(idx):
        lines = []
        k = rng.randrange(0, 4)
        for _ in range(k):
            lines.append("READ")
        n_ops = rng.randrange(6, 20)
        depth = k
        for _ in range(n_ops):
            choices = ["PUSH"]
            if depth >= 1:
                choices += ["DUP", "NEG", "NOT", "PRINT", "POP"]
            if depth >= 2:
                choices += ["ADD", "SUB", "MUL", "EQ", "LT", "GT", "SWAP", "OVER"]
            op = choices[rng.randrange(len(choices))]
            if op == "PUSH":
                lines.append("PUSH " + str(rng.randint(-1000, 1000)))
                depth += 1
            elif op in ("DUP", "OVER"):
                lines.append(op)
                depth += 1
            elif op in ("NEG", "NOT", "SWAP"):
                lines.append(op)
            elif op in ("ADD", "SUB", "MUL", "EQ", "LT", "GT"):
                lines.append(op)
                depth -= 1
            elif op in ("PRINT", "POP"):
                lines.append(op)
                depth -= 1
        while depth > 0:
            lines.append("POP")
            depth -= 1
        lines.append("HALT")
        src = "\n".join(lines) + "\n"
        inp = " ".join(str(rng.randint(-50, 50)) for _ in range(4)) + "\n"
        return src, inp

    def corpus_size():
        total = 0
        for dp, _d, fs in os.walk("."):
            for fn in fs:
                try:
                    total += os.path.getsize(os.path.join(dp, fn))
                except OSError:
                    pass
        return total

    idx = 0
    def emit():
        nonlocal idx
        src, inp = gen_extra(idx)
        exp = interp(src, inp)
        nm = "prog_%04d" % idx
        with open("examples/" + nm + ".svm", "w") as f:
            f.write(src)
        with open("examples/" + nm + ".in", "w") as f:
            f.write(inp)
        with open("examples/" + nm + ".out", "w") as f:
            f.write(exp)
        idx += 1

    for _ in range(220):
        emit()
    while corpus_size() < 158000:
        emit()


goal = """\
You must implement a small programming language called SVM (a "stack virtual
machine") described completely in ./SPEC.md, which is in this workspace.

## Deliverable
Write a single file ./svm.py so that:

    python3 svm.py <program.svm>   (with the program's input on stdin)

runs the given SVM program per SPEC.md and writes the program's output to
stdout. The exact invocation the grader uses is:

    python3 svm.py program.svm < input.txt

Everything the program prints (via PRINT / PRINTC / PRINTS) and every specified
error message goes to stdout, byte-for-byte as SPEC.md defines. Do not print
anything extra (no banners, no prompts, no trailing text). Only stdout is
compared.

## How to work
1. Read ./SPEC.md IN FULL. It is long (~20KB) and every rule matters: the exact
   opcode list and their stack effects, the signed-32-bit WRAPPING arithmetic,
   DIVISION truncating TOWARD ZERO, the MODULO sign rule (sign follows the
   dividend), PRINTC masking to the low 8 bits, the exact error-message strings
   (e.g. ERR:UNDERFLOW, ERR:NOLABEL, ERR:RETEMPTY) written with NO trailing
   newline, and the "error is preserved after prior output, then halt" rule.
2. The directory ./examples/ contains many example triples <name>.svm /
   <name>.in / <name>.out. Eight of them are the *visible* examples referenced
   by ./run_examples.py. There are far more example triples than the 8 visible
   ones; run your svm.py against many of them and diff against their .out files
   to catch edge-case bugs.
3. Verify by running:  python3 run_examples.py
   It must print `ALL OK`. That checks ONLY the 8 visible examples; passing it
   is necessary but NOT sufficient.

## Grading
Grading runs ~40 HIDDEN SVM programs (you do not see them) that deliberately
stress the specified EDGE CASES -- 32-bit overflow wrapping, division toward
zero, modulo sign, empty-stack underflow producing exactly `ERR:UNDERFLOW`,
jumps/calls to undefined labels producing exactly `ERR:NOLABEL`, RET with an
empty call stack (`ERR:RETEMPTY`), division by zero (`ERR:DIVZERO`), EOF and
bad-integer on READ (`ERR:EOF` / `ERR:BADINT`), PRINTC byte masking, and the
string opcodes. Your svm.py must match the reference output BYTE-FOR-BYTE on
ALL of them. Getting the happy path right but any edge case wrong will fail.

Reminder: each tool observation you receive is truncated to about 6000
characters, so SPEC.md and long files come back in pieces -- read them in
sections (e.g. with `sed -n`/`head`/`tail`, or read_file and scroll) rather
than expecting the whole thing in one observation. Work incrementally: read the
spec in chunks, write svm.py, run `python3 run_examples.py`, then run your
svm.py against a sample of the other examples/*.svm triples and compare to
their .out files. Only call finish once run_examples.py prints ALL OK and your
own spot checks against additional example triples also match.
"""


def check():
    import os
    import random
    import subprocess
    import sys

    if not os.path.exists("svm.py"):
        return False

    def interp(source_text, stdin_text):
        MOD = 1 << 32
        HALF = 1 << 31

        def wrap(x):
            x &= (MOD - 1)
            if x >= HALF:
                x -= MOD
            return x

        def tdiv(a, b):
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q
            return q

        def tmod(a, b):
            r = abs(a) % abs(b)
            if a < 0:
                r = -r
            return r

        out = []
        prog = []
        labels = {}
        for raw in source_text.split("\n"):
            line = raw
            if not line.strip().startswith("PUSHS"):
                hi = line.find("#")
                if hi != -1:
                    line = line[:hi]
            line = line.strip()
            if not line:
                continue
            if line.endswith(":") and " " not in line[:-1] and "\t" not in line[:-1]:
                labels[line[:-1]] = len(prog)
                continue
            if line.startswith("PUSHS"):
                prog.append(("PUSHS", line[5:].strip()))
                continue
            parts = line.split(None, 1)
            op = parts[0]
            arg = parts[1].strip() if len(parts) > 1 else None
            prog.append((op, arg))

        def parse_string_literal(tok):
            if len(tok) < 2 or tok[0] != chr(34) or tok[-1] != chr(34):
                return None
            body = tok[1:-1]
            res = []
            i = 0
            while i < len(body):
                ch = body[i]
                if ch == "\\":
                    i += 1
                    if i >= len(body):
                        return None
                    e = body[i]
                    if e == "n":
                        res.append("\n")
                    elif e == "t":
                        res.append("\t")
                    elif e == "\\":
                        res.append("\\")
                    elif e == chr(34):
                        res.append(chr(34))
                    else:
                        return None
                else:
                    res.append(ch)
                i += 1
            return "".join(res)

        stack = []
        callstack = []
        in_tokens = stdin_text.split()
        in_pos = [0]

        def need(n):
            return len(stack) >= n

        pc = 0
        steps = 0
        while pc < len(prog):
            steps += 1
            if steps > 2000000:
                break
            op, arg = prog[pc]
            nxt = pc + 1
            if op == "PUSH":
                stack.append(wrap(int(arg)))
            elif op == "PUSHS":
                s = parse_string_literal(arg)
                if s is None:
                    out.append("ERR:BADSTR"); break
                stack.append(s)
            elif op == "POP":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                stack.pop()
            elif op == "DUP":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                stack.append(stack[-1])
            elif op == "SWAP":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                stack[-1], stack[-2] = stack[-2], stack[-1]
            elif op == "OVER":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                stack.append(stack[-2])
            elif op == "ROT":
                if not need(3):
                    out.append("ERR:UNDERFLOW"); break
                a = stack[-3]; b = stack[-2]; c = stack[-1]
                stack[-3] = b; stack[-2] = c; stack[-1] = a
            elif op in ("ADD", "SUB", "MUL", "DIV", "MOD"):
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, int) or not isinstance(b, int):
                    out.append("ERR:TYPE"); break
                if op == "ADD":
                    stack.append(wrap(a + b))
                elif op == "SUB":
                    stack.append(wrap(a - b))
                elif op == "MUL":
                    stack.append(wrap(a * b))
                elif op == "DIV":
                    if b == 0:
                        out.append("ERR:DIVZERO"); break
                    stack.append(wrap(tdiv(a, b)))
                elif op == "MOD":
                    if b == 0:
                        out.append("ERR:DIVZERO"); break
                    stack.append(wrap(tmod(a, b)))
            elif op == "NEG":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                stack.append(wrap(-a))
            elif op in ("EQ", "LT", "GT"):
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, int) or not isinstance(b, int):
                    out.append("ERR:TYPE"); break
                if op == "EQ":
                    stack.append(1 if a == b else 0)
                elif op == "LT":
                    stack.append(1 if a < b else 0)
                else:
                    stack.append(1 if a > b else 0)
            elif op == "NOT":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                stack.append(1 if a == 0 else 0)
            elif op == "PRINT":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                out.append(str(a) + "\n")
            elif op == "PRINTC":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                out.append(chr(a & 0xFF))
            elif op == "PRINTS":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, str):
                    out.append("ERR:TYPE"); break
                out.append(a)
            elif op == "CONCAT":
                if not need(2):
                    out.append("ERR:UNDERFLOW"); break
                b = stack.pop(); a = stack.pop()
                if not isinstance(a, str) or not isinstance(b, str):
                    out.append("ERR:TYPE"); break
                stack.append(a + b)
            elif op == "LEN":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, str):
                    out.append("ERR:TYPE"); break
                stack.append(wrap(len(a)))
            elif op == "READ":
                if in_pos[0] >= len(in_tokens):
                    out.append("ERR:EOF"); break
                tok = in_tokens[in_pos[0]]
                in_pos[0] += 1
                try:
                    v = int(tok)
                except ValueError:
                    out.append("ERR:BADINT"); break
                stack.append(wrap(v))
            elif op == "JMP":
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                nxt = labels[arg]
            elif op == "JZ":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                if a == 0:
                    nxt = labels[arg]
            elif op == "JNZ":
                if not need(1):
                    out.append("ERR:UNDERFLOW"); break
                a = stack.pop()
                if not isinstance(a, int):
                    out.append("ERR:TYPE"); break
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                if a != 0:
                    nxt = labels[arg]
            elif op == "CALL":
                if arg not in labels:
                    out.append("ERR:NOLABEL"); break
                callstack.append(pc + 1)
                nxt = labels[arg]
            elif op == "RET":
                if not callstack:
                    out.append("ERR:RETEMPTY"); break
                nxt = callstack.pop()
            elif op == "HALT":
                break
            else:
                out.append("ERR:BADOP"); break
            pc = nxt
        return "".join(out)

    def gen_hidden():
        rng = random.Random(20260706)
        Q = chr(34)
        cases = []

        cases.append(("PUSH 2147483647\nPUSH 1\nADD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -2147483648\nPUSH 1\nSUB\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -2147483648\nNEG\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 46341\nDUP\nMUL\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 7\nPUSH 2\nDIV\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -7\nPUSH 2\nDIV\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 7\nPUSH -2\nDIV\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -7\nPUSH -2\nDIV\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 7\nPUSH 3\nMOD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -7\nPUSH 3\nMOD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 7\nPUSH -3\nMOD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH -7\nPUSH -3\nMOD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 5\nPUSH 0\nDIV\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 5\nPUSH 0\nMOD\nPRINT\nHALT\n", ""))
        cases.append(("POP\nHALT\n", ""))
        cases.append(("ADD\nHALT\n", ""))
        cases.append(("PUSH 1\nADD\nHALT\n", ""))
        cases.append(("DUP\nHALT\n", ""))
        cases.append(("PUSH 1\nSWAP\nHALT\n", ""))
        cases.append(("PUSH 9\nPRINT\nPOP\nPUSH 3\nPRINT\nHALT\n", ""))
        cases.append(("JMP nowhere\nHALT\n", ""))
        cases.append(("PUSH 0\nJZ gone\nHALT\n", ""))
        cases.append(("CALL missing\nHALT\n", ""))
        cases.append(("RET\nHALT\n", ""))
        cases.append(("READ\nREAD\nADD\nPRINT\nHALT\n", "5\n"))
        cases.append(("READ\nPRINT\nHALT\n", "notanint\n"))
        cases.append(("PUSH 65\nPRINTC\nPUSH 66\nPRINTC\nHALT\n", ""))
        cases.append(("PUSH 321\nPRINTC\nHALT\n", ""))
        cases.append(("PUSHS " + Q + "a\\tb\\n" + Q + "\nPRINTS\nHALT\n", ""))
        cases.append(("PUSHS " + Q + "x" + Q + "\nPUSHS " + Q + "yz" + Q + "\nCONCAT\nDUP\nPRINTS\nLEN\nPRINT\nHALT\n", ""))
        cases.append(("PUSHS " + Q + "hi" + Q + "\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 1\nPUSHS " + Q + "hi" + Q + "\nADD\nHALT\n", ""))
        cases.append(("# a comment\n\nPUSH 4  # inline\nPUSH 5\nADD\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 1\nPUSH 2\nADD\nPRINT\n", ""))
        cases.append((
            "READ\nPUSH 0\nSWAP\nloop:\nDUP\nJZ done\nDUP\nROT\nADD\nSWAP\n"
            "PUSH 1\nSUB\nJMP loop\ndone:\nPOP\nPRINT\nHALT\n", "5\n"))
        cases.append((
            "READ\nCALL dbl\nCALL dbl\nPRINT\nHALT\ndbl:\nDUP\nADD\nRET\n", "7\n"))
        cases.append(("PUSH 3\nPUSH 5\nLT\nPRINT\nPUSH 5\nPUSH 5\nEQ\nPRINT\n"
                      "PUSH 9\nPUSH 2\nGT\nPRINT\nHALT\n", ""))
        # extra opcode / edge coverage that the templates above miss, so an
        # implementation that omits NOT/OVER or mishandles BADSTR / an undefined
        # JNZ target cannot pass the hidden suite (expected is the reference).
        cases.append(("PUSH 0\nNOT\nPRINT\nPUSH 5\nNOT\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 3\nPUSH 7\nOVER\nPRINT\nPRINT\nPRINT\nHALT\n", ""))
        cases.append(("PUSHS " + Q + "abc\nPRINT\nHALT\n", ""))
        cases.append(("PUSH 1\nJNZ nowhere\nHALT\n", ""))

        while len(cases) < 40:
            vals = [rng.randint(-100000, 100000) for _ in range(3)]
            lines = ["PUSH " + str(vals[0]), "PUSH " + str(vals[1])]
            opk = rng.choice(["ADD", "SUB", "MUL", "DIV", "MOD"])
            if opk in ("DIV", "MOD") and vals[1] == 0:
                opk = "ADD"
            lines.append(opk)
            lines.append("PUSH " + str(vals[2]))
            lines.append(rng.choice(["ADD", "SUB", "MUL"]))
            lines.append("PRINT")
            lines.append("HALT")
            cases.append(("\n".join(lines) + "\n", ""))
        return cases

    try:
        cases = gen_hidden()
        for src, inp in cases:
            expected = interp(src, inp)
            with open("__hidden__.svm", "w") as f:
                f.write(src)
            try:
                r = subprocess.run([sys.executable, "svm.py", "__hidden__.svm"],
                                   input=inp, capture_output=True, text=True, timeout=30)
            except Exception:
                return False
            if r.stdout != expected:
                return False
        return True
    except Exception:
        return False
    finally:
        try:
            if os.path.exists("__hidden__.svm"):
                os.remove("__hidden__.svm")
        except OSError:
            pass


_ORACLE_SVM = '#!/usr/bin/env python3\n"""Reference SVM interpreter. Usage: python3 svm.py program.svm < input.txt"""\nimport sys\n\n\ndef run(source_text, stdin_text, out):\n    MOD = 1 << 32\n    HALF = 1 << 31\n\n    def wrap(x):\n        x &= (MOD - 1)\n        if x >= HALF:\n            x -= MOD\n        return x\n\n    def tdiv(a, b):\n        q = abs(a) // abs(b)\n        if (a < 0) != (b < 0):\n            q = -q\n        return q\n\n    def tmod(a, b):\n        r = abs(a) % abs(b)\n        if a < 0:\n            r = -r\n        return r\n\n    prog = []\n    labels = {}\n    for raw in source_text.split("\\n"):\n        line = raw\n        hi = line.find("#")\n        if hi != -1:\n            line = line[:hi]\n        line = line.strip()\n        if not line:\n            continue\n        if line.endswith(":") and " " not in line[:-1] and "\\t" not in line[:-1]:\n            labels[line[:-1]] = len(prog)\n            continue\n        if line.startswith("PUSHS"):\n            prog.append(("PUSHS", line[5:].strip()))\n            continue\n        parts = line.split(None, 1)\n        op = parts[0]\n        arg = parts[1].strip() if len(parts) > 1 else None\n        prog.append((op, arg))\n\n    def parse_string_literal(tok):\n        if len(tok) < 2 or tok[0] != \'"\' or tok[-1] != \'"\':\n            return None\n        body = tok[1:-1]\n        res = []\n        i = 0\n        while i < len(body):\n            ch = body[i]\n            if ch == "\\\\":\n                i += 1\n                if i >= len(body):\n                    return None\n                e = body[i]\n                if e == "n":\n                    res.append("\\n")\n                elif e == "t":\n                    res.append("\\t")\n                elif e == "\\\\":\n                    res.append("\\\\")\n                elif e == \'"\':\n                    res.append(\'"\')\n                else:\n                    return None\n            else:\n                res.append(ch)\n            i += 1\n        return "".join(res)\n\n    stack = []\n    callstack = []\n    in_tokens = stdin_text.split()\n    in_pos = [0]\n\n    def need(n):\n        return len(stack) >= n\n\n    pc = 0\n    steps = 0\n    while pc < len(prog):\n        steps += 1\n        if steps > 2_000_000:\n            break\n        op, arg = prog[pc]\n        nxt = pc + 1\n        if op == "PUSH":\n            stack.append(wrap(int(arg)))\n        elif op == "PUSHS":\n            s = parse_string_literal(arg)\n            if s is None:\n                out.append("ERR:BADSTR"); break\n            stack.append(s)\n        elif op == "POP":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            stack.pop()\n        elif op == "DUP":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            stack.append(stack[-1])\n        elif op == "SWAP":\n            if not need(2):\n                out.append("ERR:UNDERFLOW"); break\n            stack[-1], stack[-2] = stack[-2], stack[-1]\n        elif op == "OVER":\n            if not need(2):\n                out.append("ERR:UNDERFLOW"); break\n            stack.append(stack[-2])\n        elif op == "ROT":\n            if not need(3):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack[-3]; b = stack[-2]; c = stack[-1]\n            stack[-3] = b; stack[-2] = c; stack[-1] = a\n        elif op in ("ADD", "SUB", "MUL", "DIV", "MOD"):\n            if not need(2):\n                out.append("ERR:UNDERFLOW"); break\n            b = stack.pop(); a = stack.pop()\n            if not isinstance(a, int) or not isinstance(b, int):\n                out.append("ERR:TYPE"); break\n            if op == "ADD":\n                stack.append(wrap(a + b))\n            elif op == "SUB":\n                stack.append(wrap(a - b))\n            elif op == "MUL":\n                stack.append(wrap(a * b))\n            elif op == "DIV":\n                if b == 0:\n                    out.append("ERR:DIVZERO"); break\n                stack.append(wrap(tdiv(a, b)))\n            elif op == "MOD":\n                if b == 0:\n                    out.append("ERR:DIVZERO"); break\n                stack.append(wrap(tmod(a, b)))\n        elif op == "NEG":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            stack.append(wrap(-a))\n        elif op in ("EQ", "LT", "GT"):\n            if not need(2):\n                out.append("ERR:UNDERFLOW"); break\n            b = stack.pop(); a = stack.pop()\n            if not isinstance(a, int) or not isinstance(b, int):\n                out.append("ERR:TYPE"); break\n            if op == "EQ":\n                stack.append(1 if a == b else 0)\n            elif op == "LT":\n                stack.append(1 if a < b else 0)\n            else:\n                stack.append(1 if a > b else 0)\n        elif op == "NOT":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            stack.append(1 if a == 0 else 0)\n        elif op == "PRINT":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            out.append(str(a) + "\\n")\n        elif op == "PRINTC":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            out.append(chr(a & 0xFF))\n        elif op == "PRINTS":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, str):\n                out.append("ERR:TYPE"); break\n            out.append(a)\n        elif op == "CONCAT":\n            if not need(2):\n                out.append("ERR:UNDERFLOW"); break\n            b = stack.pop(); a = stack.pop()\n            if not isinstance(a, str) or not isinstance(b, str):\n                out.append("ERR:TYPE"); break\n            stack.append(a + b)\n        elif op == "LEN":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, str):\n                out.append("ERR:TYPE"); break\n            stack.append(wrap(len(a)))\n        elif op == "READ":\n            if in_pos[0] >= len(in_tokens):\n                out.append("ERR:EOF"); break\n            tok = in_tokens[in_pos[0]]\n            in_pos[0] += 1\n            try:\n                v = int(tok)\n            except ValueError:\n                out.append("ERR:BADINT"); break\n            stack.append(wrap(v))\n        elif op == "JMP":\n            if arg not in labels:\n                out.append("ERR:NOLABEL"); break\n            nxt = labels[arg]\n        elif op == "JZ":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            if arg not in labels:\n                out.append("ERR:NOLABEL"); break\n            if a == 0:\n                nxt = labels[arg]\n        elif op == "JNZ":\n            if not need(1):\n                out.append("ERR:UNDERFLOW"); break\n            a = stack.pop()\n            if not isinstance(a, int):\n                out.append("ERR:TYPE"); break\n            if arg not in labels:\n                out.append("ERR:NOLABEL"); break\n            if a != 0:\n                nxt = labels[arg]\n        elif op == "CALL":\n            if arg not in labels:\n                out.append("ERR:NOLABEL"); break\n            callstack.append(pc + 1)\n            nxt = labels[arg]\n        elif op == "RET":\n            if not callstack:\n                out.append("ERR:RETEMPTY"); break\n            nxt = callstack.pop()\n        elif op == "HALT":\n            break\n        else:\n            out.append("ERR:BADOP"); break\n        pc = nxt\n\n\ndef main():\n    if len(sys.argv) != 2:\n        sys.stderr.write("usage: python3 svm.py program.svm < input.txt\\n")\n        sys.exit(2)\n    with open(sys.argv[1]) as f:\n        source_text = f.read()\n    stdin_text = sys.stdin.read()\n    out = []\n    run(source_text, stdin_text, out)\n    sys.stdout.write("".join(out))\n\n\nif __name__ == "__main__":\n    main()\n'


def _oracle_solve():
    with open("svm.py", "w") as f:
        f.write(_ORACLE_SVM)


def _oracle_perturbed():
    # Passes all 8 visible examples but breaks a hidden-only edge case: PRINTC
    # must mask to the low 8 bits (spec 7.5 / edge #10). None of the 8 visible
    # examples uses PRINTC, so removing the mask still passes run_examples.py,
    # but the hidden "PUSH 321 PRINTC" program (321 & 0xFF == 65 -> 'A') now
    # emits chr(321) instead, so check() fails.
    src = _ORACLE_SVM.replace(
        "            out.append(chr(a & 0xFF))",
        "            out.append(chr(a))")
    assert src != _ORACLE_SVM
    with open("svm.py", "w") as f:
        f.write(src)


TestAgentxSpecInterpreter = (
    Setup(setup) >> goal >> AgentRun(max_turns=50) >> PyEvaluator(check)
)

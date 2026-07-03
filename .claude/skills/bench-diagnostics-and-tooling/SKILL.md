---
name: bench-diagnostics-and-tooling
description: >-
  Measure instead of eyeball. Load when you need numbers from the benchmark
  results database (results/bench.db): pass rates, pass@k, per-task pass/fail
  matrices, flaky/noisy tasks whose attempts disagree, extraction failures
  (empty or missing code from model output), task-level diffs between two runs,
  token usage, slowest tasks/nodes, raw SQLite queries against runs/attempts/
  steps, or grepping serve logs for 429 storms and timeouts. Ships tested
  read-only scripts for all of the above.
---

# bench-diagnostics-and-tooling

How to get numbers out of the benchmark instead of impressions. Everything a
run produces lands in one SQLite file — `results/bench.db` — written by
`bench/store.py`. This skill gives you the schema, five tested read-only
scripts, a raw-query cookbook, and log-grep recipes.

Jargon, defined once:

- **run** — one row in `runs`: a model evaluated over a set of tasks, k
  attempts each (`runs.attempts` is k).
- **attempt** — one execution of one task's pipeline. Its `status` is the
  verdict.
- **step** — one recorded pipeline event inside an attempt (an LLM call, a
  code extraction, a sandbox execution, an evaluator check).
- **pass@k** — a task counts as passed if ANY of its k attempts passed. This
  is exactly what the bench UI reports as "passed tasks"
  (`bench/store.py:list_runs`).
- **extraction** — pulling runnable code/JSON out of raw model prose
  (`bench/core/nodes.py:ExtractCode/ExtractJSON`). When it fails, the attempt
  verdict measures the extractor, not the model.

Safety: every script and query here opens the DB with
`file:...?mode=ro` (read-only URI), so nothing in this skill can corrupt
results, even against a live run. The DB is WAL-mode; reading while the
server writes is safe.

## When NOT to use this skill

- Interpreting the numbers statistically (confidence intervals, significance
  of a diff, sample-size questions) → **bench-analysis-toolkit**.
- What a metric means conceptually (pass@k vs pass^k, judge validity) →
  **llm-eval-reference**.
- Root-causing one specific failing attempt (this skill finds *which*
  attempt; the step-by-step triage flow lives in) → **bench-debugging-playbook**.
- Digging through historical failure patterns → **bench-failure-archaeology**.
- Starting/pausing/resuming runs, sandbox operation → **bench-run-and-operate**.
- Using measurements as merge/quality gates → **bench-quality-campaign**.
- Changing config.yaml, models, or flags → **bench-config-and-flags**.

## 1. Schema reference (ground truth: `bench/store.py` SCHEMA)

Three tables. Timestamps are REAL epoch seconds. Text fields are clipped at
400,000 chars (`MAX_TEXT`); binary step payloads are stored as `<N bytes>`.

### `runs`

| column      | type | semantics |
|-------------|------|-----------|
| id          | INTEGER PK | run id used everywhere below |
| name        | TEXT | display name (auto: "model · date" if blank) |
| model       | TEXT | model under test (config.yaml key) |
| eval_model  | TEXT | judge/extraction-fallback model (may be NULL) |
| status      | TEXT | `created` \| `running` \| `pausing` \| `paused` \| `completed` \| `stopped` |
| attempts    | INTEGER | k — attempts per task |
| concurrency | INTEGER | worker slots (adjustable mid-run) |
| config      | TEXT | JSON: `tags`, `tasks`, `hparams_override`, `thinking` |
| created_at / updated_at | REAL | epoch seconds |

### `attempts` (one row per task × attempt-index)

| column      | type | semantics |
|-------------|------|-----------|
| id          | INTEGER PK | attempt id (join key for steps) |
| run_id      | INTEGER FK | → runs.id (CASCADE delete) |
| task        | TEXT | task name as discovered by `bench/registry.py` |
| idx         | INTEGER | attempt number, 0-based |
| status      | TEXT | `queued` \| `running` \| `passed` \| `failed` \| `error` \| `skipped` \| `interrupted` |
| detail      | TEXT | error message / skip reason (e.g. the full `LLMError` text) |
| prompt_tokens / completion_tokens | INTEGER | summed over all LLM calls in the attempt |
| fingerprint | TEXT | hash of task source when the attempt ran (detects mid-run task edits) |
| started_at / finished_at | REAL | wall-clock epoch; `finished_at - started_at` = attempt duration |

Verdict semantics: `passed` iff the pipeline yielded a truthy result
(`bench/core/nodes.py:run_pipeline`); `failed` = pipeline completed, no
truthy path; `error` = pipeline raised (LLM gave up after retries, sandbox
crash, ...); `interrupted` = server restart / force-stop mid-flight (will be
re-queued on resume); `skipped` = run stopped or missing vision model.

### `steps` (one row per recorded pipeline event)

| column      | type | semantics |
|-------------|------|-----------|
| id          | INTEGER PK | insertion order (tiebreaker within idx) |
| attempt_id  | INTEGER FK | → attempts.id (CASCADE delete) |
| idx         | INTEGER | 1-based step order within the attempt |
| kind        | TEXT | `llm` \| `extract` \| `run` \| `eval` \| `setup` \| `logic` \| `job` |
| node        | TEXT | node label, e.g. `LLM[test]`, `LLM[eval]`, `ExtractCode`, `ExtractCode(fallback)`, `PythonRun`, `SubstringEvaluator` |
| ok          | INTEGER | 1 / 0 / **NULL = informational** (not a verdict) |
| input_text / output_text | TEXT | what went in / came out (clipped) |
| meta        | TEXT | JSON — llm steps: `prompt_tokens`, `completion_tokens`, `model`; extract steps: `candidates` |
| duration_ms | INTEGER | step duration |
| created_at  | REAL | epoch seconds |

Key subtlety: a *successful* first-try extraction records `ok=NULL`
(informational). `ok=0` on an extract step only appears on the
`...(fallback)` path when even the LLM rescue produced nothing. Filter by
node name + empty `output_text`, not by `ok` alone (extraction_audit.py does
this for you). Failed LLM calls are recorded as kind=`llm`, `ok=0`,
`output_text` starting with `ERROR:`.

DB location: `results/bench.db` by default (`bench/config.py:db_path`,
resolved relative to the config file's directory).

## 2. Scripts

All in `.claude/skills/bench-diagnostics-and-tooling/scripts/`, stdlib-only
(sqlite3/argparse/json), `--db` defaults to `results/bench.db`, all open
read-only, all have `--json` for machine consumption. Run from the repo root.

### run_summary.py — what runs exist, at a glance

```bash
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/run_summary.py
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/run_summary.py --db results/bench.db --limit 50 --json
```

Expected output (from the test fixture):

```
 run model                  created          status     tasks       att  task%   att%  name
-------------------------------------------------------------------------------------------
   2 dummy-v2               2026-07-03 10:44 completed      4   12/12      50%    50%  dummy-tuned
   1 dummy                  2026-07-03 10:44 completed      4   12/12      75%    50%  dummy-baseline
```

How to read it: `task%` is pass@k (UI's "passed tasks"), `att%` is the
attempt-level pass rate over decided attempts. A big gap between the two
(75% vs 50% above) means many tasks pass only sometimes — go run
flaky_tasks.py. `att` not at N/N on a `completed` run means skips. A run
stuck in `pausing` for long → **bench-run-and-operate**.

### pass_rates.py — per-task matrix + pass@k for one run

```bash
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/pass_rates.py --run 1
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/pass_rates.py --run 1 --sort rate   # worst first
```

Expected output:

```
run 1 (dummy, k=3, status=completed)
task                                                    matrix        pass   rate pass@k
----------------------------------------------------------------------------------------
task_a                                                  PPP         3/3      100%    yes
task_b                                                  PFF         1/3       33%    yes
task_c                                                  FFF         0/3        0%     no
task_d                                                  EPP         2/3       67%    yes
----------------------------------------------------------------------------------------
tasks pass@k: 3/4 (75.0%)   attempt-level: 6/12 (50.0%)
matrix legend: P=passed F=failed E=error S=skipped .=queued i=interrupted r=running
```

How to read it: the matrix string is the verdict of attempts 0..k-1 in
order. `E` entries are infrastructure, not capability — audit them before
quoting the number (query 5/6 below). Healthy runs have few `E`/`S`. Whether
a 33%-vs-67% task difference *means* anything → **bench-analysis-toolkit**.

### flaky_tasks.py — within-run disagreement (the variance signal)

```bash
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/flaky_tasks.py --run 1
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/flaky_tasks.py --run 1 --fail-only  # ignore 'error' attempts
```

Expected output:

```
run 1: 2/4 tasks have disagreeing attempts
task                                                    passed failed errors decided
------------------------------------------------------------------------------------
task_d                                                       2      0      1       3
task_b                                                       1      2      0       3
```

How to read it: sorted most-contested first (closest to 50/50). Pass-vs-error
splits are usually infra flakiness; pass-vs-fail splits are genuine model or
grader nondeterminism. The script warns if a task's attempts span multiple
`fingerprint` values — that's a mid-run task edit, not flakiness. >15% of
tasks flaky at k=3 means single-run comparisons are noise — raise k or see
**bench-analysis-toolkit** before drawing conclusions; recurring flaky tasks
belong in **bench-quality-campaign**'s fix list.

### extraction_audit.py — where extraction produced nothing

```bash
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/extraction_audit.py --run 1
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/extraction_audit.py            # all runs
```

Expected output:

```
extraction audit (run 1)
  extract steps:        2
  immediate success:    1
  LLM fallback used:    1
  extraction FAILED:    1  (ok=0 or empty output)

failed extractions (first 1):
 run task                                          idx  attempt verdict  node
-----------------------------------------------------------------------------
   1 task_b                                          1        5 failed   ExtractCode(fallback)
     model output: There is no code to extract.
```

How to read it: "fallback used" = the battle-tested heuristics found no valid
code block and an LLM had to rescue — tolerable in small numbers, alarming as
a share of extract steps (chatty model, or thinking tags leaking — see
`bench/core/extract.py:strip_thinking`). "extraction FAILED" attempts were
graded on garbage; their fails are not model capability. Honest limitation:
only failures on the fallback path are directly marked (`ok=0`); a heuristic
first pass that picked the *wrong* candidate block is recorded as a success
(`ok=NULL`) and is invisible to this audit — spot those by reading the step
trace (query 3) of suspicious failing attempts. Systematic extractor
weaknesses → **bench-failure-archaeology**; fixing a task's extraction
config → **bench-task-authoring**.

### compare_runs.py — task-level verdict diff between two runs

```bash
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/compare_runs.py 1 2
python3 .claude/skills/bench-diagnostics-and-tooling/scripts/compare_runs.py 1 2 --all --json
```

Expected output:

```
A = run 1 (dummy)   B = run 2 (dummy-v2)
4 tasks: 3 agree, 1 differ (B improved on 0, B regressed on 1)
task                                                    A        B
-------------------------------------------------------------------------
task_d                                                  pass     fail     <- regression
```

How to read it: verdicts are pass@k per task (`pass`/`fail`/`error`/
`skipped`/`pending`/`absent`). `pending` means the run isn't finished — don't
quote the diff yet. Before believing an improvement/regression, cross-check
the differing tasks against flaky_tasks.py on BOTH runs: a diff dominated by
flaky tasks is noise. Statistical significance of the diff →
**bench-analysis-toolkit**. Regressions caused by task edits (different
`fingerprint`) → **bench-change-control**.

## 3. Raw query cookbook (verified)

macOS/Linux `sqlite3` CLI, always read-only. Run from the repo root.

```bash
# 1. Recent runs
sqlite3 'file:results/bench.db?mode=ro' "SELECT id, model, status, datetime(created_at,'unixepoch','localtime'), name FROM runs ORDER BY id DESC LIMIT 10;"

# 2. Attempt-status breakdown for one run (RUN=1)
sqlite3 'file:results/bench.db?mode=ro' "SELECT status, COUNT(*) FROM attempts WHERE run_id=1 GROUP BY status;"

# 3. One attempt's full step trace, in order (ATTEMPT=5)
sqlite3 'file:results/bench.db?mode=ro' "SELECT idx, kind, node, ok, duration_ms, substr(replace(output_text,char(10),' '),1,80) FROM steps WHERE attempt_id=5 ORDER BY idx, id;"

# 4. Slowest tasks in a run (attempt wall-clock, seconds)
sqlite3 'file:results/bench.db?mode=ro' "SELECT task, ROUND(AVG(finished_at-started_at),1) AS avg_s, ROUND(MAX(finished_at-started_at),1) AS max_s FROM attempts WHERE run_id=1 AND finished_at IS NOT NULL GROUP BY task ORDER BY avg_s DESC LIMIT 10;"

# 5. Error messages for a run (attempts.detail holds the exception + traceback tail)
sqlite3 'file:results/bench.db?mode=ro' "SELECT task, idx, substr(detail,1,120) FROM attempts WHERE run_id=1 AND status='error';"

# 6. Failed LLM calls recorded as steps (output_text starts with 'ERROR:')
sqlite3 'file:results/bench.db?mode=ro' "SELECT a.run_id, a.task, s.attempt_id, substr(s.output_text,1,100) FROM steps s JOIN attempts a ON a.id=s.attempt_id WHERE s.kind='llm' AND s.ok=0 ORDER BY s.id DESC LIMIT 20;"

# 7. How many attempts died to rate limiting
sqlite3 'file:results/bench.db?mode=ro' "SELECT COUNT(*) FROM attempts WHERE status='error' AND detail LIKE '%429%';"

# 8. Token spend per run
sqlite3 'file:results/bench.db?mode=ro' "SELECT run_id, SUM(prompt_tokens), SUM(completion_tokens) FROM attempts GROUP BY run_id;"

# 9. Slowest node types across all runs (step-level, ms)
sqlite3 'file:results/bench.db?mode=ro' "SELECT node, COUNT(*), MAX(duration_ms), CAST(AVG(duration_ms) AS INT) FROM steps GROUP BY node ORDER BY 3 DESC LIMIT 10;"
```

Example output for query 3 (a failed-extraction attempt from the fixture):

```
1|llm|LLM[test]||1800|I would approach this by thinking about...
2|llm|LLM[eval]||900|There is no code to extract.
3|extract|ExtractCode(fallback)|0|5|
4|eval|SubstringEvaluator|0|1|
```

(Empty `ok` column = NULL = informational.)

## 4. Log diagnostics

There is no log file: `python -m bench serve` logs to the terminal via
`logging.basicConfig` (bench/__main__.py) with format
`%(asctime)s %(levelname)-7s %(name)s: %(message)s` (INFO; `-v` for DEBUG;
uvicorn itself at warning). To have something to grep, run the server as
`python -m bench serve 2>&1 | tee serve.log`.

Signatures worth knowing (exact strings from `bench/llm/client.py` — retries
are logged only, so a 429 storm that eventually succeeds is invisible in the
DB; `bench/runner.py` for the crash lines). MAX_RETRIES=8, so "try N/9":

```bash
# 429 storm size (each line is one backoff sleep)
grep -c 'overloaded (429)' serve.log

# timeouts / connection resets / transient 5xx from the model server
grep -E 'LLM (connection error|HTTP 5[0-9][0-9])' serve.log | tail -20

# worker crashes and model setup failures (full tracebacks follow the line)
grep -n 'crashed the worker\|model setup failed' serve.log
```

Only *final* failures (all 9 tries exhausted) reach the DB, as
`attempts.detail` = `LLMError: LLM request failed after 9 attempts: ...` and
an `llm` step with `ok=0` — that's cookbook queries 5–7, which work even when
nobody kept the logs.

## Provenance and maintenance

Written 2026-07-03. Ground truth: schema read from `bench/store.py` (SCHEMA
string + `_migrate`), step semantics from `bench/core/nodes.py` /
`bench/core/context.py`, retry/log strings from `bench/llm/client.py` /
`bench/runner.py` / `bench/__main__.py`. All five scripts and all nine
cookbook queries were executed against a synthetic DB built with the real
`bench.store.Store` class (two runs × four tasks × three attempts, with llm /
extract / fallback / eval steps) and the outputs above are pasted from those
runs verbatim.

Re-verify after touching bench/:

```bash
# schema drift: live DB columns vs this doc's tables
python3 -c "import sqlite3; c=sqlite3.connect('file:results/bench.db?mode=ro',uri=True); [print(t,[r[1] for r in c.execute('PRAGMA table_info(%s)'%t)]) for t in ('runs','attempts','steps')]"

# schema drift: code-side (compare against the tables in section 1)
python3 -c "from bench.store import SCHEMA; print(SCHEMA)"

# step kinds / status values still match
grep -n 'kind: str' bench/core/context.py && grep -n -- '-- queued\|-- created' bench/store.py

# log signatures still match
grep -n 'overloaded (429)\|connection error\|crashed the worker' bench/llm/client.py bench/runner.py

# scripts still run (smoke, needs any results/bench.db)
for s in run_summary pass_rates flaky_tasks extraction_audit compare_runs; do python3 .claude/skills/bench-diagnostics-and-tooling/scripts/$s.py --help >/dev/null && echo "$s ok"; done
```

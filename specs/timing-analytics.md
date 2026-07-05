# 🟦 Run Timing Analytics & Think-vs-No-Think Insights — Tier 0 Contract

> **Status**: 🟦 Draft
> **Last Updated**: 2026-07-05
> **Tier**: 0 (Minimal Contract)

> Derived from a requirements interview on 2026-07-05. Grounded against the
> current data model (`bench/store.py`, `bench/core/context.py`,
> `bench/runner.py`, `bench/llm/client.py`, `bench/web/app.py`,
> `bench/web/static/index.html`).

---

## Status History

| Date | From | To | Changed By | Reason |
|------|------|----|-----------:|--------|
| 2026-07-05 | — | 🟦 | @anton | Initial spec from interview |

---

## Goal

Let a user answer *"how much does this cost in time?"* when comparing two (or
more) benchmark runs — most sharply **"does think mode take 10× longer or just
1.1×, and is the accuracy gain worth it?"** — without leaving the existing
Compare view.

The key realization from discovery: **the raw timing data is already
persisted** on every attempt and step. Nothing new needs to be *instrumented*.
This feature is purely an **aggregation + presentation** layer that surfaces
median generation time, total time, and their deltas per task and per run.

---

## Out of Scope

- **New instrumentation.** No new timestamps or DB columns are added; we read
  `attempts.started_at/finished_at` and `steps.duration_ms` that already exist.
- **New surfaces.** No dedicated analytics page, no CLI/headless output, no
  run-detail timing block. All output lands in the existing `/compare` view
  (`bench/web/static/index.html`) and its API (`GET /api/compare`). *(Interview
  decision — may be revisited later; see Open Questions.)*
- **Within-run think toggling.** Thinking is a per-run setting today; a single
  run is entirely think or entirely no-think. Think-vs-no-think is expressed by
  selecting two runs that differ on that flag. No per-attempt thinking toggle.
- **Charts / time-series.** Tabular medians + deltas only. No plotted
  distributions or histograms in this tier.
- **Wall-clock of the whole run** (queue waits, pause gaps). We measure
  per-attempt time, not run elapsed time.
- **Changing pass/fail scoring.** Pass-rate numbers are unchanged; timing is
  additive.

---

## Contract

### Concepts & Definitions (normative)

All times are **milliseconds**, integer, unless noted. Definitions are chosen
so the headline metric isolates the model's own work from everything thinking
does *not* affect.

| Term | Definition | Source |
|------|------------|--------|
| **Generation time** *(headline)* | Sum of `steps.duration_ms` for steps of the attempt where `kind='llm'` AND `node='LLM[test]'` (the model under test). | `context.py:69-77` records one such step per model call. |
| **Judge time** | Sum of `duration_ms` where `node IN ('LLM[eval]','LLM[vision]')`. | eval/vision LLM handles |
| **Sandbox time** | Sum of `duration_ms` where `kind='run'`. | container exec steps |
| **Total attempt time** | `(finished_at − started_at) × 1000`, only when `started_at IS NOT NULL`. | `runner.py:389,436` |
| **Overhead** | `Total − (Generation + Judge + Sandbox)`. Includes 429/5xx **retry backoff sleeps**, extraction, framework glue. | derived |

**Why generation time is the honest headline:** `duration_ms` on an LLM step
measures only the *successful* HTTP request (`client.py:127` resets the clock
each retry; `client.py:140` times only the final success). It therefore
**excludes retry-backoff sleeps**, which *are* included in total attempt time.
Thinking inflates generation time specifically; sandbox and judge time are
unaffected by it. Reporting generation time as the headline keeps the
think-vs-no-think ratio clean; total is shown alongside for full context.

**Multi-call attempts** (agentic `AgentRun`, multi-turn `Conversation`):
generation time sums *all* `LLM[test]` calls in the attempt — i.e. total
model-under-test time for that attempt. This is intended.

### Attempt population (normative)

An attempt is **included** in timing aggregates iff:
`started_at IS NOT NULL` **AND** `status IN ('passed','failed')`.

- `error` attempts are **excluded** (infra noise: 429 exhaustion, malformed
  responses, crashes distort timing and are not "time to resolve").
- `skipped` / `interrupted` / `queued` / `running` are **excluded**.
- For the **generation** aggregate specifically, an included attempt also needs
  ≥1 `LLM[test]` step (i.e. generation time > 0); attempts with zero model
  calls do not dilute the generation median with zeros. They still count toward
  the **total** aggregate.

*(This is the "time to resolve = passed + failed, errors dropped" decision. An
alternative "passed-only" view is an Open Question.)*

### Statistics (normative)

For each `(run, task)` cell and each `(run)` aggregate, over the included
attempts, report:

- `n` — count of included attempts (the honest denominator).
- `median_ms` — p50. With `attempts=1`, median == the single value; `n` makes
  that explicit rather than implying a distribution.
- `p90_ms` — p90 (for `n<10`, this is the max; still informative for skew).

Reported per metric: **generation** (headline) and **total**. Judge/sandbox are
available as a per-run breakdown but need not appear per-cell.

Median/percentile are computed in Python (SQLite lacks a median function) over
per-attempt values fetched read-only. Percentile method: nearest-rank on the
sorted included values.

### API Contract — `GET /api/compare?runs=<id,id,...>`

Extends the existing response (`store.compare`, `store.py:297`). **Additive
only** — existing keys keep their meaning.

**Input**: `runs` — comma-separated run ids (unchanged).

**Output (additions)**:

Per entry in `runs[]` (currently `{id,name,model,status,attempts}`), add:
- `thinking`: `true | false | null` — from `runs.config.thinking`.
- `eval_model`: string — from `runs.eval_model`.
- `concurrency`: integer — from `runs.concurrency` (drives concurrency
  handling below).
- `timing`: `{ gen: {n, median_ms, p90_ms}, total: {n, median_ms, p90_ms},
  judge_median_ms, sandbox_median_ms }` — aggregate over all included attempts
  in the run.
- `tokens`: `{ prompt_median, completion_median, prompt_total, completion_total }`
  — from `attempts.prompt_tokens/completion_tokens` over included attempts.
  Concurrency-independent; always returned even when timing is suppressed
  client-side.

Per `(task → run_id)` cell (currently `{passed,done,total,errors}`), add a
single nested `timing` object (nested to avoid colliding with the existing
integer attempt-count `total` — that key keeps its meaning):
- `timing.gen`: `{n, median_ms, p90_ms}` — generation stats for that task/run.
- `timing.total`: `{n, median_ms, p90_ms}` — total-time stats for that task/run.
- `timing.completion_median`: integer — median completion tokens for that
  task/run (lets the per-task ratio fall back to tokens when timing is
  suppressed).

Ratios and pass-rate deltas are **derived client-side** (they only make sense
between a chosen pair), so the API stays a pure data provider.

### UI Behavior Contract (Compare view)

**User Inputs** (existing, unchanged):
- Run checkboxes to select which runs to compare.
- "only tasks where results differ" toggle.

**New User Inputs**:
- **"show timing"** toggle (default **on**). When off, the view renders exactly
  as today (pure regression safety).
- When exactly **2** runs are selected, a **baseline** is implied (the
  lower-id / left run) and the other is compared against it for ratios.

**UI Outputs**:
- **Diff banner** (top of comparison): one line stating what differs across the
  selected runs among {model, thinking, eval_model, concurrency}. Examples:
  - `Comparing: qwen3-8b — thinking ON vs OFF` (think-vs-no-think)
  - `Comparing: qwen3-8b vs qwen3-14b (both no-think)` (model-vs-model)
  - `Comparing: qwen3-8b (think, conc 8) vs qwen3-14b (no-think, conc 1)`
    **· timing hidden — concurrency differs; compare tokens & pass rate** (see
    "Concurrency handling" below).
- **Per-run stat cards** (extends the existing pass/total statgrid): add
  `median gen` and `median total` under each run's pass count, with `n`, plus
  `median completion tokens`.
- **Per-task table**: each run column shows, in addition to the pass cell,
  `gen median` (headline) with `total median` as secondary/hover text.
- **Ratio + summary row (2-run case only)**: for each task, `gen ratio = B/A`
  and `pass-rate delta = B − A` (percentage points). A run-level summary row
  shows, across all tasks: **gen-time ratio**, **completion-token ratio**, and
  **pass-rate delta** — the "3.2× time, 4.1× tokens, +12pp" answer. The token
  ratio is the concurrency-independent companion to the time ratio.
- Timing cells render `–` when a run has no included attempts for that task
  (missing task, all errored, or not yet run).

**Concurrency handling (normative)**:
- When all selected runs share the same `concurrency`, timing renders normally.
- When `concurrency` **differs** across selected runs, **all time-based output
  is suppressed** (greyed / hidden): per-run time cards, per-task time cells,
  and the gen-time ratio. The **token ratio and pass-rate delta remain shown**,
  because tokens are concurrency-independent. The banner explains why and
  invites re-selecting runs with matching concurrency for time comparison.
- Rationale: a loaded model server inflates per-request latency, so
  cross-concurrency time comparison is misleading; tokens are not affected.

**Data Dependencies**:
- Reads: `attempts` (status, started_at, finished_at, prompt_tokens,
  completion_tokens), `steps` (kind, node, duration_ms), `runs` (model,
  eval_model, concurrency, config.thinking).
- Writes: none (read-only feature).

---

## State Machine

This feature is a stateless read/derive view. Its only meaningful state is the
completeness of the underlying runs' timing data.

```
[No runs selected] -- select 1+ run --> [Rendering]
[Rendering] -- run still executing --> [Partial] -- SSE attempt event --> [Rendering]
[Rendering] -- all selected runs finished --> [Complete]
```

### Transition Table

| From State | To State | Trigger | Guard | Action |
|------------|----------|---------|-------|--------|
| No runs selected | Rendering | User checks ≥1 run | — | Fetch `/api/compare`, compute medians |
| Rendering | Partial | Selected run has queued/running attempts | `done < total` for a run | Show medians over completed subset, mark "partial" |
| Partial | Rendering | SSE `attempt` event for a selected run | debounce ~1.5s | Refetch + recompute |
| Rendering | Complete | All selected runs terminal | every run `done == total` | Freeze medians |

---

## Acceptance Criteria

### Happy Path — think vs no-think

```gherkin
GIVEN a finished run A (qwen3-8b, thinking=false) and run B (qwen3-8b, thinking=true)
  over the same task set with attempts=1
WHEN the user selects both in the Compare view with "show timing" on
THEN each task row shows generation-time medians for A and B
AND a gen ratio B/A and a pass-rate delta (pp) per task
AND a summary row shows overall gen-time ratio and overall pass-rate delta
AND the diff banner reads that thinking is the differing dimension
```

### Happy Path — model vs model

```gherkin
GIVEN run A (qwen3-8b, no-think) and run B (qwen3-14b, no-think), same tasks
WHEN the user compares them with timing on
THEN generation medians and the B/A ratio are shown per task and overall
AND the diff banner names the model difference (not thinking)
```

### Metric correctness

```gherkin
GIVEN an attempt with LLM[test] steps summing 4000ms, an LLM[eval] step 700ms,
  a sandbox run step 1900ms, started_at→finished_at spanning 8000ms
WHEN timing is computed for that attempt
THEN generation time = 4000ms
AND total time = 8000ms
AND judge time = 700ms and sandbox time = 1900ms
AND overhead = 8000 − (4000+700+1900) = 1400ms
```

### Regression safety

```gherkin
GIVEN the "show timing" toggle is off
WHEN the Compare view renders
THEN the output is byte-for-byte the existing pass/fail comparison
AND the /api/compare additions are ignored by the renderer
```

### Error / edge paths

```gherkin
GIVEN a task where every attempt in a run has status 'error'
WHEN timing is computed
THEN that (run,task) timing cell shows '–' with n=0
AND the run-level median ignores those attempts
```

```gherkin
GIVEN two runs selected with different `concurrency` values
WHEN the comparison renders
THEN all time-based cells, cards, and the gen-time ratio are suppressed
AND the completion-token ratio and pass-rate delta are still shown
AND the diff banner explains timing is hidden due to differing concurrency
```

```gherkin
GIVEN two runs selected with the SAME concurrency (think vs no-think)
WHEN the 2-run summary renders
THEN it shows gen-time ratio B/A, completion-token ratio B/A, and pass-rate
  delta (pp) across all tasks
```

```gherkin
GIVEN a run still executing (some attempts queued/running)
WHEN it is included in a comparison
THEN medians are computed over completed attempts only
AND the run is marked "partial"
AND the view refreshes on SSE attempt events
```

---

## Error Conditions

| Error Constant | When This Occurs | User-Facing Message | System Action |
|----------------|------------------|---------------------|---------------|
| `NO_TIMED_ATTEMPTS` | A (run,task) or run has 0 included attempts (all error/skipped/queued, or `started_at` null) | Cell shows `–`; run card shows `n=0` | Omit from medians; render placeholder |
| `CONCURRENCY_MISMATCH` | Selected runs have differing `concurrency` | "timing hidden — concurrency differs; compare tokens & pass rate" | **Suppress all time output**; keep token ratio + pass-rate delta |
| `SINGLE_ATTEMPT_MEDIAN` | `attempts=1` (median == single value) | Show `n=1` next to the value | Render value; no false spread |
| `INVALID_RUN_IDS` | `runs` param non-integer (existing) | HTTP 400 "runs must be comma-separated ids" | Reject (unchanged) |

---

## Feature Interactions (Required)

| Interacting Feature | Integration Point | Behavior at Boundary |
|---------------------|-------------------|----------------------|
| Compare view (existing) | `GET /api/compare` + `renderCompare()` | Timing is purely additive; with timing off, behavior is identical to today. |
| Live run / SSE (`/api/events`) | `attempt` events trigger compare refresh | Partial medians update live; completed attempts never re-run so numbers only grow more complete. |
| Thinking toggle (`runner.create_run`, `runs.config.thinking`) | Read of `config.thinking` per run | Drives the diff banner; if `null` (model default), banner shows "default". |
| Task sync / fingerprints | `reset_task_attempts` clears steps & timestamps | A synced/requeued task's timing recomputes from the new attempts; stale timing never lingers because steps are deleted on requeue (`store.py:174-184`). |

### Cross-Feature Failure Modes

| Scenario | This Feature | Other Feature | Required Behavior |
|----------|--------------|---------------|-------------------|
| Run requeued (fingerprint changed) mid-comparison | Showing medians | Attempts reset to queued, steps deleted | Recompute over remaining completed attempts; show "partial". No crash on missing steps. |
| Attempt errored after partial generation | Excludes it | Attempt status='error' with some LLM[test] steps recorded | Excluded from both gen and total medians (status filter dominates). |

### Cross-Feature Acceptance Criteria

```gherkin
GIVEN a comparison is open and showing timing
WHEN a selected run's task is requeued via sync (its steps are deleted)
THEN the next refresh computes timing only over attempts that have completed since
AND no error occurs due to now-missing steps
```

---

## Verification Requirements (Required)

All verification uses `framework_tests/` with a seeded `Store` — **no real
benchmark run, no GPU, no docker** (per project rules).

- **Metric math**: seed a `Store` with attempts + steps of known `duration_ms`
  across `LLM[test]`, `LLM[eval]`, `run` kinds and known `started_at/finished_at`;
  assert `compare()` returns exact generation / total / judge / sandbox medians
  and correct `n`. Durable artifact: the JSON returned by `store.compare()`.
- **Population filter**: seed `error`, `skipped`, `queued`, and `started_at IS
  NULL` attempts; assert they are excluded from medians and counted correctly
  (n).
- **Zero-generation attempt**: seed a passed attempt with no `LLM[test]` step;
  assert it is excluded from the generation median but included in total `n`.
- **Single attempt**: seed `attempts=1`; assert median == value and p90 == value
  and `n=1`.
- **Percentile method**: seed a known distribution; assert nearest-rank p50/p90.
- **API additivity**: assert existing keys (`passed/done/total/errors`) are
  unchanged and new keys are present.
- **UI regression**: with "show timing" off, the rendered comparison equals the
  pre-change output (snapshot or structural assertion).
- Each error condition (`NO_TIMED_ATTEMPTS`, `CONCURRENCY_MISMATCH`,
  `SINGLE_ATTEMPT_MEDIAN`) has a negative/edge-path test.

---

## Performance Requirements (Optional)

```gherkin
GIVEN a comparison of runs totaling up to ~150 tasks × a few attempts each
WHEN /api/compare is requested
THEN it returns in well under 1s (single read of attempts+steps aggregated;
  medians computed in Python over a bounded row set)
```

Implementation note: fetch per-attempt aggregated `gen_ms`/`total_ms` with one
grouped SQL pass (join `steps` conditionally summed), then median in Python;
avoid per-attempt N+1 queries.

---

## Dependencies (Optional)

### Depends on:
- [x] `attempts.started_at`, `attempts.finished_at` (already written, `runner.py`)
- [x] `steps.duration_ms`, `steps.kind`, `steps.node` (already written, `context.py`)
- [x] `runs.config.thinking`, `runs.model`, `runs.eval_model`, `runs.concurrency`
- [ ] Extension of `store.compare()` (`bench/store.py`)
- [ ] Extension of `renderCompare()` / `viewCompare()` (`bench/web/static/index.html`)

### Depended on by:
- [ ] The Compare view UI

---

## Implementation Notes (Non-Normative)

- **API Endpoint**: `GET /api/compare` (`bench/web/app.py:211`) — no signature
  change; response gains keys.
- **Store**: extend `Store.compare()` (`bench/store.py:297`). Suggested query
  shape — one row per included attempt:
  ```sql
  SELECT a.run_id, a.task, a.status, a.started_at, a.finished_at,
    COALESCE(SUM(CASE WHEN s.kind='llm' AND s.node='LLM[test]'
                      THEN s.duration_ms END),0) AS gen_ms,
    COALESCE(SUM(CASE WHEN s.node IN ('LLM[eval]','LLM[vision]')
                      THEN s.duration_ms END),0) AS judge_ms,
    COALESCE(SUM(CASE WHEN s.kind='run' THEN s.duration_ms END),0) AS sandbox_ms
  FROM attempts a LEFT JOIN steps s ON s.attempt_id=a.id
  WHERE a.run_id IN (...) AND a.status IN ('passed','failed') AND a.started_at IS NOT NULL
  GROUP BY a.id;
  ```
  Then bucket by `(run_id, task)`, compute `total_ms = (finished_at-started_at)*1000`,
  and take medians in Python. A small `_median`/`_percentile` helper (nearest-rank).
- **UI**: `viewCompare()`/`renderCompare()` (`index.html:450-506`). Add the
  "show timing" checkbox next to "only tasks where results differ"; compute
  ratios/deltas client-side; render the diff banner from the enriched `runs[]`.
- **Ownership boundary**: `store.compare()` is the authoritative owner of timing
  aggregation; the UI is orchestration/derivation only (ratios, banner).
- **Format**: show times as seconds with one decimal (`4.2s`) when ≥1s, else ms.

---

## Resolved Decisions (interview, 2026-07-05)

1. **Population** → **passed + failed**, errors excluded. "Time the model spent
   working on the task." A passed-only view is deferred (not a blocker).
2. **Concurrency confound** → **grey out / suppress timing** when concurrency
   differs; keep token ratio + pass-rate delta live (tokens are
   concurrency-independent). For the cleanest "10× vs 1.1×" time answer, run both
   sides at the **same concurrency (ideally 1)**.
3. **Tokens** → **yes**, show completion-token ratio next to the time ratio in
   the 2-run summary; it is the confound-free companion to gen-time.

## Open Questions (non-blocking)

1. **N>2 runs** — ratios render only for exactly 2 selected runs; for 3+ we show
   per-run medians/tokens without a pairwise ratio. Assumed acceptable.
2. **Passed-only toggle** — deferred; add later if failed attempts visibly skew
   medians.
3. **Later surfaces** — this tier is Compare-only by decision. A run-detail
   timing block and a CLI print are natural follow-ups (deferred).

---

## Checklist

- [x] Feature heading includes exactly one status marker
- [x] Requirements are observable and testable
- [x] Error conditions are complete and unambiguous
- [x] State machine transitions are specified
- [x] Acceptance criteria cover happy path and error paths
- [x] Feature Interactions section lists interacting features with boundary behavior
- [x] Cross-Feature Acceptance Criteria cover the requeue/error interactions
- [x] Implementation Notes document endpoint/store/UI (non-normative)
- [x] Blocking decisions resolved (population, concurrency handling, tokens)
- [ ] Reviewer sign-off before status → ⏳ Frozen

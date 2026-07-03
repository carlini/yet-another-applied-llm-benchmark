---
name: bench-positioning-and-reproducibility
description: >
  Load before publishing benchmark results, writing README/docs sections,
  drafting a blog post or public writeup, comparing models publicly, or
  claiming novelty for this fork. Answers: "is this claim true?", "what facts
  must accompany a published number?", "is this feature actually novel or
  just standard practice wired together?", "what does this benchmark NOT give
  me (seeds, snapshots, judge determinism)?", "what's the exact upstream
  disclaimer I should quote?". Ships a novelty ledger, a claims-discipline
  checklist, a pre-publish reproducibility checklist, and the doc-maintenance
  rules for this repo. Enforces no-oversell as a discipline, not just a
  description of one.
---

# bench-positioning-and-reproducibility

This skill is itself the no-oversell enforcement point for this repo. Every
claim below was checked against source on 2026-07-03 (see per-section
verification and "Provenance and maintenance"). If you are about to write a
sentence containing a percentage, a model name, or the word "novel", read
this first.

## When NOT to use this skill

| You actually want to... | Load instead |
|---|---|
| Understand pass@k, judge bias, contamination, thinking-mode theory | `llm-eval-reference` (canonical home — this skill only *requires* the caveats, it doesn't re-derive them) |
| Get numbers out of `results/bench.db` (pass rates, matrices, token spend) | `bench-diagnostics-and-tooling` |
| Decide if a change is safe / what gates a merge | `bench-change-control` |
| Understand why the code is shaped this way | `bench-architecture-contract` |
| Config keys, CLI flags, run-time options | `bench-config-and-flags` |
| Start/pause/resume/sync/compare a run mechanically | `bench-run-and-operate` |
| Set up the environment from scratch | `bench-build-and-env` |
| Debug a failing attempt | `bench-debugging-playbook` |
| Statistical significance of a diff, sample-size questions | `bench-analysis-toolkit` |

This skill owns only: what's true to say about the project, what's actually
novel vs standard, what a published claim must carry, and where the docs of
record live. It does not re-explain pass@k or judge bias — it tells you which
caveats a public claim must cite and points at `llm-eval-reference` for the
theory.

---

## 1. What this project is (verified)

**Lineage.** This repo is a fork of Nicholas Carlini's
`yet-another-applied-llm-benchmark` (public on GitHub since ~2024, task
content licensed Apache 2.0, upstream results published at
nicholas.carlini.com). The upstream `README.old.md` and `LICENSE` are
preserved verbatim under `legacy/` (frozen, never modified — `CLAUDE.md`
rule). This repo's own `README.md` states: "Task content derives from
Nicholas Carlini's yet-another-applied-llm-benchmark" and is licensed
GPL v3 for the new code.

**v1 → v2 delta.** v1 (`legacy/`) was a CLI tool: `main.py --run-tests
--generate-report` runs a batch, pickles results to
`results/[commit]/[model]-run[N].p`, and produces static HTML reports after
the fact. v2 (`bench/`, this repo, rewritten at commit `426f2f1` "Rewrite as
live web-app benchmark") replaces that with a FastAPI + SQLite + thread-pool
service: `python -m bench serve` starts a live web app where runs execute
under a thread-pool `Runner`, every attempt lands in `results/bench.db`
(SQLite, WAL) as it completes, and the UI streams progress over SSE instead
of waiting for a final report. Current `HEAD` (`88632a9`, 2026-07-02) is two
commits past the v2 rewrite, adding task-sync, thinking-mode toggle, and the
agentic (`AgentRun`) task family — treat "v2" as "the FastAPI/SQLite
architecture introduced at `426f2f1` and evolved since", not one frozen
commit.

**Heritage: applied/personal, not academic.** Quote these upstream
disclaimers exactly when describing what kind of benchmark this is —
`legacy/README.old.md` is the source of record and is frozen, so the
disclaimer never goes stale out from under you:

> "This is not meant to try to rigorously evaluate the capabilities of
> models on any particular task. It's not meant to be something you can use
> to decide which model is more capable, more knowledgeable, more factual,
> less biased, less harmful, more aligned, more helpful, or anything else."

> "No you probably don't [want to cite this in an academic paper]. ... This
> is not meant to be something for academic papers and only evaluates a very
> specific set of capabilities."

> "if you want to [use] this in a paper, then link to this github project
> AND INCLUDE THE GIT COMMIT HASH YOU USED. I make NO GUARANTEES that I
> won't just arbitrarily edit test cases without warning."

v2 inherits this heritage in full: the tasks and their design philosophy are
unchanged (real questions the maintainer actually asked an LLM, mechanically
verifiable, not prompt-engineered, not academically curated). v2 changes
*how you run and watch* the benchmark, not *what kind of benchmark it is*.
Any claim implying academic rigor, leaderboard authority, or "this proves
model X is better" contradicts the project's own stated identity — see §3.

---

## 2. Novelty ledger

Be conservative: individual building blocks below (SSE, SQLite WAL, hash
fingerprinting, tool-call loops) are all standard engineering practice
elsewhere. The claim to make, if any, is about the *integration* — a
personal/applied benchmark harness with these properties together — not
about any single technique being invented here.

| Feature | Status | Evidence (verify yourself before repeating the claim) |
|---|---|---|
| Live SSE view of every attempt | STANDARD PRACTICE (SSE is a 15+ year old browser primitive) | `bench/web/app.py`: `/api/.../events` streams `text/event-stream` via `EventBus.sse_format`; thread→asyncio bridge in `bench/events.py`. Novel only relative to upstream v1's batch-then-static-HTML flow. |
| Pause/resume, never re-running completed attempts | NOVEL-ish for a *personal* benchmark harness (uncommon integration; the underlying idea — durable job queues — is old) | `bench/runner.py`: `pause()`/`resume()` set run status `pausing`→`paused`; dispatcher "parks itself while paused" (line ~118) and resumes the queue; killing the server mid-run leaves status `paused` and resumable (verified: attempts already `passed`/`failed`/`error` are not re-queued, only `queued`/`interrupted` ones are). Compare to v1, which has no concept of a resumable run at all. |
| Fingerprint-based task-sync delta | NOVEL-ish for this class of tool | `bench/registry.py:_fingerprint_source` = sha256 of the task file's raw bytes, truncated to 16 hex chars, stamped per-attempt; `Runner.sync_run()` in `bench/runner.py` diffs the current task set against a run's recorded fingerprints and requeues only new/changed tasks, drops removed ones, leaves unchanged tasks alone. v1 had `--only-changed [commit hash]`, a coarser git-level delta — v2's is task-file-content-level and works on a specific run rather than a full re-run. **Caveat, verified in `bench-change-control`:** the hash is byte-level, so *any* edit — including a comment or whitespace fix — triggers a full requeue (deletes recorded steps for that task, resets attempts to `queued`). Don't oversell this as "semantic diffing." |
| Side-by-side compare across runs | STANDARD PRACTICE (any A/B dashboard does this) | `bench/store.py:compare(run_ids)` returns a per-task matrix keyed by run id (`passed`/`done`/`total`/`errors`); `GET /api/compare?runs=...`. **Verified gap:** `compare()` does not check fingerprints — comparing two runs where the task changed between them silently compares different task versions (`bench-change-control` §(a)). Never claim compare() is fingerprint-aware; it isn't. |
| Agentic (Claude-Code-style) tasks in a personal benchmark | NOVEL-ish for this specific lineage (Carlini's original benchmark was single-shot only; adding a multi-turn tool-use loop is a real extension, not a repackaging) | `bench/core/agent.py` + `AgentRun` node (`bench/core/nodes.py:630`): bash/read_file/write_file/edit_file/list_files/finish tools, JSON-in-fenced-block protocol (provider-agnostic, no function-calling API needed), `DEFAULT_MAX_TURNS` loop, outcome-scored (a following evaluator node inspects sandbox end-state, not the trajectory). `tasks/agent_*.py` family. The individual technique (ReAct-style tool loop) is well-established in the field; wiring it into this benchmark's DSL/pipeline/sandbox model is the actual delta. |
| Thinking / no-think A/B toggle | STANDARD PRACTICE (exposing a server-side chat-template flag) | `bench/web/app.py`: `thinking: bool | None` on run creation; `bench/runner.py:_thinking_override` deep-merges `{"extra_body": {"chat_template_kwargs": {"enable_thinking": <bool>}}}` into hparams — this is vLLM's own Qwen3-style switch, not an invented mechanism. The benchmark-side value is running the *same tasks* both ways and diffing via Compare, which is just applying the existing compare feature to a new axis. |

**How to phrase this in public docs:** "integrates fingerprinted task-sync,
resumable runs, live SSE views, and agentic tasks into one applied
benchmark harness" is defensible. "First benchmark with live streaming" or
"novel evaluation methodology" is not — say what's true (the integration,
for this class of personal-benchmark tool) and no more.

---

## 3. Claims discipline

Every public number (a pass rate, a model comparison, a "model X passed Y%
of tasks") must carry all of the following, or it is not a reproducible
claim:

| Must carry | Why | How to get it |
|---|---|---|
| Git commit of `tasks/` (or whole repo) at run time | Carlini's own disclaimer: task content "will just arbitrarily edit test cases without warning" — a percentage without a commit hash is unfalsifiable | `git rev-parse HEAD` (or `--short`) at the time of the run |
| Model id **and** endpoint type | "gpt-4" via OpenAI vs a self-hosted quantized checkpoint behind an OpenAI-compatible shim are different experiments | `models[].model` + `api_base` from the run's `config.yaml`, or the run's stored `model` column |
| Hyperparameters: temperature, max_tokens (and any `extra_body`/thinking override) | pass@k and pass@1 mean different things at temperature 0 vs 0.7 (see `llm-eval-reference` §2); thinking on/off changes effective max_tokens budget | run's `hparams` / `hparams_override`, stored in `runs.config` JSON (`bench/store.py`) |
| k (attempts) and aggregation method | This repo's k is literal (runs exactly k, reports any-of-k), not the unbiased combinatorial estimator some papers use — the two are not the same statistic. Never compare a k=1 run to a k=5 run and call it a capability difference | `runs.attempts`; aggregation = any-of-k, verified `bench/store.py` (`passed_tasks` = `COUNT(DISTINCT task)` over `status='passed'` attempts) |
| Judge model identity (or "self-judged") | `defaults.eval_model: null` means **the model under test grades itself** — a systematic leniency bias, not a neutral judge (see `llm-eval-reference` §4) | run's stored `eval_model` column; `null`/absent = self-judged, must be stated explicitly, not omitted |
| Sandbox image state | The Dockerfile defines every sandboxed task's runtime environment; changing it is a semantic change to every `needs_sandbox` task without changing any fingerprint (`bench-change-control` §(c)) | `Dockerfile` git blob hash at run time, or note "image unchanged since commit X" |

**Forbidden phrasings without qualifiers:**

- "Model X is better than model Y" — say "model X passed N/152 tasks at
  k=<k>, temperature=<t>, judged by <model or self>, tasks@<commit>; model Y
  passed M/152 under the same conditions." Comparisons across different k,
  temperature, or judge are comparing experimental conditions, not models
  (`llm-eval-reference` §2, "the cardinal comparison trap").
- Any claim of "state of the art" or ranking against external published
  leaderboards — this benchmark was never validated against, or intended to
  correlate with, any external ranking.
- "Novel evaluation methodology" or "first benchmark to..." unqualified —
  check §2 first; most claims here are "novel integration," not "novel
  technique."

**Contamination caveat — REQUIRED on every public claim involving original
(non-`agent_*`, non-reworked) tasks:** the task content derives from a
benchmark public on GitHub since ~2024; any model with a later training
cutoff may have seen the tasks, prompts, or expected answers verbatim.
High scores on unmodified original tasks are an upper bound on capability,
not proof of it — they may reflect memorization. This is theory, not
framework code, so the full mechanism and mitigations live in
`llm-eval-reference` §7 ("Contamination & memorization") — link it, don't
re-derive it. The practical rule for a publish-facing writeup: name which
tasks are original-Carlini vs reworked/derivative vs `agent_*` (v2-specific,
lower contamination risk since they didn't exist in the public corpus before
this fork), and don't claim a score "proves" capability on the original set
without that breakdown.

---

## 4. Reproducibility checklist (run before publishing)

Record every fact below and how you captured it. Where the repo does not
provide something, that is stated honestly as OPEN, not silently omitted.

| # | Fact | Capture command |
|---|---|---|
| 1 | Repo commit at run time | `git rev-parse HEAD` |
| 2 | Task set commit/state (usually same repo, but note if tasks were edited mid-campaign) | `git log -1 --format=%H -- tasks/` |
| 3 | Config used, secrets stripped | `python3 -c "import yaml,json; c=yaml.safe_load(open('config.yaml')); c.pop('api_key',None); [m.pop('api_key',None) for m in c.get('models',[])]; print(json.dumps(c, indent=2))"` — manually confirm no `api_key` survives before sharing output |
| 4 | Run's actual stored config (model, hparams, eval_model, attempts, thinking) | `sqlite3 'file:results/bench.db?mode=ro' "SELECT id, model, eval_model, attempts, config FROM runs WHERE id=<RUN>;"` — this is ground truth over the yaml file, since `hparams_override` and per-run `eval_model`/`thinking` can differ from `config.yaml` defaults |
| 5 | Task fingerprint list for the run (proves which task version each attempt used) | `sqlite3 'file:results/bench.db?mode=ro' "SELECT DISTINCT task, fingerprint FROM attempts WHERE run_id=<RUN> ORDER BY task;"` — no dedicated API/CLI for this exists; this raw query is the mechanism (cross-ref `bench-diagnostics-and-tooling` for more query patterns) |
| 6 | Per-task pass/fail matrix + pass@k | `python3 .claude/skills/bench-diagnostics-and-tooling/scripts/pass_rates.py --run <RUN>` (owned by `bench-diagnostics-and-tooling`, don't duplicate its scripts here) |
| 7 | Sandbox image state | `docker image inspect llm-benchmark-image --format '{{.Id}} {{.Created}}'` (or `podman image inspect` on podman backend) — record alongside the `Dockerfile`'s git blob hash (`git log -1 --format=%H -- Dockerfile`) since the image is built lazily and may predate the current Dockerfile |
| 8 | Judge identity | From row in #4 (`eval_model` column); if null, state "self-judged by <model>" explicitly in the writeup |

**What this system does NOT give you — label these OPEN in any writeup, do
not imply they're solved:**

- **No seed control.** `bench/llm/client.py` passes `hparams` through
  verbatim to the API; a `seed` key works only if the target server honors
  it (most OpenAI-compatible local servers do not guarantee determinism even
  with a seed). There is no framework-level seed pinning or verification.
- **No model snapshot pinning.** Config records a model *id* (e.g.
  `Qwen/Qwen3.6-27B`) and an `api_base`, not a weights hash or served
  revision. A remote/hosted endpoint can change what it serves under the
  same id without this framework noticing.
- **Judge nondeterminism.** The judge model samples too (§3, `eval_model`);
  the same answer can pass one attempt and fail the next. There is no
  judge-side temperature-0 enforcement or majority-vote judging built in.
- **Contamination is unmitigated at the framework level** — it's a content
  problem (§3), not something code can detect or fix.

These are open problems, not oversights to paper over — link
`bench-research-frontier` for anyone considering work on closing them (e.g.
seed-forcing where supported, snapshot-hash recording, judge ensembling).

---

## 5. Docs of record

**What exists (verified 2026-07-03):**

- `README.md` — the current public-facing doc. Verified `## ` heading list
  at time of writing (`grep -n "^## " README.md`): Quick start, What you can
  do, CLI, Configuration (config.yaml), Writing a task (with "Agentic
  (Claude-Code style) tasks" and "Reliability" as `###` subsections),
  Architecture, License. If you add or reorder sections, that's a docs
  change — see below.
- `CLAUDE.md` — repo instructions/contract for AI agents working in this
  codebase (environment, rules, non-negotiables). Not user-facing.
- `legacy/README.old.md`, `legacy/ARCHITECTURE.md` — frozen v1 docs, never
  edited (`CLAUDE.md` rule enforced by `bench-change-control`). Use them only
  as historical source-of-truth for upstream lineage and disclaimers (§1);
  never update them even if they describe behavior v2 has changed.
- `.claude/skills/` — this skill and its siblings (listed in the table at
  the top). Together they are the operational and positioning documentation
  for the repo; each owns one topic ("one home per fact" —
  `bench-change-control` §(e)).
- `config.example.yaml` — the documented config template; must stay in sync
  with `bench/config.py` (enforced by `bench-change-control` §(c) and
  `bench-config-and-flags`).

**Maintenance rules:**

1. **README changes are a docs class change** — low ceremony but "keep
   claims true" (`bench-change-control` §(e)). Before merging a README edit
   that adds a feature claim, verify it against code the same way this
   skill's §2 table does; don't let aspirational copy in.
2. **Keep quick-start verified.** The `uv venv` / `pip install` / `cp
   config.example.yaml` / `python -m bench serve` sequence in the README is
   a claim like any other — if setup steps change (verified via
   `bench-build-and-env`), the README changes in the same commit, not later.
3. **Present tense for what works; explicit "planned" for what doesn't
   exist yet.** Never document an aspiration as a shipped feature. If a
   feature is mid-implementation, either leave it out of `README.md`
   entirely or mark it "planned" — do not describe partial or in-progress
   functionality using the same declarative present tense as shipped
   features.
4. **Don't duplicate a sibling skill's charter.** If a fact belongs to
   `llm-eval-reference` (eval theory), `bench-diagnostics-and-tooling`
   (how to query results), or `bench-change-control` (what gates a merge),
   link it, don't restate it. This skill's own content is deliberately thin
   on mechanism and thick on "what may I claim, and what must accompany the
   claim."

---

## 6. Writing house style (for this skill and anything it governs)

- Short sentences, imperative mood ("Record the commit hash," not "The
  commit hash should be recorded").
- Every command shown must be one you could actually run from the repo root
  — verify before writing it down, the same way this file's own commands
  were verified (see Provenance below).
- Date-stamp any volatile number (task count, commit hash, framework test
  count) in-line, e.g. "152 tasks (2026-07-03, `python -m bench list-tasks`)"
  — a bare number ages into a lie the moment the repo changes.
- Tables and checklists over prose paragraphs wherever there's more than
  three items — this is a reference document, optimized for scanning under
  publish-deadline pressure, not for narrative reading.
- Define jargon once, at first use, then use the term bare. If you need the
  definition again, that's a sign the fact belongs in `llm-eval-reference`
  instead of being re-explained here.

---

## Provenance and maintenance

Written 2026-07-03. Every fact above was verified directly against this
working tree on that date:

- Fork lineage, GPL v3 / Apache 2.0 licensing, "derives from Nicholas
  Carlini's..." — `README.md` (License section), `LICENSE`,
  `legacy/README.old.md` (License section, copyright notice).
- Upstream disclaimer quotes — `legacy/README.old.md`, "What this is not"
  and "I want to cite this in an academic paper" sections, quoted verbatim
  above.
- v1 vs v2 architecture delta — `legacy/ARCHITECTURE.md` (main.py / pickle /
  HTML-report v1 flow) vs `README.md` Architecture section (`bench/` FastAPI
  + SQLite + SSE v2 flow).
- v2 rewrite commit and current HEAD — `git log --oneline`: `426f2f1
  Rewrite as live web-app benchmark (v2)`; current `HEAD` = `88632a9`
  (2026-07-02), two commits ahead (`dadb377` agentic+429backoff,
  `88632a9` task-sync+thinking+tests).
- Task count — `python -m bench list-tasks` reports "Registry: 152 tasks
  from tasks (0 module errors)" (152 discovered `Test*` pipelines across
  ~128 files under `tasks/`, per `bench-change-control`'s provenance note).
- Pause/resume, task-sync/fingerprint, compare, AgentRun, thinking-mode
  mechanics — read directly from `bench/runner.py`, `bench/registry.py`
  (`_fingerprint_source`), `bench/store.py` (`compare`, `run_summary`),
  `bench/core/nodes.py` (`AgentRun` at line 630), `bench/web/app.py`
  (`thinking` field, `/api/compare`), cross-checked against
  `bench-architecture-contract`, `bench-change-control`,
  `llm-eval-reference`, and `bench-diagnostics-and-tooling`, which had
  already independently verified overlapping facts as of the same date.
- `eval_model: null` = self-judging — `bench/config.py` (`eval_model: str |
  None = None`), `config.example.yaml` (`eval_model: null # ... null = the
  model under test judges itself`), confirmed in `llm-eval-reference` §4.
- No seed/snapshot pinning — `bench/llm/client.py` hparams passthrough
  (`payload.update(self.hparams)`, no seed-specific handling); `config.yaml`
  schema has no snapshot/revision field alongside `model:`/`api_base:`.

Re-verify before reusing any claim in this file:

```bash
# task count (must match §"Provenance" and any number quoted in a public writeup)
python -m bench list-tasks 2>&1 | tail -1

# current commit / lineage
git rev-parse HEAD && git log --oneline | grep 426f2f1

# self-judging default still the default
grep -n "eval_model" config.example.yaml bench/config.py

# pause/resume/never-re-run-completed still true
grep -n "def pause\|def resume\|paused" bench/runner.py

# fingerprint mechanism unchanged
grep -n "_fingerprint_source" -A 5 bench/registry.py

# compare() still ignores fingerprints (don't oversell it as sync-aware)
grep -n "def compare" -A 20 bench/store.py

# AgentRun still outcome-scored, not trajectory-scored
grep -n "class AgentRun" -A 10 bench/core/nodes.py

# README section list unchanged (re-copy §5's list if headings changed)
grep -n "^## " README.md

# upstream disclaimer text unchanged (legacy/ is frozen, but re-check after any legacy/ incident)
grep -n "not meant to try to rigorously evaluate" legacy/README.old.md
```

If any command's output contradicts a claim in this file, the code and
`legacy/` docs win — update this skill, don't patch over the discrepancy in
a published writeup.

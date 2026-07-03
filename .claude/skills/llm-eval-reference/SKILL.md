---
name: llm-eval-reference
description: >
  LLM-evaluation domain knowledge as it applies to this benchmark. Load when
  reasoning about pass@k or attempts-per-task, LLM-as-judge reliability and
  bias, sampling parameters (temperature, top-p, max_tokens), thinking/reasoning
  modes (enable_thinking, <think> tags, reasoning_content), benchmark
  contamination and memorization, task saturation, agentic/tool-use evaluation,
  or when interpreting benchmark scores and comparing runs. Also load before
  explaining evaluation concepts to someone unfamiliar with LLM benchmarking.
---

# LLM evaluation reference (as it applies to this repo)

This is the domain-theory pack for the benchmark: the LLM-evaluation concepts a
mid-level engineer typically has not met, each tied to where it lives in this
codebase. It explains *what things mean and why they matter here*. It does not
give operational procedures.

## When NOT to use this skill

- **How the runner/pipeline machinery works** (threads, Context, sandbox
  lifecycle) → `bench-architecture-contract`.
- **Exact config keys and flags** → `bench-config-and-flags`.
- **How to write or fix a checker/task** → `bench-task-authoring`.
- **Statistics procedures** (confidence intervals, comparing runs numerically)
  → `bench-analysis-toolkit`; this skill gives you the concepts, that one gives
  the recipes.
- **Debugging a failing attempt** → `bench-debugging-playbook` /
  `bench-diagnostics-and-tooling`.
- **Past incidents and their fixes** → `bench-failure-archaeology`.
- **Running/operating the app** → `bench-run-and-operate`, `bench-build-and-env`.

---

## 1. Vocabulary

Every term below is used throughout the repo and the sibling skills. Anchors
are verified against the code as of the provenance date.

| Term | One-sentence definition | Repo anchor |
|---|---|---|
| **Task** | One benchmark problem: a prompt plus an automated check, defined as a `Test*` pipeline in a `tasks/*.py` module. | `bench/registry.py` (`TaskDef`), `tasks/` (152 tasks per `python -m bench list-tasks`) |
| **Pipeline** | The chain of nodes (`>>`, `&`, `\|`, `~`) that turns a prompt into a pass/fail verdict. | `bench/core/nodes.py` (`ThenNode`, `run_pipeline`) |
| **Node** | One immutable stage of a pipeline (query the model, extract code, run it, evaluate output). | `bench/core/nodes.py` (`Node` base class) |
| **Attempt** | One independent execution of one task's pipeline against the model; the unit of work and of DB storage. | `bench/store.py` (`attempts` table), `bench/runner.py` (`_run_attempt`) |
| **Run** | A batch: (model, hparams, task selection, k attempts per task), executed by the thread-pool runner. | `bench/runner.py` (`create_run`), `runs` table in `bench/store.py` |
| **Evaluator** | A deterministic or executable node that emits the pass/fail signal (truthy/falsy). | `bench/core/nodes.py` "Evaluators" section (`SubstringEvaluator` etc.) |
| **Judge** | An LLM asked to grade another LLM's answer; here a second `LLMRun` with `llm=EVAL_LLM` followed by a `SubstringEvaluator("student passes")`. | `bench/core/nodes.py` (`LLMRun(check_prompt, llm=EVAL_LLM)`), e.g. `tasks/baking_help.py` |
| **pass@k** | The probability (here: observed fact) that at least one of k independent attempts passes. | UI "attempts"; `defaults.attempts` in `config.example.yaml`; aggregation in `bench/store.py` (`passed_tasks` = `COUNT(DISTINCT task) ... status='passed'`) |
| **Sampling temperature** | Scales the randomness of token selection: 0 ≈ deterministic-ish greedy decoding, higher = more diverse outputs. | Per-model `hparams: {temperature: 0.7}` in `config.yaml`; passed through verbatim by `bench/llm/client.py` (`payload.update(self.hparams)`) |
| **top-p (nucleus sampling)** | Restricts sampling to the smallest token set whose cumulative probability ≥ p; another diversity dial. | Any `hparams` key passes through `bench/llm/client.py` untouched — put `top_p` next to `temperature` |
| **max_tokens** | Hard cap on completion length; hitting it truncates the answer mid-sentence (or mid-thought). | `hparams.max_tokens` in `config.yaml`; per-call override in `ChatModel.chat(max_tokens=...)` (`bench/llm/client.py`) |
| **Thinking / reasoning tokens** | Extra "scratchpad" text some models emit before the answer (`<think>...</think>`, Harmony analysis channels, or a separate `reasoning_content` field). | `bench/core/extract.py` (`strip_thinking`), `bench/llm/client.py` (`reasoning_content` fallback), `bench/runner.py` (`_thinking_override`) |
| **System prompt** | A message with `role: system` prepended to every conversation to set model behavior. | `system_prompt` in `config.yaml`; `ChatModel._build_messages` in `bench/llm/client.py` |
| **Agentic / tool-use loop** | The model acts over multiple turns, calling tools (bash, file edits) and observing results, instead of answering once. | `bench/core/agent.py` (`run_agent`), `AgentRun` node in `bench/core/nodes.py` |
| **Contamination** | Benchmark problems (or their answers) present in a model's training data, inflating scores via memorization. | No code anchor — a property of the *tasks*: they derive from Carlini's public 2024 benchmark (see §7) |
| **Saturation** | A task (or whole benchmark) that essentially all current models pass, so it no longer discriminates. | Visible in `bench/store.py` `compare()` output / the Compare page (see §8) |

---

## 2. pass@k

**Definition.** pass@k = the probability that at least one of k independent
samples from the model solves the task. In research papers this is often
*estimated* from n > k samples with an unbiased combinatorial formula; **this
repo does the simpler literal thing**: it runs exactly k attempts and reports
whether any passed.

**Where it happens here.** There is no aggregation function named "pass@k".
The semantics fall out of two places, both verified:

- Per attempt: `run_pipeline()` at the bottom of `bench/core/nodes.py` returns
  `True` if *any candidate path* through the pipeline yields truthy (extractors
  fan out multiple code-block candidates; one success suffices).
- Per task: `bench/store.py` — `list_runs()` computes `passed_tasks` as
  `COUNT(DISTINCT task)` over attempts with `status='passed'`, i.e. **a task
  counts as passed if any of its k attempts passed** (any-of-k). `run_summary()`
  and `compare()` expose the raw per-task passed/total counts so you can also
  read pass rate per task.

k is set per run as "attempts" (`defaults.attempts` in `config.yaml`, override
in the UI / `create_run(attempts=...)` in `bench/runner.py`).

**Why k > 1 matters.** With temperature > 0 the model is stochastic: the same
prompt yields different completions. A task a model solves 40% of the time will
look like a coin flip at k=1; at k=5 the any-of pass probability is
1 − 0.6⁵ ≈ 92%. Multiple attempts turn a noisy binary reading into a
capability measurement, and the per-attempt pass *rate* (passed/total in
`run_summary`) tells you *how reliably* the model solves it, which any-of-k
alone hides.

**The cardinal comparison trap.** pass@1 and pass@5 are different metrics.
Never compare a k=1 run against a k=5 run and conclude the second model is
better — the second got five lottery tickets. In this repo the run's `attempts`
value is stored on the run row (`runs.attempts`) and shown on the Compare page;
check it before drawing conclusions across runs. Same trap in miniature:
comparing runs with different `temperature` or `max_tokens` (both live in
`hparams` and `hparams_override` in the run config JSON) is comparing different
experimental conditions, not different models.

**Temperature × pass@k interaction.** Higher temperature lowers pass@1 (more
chances to derail) but often *raises* pass@k for large k (more diverse
attempts explore more solution paths). Temperature 0 makes all k attempts
near-identical, so k > 1 buys almost nothing — if you run k=5 at temperature 0
you are mostly measuring infrastructure flakiness. Sampling params live in
`config.yaml` `hparams` and can be overridden per run (`hparams_override` in
`bench/runner.py:create_run`, deep-merged by `_deep_merge`).

---

## 3. Checker taxonomy

"Checker" = the evaluator tail of a pipeline. All class names below are real
and live in `bench/core/nodes.py`, exported via `bench/dsl.py`. Ordered from
most to least reliable:

| Tier | Nodes | How it decides | Typical failure mode |
|---|---|---|---|
| 1. Deterministic string/structure match | `SubstringEvaluator`, `EqualEvaluator`, `RegexEvaluator`, `ContainsIntEvaluator`, `JSONSubsetEvaluator` | Pure function of the text: substring (with unicode normalization via `extract.normalize_for_comparison`), equality, regex, integer presence, recursive JSON-subset containment. | **False fails** from formatting the checker didn't anticipate (markdown wrapping, unicode variants, "1,000" vs "1000"); **false passes** when the expected substring is guessable or appears in an explanation of a *wrong* answer. |
| 2. Executable check | `PythonRun`/`CRun`/`CppRun`/`RustRun`/`SwiftRun`/`BashRun`/`SQLRun` + a tier-1 evaluator on their stdout; `PyEvaluator` (checker function in the container printing `final: True`); helpers `make_python_test` etc. in `bench/dsl.py` | Actually runs the model's code in the sandbox and asserts on behavior. | Environment drift (missing package in the `Dockerfile` image), timeouts, under-specified tests that wrong code still passes, extraction picking the wrong code block upstream (`ExtractCode` ranks candidates heuristically). |
| 3. LLM-as-judge | `LLMRun(judge_prompt, llm=EVAL_LLM) >> SubstringEvaluator("student passes")`; vision variant `LLMVisionRun` | Another LLM reads the answer and is asked to say "The student passes" or "The student fails". | Everything in §4: bias, nondeterminism, prompt-following failures, and the judge's own thinking tokens leaking into the verdict text. |

**Reliability ordering: deterministic > executable > judge.** Prefer the
highest tier the task allows; use `&` to combine an executable check with a
judge when you need both behavior and explanation quality (see
`tasks/rust_parallel_wordcount.py` for a real `&` combination).

**Why false verdicts are the cardinal sin.** A benchmark exists to produce
trustworthy bits. A *false pass* silently inflates a model and, worse,
saturates the task (§8); a *false fail* makes every run pay for a checker bug
and poisons cross-model comparisons in a correlated way (all models fail the
same broken check, or one model's output style trips it and another's
doesn't — which looks exactly like a capability difference). Noise from model
stochasticity averages out over attempts; checker bias does not. Building
checkers that avoid this is `bench-task-authoring`'s territory; recognizing
the symptoms is §8 and `bench-diagnostics-and-tooling`.

Note this repo's pipelines are *lenient by construction*: extractors yield
multiple candidates and `run_pipeline` passes if any path succeeds. That design
trades a small false-pass risk for a large reduction in false fails caused by
answer formatting — a deliberate choice, because formatting-induced false fails
were historically the dominant error class (see `bench-failure-archaeology`).

---

## 4. LLM-as-judge

**How this repo wires the judge.** Verified chain:

- `defaults.eval_model` in `config.yaml` names the judge model; `null` means
  **the model under test judges itself** (`bench/runner.py:create_run` falls
  back to `self.config.defaults.eval_model`; `_build_models` sets
  `ctl.models["eval"] = ctl.models["main"]` when unset or identical; per-run
  override exists via `eval_model` on run creation).
- Task pipelines reach it with `LLMRun(prompt, llm=EVAL_LLM)`
  (`EVAL_LLM = "eval_llm"` in `bench/core/context.py`; `Context.eval_llm`
  aliases `Context.llm` when no separate judge is configured).
- Judge prompts embed the answer via the `<A>` placeholder; for judge calls the
  repo additionally appends a normalized, fenced "student answer" block plus an
  extracted final-answer candidate (`_augment_judge_prompt` /
  `_format_judge_context` in `bench/core/nodes.py`) so the judge is not
  confused by thinking remnants or formatting.
- The verdict is read by a plain `SubstringEvaluator("student passes")` on the
  judge's reply — the judge is prompted to say "The student passes" / "The
  student fails".

**Known judge biases** (textbook-level, uncontroversial; assume all apply to
whatever judge model you configure):

- **Position bias** — in A/B comparisons, judges favor an answer by its
  position. This repo's judges grade single answers, so this mostly matters if
  you ever add pairwise tasks.
- **Verbosity bias** — longer, more elaborate answers get graded more
  favorably at equal correctness.
- **Self-preference** — a model grades its own outputs (and its family's style)
  leniently. Directly relevant here because `eval_model: null` *is*
  self-judging: expect a systematic upward bias vs. an independent judge, and
  never compare a self-judged run against an independently-judged run.
- **Leniency / sycophancy drift** — judges err toward "pass" on borderline or
  confidently-worded answers; a plausible-sounding wrong explanation often
  passes.
- **Nondeterminism** — the judge samples too; the same answer can pass one
  attempt and fail the next. The judge inherits the eval model's `hparams`
  (there is no separate judge temperature knob in this repo).

**Mitigation rules of thumb, as applied here:**

1. Prefer tiers 1–2 (§3); use a judge only for genuinely open-ended quality
   ("is this explanation correct?").
2. Configure a *fixed, strong, independent* `eval_model` for any run whose
   numbers you intend to keep — and hold it constant across every run you
   compare. Changing the judge changes the ruler.
3. Make the judge's job binary and phrase-anchored (this repo's "student
   passes" convention) rather than numeric scoring — coarse verdicts are far
   more stable than 1–10 scales.
4. Give the judge the criteria, not just the answer (the repo's judge prompts
   spell out what counts as passing; keep doing that in new tasks).
5. When a judge task's results look off, read the judge's actual reply in the
   attempt step view before blaming the model — misgraded attempts are a
   checker bug (§3), and the step log records every judge call
   (`LLM[eval]` steps via `bench/core/context.py:LLMHandle`).

---

## 5. Thinking / reasoning models

**What thinking tokens are.** Reasoning-tuned models (Qwen3 family, DeepSeek-R1
style, gpt-oss/Harmony) emit an internal chain of thought before the final
answer. Depending on server and template it arrives as inline `<think>...</think>`
text, Harmony `<|channel|>analysis` segments, or a separate
`reasoning_content` field in the API response. Thinking usually *improves*
correctness on hard tasks at the cost of many extra completion tokens and
latency.

**How this repo toggles it (verified).** The UI's thinking selector
(`thinking: bool | None` in `bench/web/app.py`'s run schema) flows into
`bench/runner.py:_thinking_override`, which deep-merges

```
{"extra_body": {"chat_template_kwargs": {"enable_thinking": <bool>}}}
```

into the model's hparams. That is vLLM's Qwen3-style chat-template switch;
`_deep_merge` exists precisely so the toggle doesn't wipe sibling keys like a
configured `thinking_budget` (`config.example.yaml` shows
`extra_body.chat_template_kwargs.thinking_budget`). Models that don't know the
kwarg ignore it. `None` means "model default". Tested in
`framework_tests/test_sync.py` (merge preserves siblings, override recorded in
run config).

**Why raw thinking output breaks extraction.** Downstream nodes assume the
model's text is the *answer*. Thinking blocks are full of candidate code
snippets, rejected approaches, and phrases like "the student passes" uttered
hypothetically — poison for `ExtractCode`, `SubstringEvaluator`, and judges
alike. Two defenses are wired in, both verified:

- `bench/core/extract.py:strip_thinking` removes `<think>` blocks (and
  variants), Harmony analysis channels, and handles the truncation case where
  a think tag opens but never closes. `LLMRun` applies it by default
  (`strip_think=True`), as does `LLMConversation`.
- `bench/llm/client.py` falls back to `reasoning_content` when `content` is
  empty — the "model thought so long there was no answer" case — so the
  pipeline sees *something* rather than an empty string.

The historical incident where unstripped thinking output corrupted results —
and the truncation variant (thinking consuming the whole `max_tokens` budget
so the answer never starts) — is documented in `bench-failure-archaeology`;
read it before touching `strip_thinking` or the client fallback.

**max_tokens implications.** Thinking tokens count against `max_tokens`. A
budget that is generous for a no-think run (e.g. 8192 in
`config.example.yaml`) can be tight with thinking enabled: the model burns
most of it reasoning, the answer truncates, extraction fails, and the failure
is *silent* — it looks like the model couldn't solve the task. When comparing
thinking vs no-think runs (the README's intended A/B), keep `max_tokens` high
enough that thinking runs aren't budget-limited, or you're measuring the
budget, not the reasoning.

---

## 6. OpenAI-compatible API essentials

The entire model interface is one file: `bench/llm/client.py` (`ChatModel`).
Facts below are read from that file.

- **Endpoint & shape.** One synchronous `httpx` POST to `/chat/completions`
  under the model's `api_base`, payload `{"model": model_id, "messages": [...]}`.
  Messages are built by `_build_messages`: optional system prompt, then strict
  user/assistant alternation from either a string or a list (even index = user).
  This "OpenAI-compatible" shape is why vLLM, llama.cpp server, ollama `/v1`,
  OpenRouter, and OpenAI itself all work unmodified.
- **hparams passthrough.** `payload.update(self.hparams)` — every key under a
  model's `hparams:` in `config.yaml` lands in the request body verbatim
  (temperature, top_p, max_tokens, seed, anything the server accepts).
- **extra_body.** In the OpenAI Python SDK, `extra_body` is the escape hatch
  for non-standard fields. This repo doesn't use the SDK, so there is no
  special handling: an `extra_body:` dict in hparams is simply sent as a
  top-level `extra_body` key, which **vLLM** reads for server-specific options
  like `chat_template_kwargs` (§5). Non-vLLM servers ignore or reject it.
- **JSON mode & images.** `json_mode=True` sends
  `response_format: {"type": "json_object"}`; images are inlined as base64
  `image_url` parts (used by `LLMVisionRun`).
- **Retries (exact params).** Retryable statuses: 408, 409, 425, 429, 500,
  502, 503, 504, plus connection-level `httpx.HTTPError`. Full-jitter
  exponential backoff: delay = `uniform(0, min(2.0 · 2**n, 120.0))` seconds,
  honoring a `Retry-After` header (delta-seconds or HTTP-date) when present;
  `MAX_RETRIES = 8` (9 total tries); request timeout 1800 s
  (`DEFAULT_TIMEOUT`, per-model `timeout:` override). Practical upshot: a
  429-storming server makes runs *slow*, not *failed* — if you see `error`
  attempts citing HTTP errors, the server was down hard, not merely busy.
- **Why 429 handling matters for benchmarks.** Attempts run concurrently
  (`concurrency` per run); without honest backoff, load-induced failures would
  concentrate in whichever run is executing, biasing scores against it.
  Infrastructure errors must never be recorded as model failures — that is why
  attempt status distinguishes `error` from `failed`
  (`bench/store.py` schema comment: queued | running | passed | failed |
  error | skipped | interrupted) and why `run_summary` counts them separately.
- **Token accounting.** The `usage` block (prompt/completion tokens) is
  captured per call, accumulated per attempt
  (`bench/core/context.py:add_usage`), stored on the attempt row, and summed in
  `run_summary` — your cost/latency ground truth.

---

## 7. Contamination & memorization

**The mechanism.** LLMs train on web-scale scrapes including GitHub. Any
benchmark whose tasks and checkers are public will, over time, appear in
training corpora; models then reproduce memorized solutions rather than
solving. The score measures recall, not capability. This is uncontroversial
and affects every long-lived public benchmark.

**What it means for this fork specifically.** The task content derives from
Nicholas Carlini's `yet-another-applied-llm-benchmark`, public on GitHub since
early 2024 (README and LICENSE here acknowledge the derivation). Assume any
model with a post-2024 training cutoff *may* have seen the original tasks,
prompts, and expected answers. Consequences:

- **High scores on original tasks are an upper bound, not proof.** A model
  acing `tasks/` items that match upstream verbatim may be recalling them.
  Contamination is task-level, not benchmark-level: renamed/reworked tasks
  (e.g. `find_bug_in_paper_improved.py` style derivatives) and genuinely new
  tasks (the `agent_*` family is v2-specific) carry less risk.
- **Cross-model comparison partially survives contamination** (both models had
  the same opportunity to memorize) — but not fully, since training corpora
  and cutoffs differ. Treat small deltas on old public tasks with suspicion.
- **Discrimination decays.** Contamination is one driver of saturation (§8):
  a task everyone passes may be easy *or* memorized; you cannot tell from the
  pass rate alone. One tell: a model reproducing the expected answer's exact
  wording or the checker's magic string without performing the work.
- **The fix is content work, not framework work:** perturbing, rewriting, and
  replacing leaked tasks. That effort — which tasks to prioritize and how to
  vet replacements — is `bench-quality-campaign`'s charter; positioning claims
  you can honestly make about the benchmark live in
  `bench-positioning-and-reproducibility`.

Also keep the *benchmark's own outputs* from becoming contamination: publishing
tasks together with reference solutions is what leaked the originals. This
repo's checkers embed expected answers in `tasks/*.py` — anything pushed to a
public remote should be assumed future training data.

---

## 8. Saturation & difficulty (concepts only)

A benchmark discriminates only in the middle of its difficulty range. Two
degenerate signatures to recognize on the Compare page
(`bench/store.py:compare`, per-task passed/done/total across runs):

- **Saturated task:** near-100% pass across every model, including weak ones,
  at k=1. It contributes no signal, only score compression at the top (all
  models bunch near the ceiling, so real capability differences shrink into
  noise). Causes: genuinely easy, memorized (§7), or a checker that
  false-passes (§3). A saturated *benchmark* is one where headline scores of
  distinguishable models are statistically indistinguishable.
- **Broken (floor) task:** ~0% across every model, including strong ones.
  Before concluding "too hard", suspect in order: checker bug (false fails),
  environment gap in the sandbox image, extraction failure on the answer
  format, `max_tokens` truncation (§5). A task no model ever passes also
  contributes no signal — and if it's broken it silently taxes every run's
  wall-clock and token budget.
- Related reading of the same numbers: high *variance* across attempts of one
  task (pass rate near 0.5 at k>3) means the task measures reliability — a
  legitimate and interesting middle ground, not a defect. And a task where
  models differ (one passes always, another never) is your highest-signal
  item; protect it from churn.

The concepts stop here. Detection procedures (queries over `results/bench.db`,
per-task pass-rate matrices, flagging thresholds) live in
`bench-analysis-toolkit`; investigating *why* a specific task hit floor or
ceiling is `bench-diagnostics-and-tooling` + `bench-debugging-playbook`;
deciding what to do with the task is `bench-quality-campaign`.

---

## 9. Agentic evaluation basics

**Outcome vs trajectory scoring.** An agentic task can be graded on the
*trajectory* (did the agent take sensible steps?) or the *outcome* (is the
world in the desired end state?). Outcome scoring is more objective and is
what this repo does — verified in `bench/core/agent.py`'s module docstring and
design: `AgentRun` returns only a transcript summary; the verdict comes from a
*following* node inspecting the sandbox workspace (e.g.
`Setup(...) >> "goal" >> AgentRun(max_turns=16) >> PyEvaluator(tests_now_pass)`
— see the `tasks/agent_*.py` family). The trajectory is still fully recorded
(every turn and tool observation is a step), so you can read it when debugging;
you just don't score it.

**The loop (verified in `bench/core/agent.py`).** `AgentRun` (node in
`bench/core/nodes.py`) calls `run_agent`: the model gets a tool manual
(`TOOLS_DOC`) plus the goal, then loops up to `max_turns` (default
`DEFAULT_MAX_TURNS = 18`). Each turn it must reply with exactly one fenced
json block `{"tool": ..., "args": ...}` — a deliberately portable
JSON-in-a-block protocol instead of provider function-calling APIs, so any
OpenAI-compatible local server works. Tools: `bash`, `read_file`,
`write_file`, `edit_file`, `list_files`, `finish`. Observations are truncated
to `OBS_LIMIT = 6000` chars before being fed back; unparseable replies get an
error observation and cost a turn.

**Why reproducibility is harder than single-shot.** Verified structurally,
not just theoretically:

- **Compounding stochasticity.** A single-shot task samples once; an agent
  samples up to 18 times, and each sampled action changes the state the next
  sample conditions on. Small temperature effects compound into divergent
  trajectories — expect higher attempt-to-attempt variance, and size k
  accordingly (§2).
- **Stateful environment.** The sandbox container accumulates the agent's own
  side effects (`sandbox.ensure_started()`, one container per attempt —
  isolation between attempts is guaranteed, determinism within one is not:
  `bash` can hit the network when `sandbox.network: true`, timestamps differ,
  etc.).
- **Budget cliffs.** `max_turns` and `OBS_LIMIT` are part of the measured
  system: an agent that solves the task in 19 turns scores identically to one
  that never would. When comparing models on `agent_*` tasks, hold these
  constants fixed, same as temperature.
- **Protocol tax.** A model can fail purely at emitting valid tool-call JSON —
  a real (and interesting) capability, but distinguish it from task failure by
  reading the `agent:parse_error` steps in the attempt view.

The agent loop's contract is pinned by `framework_tests/test_agent.py` and
`framework_tests/test_agent_edge.py` (run with
`python -m pytest framework_tests/` — no GPU or docker; uses the dummy model
and FakeSandbox). Read those before changing loop semantics.

---

## Provenance and maintenance

Written 2026-07-03 against the repo at that date. All repo anchors (file
paths, class names, config keys, constants) were verified by reading the code;
general evaluation theory (judge biases, contamination mechanics,
temperature/pass@k interaction, saturation) is standard field knowledge stated
without citations by design.

Re-verify the load-bearing anchors before trusting details after major
refactors:

```bash
# pass@k semantics: any-of-k aggregation + attempts config
grep -n "passed_tasks\|COUNT(DISTINCT task)" bench/store.py
grep -n "attempts" config.example.yaml

# evaluator class inventory
grep -n "^class .*Evaluator\|^class .*Run\|^class Extract" bench/core/nodes.py

# judge wiring
grep -n "eval_model" bench/config.py bench/runner.py
grep -rn "llm=EVAL_LLM" tasks/ | head

# thinking-mode plumbing
grep -n "enable_thinking\|chat_template_kwargs" bench/runner.py
grep -n "strip_thinking\|reasoning_content" bench/core/extract.py bench/llm/client.py

# client retry params
grep -n "RETRY_BASE\|RETRY_CAP\|MAX_RETRIES\|DEFAULT_TIMEOUT\|RETRYABLE_STATUS" bench/llm/client.py

# agent loop constants
grep -n "DEFAULT_MAX_TURNS\|OBS_LIMIT\|TOOLS_DOC" bench/core/agent.py

# task count and framework health
python -m bench list-tasks | wc -l          # 152 at time of writing
python -m pytest framework_tests/ -q
```

If any command's output contradicts this file, the code wins — update this
skill.

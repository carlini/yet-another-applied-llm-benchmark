---
name: bench-config-and-flags
description: >
  Catalog of every configuration axis of the applied LLM benchmark: all
  config.yaml keys (models[], defaults, sandbox, system_prompt, db_path) with
  code-verified defaults, every CLI flag of `python -m bench serve|run|list-tasks`,
  per-run web API options (attempts, concurrency, thinking toggle, eval_model,
  task/tag selection), and the precedence chain between them. Load this when
  editing config.yaml, adding a model, changing attempts/concurrency/sandbox
  settings, adding a new config key, wiring hparams/extra_body/enable_thinking,
  or wondering what a config key does or where a default comes from.
---

# bench-config-and-flags

Every knob the benchmark accepts, verified against the parsing code — not just
the example file. Source of truth files:

| Concern | File |
|---|---|
| config.yaml parsing, defaults | `bench/config.py` |
| model spec consumption, hparams passthrough | `bench/llm/client.py` (`build_model`, `ChatModel.chat`) |
| dummy provider | `bench/llm/dummy.py` |
| CLI flags | `bench/__main__.py` |
| per-run API params, live patch | `bench/web/app.py` (`NewRun`, `Patch`) |
| hparams/thinking merge, run creation | `bench/runner.py` (`_deep_merge`, `_thinking_override`, `create_run`, `_build_models`) |
| sandbox settings consumption | `bench/core/sandbox.py` |
| annotated example | `config.example.yaml` |
| config tests | `framework_tests/test_config.py` |

Jargon, defined once:

- **hparams** — a free-form dict per model that is copied verbatim into the
  `POST /chat/completions` JSON body (sampling params like `temperature`,
  `max_tokens`, plus anything else the server accepts).
- **thinking toggle** — a per-run tri-state (`null`/`true`/`false`) that, when
  set, injects `extra_body.chat_template_kwargs.enable_thinking` into hparams
  (vLLM Qwen3-style reasoning switch).
- **pass@k** — a task counts as passed if any of its k attempts passes;
  `attempts` is that k.

## When NOT to use this skill

- First-time setup, installing deps, building the sandbox image →
  `bench-build-and-env`.
- Actually starting/pausing/resuming runs, day-to-day operation →
  `bench-run-and-operate`.
- What temperature/pass@k/judge-model choices *mean* methodologically →
  `llm-eval-reference`.
- Debugging a failing run or attempt → `bench-debugging-playbook`,
  `bench-diagnostics-and-tooling`.
- Writing or modifying tasks → `bench-task-authoring`.
- Any change to tracked files must go through `bench-change-control`.

## 1. Config file catalog

Loading (`bench/config.py:load_config`): tries `--config PATH` if given, else
`config.yaml` then `config.yml`, relative to cwd. A **missing file is not an
error** — you silently get all defaults with an empty model list. Unknown
top-level keys are kept in `Config.raw` but used by nothing. There is **no
environment-variable expansion** anywhere in config parsing — `api_key` values
are literal strings.

Security note: `config.yaml` is **tracked in git** in this repo. Never commit
real API keys; use placeholder/`not-needed` values or move the key before
committing (see `data-protection:scan-for-secrets`).

### Top level

| Key | Type | Default (code) | Meaning | Status |
|---|---|---|---|---|
| `models` | list of dicts | `[]` | Models available in UI/CLI. See below. | production |
| `defaults` | dict | see below | Fallbacks for run parameters. | production |
| `sandbox` | dict | see below | Container backend for code-executing tasks. | production |
| `system_prompt` | str | `""` | System message prepended to every chat for every model (unless the model spec overrides it). Empty = no system message. | production |
| `db_path` | str | `results/bench.db` | SQLite results DB, resolved **relative to the config's base dir** (`str(base / db_path)`). | production |
| `llms`, `hparams`, `container` | legacy | — | Old v1 layout, auto-migrated by `_migrate_legacy`: each `llms:` entry **with an `api_base`** becomes a `models[]` entry (global `hparams` merged under per-model ones); `container` becomes `sandbox.backend`. Entries without `api_base` are dropped. Ignored entirely if `models:` is present. | legacy — do not write new configs this way |

### `models[]` entries

Keys consumed by `bench/llm/client.py:build_model` (anything else in the dict
is silently ignored):

| Key | Type | Default | Meaning | Notes |
|---|---|---|---|---|
| `name` | str | required (non-dummy) | Display name in UI, and the id you pass to `--model` / the API. | Must be unique; `Config.model_spec` returns first match. |
| `model` | str | falls back to `name` | Model id sent as `"model"` in the request body. | |
| `api_base` | str | `http://localhost:8000/v1` | OpenAI-compatible base URL (vLLM, llama.cpp server, ollama `/v1`, OpenRouter, OpenAI). | Trailing `/` stripped. |
| `api_key` | str | `"not-needed"` | Sent as `Authorization: Bearer <key>`. | Plaintext in a git-tracked file — see security note. |
| `hparams` | dict | `{}` | Passed through verbatim — see passthrough semantics below. | production |
| `system_prompt` | str | top-level `system_prompt` | Per-model override of the global system prompt. | Not shown in `config.example.yaml`; code-verified (`client.py:205`). |
| `timeout` | float | `1800` (s) | Per-request httpx timeout (connect fixed at 30 s). | Not in example file; code-verified (`client.py:206`, `DEFAULT_TIMEOUT`). |
| `provider` | str | unset | Only recognized value: `"dummy"` → build `DummyModel` (no network, canned replies). `name: dummy` also triggers it. | framework-testing only |
| `script` | dict | `null` | Dummy-only: substring-of-prompt → canned response mapping. | framework-testing only |

**hparams passthrough semantics (verified, `client.py:chat`):** the request
body starts as `{model, messages}`, then `payload.update(self.hparams)` copies
every hparams key **verbatim and unvalidated** into the JSON body. Consequences:

- Unknown keys are not filtered — they reach the server as-is; whether the
  server tolerates them is the server's business.
- `extra_body:` is **not unwrapped** (this is raw httpx, not the OpenAI SDK):
  the wire body literally contains `"extra_body": {...}`. vLLM reads
  `chat_template_kwargs` etc. from there; the example file's comment "vLLM
  extras pass through as-is" means exactly this. The thinking toggle relies on
  it and is documented in code as "harmless for models that ignore it".
- Footgun: an hparams key named `model` or `messages` would overwrite the real
  ones — nothing guards against it.
- Order of override at request time: hparams < `response_format` (forced to
  `json_object` when a node requests JSON mode) and < `max_tokens` when a node
  passes one explicitly. So node-level needs beat your configured hparams.

**thinking / deep-merge plumbing (verified, `bench/runner.py:37-53,94-96,341`):**
when a run sets `thinking: true|false`, `create_run` deep-merges
`{"extra_body": {"chat_template_kwargs": {"enable_thinking": <bool>}}}` into the
run's `hparams_override` (thinking wins on conflict) and stores it in the run's
config JSON. At dispatch, `_build_models` deep-merges that override on top of
the model spec's `hparams`. `_deep_merge` recurses into dicts and replaces
scalars — this exists because the pre-88632a9 shallow merge would have replaced
the whole `extra_body` dict, wiping siblings like
`chat_template_kwargs.thinking_budget` configured in `models[].hparams`.
If you touch this merge, keep it deep (commit `88632a9` is the reference).

### `defaults`

| Key | Type | Default (code) | Meaning | Interactions |
|---|---|---|---|---|
| `attempts` | int | `1` | Attempts per task (pass@k). | UI prefill + CLI fallback only; the API body always carries an explicit value (see precedence). |
| `concurrency` | int | `4` | Parallel attempts. | Same precedence as attempts; runtime hard cap `MAX_WORKERS = 32` (`runner.py`), UI input caps at 16. |
| `eval_model` | str or null | `null` | Judge model **name from `models[]`** used by LLM-judge nodes. `null` = model under test judges itself — the UI surfaces a warning listing affected tasks (`app.py:/api/state`). | Overridable per run via API. If it equals the run model, the same client instance is reused. |
| `vision_eval_model` | str or null | `null` | Model for vision-grading nodes. `null` → vision tasks are **skipped** (with a `/api/state` warning), not failed. | Not overridable per run — config-only (verified: `_build_models` reads `cfg.defaults.vision_eval_model` directly). |

### `sandbox`

| Key | Type | Default (code) | Meaning | Interactions |
|---|---|---|---|---|
| `backend` | str | `auto` | `docker` \| `podman` \| `auto`. `auto` probes **podman first**, then docker (`sandbox.py:detect_backend`); raises if neither responds to `<backend> info`. | One container per sandboxed attempt, torn down after. |
| `image` | str | `llm-benchmark-image` | Image name. If absent locally it is **auto-built once** from the repo `Dockerfile` (build path = config base dir; `build_path` is set by code, not a yaml key). | First sandboxed attempt after a fresh checkout is slow. |
| `network` | bool | `true` | `false` adds `--network none` to `run` — LLM-generated code gets no network. | Some tasks may assume network; check task tags before flipping. |

## 2. CLI flags (`bench/__main__.py`)

Top level: `python -m bench [--config PATH] [-v] {serve|run|list-tasks}`

| Flag | Default | Effect |
|---|---|---|
| `--config PATH` | `None` → try `config.yaml`, `config.yml` in cwd | Config file path, resolved relative to cwd. Applies to `serve` and `run` (ignored by `list-tasks`, which never loads config). |
| `-v` / `--verbose` | off | `logging.DEBUG` instead of `INFO`. |

`serve` — start the FastAPI web app:

| Flag | Default | Notes |
|---|---|---|
| `--host` | `127.0.0.1` | |
| `--port` | `8123` | |

`run` — headless run, same DB as the UI:

| Flag | Default | Overrides |
|---|---|---|
| `--model NAME` | required | Must be a `models[].name` — or the ad-hoc form `name@http://host:port/v1` (verified: `runner._build_models` splits on `@`). |
| `--attempts N` | `None` | Falls back to `defaults.attempts` via `args.attempts or ...` — note `0` is falsy and also falls back. |
| `--concurrency N` | `None` | Falls back to `defaults.concurrency`, same footgun. |
| `--tags a,b` | `None` = all | Comma-separated; a task matches if it has **any** listed tag. |
| `--tasks x,y` | `None` = all | Comma-separated; matches full task name (`module.TestName`) **or bare module name** (`registry.select`). |

`list-tasks` — no flags; prints every discovered task with sandbox and vision
markers plus import errors. Safe to run anytime.

There are **no CLI flags** for eval_model, thinking, hparams override, or run
name — headless runs always use `defaults.eval_model`, `thinking=None`, no
override. Use the API/UI for those axes.

## 3. Per-run options (web UI / API)

`POST /api/runs` body (`app.py:NewRun` — these are request parameters, not
config):

| Field | Type / default | Range & behavior |
|---|---|---|
| `model` | str, required | `models[].name` or `name@base_url`. 400 if unknown and not ad-hoc. |
| `name` | str, `""` | Auto-named `"<model> · <timestamp>"` (+ `· thinking`/`· no-think` if toggled). |
| `attempts` | int, `1` (pydantic default) | Server clamps to ≥ 1. UI input allows 1–10 and prefills from `defaults.attempts`. Fixed at creation (sync re-uses it for added tasks). |
| `concurrency` | int, `4` (pydantic default) | Server clamps 1–32; UI allows 1–16, prefills from `defaults.concurrency`. **Live-adjustable** mid-run via `PATCH /api/runs/{id}` `{"concurrency": N}` (`runner.set_concurrency`). |
| `tasks` | list[str] or null | Task-name filter, same matching as CLI `--tasks`. Not exposed in the UI form (API-only). |
| `tags` | list[str] or null | Any-tag-matches filter; UI multi-select. Empty selection → all tasks; no match → 400. |
| `eval_model` | str or null | null → `defaults.eval_model` → model under test. API-only (UI displays the configured judge, doesn't offer a picker). |
| `hparams` | dict or null | Deep-merged over the model's `hparams` for this run only. API-only. |
| `thinking` | bool or null | UI select: model default / thinking on / no-think. See plumbing in section 1. |
| `autostart` | bool, `true` | `false` = create paused. |

The dummy-model path plus these API params is how you exercise every per-run
axis without a GPU (see checklist 5).

## 4. Precedence

Verified chain, most-specific wins:

1. **Config file selection**: `--config PATH` → `config.yaml` → `config.yml`
   → nothing (all defaults). (`bench/config.py:75-83`)
2. **attempts / concurrency**:
   - Web: the API body value is always used (pydantic defaults 1/4 apply if a
     raw API caller omits the field). Config `defaults` reach the web path
     **only as UI prefill** (`/api/state` → form values). (`app.py:114-125`)
   - CLI: `--attempts/--concurrency` else `defaults.*`. (`__main__.py:76-77`)
   - Runtime: concurrency re-clamped to 1..32 on every live change.
     (`runner.py:170-171`)
3. **eval_model**: request `eval_model` → `defaults.eval_model` → run model
   itself. (`runner.py:93`)
4. **hparams**, innermost to outermost at request time:
   `models[].hparams` ← deep-merge run `hparams` override ← deep-merge
   thinking toggle (at create_run) ← then per-call `response_format`
   (json_mode) and `max_tokens` from the node override everything.
   (`runner.py:94-96,341`, `client.py:115-123`)
5. **system_prompt**: `models[].system_prompt` → top-level `system_prompt` →
   none. (`client.py:205`)

## 5. Add-a-model checklist

1. Confirm the endpoint is OpenAI-compatible (`/v1/chat/completions`).
2. Append to `models:` in `config.yaml` (never in `config.example.yaml` with
   real values):

   ```yaml
   - name: my-model-8b                 # unique display name
     model: org/My-Model-8B            # id sent to the API
     api_base: http://localhost:8002/v1
     api_key: not-needed               # or a real key — see security note
     hparams:
       temperature: 0.7
       max_tokens: 8192
     # timeout: 3600                   # optional, seconds (default 1800)
     # system_prompt: "..."            # optional per-model override
   ```

3. Smoke-test without any real run:
   - Parse + lookup: `python3 -c "from bench.config import load_config; c=load_config(); print(c.model_names()); print(c.model_spec('my-model-8b'))"`
   - Client construction: `python3 -c "from bench.config import load_config; from bench.llm import build_model; c=load_config(); m=build_model(c.model_spec('my-model-8b'), c.system_prompt); print(m.model_id, m.api_base, m.hparams, m.timeout)"`
   - Framework intact: `python3 -m pytest framework_tests/ -q`
   - That covers everything config-side. (A single live `m.chat("say hi")`
     does hit the real endpoint; only do that if the endpoint is yours and
     cheap. Never start a real benchmark run to test config.)
4. For quick one-off endpoints, skip config entirely:
   `--model "my-model-8b@http://host:8002/v1"` works in CLI and API.
5. Commit via `bench-change-control`. Do not commit real `api_key` values.

## 6. Add-a-config-key checklist

1. `bench/config.py` — add the field to the right dataclass
   (`Defaults`/`SandboxConfig`/`Config`) **with a default**, and read it in
   `load_config` with the same default (missing-file behavior must stay
   default-complete).
2. Wire the consumer (`runner.py`, `client.py`, `sandbox.py`, or
   `web/app.py`) — a key nothing reads is drift by construction.
3. `config.example.yaml` — add the key with a commented explanation and a
   safe placeholder.
4. `framework_tests/test_config.py` — extend `test_new_format_basic` (or add
   a test) for the parsed value **and** `test_defaults_when_empty` /
   `test_missing_config_file` for the default. Run
   `python3 -m pytest framework_tests/test_config.py -q`.
5. Mention it in `README.md` only if it's a user-facing knob.
6. Gate the whole change through `bench-change-control`. Never touch
   `legacy/`.

## 7. Drift guards

Run these when this skill and the code might have diverged:

```bash
# top-level keys the code reads vs keys the example documents
python3 -c "import re,yaml; code=set(re.findall(r'raw\.get\(\"(\w+)\"', open('bench/config.py').read())); ex=set(yaml.safe_load(open('config.example.yaml'))); print('code-only:', sorted(code-ex-{'llms','hparams','container'})); print('example-only:', sorted(ex-code))"

# model-spec keys build_model consumes (compare against section 1 table)
python3 -c "import re; print(sorted(set(re.findall(r'spec\.get\(\"(\w+)\"', open('bench/llm/client.py').read())) | {'name'}))"

# dataclass defaults (compare against the tables above)
python3 -c "import dataclasses as d; from bench.config import Defaults, SandboxConfig; [print(c.__name__, [(f.name, f.default) for f in d.fields(c)]) for c in (Defaults, SandboxConfig)]"

# CLI flags
python3 -m bench --help; python3 -m bench serve --help; python3 -m bench run --help

# per-run API fields
python3 -c "from bench.web.app import NewRun, Patch; print(NewRun.model_fields); print(Patch.model_fields)"
```

## Provenance and maintenance

Written 2026-07-03 from direct reading of `bench/config.py`,
`bench/llm/client.py`, `bench/llm/dummy.py`, `bench/__main__.py`,
`bench/web/app.py`, `bench/runner.py`, `bench/core/sandbox.py`,
`bench/registry.py`, `bench/web/static/index.html`, `config.example.yaml`,
`framework_tests/test_config.py`, and commit `88632a9` (thinking toggle +
deep-merge fix). Defaults were confirmed by executing the dataclass-fields
and `--help` one-liners in section 7 on the same date.

Flags and keys drift fast in this repo — before trusting any table here,
re-run the section 7 one-liners (10 seconds total) and fix this file if they
disagree.

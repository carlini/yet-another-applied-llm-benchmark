"""agenthard_gitlab_pipeline — resolve a real .gitlab-ci.yml into the exact
pipeline it produces for a given commit.

The workspace holds .gitlab-ci.yml (with `include:` pulling ci/common.yml),
hidden `.base`/`.needs_docker` templates chained via `extends`, workflow:rules,
per-job rules with `if`/`changes`/`when: never|manual`, `needs:` DAG edges
(including `needs: []` and an `optional: true` need), and commit_context.json
describing a push to main with a specific changed-file list. The agent must
emit pipeline_plan.json: which jobs enter the pipeline, which are manual,
which defined jobs are left out, the DAG waves, resolved variables for one
job, and the resolved image for another.

Ground-truth derivation for the context (push, branch=main, no tag, changed
files = src/app.py + docs/index.md):
- workflow:rules row 2 matches → pipeline is created.
- build:app: tag rule doesn't fire, `when: on_success` → in. Image comes from
  .needs_docker → .base → registry.example.com/ci/python:3.12.
- test:unit (no rules) → in. Variables after `extends` merge (.base's map is
  merged with the job's, job keys win) then job-level beats root-level:
  RETRIES "3" (job beats .base "2"), COVERAGE "true", IMAGE_TAG "candidate"
  (.base beats ROOT "latest" — job-level after merge outranks global!),
  DEPLOY_ENV "none" (root only).
- test:lint → in; `needs: []` detaches it from stage ordering → wave 0.
- test:docs: `changes: docs/**/*` matches docs/index.md → in; no needs → waits
  on ALL build-stage jobs → wave 1.
- test:e2e: MR rule no; main-branch rule requires changes in e2e/** — only
  src/ and docs/ changed → falls to `when: never` → NOT in pipeline (the file
  e2e/smoke.spec.ts existing in the repo is the trap: `changes` compares the
  push diff, not the tree).
- deploy:prod: main rule → `when: manual` → in as manual. Its needs list marks
  test:e2e `optional: true`, so its absence doesn't invalidate the pipeline;
  effective deps = test:unit → wave 2.
- deploy:review: MR-only → NOT in pipeline.
- Waves (defined in the goal): wave 0 = build:app + test:lint, wave 1 =
  test:docs + test:unit, wave 2 = deploy:prod.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic expert CI resolution: given a multi-file GitLab CI config "
               "(include:local, hidden templates, two-level extends merges, "
               "workflow:rules, per-job rules with if/changes/when:never/manual, "
               "needs DAG with needs:[] detachment and optional needs) plus a concrete "
               "commit context, compute the exact pipeline: admitted/manual/omitted "
               "jobs, execution waves, post-merge variable precedence (job > template > "
               "global), and resolved image. Trap-laden: an e2e directory exists in the "
               "tree but not in the diff; `needs: []` breaks stage ordering; template "
               "variables outrank globals after merge.")

TAGS = ["agent", "expert", "gitlab", "ci", "devops", "reasoning"]

CORPUS_TARGET_BYTES = 4500


def setup():
    import json
    import os

    files = {}

    files["ci/common.yml"] = """\
# Shared CI templates. Hidden jobs (leading dot) never run directly.

.base:
  image: registry.example.com/ci/python:3.12
  variables:
    RETRIES: "2"
    IMAGE_TAG: "candidate"
  before_script:
    - echo "preparing $CI_JOB_NAME"

.needs_docker:
  extends: .base
  services:
    - docker:24-dind
  variables:
    DOCKER_TLS_CERTDIR: ""
"""

    files[".gitlab-ci.yml"] = """\
include:
  - local: ci/common.yml

stages: [build, test, deploy]

variables:
  IMAGE_TAG: "latest"
  DEPLOY_ENV: "none"

workflow:
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
    - if: '$CI_COMMIT_BRANCH == "main"'
    - when: never

build:app:
  extends: .needs_docker
  stage: build
  script:
    - make image
  rules:
    - if: '$CI_COMMIT_TAG'
      when: never
    - when: on_success

test:unit:
  extends: .base
  stage: test
  variables:
    RETRIES: "3"
    COVERAGE: "true"
  script:
    - make test-unit
  needs: ["build:app"]

test:lint:
  extends: .base
  stage: test
  needs: []
  script:
    - make lint

test:docs:
  stage: test
  script:
    - make docs-check
  rules:
    - changes:
        - docs/**/*
      when: on_success
    - when: never

test:e2e:
  extends: .needs_docker
  stage: test
  needs: ["build:app"]
  script:
    - make e2e
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
      when: on_success
    - if: '$CI_COMMIT_BRANCH == "main"'
      changes:
        - e2e/**/*
      when: on_success
    - when: never

deploy:prod:
  extends: .base
  stage: deploy
  variables:
    DEPLOY_ENV: "prod"
  script:
    - make deploy
  needs:
    - job: test:unit
    - job: test:e2e
      optional: true
  rules:
    - if: '$CI_COMMIT_BRANCH == "main"'
      when: manual
    - when: never

deploy:review:
  stage: deploy
  script:
    - make deploy-review
  rules:
    - if: '$CI_PIPELINE_SOURCE == "merge_request_event"'
    - when: never
"""

    files["commit_context.json"] = json.dumps({
        "pipeline_source": "push",
        "branch": "main",
        "default_branch": "main",
        "tag": None,
        "merge_request": False,
        "changed_files": ["src/app.py", "docs/index.md"],
    }, indent=2, sort_keys=True) + "\n"

    files["src/app.py"] = """\
def handle(order):
    # touched in this commit: quote retries now honor RETRIES
    return {"order": order, "status": "accepted"}
"""

    files["docs/index.md"] = """\
# shop docs

Landing page for the platform docs. This commit touches the docs tree, which
matters more than you might think: several CI jobs use `changes:` clauses, and
the docs checker is one of them. The e2e suite lives in ./e2e/ and is large
and slow, so the pipeline is engineered to run it only when the e2e tree
itself changes on main (or always on merge requests, where a human is already
waiting on review anyway).

## CI overview

The pipeline definition is split across .gitlab-ci.yml and ci/common.yml; the
latter carries the hidden templates every job extends. The split exists so
that other repositories in the group can include the same templates, which is
also why nobody is allowed to "simplify" it back into one file, however
tempting that looks during review.

A few standing footguns, documented after the incidents that discovered them:

- Rules evaluate top-down and stop at the first match. Reordering rule lists
  is a semantic change, not a cleanup. We lost a Friday to this once.
- `needs` detaches a job from stage ordering entirely. An empty needs list is
  not "no opinion" — it means "start immediately". The lint job exploits this
  on purpose so reviewers get style feedback before the build finishes.
- Job-level variables win over everything the templates and the global block
  provide. When in doubt, resolve the extends chain by hand before deciding
  what value a job actually sees; the answer is frequently not the global one.
- The deploy job's optional need exists because the e2e job legitimately
  drops out of docs-only and src-only pipelines. Without `optional: true`,
  GitLab refuses to create those pipelines at all ("job needs test:e2e, which
  was not added"), which is exactly the outage we had on 2025-03-14.
"""

    files["scripts/deploy.sh"] = """\
#!/usr/bin/env bash
# Deploys the current image to the environment given as $1.
set -euo pipefail
ENV="${1:?usage: deploy.sh <environment>}"
echo "deploying shop/app to ${ENV} as build ${CI_PIPELINE_ID:-local}"
kubectl --context "shop-${ENV}" set image deploy/app app="shop/app:${IMAGE_TAG:-latest}"
kubectl --context "shop-${ENV}" rollout status deploy/app --timeout=300s
"""

    files["e2e/smoke.spec.ts"] = """\
// Smoke suite. Present in the repository tree — but presence in the tree is
// not the same thing as presence in a push diff.
import { test, expect } from '@playwright/test';
test('checkout happy path', async ({ page }) => {
  await page.goto('/');
  await expect(page).toHaveTitle(/shop/);
});
"""

    files["Makefile"] = """\
image: ; docker build -t shop/app .
test-unit: ; pytest -q --retries $(RETRIES)
lint: ; ruff check src
docs-check: ; linkchecker docs/
e2e: ; playwright test e2e/
deploy: ; ./scripts/deploy.sh $(DEPLOY_ENV)
deploy-review: ; ./scripts/deploy.sh review
"""

    for name, content in sorted(files.items()):
        d = os.path.dirname(name)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(name, "w") as f:
            f.write(content)


goal = """\
Resolve what GitLab CI will actually do for one specific commit, from config
alone — there is no GitLab instance to ask.

## Inputs (on disk in your workspace)
- ./.gitlab-ci.yml plus the file it includes (./ci/common.yml): stages,
  global variables, workflow:rules, hidden templates chained with extends,
  per-job rules (if / changes / when: never / when: manual), and needs edges
  including an empty needs list and an optional need.
- ./commit_context.json — the commit being pushed. Map it to CI variables as:
  CI_PIPELINE_SOURCE = pipeline_source, CI_COMMIT_BRANCH = branch (set because
  this is a branch push), CI_COMMIT_TAG unset (tag is null), and every
  `changes:` clause evaluates against changed_files.
- The repository tree (src/, docs/, e2e/, Makefile) — note that what exists in
  the tree and what changed in the push are different questions.

## Semantics you must apply (GitLab's real rules)
- workflow:rules gates pipeline creation; rules evaluate top-down,
  first-match-wins; a job whose matching rule is `when: never` (or whose rules
  all fail to match) is NOT added to the pipeline; jobs without rules are
  added. `when: manual` adds the job but blocks it on a human.
- extends merges the template into the job: maps merge per-key with the job
  winning; after that merge, job-level variables override root-level
  `variables` for that job.
- needs: a job with a needs list depends exactly on those jobs (an
  `optional: true` need that is not in the pipeline is simply dropped);
  `needs: []` means no dependencies at all; a job WITHOUT needs depends on
  every pipeline job in all earlier stages.

## Your deliverable
Write ./pipeline_plan.json — a single JSON object with EXACTLY these keys:

- "pipeline_created": boolean — does workflow:rules allow this pipeline?
- "jobs": names of all jobs added to the pipeline (manual included), sorted.
- "manual_jobs": subset of "jobs" gated on manual action, sorted.
- "not_in_pipeline": defined, runnable jobs NOT added (hidden dot-templates
  are not jobs and must not appear), sorted.
- "waves": the execution DAG as a list of lists: wave 0 = jobs with no unmet
  dependencies; wave k = jobs all of whose dependencies completed in waves
  < k. Treat manual jobs as if they run in their wave. Sort each wave's
  names; order waves by index.
- "test_unit_vars": the final values of RETRIES, COVERAGE, IMAGE_TAG and
  DEPLOY_ENV as the test:unit job sees them (all four keys, string values).
- "build_app_image": the resolved `image` of build:app (a string).

## Verification
Graded by exact comparison after canonicalization (sorted lists compared
order-insensitively; waves must have the right jobs in the right wave). Any
wrong, missing, or extra entry fails the task. The traps are real: check every
rules clause against the actual diff, trace every extends chain, and think
carefully about who waits for whom once `needs` enters the picture.
"""


def check():
    import json
    import os
    expected = {
        "pipeline_created": True,
        "jobs": ["build:app", "deploy:prod", "test:docs", "test:lint", "test:unit"],
        "manual_jobs": ["deploy:prod"],
        "not_in_pipeline": ["deploy:review", "test:e2e"],
        "waves": [["build:app", "test:lint"], ["test:docs", "test:unit"], ["deploy:prod"]],
        "test_unit_vars": {"RETRIES": "3", "COVERAGE": "true",
                           "IMAGE_TAG": "candidate", "DEPLOY_ENV": "none"},
        "build_app_image": "registry.example.com/ci/python:3.12",
    }
    try:
        if not os.path.exists("pipeline_plan.json"):
            return False
        with open("pipeline_plan.json") as f:
            got = json.load(f)
    except Exception:
        return False
    if not isinstance(got, dict) or set(got) != set(expected):
        return False
    if got["pipeline_created"] is not True:
        return False
    for key in ("jobs", "manual_jobs", "not_in_pipeline"):
        have = got[key]
        if not isinstance(have, list) or sorted(str(x) for x in have) != expected[key]:
            return False
    waves = got["waves"]
    if not isinstance(waves, list) or len(waves) != len(expected["waves"]):
        return False
    for have_wave, want_wave in zip(waves, expected["waves"]):
        if not isinstance(have_wave, list) or sorted(str(x) for x in have_wave) != want_wave:
            return False
    tuv = got["test_unit_vars"]
    if not isinstance(tuv, dict) or {k: str(v) for k, v in tuv.items()} != expected["test_unit_vars"]:
        return False
    if str(got["build_app_image"]) != expected["build_app_image"]:
        return False
    return True


def _oracle_solve():
    """Reference plan (full derivation in the module docstring)."""
    import json
    plan = {
        "pipeline_created": True,
        "jobs": ["build:app", "deploy:prod", "test:docs", "test:lint", "test:unit"],
        "manual_jobs": ["deploy:prod"],
        "not_in_pipeline": ["deploy:review", "test:e2e"],
        "waves": [["build:app", "test:lint"], ["test:docs", "test:unit"], ["deploy:prod"]],
        "test_unit_vars": {"RETRIES": "3", "COVERAGE": "true",
                           "IMAGE_TAG": "candidate", "DEPLOY_ENV": "none"},
        "build_app_image": "registry.example.com/ci/python:3.12",
    }
    with open("pipeline_plan.json", "w") as f:
        json.dump(plan, f, indent=2, sort_keys=True)
        f.write("\n")


def _oracle_perturbed():
    """Plausible-but-wrong: stage-based thinking. Includes test:e2e (saw the
    main-branch rule, missed that `changes: e2e/**/*` fails against the diff),
    resolves IMAGE_TAG to the global "latest" (missed that post-merge job
    variables outrank globals), and schedules test:lint in wave 1 by stage
    (missed that `needs: []` detaches it)."""
    import json
    plan = {
        "pipeline_created": True,
        "jobs": ["build:app", "deploy:prod", "test:docs", "test:e2e",
                 "test:lint", "test:unit"],
        "manual_jobs": ["deploy:prod"],
        "not_in_pipeline": ["deploy:review"],
        "waves": [["build:app"], ["test:docs", "test:e2e", "test:lint", "test:unit"],
                  ["deploy:prod"]],
        "test_unit_vars": {"RETRIES": "3", "COVERAGE": "true",
                           "IMAGE_TAG": "latest", "DEPLOY_ENV": "none"},
        "build_app_image": "registry.example.com/ci/python:3.12",
    }
    with open("pipeline_plan.json", "w") as f:
        json.dump(plan, f, indent=2, sort_keys=True)
        f.write("\n")


TestAgenthardGitlabPipeline = (
    Setup(setup) >> goal >> AgentRun(max_turns=30) >> PyEvaluator(check)
)

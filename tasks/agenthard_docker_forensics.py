"""agenthard_docker_forensics — predict the exact final image of a multi-stage
build without running docker.

The workspace holds a build context (app/, docs/, scripts/, secrets/, vendor/,
stray *.md files), a .dockerignore exercising the classic traps, and a
three-stage Dockerfile. The sandbox has no docker daemon — the agent must
mentally execute the build (`docker build --target runtime -t shop/api .`,
no --build-arg) and emit image_report.json with the exact final-image facts.

Traps encoded (all resolved per real Docker semantics):
- .dockerignore `*.md` matches ROOT-level .md files only (no `/` crossing):
  notes.md and README.md are excluded, but app/README.md and docs/guide.md are
  SENT to the builder. `!README.md` re-includes the root README. `vendor`
  (no slash) prunes the whole directory. `secrets/` likewise.
- ARG PYVER is declared before the first FROM: usable in every FROM line, but
  invisible inside a stage unless redeclared — the base stage redeclares it,
  so build_info.txt reads "built with python 3.11".
- ENV APP_HOME is set in the *base* stage; the runtime stage starts FROM the
  python image again, so APP_HOME does NOT exist in the final image. The
  final stage sets only BUILD_ID (from its ARG default "dev") and PATH.
- COPY app/ ./ copies the *contents* of app/ into the WORKDIR; COPY --from=base
  /app/ ./current/ copies contents (including the RUN-generated build_info.txt
  and docs/ subtree). The `test` stage's test_marker.txt is in no final image.
- EXPOSE defaults to tcp → "8000/tcp", "9000/udp".
- ENTRYPOINT exec-form + CMD exec-form concatenate; `docker run shop/api
  --debug` replaces only CMD → ["python","current/main.py","--debug"].

Expected report is embedded in check(); grading canonicalizes JSON (sorts the
order-insensitive lists) so formatting freedom doesn't matter, content does.
"""

from bench.dsl import *

DESCRIPTION = ("Agentic expert Docker forensics: given a multi-stage Dockerfile plus a "
               "build context with a trap-laden .dockerignore (root-anchored *.md with a "
               "! re-include, directory prunes), ARG-before-FROM scoping, cross-stage ENV "
               "non-inheritance, COPY --from content semantics and ENTRYPOINT/CMD argv "
               "resolution, predict the exact final image: file tree, env vars, exposed "
               "ports, user, workdir, default and overridden argv — without a docker "
               "daemon. Graded exactly against the real build-spec semantics.")

TAGS = ["agent", "expert", "docker", "devops", "reasoning"]

CORPUS_TARGET_BYTES = 4500


def setup():
    import os

    files = {}

    files["Dockerfile"] = """\
# syntax=docker/dockerfile:1
ARG PYVER=3.11

FROM python:${PYVER}-slim AS base
ARG PYVER
ENV APP_HOME=/app
WORKDIR $APP_HOME
COPY app/ ./
COPY docs ./docs
RUN echo "built with python ${PYVER}" > build_info.txt

FROM base AS test
RUN echo "pytest ok" > test_marker.txt

FROM python:${PYVER}-slim AS runtime
ARG BUILD_ID=dev
ENV BUILD_ID=${BUILD_ID} PATH=/opt/tools:$PATH
WORKDIR /srv
COPY --from=base /app/ ./current/
COPY scripts/ ./scripts/
COPY README.md ./
EXPOSE 8000
EXPOSE 9000/udp
USER 1001
ENTRYPOINT ["python", "current/main.py"]
CMD ["--serve", "--port", "8000"]
"""

    files[".dockerignore"] = """\
*.md
!README.md
secrets/
vendor
**/__pycache__
"""

    files["app/main.py"] = """\
\"\"\"shop/api entrypoint. Parses flags, wires the router, serves forever.\"\"\"
import sys

from util import load_config, make_router


def main(argv):
    cfg = load_config("config.yaml")
    router = make_router(cfg)
    if "--serve" in argv:
        port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 8080
        print(f"serving {router!r} on :{port}")
    elif "--debug" in argv:
        print(f"debug dump: cfg={cfg!r}")
    else:
        print("nothing to do; pass --serve or --debug")


if __name__ == "__main__":
    main(sys.argv[1:])
"""

    files["app/util.py"] = """\
\"\"\"Config loading and router assembly for shop/api.\"\"\"


def load_config(path):
    with open(path) as f:
        return dict(line.strip().split(": ", 1) for line in f
                    if ": " in line and not line.startswith("#"))


def make_router(cfg):
    return {"routes": ["/health", "/v1/orders", "/v1/quotes"],
            "flags": cfg.get("feature_flags", "")}
"""

    files["app/config.yaml"] = """\
# runtime configuration for shop/api
feature_flags: checkout_v2,search_v3
upstream_quotes: http://quotes.internal:9000
log_level: info
"""

    files["app/README.md"] = """\
# app/

Application sources for shop/api. This file documents the app directory layout
for developers; it is not needed at runtime but nothing excludes it from the
image build either.
"""

    files["docs/guide.md"] = """\
# Operations guide

This guide is shipped alongside the application sources so that on-call
engineers can read deployment notes directly from a running container when the
wiki is down (it happens more often than anyone would like to admit).

## Rollout

The service rolls out via the standard blue/green pipeline. Watch the p99 of
/v1/quotes during the bake period; the quote upstream is the first thing to
fall over under connection churn, and its failure mode is a slow bleed rather
than a crash. If the bake alarm fires, roll back first, diagnose second.

## Configuration

All runtime configuration comes from config.yaml baked into the image; the
container takes no environment-specific configuration except BUILD_ID, which
the pipeline stamps at build time for traceability. If you need to know what
python version an image was built with, read build_info.txt next to the app.

## Incident 2024-11: the missing guide

A previous revision of the pipeline excluded every Markdown file from the
build context, which meant this very guide silently vanished from the image.
On-call only noticed during an outage, when the wiki was also down. The
.dockerignore was then rewritten to its current form, and reviewing exactly
which files it excludes is now part of the release checklist. Take that
review seriously: dockerignore pattern matching is subtler than shell globs,
and at least one of our engineers has been publicly wrong about what `*.md`
matches in a subdirectory. Run the checklist against the context root, not
against your intuition.

## Image contents audit

The quarterly security audit requires an exact inventory of what ships in the
runtime image: every file, every environment variable the Dockerfile sets,
the exposed ports, the user the process runs as, and the exact argv of the
container in both its default and debug invocations. Auditors compare the
submitted inventory against a build performed in a clean room; any mismatch —
extra file, missing file, wrong value — fails the audit outright and blocks
the release train until a corrected inventory is filed.

## Contact

Page #shop-platform for anything unclear. Do not page the search team; they
merely lease us a slot on their cluster and have suffered enough.
"""

    files["scripts/build.sh"] = """\
#!/usr/bin/env bash
# Convenience wrapper used by CI to build the runtime image.
set -euo pipefail
docker build --target runtime -t shop/api .
"""

    files["secrets/token.txt"] = """\
prod-deploy-token-REDACTED-do-not-commit
"""

    files["vendor/lib.py"] = """\
# vendored helper kept for a legacy script; not part of the image
def deprecated_shim():
    return "kept only for scripts/migrate_v1.py"
"""

    files["notes.md"] = """\
# scratch notes

- ask platform why the build got slow last tuesday
- rotate the deploy token (see secrets/)
- delete vendor/ once migrate_v1 is retired
"""

    files["README.md"] = """\
# shop/api

Quote-aware order API for the shop platform. Build with scripts/build.sh or:

    docker build --target runtime -t shop/api .

The pipeline passes no --build-arg flags; defaults apply. Run locally with
`docker run shop/api` (serves) or `docker run shop/api --debug` (config dump).
"""

    for name, content in sorted(files.items()):
        d = os.path.dirname(name)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(name, "w") as f:
            f.write(content)


goal = """\
There is no docker daemon in this sandbox. You must predict, exactly, what the
following build produces, using only the build context in your workspace:

    docker build --target runtime -t shop/api .

(no --build-arg flags; defaults apply — see README.md).

## Inputs (on disk in your workspace)
- ./Dockerfile — a three-stage build (base, test, runtime).
- ./.dockerignore — read it very carefully against real dockerignore matching
  rules (root-relative patterns, `/`-crossing, `!` re-includes, directory
  prunes).
- The full build context: app/, docs/, scripts/, secrets/, vendor/, README.md,
  notes.md.

## Your deliverable
Write ./image_report.json — a single JSON object with EXACTLY these keys:

- "files": every regular file in the final image under /srv, as a list of
  absolute paths, sorted ascending.
- "env_set_by_dockerfile": names of environment variables that Dockerfile
  instructions of the FINAL image's stage lineage set (i.e. present in the
  image's config on top of the python base image), sorted ascending.
- "build_id_value": the value of BUILD_ID in the final image (a string).
- "build_info_content": the single line inside the build_info.txt that ends up
  in the final image, without the trailing newline.
- "workdir": the final image's working directory.
- "user": the final image's user, as the string that appears in the image
  config.
- "exposed_ports": the final image's exposed ports in "port/proto" form,
  sorted ascending.
- "argv_default": the exact argv (list of strings) of `docker run shop/api`.
- "argv_debug": the exact argv (list of strings) of `docker run shop/api --debug`.
- "excluded_from_context": every file of the workspace (paths relative to the
  context root) that .dockerignore prevents from being sent to the builder,
  sorted ascending. Do not list Dockerfile/.dockerignore themselves.

## What makes this hard
Every key encodes a precise piece of build semantics: which stage's ENV
survives, what ARG is visible where, what COPY with and without --from and
with trailing slashes actually copies, what .dockerignore patterns match (and
what they do NOT match), which stages exist in the final image at all, and how
ENTRYPOINT and CMD combine with a `docker run` override. Guessing from vibes
produces a report that is wrong in three or four places.

## Verification
Graded by exact comparison after canonicalization (lists that are declared
sorted are compared order-insensitively; argv lists are order-sensitive). Any
wrong, missing, or extra entry fails the task.
"""


def check():
    import json
    import os
    expected = {
        "files": [
            "/srv/README.md",
            "/srv/current/README.md",
            "/srv/current/build_info.txt",
            "/srv/current/config.yaml",
            "/srv/current/docs/guide.md",
            "/srv/current/main.py",
            "/srv/current/util.py",
            "/srv/scripts/build.sh",
        ],
        "env_set_by_dockerfile": ["BUILD_ID", "PATH"],
        "build_id_value": "dev",
        "build_info_content": "built with python 3.11",
        "workdir": "/srv",
        "user": "1001",
        "exposed_ports": ["8000/tcp", "9000/udp"],
        "argv_default": ["python", "current/main.py", "--serve", "--port", "8000"],
        "argv_debug": ["python", "current/main.py", "--debug"],
        "excluded_from_context": ["notes.md", "secrets/token.txt", "vendor/lib.py"],
    }
    try:
        if not os.path.exists("image_report.json"):
            return False
        with open("image_report.json") as f:
            got = json.load(f)
    except Exception:
        return False
    if not isinstance(got, dict) or set(got) != set(expected):
        return False
    sorted_keys = {"files", "env_set_by_dockerfile", "exposed_ports", "excluded_from_context"}
    for key, want in expected.items():
        have = got[key]
        if key in sorted_keys:
            if not isinstance(have, list) or sorted(str(x) for x in have) != want:
                return False
        elif isinstance(want, list):
            if have != want:
                return False
        else:
            if str(have) != want:
                return False
    return True


def _oracle_solve():
    """Reference report (derivations in the module docstring)."""
    import json
    report = {
        "files": [
            "/srv/README.md",
            "/srv/current/README.md",
            "/srv/current/build_info.txt",
            "/srv/current/config.yaml",
            "/srv/current/docs/guide.md",
            "/srv/current/main.py",
            "/srv/current/util.py",
            "/srv/scripts/build.sh",
        ],
        "env_set_by_dockerfile": ["BUILD_ID", "PATH"],
        "build_id_value": "dev",
        "build_info_content": "built with python 3.11",
        "workdir": "/srv",
        "user": "1001",
        "exposed_ports": ["8000/tcp", "9000/udp"],
        "argv_default": ["python", "current/main.py", "--serve", "--port", "8000"],
        "argv_debug": ["python", "current/main.py", "--debug"],
        "excluded_from_context": ["notes.md", "secrets/token.txt", "vendor/lib.py"],
    }
    with open("image_report.json", "w") as f:
        json.dump(report, f, indent=2, sort_keys=True)
        f.write("\n")


def _oracle_perturbed():
    """Plausible-but-wrong: believes `*.md` in .dockerignore excludes Markdown
    files in subdirectories too (drops app/README.md and docs/guide.md from
    the image, lists them as excluded) and thinks APP_HOME survives into the
    runtime stage — the two most common misreadings."""
    import json
    report = {
        "files": [
            "/srv/README.md",
            "/srv/current/build_info.txt",
            "/srv/current/config.yaml",
            "/srv/current/main.py",
            "/srv/current/util.py",
            "/srv/scripts/build.sh",
        ],
        "env_set_by_dockerfile": ["APP_HOME", "BUILD_ID", "PATH"],
        "build_id_value": "dev",
        "build_info_content": "built with python 3.11",
        "workdir": "/srv",
        "user": "1001",
        "exposed_ports": ["8000/tcp", "9000/udp"],
        "argv_default": ["python", "current/main.py", "--serve", "--port", "8000"],
        "argv_debug": ["python", "current/main.py", "--debug"],
        "excluded_from_context": ["app/README.md", "docs/guide.md", "notes.md",
                                  "secrets/token.txt", "vendor/lib.py"],
    }
    with open("image_report.json", "w") as f:
        json.dump(report, f, indent=2, sort_keys=True)
        f.write("\n")


TestAgenthardDockerForensics = (
    Setup(setup) >> goal >> AgentRun(max_turns=25) >> PyEvaluator(check)
)

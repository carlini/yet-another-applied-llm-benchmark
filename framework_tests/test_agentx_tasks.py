"""Oracle / solvability / self-containment tests for the agentx_* suite.

No docker needed: `setup`, `check` and the module's `_oracle_solve` are plain
Python functions, exercised here in a temp dir with `os.chdir`, mirroring how
the container runs them (workdir == workspace, relative paths).

For every tasks/agentx_*.py module we assert:
  * size    — the generated corpus (and, if declared, the goal string) meets
              its byte target;
  * negative — check() is False on an unsolved workspace and on a plausible
              perturbed answer (proves the checker discriminates);
  * positive — after _oracle_solve(), check() is True;
  * self-containment — setup/check reference no module-level names: their source
              is extracted (as `_fn_source` does), exec-defined in an EMPTY
              namespace, and run; a stray global reference raises NameError;
  * determinism — the recomputed oracle answer is identical across two runs.
"""

import ast
import importlib
import inspect
import os
import pkgutil
import textwrap

import pytest

import tasks


def _agentx_modules():
    names = []
    for info in pkgutil.iter_modules(tasks.__path__):
        if info.name.startswith("agentx_"):
            names.append("tasks." + info.name)
    return sorted(names)


AGENTX_MODULES = _agentx_modules()


def _load(modname):
    return importlib.import_module(modname)


def _corpus_bytes(root="."):
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, fn))
            except OSError:
                pass
    return total


def _rebind_in_empty_ns(fn):
    """Reproduce nodes._fn_source: dedent the source, exec it in an EMPTY
    namespace, and return the freshly-defined function. Any reference to a
    module-level global will therefore fail at call time with NameError."""
    src = textwrap.dedent(inspect.getsource(fn))
    ns = {}
    exec(compile(src, f"<{fn.__name__}>", "exec"), ns)
    return ns[fn.__name__]


def test_suite_is_discovered():
    # We expect the full suite of 12 modules once complete; never zero.
    assert len(AGENTX_MODULES) >= 1


@pytest.mark.parametrize("modname", AGENTX_MODULES)
def test_agentx_module(modname, tmp_path, monkeypatch):
    mod = _load(modname)

    # Contract: required attributes exist.
    for attr in ("DESCRIPTION", "TAGS", "setup", "goal", "check",
                 "_oracle_solve", "CORPUS_TARGET_BYTES"):
        assert hasattr(mod, attr), f"{modname} missing {attr}"
    assert "agent" in mod.TAGS and "long-context" in mod.TAGS
    assert isinstance(mod.goal, str) and mod.goal.strip()

    # Self-containment: rebind setup/check from extracted source in empty ns.
    setup_fn = _rebind_in_empty_ns(mod.setup)
    check_fn = _rebind_in_empty_ns(mod.check)

    monkeypatch.chdir(tmp_path)

    # --- setup runs clean, corpus meets its byte target -------------------
    setup_fn()
    corpus = _corpus_bytes(".")
    assert corpus >= mod.CORPUS_TARGET_BYTES, (
        f"{modname}: corpus {corpus} < target {mod.CORPUS_TARGET_BYTES}")
    if hasattr(mod, "GOAL_TARGET_BYTES"):
        assert len(mod.goal) >= mod.GOAL_TARGET_BYTES, (
            f"{modname}: goal {len(mod.goal)} < target {mod.GOAL_TARGET_BYTES}")

    # --- negative: unsolved workspace must fail ---------------------------
    assert check_fn() is False, f"{modname}: check() passed on unsolved workspace"

    # --- negative: a plausible-but-wrong answer must fail -----------------
    if hasattr(mod, "_oracle_perturbed"):
        mod._oracle_perturbed()
        assert check_fn() is False, (
            f"{modname}: check() passed on perturbed answer")

    # --- positive: oracle solution passes ---------------------------------
    # fresh workspace to avoid leftovers from the perturbed answer
    for entry in list(os.listdir(".")):
        p = os.path.join(".", entry)
        if os.path.isdir(p):
            import shutil
            shutil.rmtree(p)
        else:
            os.remove(p)
    setup_fn()
    mod._oracle_solve()
    assert check_fn() is True, f"{modname}: oracle solution did not satisfy check()"


@pytest.mark.parametrize("modname", AGENTX_MODULES)
def test_agentx_determinism(modname, tmp_path, monkeypatch):
    """Two independent setup+oracle runs must produce byte-identical answers."""
    mod = _load(modname)

    def run_once(d):
        monkeypatch.chdir(d)
        mod.setup()
        mod._oracle_solve()
        # snapshot every regular file the workspace holds
        snap = {}
        for dirpath, dirs, files in os.walk("."):
            if ".git" in dirs:
                dirs.remove(".git")   # git internals carry nondeterministic packs
            for fn in files:
                fp = os.path.join(dirpath, fn)
                with open(fp, "rb") as f:
                    snap[os.path.relpath(fp, ".")] = f.read()
        return snap

    d1 = tmp_path / "a"
    d2 = tmp_path / "b"
    d1.mkdir()
    d2.mkdir()
    s1 = run_once(str(d1))
    s2 = run_once(str(d2))
    # Compare the oracle deliverable(s): keys and contents must match.
    assert set(s1) == set(s2), f"{modname}: workspace file set differs across runs"
    for k in s1:
        assert s1[k] == s2[k], f"{modname}: file {k} differs across runs"

"""Oracle / solvability / self-containment tests for the agenthard_* suite —
the expert-knowledge tasks (Kubernetes, Go concurrency, Docker forensics,
GitLab CI resolution). Mirrors the agentx contract:

  * required attributes exist, TAGS include "agent" and "expert";
  * the generated corpus meets its byte target;
  * check() is False on an unsolved workspace AND on a plausible perturbed
    answer (every module must ship an _oracle_perturbed);
  * after _oracle_solve(), check() is True;
  * setup/check survive source-extraction into an empty namespace (the way
    Setup/PyEvaluator actually ship them into the container);
  * two independent setup+oracle runs are byte-identical.
"""

import importlib
import inspect
import os
import pkgutil
import shutil
import textwrap

import pytest

import tasks


def _agenthard_modules():
    names = []
    for info in pkgutil.iter_modules(tasks.__path__):
        if info.name.startswith("agenthard_"):
            names.append("tasks." + info.name)
    return sorted(names)


AGENTHARD_MODULES = _agenthard_modules()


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
    src = textwrap.dedent(inspect.getsource(fn))
    ns = {}
    exec(compile(src, f"<{fn.__name__}>", "exec"), ns)
    return ns[fn.__name__]


def test_suite_is_discovered():
    assert len(AGENTHARD_MODULES) >= 4


@pytest.mark.parametrize("modname", AGENTHARD_MODULES)
def test_agenthard_module(modname, tmp_path, monkeypatch):
    mod = _load(modname)

    for attr in ("DESCRIPTION", "TAGS", "setup", "goal", "check",
                 "_oracle_solve", "_oracle_perturbed", "CORPUS_TARGET_BYTES"):
        assert hasattr(mod, attr), f"{modname} missing {attr}"
    assert "agent" in mod.TAGS and "expert" in mod.TAGS
    assert isinstance(mod.goal, str) and mod.goal.strip()

    setup_fn = _rebind_in_empty_ns(mod.setup)
    check_fn = _rebind_in_empty_ns(mod.check)

    monkeypatch.chdir(tmp_path)

    # --- setup runs clean, corpus meets its byte target -------------------
    setup_fn()
    corpus = _corpus_bytes(".")
    assert corpus >= mod.CORPUS_TARGET_BYTES, (
        f"{modname}: corpus {corpus} < target {mod.CORPUS_TARGET_BYTES}")

    # --- negative: unsolved workspace must fail ---------------------------
    assert check_fn() is False, f"{modname}: check() passed on unsolved workspace"

    # --- negative: a plausible-but-wrong answer must fail -----------------
    mod._oracle_perturbed()
    assert check_fn() is False, f"{modname}: check() passed on perturbed answer"

    # --- positive: oracle solution passes ---------------------------------
    for entry in list(os.listdir(".")):
        p = os.path.join(".", entry)
        shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
    setup_fn()
    mod._oracle_solve()
    assert check_fn() is True, f"{modname}: oracle solution did not satisfy check()"


@pytest.mark.parametrize("modname", AGENTHARD_MODULES)
def test_agenthard_determinism(modname, tmp_path, monkeypatch):
    mod = _load(modname)

    def run_once(d):
        monkeypatch.chdir(d)
        mod.setup()
        mod._oracle_solve()
        snap = {}
        for dirpath, dirs, files in os.walk("."):
            if ".git" in dirs:
                dirs.remove(".git")
            for fn in files:
                fp = os.path.join(dirpath, fn)
                with open(fp, "rb") as f:
                    snap[os.path.relpath(fp, ".")] = f.read()
        return snap

    d1, d2 = tmp_path / "a", tmp_path / "b"
    d1.mkdir()
    d2.mkdir()
    s1 = run_once(str(d1))
    s2 = run_once(str(d2))
    assert set(s1) == set(s2), f"{modname}: workspace file set differs across runs"
    for k in s1:
        assert s1[k] == s2[k], f"{modname}: file {k} differs across runs"

"""Task sync: re-run only new/changed tasks in an existing run; drop removed."""

import time

import pytest

import bench.runner as runner_mod
from bench.config import Config, Defaults, SandboxConfig
from bench.events import EventBus
from bench.registry import Registry, TaskDef
from bench.runner import Runner, _deep_merge, _thinking_override
from bench.store import Store

from .fakes import FakeSandbox


def wait_for(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


def _task(name, substr="dummy", fp="v1"):
    from bench.dsl import LLMRun, SubstringEvaluator
    pipe = f"task {name}" >> LLMRun() >> SubstringEvaluator(substr)
    return TaskDef(name=name, module="m", attr=name.split(".")[1], pipeline=pipe,
                   fingerprint=fp)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "Sandbox", FakeSandbox)
    store = Store(str(tmp_path / "t.db"))
    reg = Registry()
    reg.tasks = {"a.Test": _task("a.Test", "dummy", "v1"),
                 "b.Test": _task("b.Test", "nope", "v1")}
    config = Config(models=[{"name": "dummy", "provider": "dummy"}],
                    sandbox=SandboxConfig(), defaults=Defaults(),
                    db_path=str(tmp_path / "t.db"))
    runner = Runner(store, reg, config, EventBus())
    return store, reg, runner


def _run_to_completion(store, runner, run_id):
    runner.start(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed")


def test_sync_adds_new_task(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    _run_to_completion(store, runner, rid)
    assert len(store.run_attempts(rid)) == 2

    # add a new task to the registry
    reg.tasks["c.Test"] = _task("c.Test", "dummy", "v1")
    result = runner.sync_run(rid)
    assert result["added"] == ["c.Test"]
    assert result["changed"] == [] and result["removed"] == []
    assert result["unchanged"] == 2
    # the two old tasks are still 'passed'/'failed' (not reset), c is queued
    attempts = {a["task"]: a["status"] for a in store.run_attempts(rid)}
    assert attempts["c.Test"] == "queued"
    assert attempts["a.Test"] == "passed"

    # resume runs ONLY the new task
    runner.resume(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    assert {a["task"]: a["status"] for a in store.run_attempts(rid)}["c.Test"] == "passed"


def test_sync_requeues_changed_task(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    _run_to_completion(store, runner, rid)
    a_id = [a["id"] for a in store.run_attempts(rid) if a["task"] == "a.Test"][0]
    assert store.get_attempt(a_id)["status"] == "passed"

    # edit task a: bump its fingerprint
    reg.tasks["a.Test"] = _task("a.Test", "dummy", "v2")
    result = runner.sync_run(rid)
    assert result["changed"] == ["a.Test"]
    assert result["added"] == [] and result["unchanged"] == 1
    assert store.get_attempt(a_id)["status"] == "queued"
    # steps for the changed attempt were cleared
    assert store.attempt_steps(a_id) == []


def test_sync_drops_removed_task(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    _run_to_completion(store, runner, rid)
    del reg.tasks["b.Test"]
    result = runner.sync_run(rid)
    assert result["removed"] == ["b.Test"]
    tasks = {a["task"] for a in store.run_attempts(rid)}
    assert "b.Test" not in tasks and "a.Test" in tasks


def test_sync_noop_when_unchanged(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    _run_to_completion(store, runner, rid)
    result = runner.sync_run(rid)
    assert result == {"added": [], "changed": [], "removed": [], "unchanged": 2}


def test_sync_respects_run_tag_filter(env):
    store, reg, runner = env
    # tag a couple tasks; create a run filtered to 'x'
    reg.tasks["a.Test"].tags = ["x"]
    reg.tasks["b.Test"].tags = ["y"]
    rid = runner.create_run("r", "dummy", 1, 4, None, ["x"])
    _run_to_completion(store, runner, rid)
    assert {a["task"] for a in store.run_attempts(rid)} == {"a.Test"}
    # add a new 'x' task and a new 'y' task
    reg.tasks["c.Test"] = _task("c.Test", "dummy"); reg.tasks["c.Test"].tags = ["x"]
    reg.tasks["d.Test"] = _task("d.Test", "dummy"); reg.tasks["d.Test"].tags = ["y"]
    result = runner.sync_run(rid)
    assert result["added"] == ["c.Test"]      # only the matching-tag task


def test_sync_stamps_legacy_attempts_without_rerun(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    _run_to_completion(store, runner, rid)
    # simulate a legacy run: blank out fingerprints
    for a in store.run_attempts(rid):
        store.update_attempt(a["id"], fingerprint="")
    result = runner.sync_run(rid)
    # nothing re-run, but fingerprints are now backfilled
    assert result["changed"] == [] and result["added"] == []
    assert set(store.run_task_fingerprints(rid).values()) == {"v1"}
    # a subsequent edit is now detectable
    reg.tasks["a.Test"] = _task("a.Test", "dummy", "v2")
    assert runner.sync_run(rid)["changed"] == ["a.Test"]


def test_sync_blocked_while_running(env):
    store, reg, runner = env
    rid = runner.create_run("r", "dummy", 1, 1, None, None)
    store.update_run(rid, status="running")
    with pytest.raises(ValueError):
        runner.sync_run(rid)


# ---- thinking mode ------------------------------------------------------

def test_deep_merge_preserves_siblings():
    base = {"extra_body": {"chat_template_kwargs": {"foo": 1}}, "temperature": 0.7}
    merged = _deep_merge(base, _thinking_override(False))
    assert merged["temperature"] == 0.7
    assert merged["extra_body"]["chat_template_kwargs"]["foo"] == 1
    assert merged["extra_body"]["chat_template_kwargs"]["enable_thinking"] is False


def test_create_run_stores_thinking_override(env):
    import json
    store, reg, runner = env
    rid = runner.create_run("", "dummy", 1, 2, None, None, thinking=False)
    cfg = json.loads(store.get_run(rid)["config"])
    assert cfg["thinking"] is False
    assert (cfg["hparams_override"]["extra_body"]["chat_template_kwargs"]["enable_thinking"]
            is False)
    assert "no-think" in store.get_run(rid)["name"]

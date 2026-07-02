import time

import pytest

import bench.runner as runner_mod
from bench.config import Config, Defaults, SandboxConfig
from bench.events import EventBus
from bench.registry import Registry, TaskDef
from bench.runner import Runner
from bench.store import Store

from .fakes import FakeSandbox


def wait_for(predicate, timeout=30, interval=0.1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "Sandbox", FakeSandbox)
    store = Store(str(tmp_path / "test.db"))
    registry = Registry()
    from bench.dsl import LLMRun, PyFunc, SubstringEvaluator

    def make_task(name, substr="dummy", slow=0.0):
        def maybe_sleep(x):
            if slow:
                time.sleep(slow)
            return x
        pipe = f"task {name}" >> LLMRun() >> PyFunc(maybe_sleep) >> SubstringEvaluator(substr)
        return TaskDef(name=name, module="x", attr=name, pipeline=pipe)

    registry.tasks = {
        "t_pass.Test": make_task("t_pass.Test", "dummy"),
        "t_fail.Test": make_task("t_fail.Test", "no-such-thing"),
        "t_slow.Test": make_task("t_slow.Test", "dummy", slow=0.4),
    }
    config = Config(models=[{"name": "dummy", "provider": "dummy"}],
                    sandbox=SandboxConfig(), defaults=Defaults(),
                    db_path=str(tmp_path / "test.db"))
    runner = Runner(store, registry, config, EventBus())
    return store, registry, config, runner


def test_full_run_completes(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=2, concurrency=2,
                               task_names=None, tags=None)
    runner.start(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed")
    summary = store.run_summary(run_id)
    tasks = {t["task"]: t for t in summary["tasks"]}
    assert tasks["t_pass.Test"]["passed"] == 2
    assert tasks["t_fail.Test"]["failed"] == 2


def test_attempt_counts(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=3, concurrency=1,
                               task_names=["t_pass.Test"], tags=None)
    attempts = store.run_attempts(run_id)
    assert len(attempts) == 3


def test_pause_resume(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=4, concurrency=1,
                               task_names=["t_slow.Test"], tags=None)
    runner.start(run_id)
    assert wait_for(lambda: any(a["status"] != "queued"
                                for a in store.run_attempts(run_id)), timeout=10)
    runner.pause(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "paused", timeout=15)
    # nothing should be mid-flight after pause; some attempts still queued
    statuses = [a["status"] for a in store.run_attempts(run_id)]
    assert "running" not in statuses
    assert "queued" in statuses
    done_before = sum(s == "passed" for s in statuses)
    runner.resume(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed", timeout=30)
    statuses = [a["status"] for a in store.run_attempts(run_id)]
    assert statuses.count("passed") == 4
    assert statuses.count("passed") > done_before


def test_stop_skips_queue(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=6, concurrency=1,
                               task_names=["t_slow.Test"], tags=None)
    runner.start(run_id)
    assert wait_for(lambda: any(a["status"] == "passed"
                                for a in store.run_attempts(run_id)), timeout=15)
    runner.stop(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "stopped", timeout=15)
    statuses = [a["status"] for a in store.run_attempts(run_id)]
    assert "queued" not in statuses and "running" not in statuses
    assert "skipped" in statuses


def test_concurrency_change_midrun(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=6, concurrency=1,
                               task_names=["t_slow.Test"], tags=None)
    runner.start(run_id)
    runner.set_concurrency(run_id, 6)
    assert store.get_run(run_id)["concurrency"] == 6
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed", timeout=30)


def test_interrupted_marked_and_requeued(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=1, concurrency=1,
                               task_names=["t_pass.Test"], tags=None)
    # simulate a crash: attempt left in 'running'
    attempt = store.run_attempts(run_id)[0]
    store.update_attempt(attempt["id"], status="running")
    store.update_run(run_id, status="running")
    n = store.mark_interrupted()
    assert n == 1
    assert store.get_run(run_id)["status"] == "paused"
    runner.start(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed")
    assert store.run_attempts(run_id)[0]["status"] == "passed"


def test_retry_attempt(env):
    store, _, _, runner = env
    run_id = runner.create_run("r", "dummy", attempts=1, concurrency=1,
                               task_names=["t_fail.Test"], tags=None)
    runner.start(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed")
    attempt = store.run_attempts(run_id)[0]
    assert attempt["status"] == "failed"
    runner.retry_attempt(attempt["id"])
    assert store.get_attempt(attempt["id"])["status"] == "queued"
    runner.start(run_id)
    assert wait_for(lambda: store.get_run(run_id)["status"] == "completed")


def test_compare(env):
    store, _, _, runner = env
    r1 = runner.create_run("a", "dummy", 1, 2, None, None)
    r2 = runner.create_run("b", "dummy", 1, 2, None, None)
    runner.start(r1)
    runner.start(r2)
    assert wait_for(lambda: all(store.get_run(r)["status"] == "completed"
                                for r in (r1, r2)))
    cmp_data = store.compare([r1, r2])
    assert len(cmp_data["runs"]) == 2
    assert cmp_data["tasks"]["t_pass.Test"][r1]["passed"] == 1

"""Runner edge cases: concurrency bounds, ad-hoc models, error handling,
vision skip, force-stop requeue."""

import time

import pytest

import bench.runner as runner_mod
from bench.config import Config, Defaults, SandboxConfig
from bench.events import EventBus
from bench.registry import Registry, TaskDef
from bench.runner import MAX_WORKERS, Runner
from bench.store import Store

from .fakes import FakeSandbox


def wait_for(pred, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(0.05)
    return False


from bench.core.nodes import Node


class _Boom(Node):
    """A node that raises during run() to exercise the runner's error path
    (PyFunc deliberately swallows exceptions, so it can't be used here)."""
    def run(self, ctx, value):
        raise RuntimeError("intentional boom")
        yield  # pragma: no cover


def _task(name, kind="pass"):
    from bench.dsl import LLMRun, SubstringEvaluator
    if kind == "pass":
        pipe = f"t {name}" >> LLMRun() >> SubstringEvaluator("dummy")
    elif kind == "fail":
        pipe = f"t {name}" >> LLMRun() >> SubstringEvaluator("nope-xyz")
    elif kind == "error":
        pipe = f"t {name}" >> _Boom() >> SubstringEvaluator("x")
    return TaskDef(name=name, module="m", attr=name.split(".")[1], pipeline=pipe,
                   fingerprint="fp")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(runner_mod, "Sandbox", FakeSandbox)
    store = Store(str(tmp_path / "t.db"))
    reg = Registry()
    reg.tasks = {
        "p.Test": _task("p.Test", "pass"),
        "f.Test": _task("f.Test", "fail"),
        "e.Test": _task("e.Test", "error"),
    }
    config = Config(models=[{"name": "dummy", "provider": "dummy"}],
                    sandbox=SandboxConfig(), defaults=Defaults(),
                    db_path=str(tmp_path / "t.db"))
    return store, reg, Runner(store, reg, config, EventBus())


def test_error_task_records_error_status_and_detail(env):
    store, _, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, ["e.Test"], None)
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    a = store.run_attempts(rid)[0]
    assert a["status"] == "error"
    assert "intentional boom" in (store.get_attempt(a["id"])["detail"] or "")


def test_run_completes_with_mixed_outcomes(env):
    store, _, runner = env
    rid = runner.create_run("r", "dummy", 1, 4, None, None)
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    st = {a["task"]: a["status"] for a in store.run_attempts(rid)}
    assert st["p.Test"] == "passed" and st["f.Test"] == "failed" and st["e.Test"] == "error"


def test_set_concurrency_clamped(env):
    store, _, runner = env
    rid = runner.create_run("r", "dummy", 1, 1, ["p.Test"], None)
    runner.set_concurrency(rid, 9999)
    assert store.get_run(rid)["concurrency"] == MAX_WORKERS
    runner.set_concurrency(rid, 0)
    assert store.get_run(rid)["concurrency"] == 1


def test_adhoc_model_at_url(env, monkeypatch):
    # model 'x@http://host/v1' not in config -> built ad hoc.
    store, reg, runner = env
    built = {}
    import bench.runner as rmod

    def fake_build(spec, sysprompt):
        built["spec"] = spec
        from bench.llm import DummyModel
        return DummyModel()
    monkeypatch.setattr(rmod, "build_model", fake_build)
    rid = runner.create_run("r", "mymodel@http://host:9000/v1", 1, 2, ["p.Test"], None)
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    assert built["spec"]["api_base"] == "http://host:9000/v1"
    assert built["spec"]["name"] == "mymodel"


def test_unknown_model_pauses_run_gracefully(env):
    store, _, runner = env
    rid = runner.create_run("r", "does-not-exist", 1, 2, ["p.Test"], None)
    runner.start(rid)
    # model setup fails -> run parked as paused, not crashed
    assert wait_for(lambda: store.get_run(rid)["status"] == "paused")
    # nothing ran
    assert all(a["status"] in ("queued",) for a in store.run_attempts(rid))


def test_vision_task_skipped_without_vision_model(env):
    store, reg, runner = env
    from bench.dsl import LLMVisionRun
    reg.tasks["v.Test"] = TaskDef(
        name="v.Test", module="m", attr="Test",
        pipeline=("draw" >> LLMVisionRun()), needs_vision=True, fingerprint="fp")
    rid = runner.create_run("r", "dummy", 1, 4, ["v.Test"], None)
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    a = store.run_attempts(rid)[0]
    assert a["status"] == "skipped"
    assert "vision" in (store.get_attempt(a["id"])["detail"] or "").lower()


def test_retry_on_completed_run_reopens_and_reruns(env):
    store, _, runner = env
    rid = runner.create_run("r", "dummy", 1, 2, ["f.Test"], None)
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    a = store.run_attempts(rid)[0]
    runner.retry_attempt(a["id"])
    assert store.get_attempt(a["id"])["status"] == "queued"
    runner.resume(rid)
    # wait for the retried attempt itself to finish (status may briefly still
    # read 'completed' from before the new dispatcher flips it to 'running')
    assert wait_for(lambda: store.get_attempt(a["id"])["status"] == "failed")
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")


def test_multiple_attempts_per_task_pass_at_k(env):
    store, _, runner = env
    rid = runner.create_run("r", "dummy", 3, 4, ["p.Test"], None)
    assert len(store.run_attempts(rid)) == 3
    runner.start(rid)
    assert wait_for(lambda: store.get_run(rid)["status"] == "completed")
    assert all(a["status"] == "passed" for a in store.run_attempts(rid))

"""Direct tests of the SQLite store: aggregates, resets, cascades, clipping."""

import pytest

from bench.store import MAX_TEXT, Store, _clip


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "s.db"))


def _make_run(store, tasks=("a.T", "b.T"), attempts=2):
    return store.create_run("r", "m", None, attempts, 4, {"tags": []},
                            list(tasks), {t: "fp" for t in tasks})


def test_create_run_expands_attempts(store):
    rid = _make_run(store, ("a.T", "b.T"), attempts=3)
    rows = store.run_attempts(rid)
    assert len(rows) == 6
    assert {r["idx"] for r in rows} == {0, 1, 2}


def test_run_summary_counts_and_tokens(store):
    rid = _make_run(store)
    rows = store.run_attempts(rid)
    store.update_attempt(rows[0]["id"], status="passed", prompt_tokens=10, completion_tokens=20)
    store.update_attempt(rows[1]["id"], status="failed")
    s = store.run_summary(rid)
    assert s["counts"].get("passed") == 1
    assert s["counts"].get("failed") == 1
    assert s["counts"].get("queued") == 2
    assert s["tokens"]["prompt"] == 10 and s["tokens"]["completion"] == 20
    tasks = {t["task"]: t for t in s["tasks"]}
    assert tasks["a.T"]["passed"] == 1 and tasks["a.T"]["failed"] == 1


def test_steps_cascade_delete_with_run(store):
    rid = _make_run(store)
    aid = store.run_attempts(rid)[0]["id"]
    store.add_step(aid, 1, "llm", "LLMRun", None, "in", "out", {}, 5)
    assert len(store.attempt_steps(aid)) == 1
    store.delete_run(rid)
    # steps gone with the run (FK cascade)
    assert store.attempt_steps(aid) == []


def test_reset_attempt_clears_steps_and_status(store):
    rid = _make_run(store)
    aid = store.run_attempts(rid)[0]["id"]
    store.add_step(aid, 1, "eval", "E", 1, "", "", {}, 0)
    store.update_attempt(aid, status="passed", prompt_tokens=5)
    store.reset_attempt(aid)
    a = store.get_attempt(aid)
    assert a["status"] == "queued" and a["prompt_tokens"] == 0
    assert store.attempt_steps(aid) == []


def test_mark_interrupted_flips_running(store):
    rid = _make_run(store)
    aid = store.run_attempts(rid)[0]["id"]
    store.update_attempt(aid, status="running")
    store.update_run(rid, status="running")
    n = store.mark_interrupted()
    assert n == 1
    assert store.get_attempt(aid)["status"] == "interrupted"
    assert store.get_run(rid)["status"] == "paused"


def test_queued_attempts_includes_interrupted(store):
    rid = _make_run(store)
    rows = store.run_attempts(rid)
    store.update_attempt(rows[0]["id"], status="interrupted")
    store.update_attempt(rows[1]["id"], status="passed")
    q = store.queued_attempts(rid)
    statuses = {r["status"] for r in q}
    assert "interrupted" in statuses and "passed" not in statuses


def test_clip_caps_huge_text():
    big = "x" * (MAX_TEXT + 5000)
    out = _clip(big)
    assert len(out) < len(big) and "clipped" in out


def test_clip_bytes_and_none():
    assert _clip(None) == ""
    assert _clip(b"abc").startswith("<3 bytes")


def test_add_step_ok_none_stays_null(store):
    rid = _make_run(store)
    aid = store.run_attempts(rid)[0]["id"]
    store.add_step(aid, 1, "logic", "Echo", None, "", "", {}, 0)
    step = store.attempt_steps(aid)[0]
    assert step["ok"] is None


def test_compare_across_runs(store):
    r1 = _make_run(store, ("a.T",), attempts=2)
    r2 = _make_run(store, ("a.T",), attempts=2)
    for a in store.run_attempts(r1):
        store.update_attempt(a["id"], status="passed")
    for a in store.run_attempts(r2):
        store.update_attempt(a["id"], status="failed")
    cmp = store.compare([r1, r2])
    assert len(cmp["runs"]) == 2
    assert cmp["tasks"]["a.T"][r1]["passed"] == 2
    assert cmp["tasks"]["a.T"][r2]["passed"] == 0


def test_list_runs_progress_fields(store):
    rid = _make_run(store, ("a.T", "b.T"), attempts=1)
    rows = store.run_attempts(rid)
    store.update_attempt(rows[0]["id"], status="passed")
    run = [r for r in store.list_runs() if r["id"] == rid][0]
    assert run["total_attempts"] == 2 and run["done_attempts"] == 1
    assert run["passed_tasks"] == 1 and run["total_tasks"] == 2

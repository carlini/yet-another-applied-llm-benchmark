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


# ---------------------------------------------------------------------------
# compare() timing analytics (specs/timing-analytics.md)
# ---------------------------------------------------------------------------


def _seed_attempt(store, aid, *, status, gen_steps=(), judge_ms=None,
                  sandbox_ms=None, started_at=None, finished_at=None,
                  prompt_tokens=0, completion_tokens=0):
    """Seed one attempt with LLM[test]/LLM[eval]/run steps and timestamps."""
    idx = 0
    for ms in gen_steps:
        store.add_step(aid, idx, "llm", "LLM[test]", 1, "in", "out", {}, ms)
        idx += 1
    if judge_ms is not None:
        store.add_step(aid, idx, "llm", "LLM[eval]", 1, "in", "out", {}, judge_ms)
        idx += 1
    if sandbox_ms is not None:
        store.add_step(aid, idx, "run", "PythonRun", 1, "in", "out", {}, sandbox_ms)
        idx += 1
    store.update_attempt(aid, status=status, started_at=started_at,
                         finished_at=finished_at, prompt_tokens=prompt_tokens,
                         completion_tokens=completion_tokens)


def test_compare_timing_math(store):
    rid = _make_run(store, ("a.T",), attempts=1)
    aid = store.run_attempts(rid)[0]["id"]
    # LLM[test] steps summing 4000ms; judge 700ms; sandbox 1900ms; total 8000ms
    _seed_attempt(store, aid, status="passed", gen_steps=(1000, 3000),
                  judge_ms=700, sandbox_ms=1900,
                  started_at=100.0, finished_at=108.0)
    cmp = store.compare([rid])
    run = cmp["runs"][0]
    assert run["timing"]["gen"] == {"n": 1, "median_ms": 4000, "p90_ms": 4000}
    assert run["timing"]["total"] == {"n": 1, "median_ms": 8000, "p90_ms": 8000}
    assert run["timing"]["judge_median_ms"] == 700
    assert run["timing"]["sandbox_median_ms"] == 1900
    cell = cmp["tasks"]["a.T"][rid]
    # integer attempt-count "total" must be preserved (not clobbered by timing)
    assert cell["total"] == 1
    assert cell["timing"]["gen"] == {"n": 1, "median_ms": 4000, "p90_ms": 4000}
    assert cell["timing"]["total"] == {"n": 1, "median_ms": 8000, "p90_ms": 8000}


def test_compare_timing_population_filter(store):
    rid = _make_run(store, ("a.T",), attempts=5)
    rows = store.run_attempts(rid)
    # included: passed with gen 200ms
    _seed_attempt(store, rows[0]["id"], status="passed", gen_steps=(200,),
                  started_at=0.0, finished_at=1.0)
    # excluded: error / skipped / queued / started_at NULL (with steps that
    # would otherwise dominate the medians)
    _seed_attempt(store, rows[1]["id"], status="error", gen_steps=(9999,),
                  started_at=0.0, finished_at=100.0)
    _seed_attempt(store, rows[2]["id"], status="skipped", gen_steps=(9999,),
                  started_at=0.0, finished_at=100.0)
    _seed_attempt(store, rows[3]["id"], status="queued", gen_steps=(9999,),
                  started_at=0.0, finished_at=100.0)
    # passed but no started_at -> excluded
    _seed_attempt(store, rows[4]["id"], status="passed", gen_steps=(9999,),
                  started_at=None, finished_at=100.0)
    cmp = store.compare([rid])
    t = cmp["runs"][0]["timing"]
    assert t["gen"]["n"] == 1 and t["gen"]["median_ms"] == 200
    assert t["total"]["n"] == 1 and t["total"]["median_ms"] == 1000
    cell = cmp["tasks"]["a.T"][rid]
    assert cell["timing"]["gen"]["n"] == 1 and cell["timing"]["total"]["n"] == 1


def test_compare_timing_zero_generation(store):
    rid = _make_run(store, ("a.T",), attempts=2)
    rows = store.run_attempts(rid)
    # one with generation, one passed but no LLM[test] step
    _seed_attempt(store, rows[0]["id"], status="passed", gen_steps=(500,),
                  started_at=0.0, finished_at=2.0)
    _seed_attempt(store, rows[1]["id"], status="passed", gen_steps=(),
                  started_at=0.0, finished_at=4.0)
    cmp = store.compare([rid])
    t = cmp["runs"][0]["timing"]
    # gen median only over the attempt with a model call
    assert t["gen"]["n"] == 1 and t["gen"]["median_ms"] == 500
    # total counts both
    assert t["total"]["n"] == 2
    cell = cmp["tasks"]["a.T"][rid]
    assert cell["timing"]["gen"]["n"] == 1 and cell["timing"]["total"]["n"] == 2


def test_compare_timing_single_attempt(store):
    rid = _make_run(store, ("a.T",), attempts=1)
    aid = store.run_attempts(rid)[0]["id"]
    _seed_attempt(store, aid, status="passed", gen_steps=(1234,),
                  started_at=0.0, finished_at=5.0)
    g = store.compare([rid])["runs"][0]["timing"]["gen"]
    assert g["n"] == 1 and g["median_ms"] == 1234 and g["p90_ms"] == 1234


def test_compare_timing_nearest_rank_percentile(store):
    rid = _make_run(store, ("a.T",), attempts=5)
    rows = store.run_attempts(rid)
    for row, ms in zip(rows, (100, 200, 300, 400, 900)):
        _seed_attempt(store, row["id"], status="passed", gen_steps=(ms,),
                      started_at=0.0, finished_at=ms / 1000.0)
    g = store.compare([rid])["tasks"]["a.T"][rid]["timing"]["gen"]
    # nearest-rank: p50 -> xs[ceil(.5*5)-1]=xs[2]=300; p90 -> xs[ceil(.9*5)-1]=xs[4]=900
    assert g["n"] == 5
    assert g["median_ms"] == 300
    assert g["p90_ms"] == 900


def test_compare_additivity(store):
    r1 = _make_run(store, ("a.T",), attempts=2)
    r2 = _make_run(store, ("a.T",), attempts=2)
    for a in store.run_attempts(r1):
        store.update_attempt(a["id"], status="passed")
    for a in store.run_attempts(r2):
        store.update_attempt(a["id"], status="failed")
    cmp = store.compare([r1, r2])
    # existing keys unchanged
    assert len(cmp["runs"]) == 2
    assert cmp["tasks"]["a.T"][r1]["passed"] == 2
    assert cmp["tasks"]["a.T"][r2]["passed"] == 0
    for run in cmp["runs"]:
        for k in ("id", "name", "model", "status", "attempts"):
            assert k in run
        # new keys present
        for k in ("thinking", "eval_model", "concurrency", "timing", "tokens"):
            assert k in run
    for cell in (cmp["tasks"]["a.T"][r1], cmp["tasks"]["a.T"][r2]):
        for k in ("passed", "done", "total", "errors", "timing"):
            assert k in cell
        # existing "total" stays an integer attempt count; timing is nested
        assert isinstance(cell["total"], int)
        for k in ("gen", "total", "completion_median"):
            assert k in cell["timing"]


def test_compare_no_timed_attempts_returns_none(store):
    rid = _make_run(store, ("a.T",), attempts=1)
    aid = store.run_attempts(rid)[0]["id"]
    store.update_attempt(aid, status="error")
    cmp = store.compare([rid])
    t = cmp["runs"][0]["timing"]
    assert t["gen"] == {"n": 0, "median_ms": None, "p90_ms": None}
    assert t["total"] == {"n": 0, "median_ms": None, "p90_ms": None}
    assert t["judge_median_ms"] is None and t["sandbox_median_ms"] is None
    assert cmp["runs"][0]["tokens"] == {
        "prompt_median": None, "completion_median": None,
        "prompt_total": 0, "completion_total": 0}
    cell = cmp["tasks"]["a.T"][rid]
    assert cell["timing"]["gen"] == {"n": 0, "median_ms": None, "p90_ms": None}
    assert cell["timing"]["completion_median"] is None


def test_compare_tokens(store):
    rid = _make_run(store, ("a.T",), attempts=3)
    rows = store.run_attempts(rid)
    # included attempts with token counts
    _seed_attempt(store, rows[0]["id"], status="passed", gen_steps=(10,),
                  started_at=0.0, finished_at=1.0, prompt_tokens=100,
                  completion_tokens=10)
    _seed_attempt(store, rows[1]["id"], status="failed", gen_steps=(10,),
                  started_at=0.0, finished_at=1.0, prompt_tokens=200,
                  completion_tokens=30)
    _seed_attempt(store, rows[2]["id"], status="passed", gen_steps=(10,),
                  started_at=0.0, finished_at=1.0, prompt_tokens=300,
                  completion_tokens=50)
    tok = store.compare([rid])["runs"][0]["tokens"]
    assert tok["prompt_median"] == 200 and tok["completion_median"] == 30
    assert tok["prompt_total"] == 600 and tok["completion_total"] == 90
    assert store.compare([rid])["tasks"]["a.T"][rid]["timing"]["completion_median"] == 30


def test_compare_surfaces_run_config(store):
    rid = store.create_run("r", "qwen3-8b", "judge-model", 1, 8,
                           {"tags": [], "thinking": True}, ["a.T"],
                           {"a.T": "fp"})
    run = store.compare([rid])["runs"][0]
    assert run["thinking"] is True
    assert run["eval_model"] == "judge-model"
    assert run["concurrency"] == 8

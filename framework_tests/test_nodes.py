from bench.core.context import Context
from bench.core.nodes import run_pipeline
from bench.dsl import *
from bench.llm import DummyModel

from .fakes import FakeSandbox


def make_ctx(script=None, sandbox=None):
    return Context(model=DummyModel(script=script), sandbox=sandbox or FakeSandbox())


def test_string_pipeline_substring():
    pipe = "say hi" >> LLMRun() >> SubstringEvaluator("dummy")
    ok, _ = run_pipeline(pipe, make_ctx())
    assert ok


def test_substring_fails():
    pipe = "say hi" >> LLMRun() >> SubstringEvaluator("nonexistent-string-xyz")
    ok, _ = run_pipeline(pipe, make_ctx())
    assert not ok


def test_python_run_end_to_end():
    script = {"hello": "Sure:\n```python\nprint('hello world')\n```"}
    pipe = ("Write hello" >> LLMRun() >> ExtractCode(keep_main=True)
            >> PythonRun() >> SubstringEvaluator("hello world"))
    ok, _ = run_pipeline(pipe, make_ctx(script))
    assert ok


def test_candidate_fanout_recovers():
    """First code block is broken; second one works — pipeline should pass."""
    resp = ("```python\nprint('wrong thing'\n```\n"     # syntax error
            "```python\nprint('correct')\n```")
    script = {"task": resp}
    pipe = ("task" >> LLMRun() >> ExtractCode(keep_main=True)
            >> PythonRun() >> SubstringEvaluator("correct"))
    ok, _ = run_pipeline(pipe, make_ctx(script))
    assert ok


def test_and_or_not():
    ctx = make_ctx({"q": "the answer is blue and green"})
    pipe = "q" >> LLMRun() >> (SubstringEvaluator("blue") & SubstringEvaluator("green"))
    assert run_pipeline(pipe, ctx)[0]
    pipe = "q" >> LLMRun() >> (SubstringEvaluator("red") | SubstringEvaluator("green"))
    assert run_pipeline(pipe, make_ctx({"q": "the answer is blue and green"}))[0]
    pipe = "q" >> LLMRun() >> ~SubstringEvaluator("red")
    assert run_pipeline(pipe, make_ctx({"q": "the answer is blue and green"}))[0]


def test_conversation_keeps_history():
    model = DummyModel()
    ctx = Context(model=model, sandbox=FakeSandbox())
    pipe = ("first" >> LLMConversation() >> LLMConversation("follow-up: <A>"))
    run_pipeline(pipe, ctx)
    # second call must include the first exchange (history of 3 entries)
    assert len(ctx.conv.history) == 4


def test_equal_and_int_evaluators():
    assert run_pipeline("x" >> LLMRun() >> PyFunc(lambda s: "1,234") >> ContainsIntEvaluator(1234),
                        make_ctx())[0]
    assert run_pipeline("x" >> PyFunc(lambda s: "abc") >> EqualEvaluator("abc"), make_ctx())[0]


def test_json_subset_evaluator():
    script = {"give json": 'Here:\n```json\n{"a": 1, "b": {"c": 2}, "extra": 5}\n```'}
    pipe = ("give json" >> LLMRun() >> ExtractJSON()
            >> JSONSubsetEvaluator({"a": 1, "b": {"c": 2}}))
    assert run_pipeline(pipe, make_ctx(script))[0]


def test_setup_and_pyevaluator():
    sandbox = FakeSandbox()

    def setup():
        with open("flag.txt", "w") as f:
            f.write("ok")

    def check():
        return open("flag.txt").read() == "ok"

    pipe = Setup(setup) >> PyEvaluator(check)
    ok, _ = run_pipeline(pipe, make_ctx(sandbox=sandbox))
    assert ok


def test_until_done():
    counter = {"n": 0}

    def body(x):
        counter["n"] += 1
        return str(counter["n"])

    pipe = "0" >> UntilDone(PyFunc(lambda x: int(x or 0) >= 3), PyFunc(body), max_iters=10)
    run_pipeline(pipe, make_ctx())
    assert counter["n"] == 3


def test_steps_recorded():
    records = []
    ctx = Context(model=DummyModel(script={"hi": "```python\nprint('yo')\n```"}),
                  sandbox=FakeSandbox(), on_step=records.append)
    pipe = "hi" >> LLMRun() >> ExtractCode() >> PythonRun() >> SubstringEvaluator("yo")
    ok, _ = run_pipeline(pipe, ctx)
    assert ok
    kinds = [r.kind for r in records]
    assert "llm" in kinds and "extract" in kinds and "run" in kinds and "eval" in kinds


def test_tokens_accumulate():
    ctx = make_ctx()
    run_pipeline("count me" >> LLMRun(), ctx)
    assert ctx.prompt_tokens > 0 and ctx.completion_tokens > 0

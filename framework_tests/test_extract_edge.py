"""Edge-case parser tests — the area most likely to hide bugs."""

import json

from bench.core import extract as ex


# -- thinking tokens -------------------------------------------------------

def test_multiple_think_blocks():
    t = "<think>a</think>keep1<think>b</think>keep2"
    assert ex.strip_thinking(t) == "keep1keep2"


def test_nested_looking_think_and_harmony():
    t = "<|channel|>analysis<|message|>secret<|end|>real answer"
    assert "secret" not in ex.strip_thinking(t)
    assert "real answer" in ex.strip_thinking(t)


def test_think_case_insensitive():
    assert "gone" not in ex.strip_thinking("<THINK>gone</THINK>visible")


def test_unclosed_think_not_at_start_is_kept():
    # a stray opening tag mid-text without close: don't nuke everything
    t = "answer is 5 <think> then rambling"
    out = ex.strip_thinking(t)
    assert "answer is 5" in out


# -- code fences -----------------------------------------------------------

def test_tilde_fence():
    cands = ex.extract_code_candidates("~~~python\nprint('x')\n~~~", lang="python")
    assert cands[0] == "print('x')"


def test_fence_language_aliases():
    cands = ex.extract_code_candidates("```py\nimport os\n```", lang="python")
    assert "import os" in cands[0]


def test_cpp_alias_matches():
    cands = ex.extract_code_candidates("```c++\nint x=1;\n```", lang="cpp")
    assert "int x=1;" in cands[0]


def test_no_fence_returns_bare_text_when_codey():
    cands = ex.extract_code_candidates("def f():\n    return 1")
    assert any("def f" in c for c in cands)


def test_empty_input_no_candidates():
    assert ex.extract_code_candidates("") == []


def test_prose_only_yields_nothing_useful():
    cands = ex.extract_code_candidates("This is just a sentence about cats and dogs.")
    # should not fabricate code; at most the whole text, but no def/import
    assert all("def " not in c for c in cands)


def test_candidate_cap():
    text = "\n".join(f"```python\nx{i}=1\n```" for i in range(20))
    assert len(ex.extract_code_candidates(text, lang="python")) <= ex.MAX_CANDIDATES


# -- JSON ------------------------------------------------------------------

def test_json_with_braces_in_strings():
    text = '{"expr": "a {b} c", "n": 1}'
    obj = json.loads(ex.extract_json_candidates(text)[0])
    assert obj["expr"] == "a {b} c" and obj["n"] == 1


def test_json_largest_object_first():
    # a tiny example object then the real bigger one
    text = 'example: {"a":1}\n\nreal: {"a":1,"b":2,"c":3}'
    top = json.loads(ex.extract_json_candidates(text)[0])
    assert top == {"a": 1, "b": 2, "c": 3}


def test_json_array_extracted():
    cands = ex.extract_json_candidates("the list is [1, 2, 3] ok")
    assert [1, 2, 3] in [json.loads(c) for c in cands]


def test_json_python_literal_fallback():
    cands = ex.extract_json_candidates("{'a': True, 'b': None}")
    assert cands and json.loads(cands[0]) == {"a": True, "b": None}


def test_json_nested_object():
    text = '{"outer": {"inner": [1, {"deep": 2}]}}'
    obj = json.loads(ex.extract_json_candidates(text)[0])
    assert obj["outer"]["inner"][1]["deep"] == 2


def test_json_ignores_prose_braces():
    # a set-like {x} that isn't valid json shouldn't crash extraction
    cands = ex.extract_json_candidates("use {this} and {that}, then {\"ok\": 1}")
    assert any(json.loads(c) == {"ok": 1} for c in cands)


# -- normalization ---------------------------------------------------------

def test_normalize_smart_quotes_and_dashes():
    assert ex.normalize_for_comparison("“q” — ‘x’") == '"q" - \'x\''


def test_normalize_collapses_spaces_for_comparison():
    assert ex.normalize_for_comparison("a    b\tc") == "a b c"


def test_normalize_crlf():
    assert "\r" not in ex.normalize_for_extraction("a\r\nb\rc")


# -- final answer ----------------------------------------------------------

def test_final_answer_strips_bullets_and_bold():
    assert ex.extract_final_answer("stuff\nFinal answer: - **the value**") == "the value"


def test_final_answer_none_when_absent():
    assert ex.extract_final_answer("no marker here") == ""


# -- python main stripping -------------------------------------------------

def test_strip_main_keeps_defs():
    code = "import os\n\ndef f():\n    return 1\n\nif __name__ == '__main__':\n    f()"
    out = ex.strip_python_main_blocks(code)
    assert "def f" in out and "__main__" not in out


def test_strip_main_syntax_error_returns_original():
    bad = "def f(:\n  pass"
    assert ex.strip_python_main_blocks(bad) == bad

from bench.core import extract as ex


def test_strip_thinking_basic():
    assert ex.strip_thinking("<think>reasoning</think>answer").strip() == "answer"


def test_strip_thinking_unclosed():
    out = ex.strip_thinking("<think>still reasoning but truncated... print('x')")
    assert "print('x')" in out


def test_fenced_block_with_lang():
    text = "Here you go:\n```python\nprint('hi')\n```\nDone."
    cands = ex.extract_code_candidates(text, lang="python")
    assert cands[0] == "print('hi')"


def test_fenced_block_unterminated():
    text = "```python\nprint('truncated')"
    cands = ex.extract_code_candidates(text, lang="python")
    assert any("print('truncated')" in c for c in cands)


def test_prefers_matching_lang():
    text = ("Run it like this:\n```bash\npython main.py\n```\n"
            "The code:\n```python\ndef f():\n    return 1\n```")
    cands = ex.extract_code_candidates(text, lang="python")
    assert cands[0].startswith("def f")


def test_multiple_python_blocks_concatenated_candidate():
    text = "```python\ndef a():\n    return 1\n```\ntext\n```python\ndef b():\n    return 2\n```"
    cands = ex.extract_code_candidates(text, lang="python")
    assert any("def a" in c and "def b" in c for c in cands)


def test_unfenced_code():
    text = "Sure! Here is the program:\n\nimport os\nprint(os.getcwd())\n\nThis works because of magic that prints the dir."
    cands = ex.extract_code_candidates(text)
    assert any("import os" in c and "magic" not in c for c in cands)


def test_strip_main_block():
    code = "def f():\n    return 1\n\nif __name__ == '__main__':\n    print(f())"
    out = ex.strip_python_main_blocks(code)
    assert "__main__" not in out and "def f" in out


def test_json_extraction_from_fence():
    text = 'Answer:\n```json\n{"a": 1, "b": [2, 3]}\n```'
    cands = ex.extract_json_candidates(text)
    import json
    assert json.loads(cands[0]) == {"a": 1, "b": [2, 3]}


def test_json_trailing_comma():
    text = '{"a": 1, "b": 2,}'
    cands = ex.extract_json_candidates(text)
    import json
    assert json.loads(cands[0]) == {"a": 1, "b": 2}


def test_json_embedded_in_prose():
    text = 'The result is {"name": "x", "vals": [1,2]} as requested.'
    cands = ex.extract_json_candidates(text)
    import json
    assert {"name": "x", "vals": [1, 2]} in [json.loads(c) for c in cands]


def test_normalize_unicode():
    assert ex.normalize_for_comparison("a’b — c") == "a'b - c"


def test_final_answer():
    assert ex.extract_final_answer("blah\nFinal Answer: **42**\nmore") == "42"

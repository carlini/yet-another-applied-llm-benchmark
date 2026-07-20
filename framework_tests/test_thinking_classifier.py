"""Tests for the stateful ThinkingClassifier.

Covers R3 (field-based classification), R4 (tag-based with state across
chunks), R5 (non-thinking models emit answer-only).
"""

import pytest

from bench.core.extract import ThinkingClassifier
from bench.llm.client import LLMStreamChunk


def chunk(reasoning_content="", content=""):
    return LLMStreamChunk(reasoning_content=reasoning_content, content=content)


def collect(chunks):
    """Feed all chunks into a fresh classifier, return list of (kind, text)."""
    c = ThinkingClassifier()
    out = []
    for ch in chunks:
        out.extend(c.feed(ch))
    return out, c


# -- Field-based mode ------------------------------------------------------

def test_field_based_simple():
    """Covers AE2 / R3: field-based routing when reasoning_content is non-empty."""
    out, _ = collect([
        chunk(reasoning_content="thinking..."),
        chunk(content="the answer"),
    ])
    assert out == [
        ("thinking", "thinking..."),
        ("answer", "the answer"),
    ]


def test_field_based_locks_in_after_first_reasoning():
    """Once reasoning_content is seen, mode is field — even if later chunks
    embed <think> tags in content."""
    out, _ = collect([
        chunk(reasoning_content="think A"),
        chunk(content="<think>tag in answer</think> rest"),
    ])
    # Second chunk's content goes entirely to answer (no tag parsing in field mode)
    assert out == [
        ("thinking", "think A"),
        ("answer", "<think>tag in answer</think> rest"),
    ]


def test_field_based_both_fields_in_one_chunk():
    """A single chunk carrying both reasoning and content yields both."""
    out, _ = collect([
        chunk(reasoning_content="r", content="c"),
    ])
    assert out == [("thinking", "r"), ("answer", "c")]


# -- Tag-based mode across chunks ------------------------------------------

def test_tag_based_across_chunks():
    """Covers AE1 / R4: <think> open in one chunk, body in another, close in
    a third, then answer text."""
    out, _ = collect([
        chunk(content="<think>"),
        chunk(content="reasoning here"),
        chunk(content="</think>"),
        chunk(content="the answer"),
    ])
    assert out == [
        ("thinking", "reasoning here"),
        ("answer", "the answer"),
    ]


def test_tag_based_inline_in_single_chunk():
    """A single chunk with embedded think tags splits correctly."""
    out, _ = collect([
        chunk(content="<think>reasoning</think>answer"),
    ])
    assert out == [
        ("thinking", "reasoning"),
        ("answer", "answer"),
    ]


def test_tag_based_spanning_chunk_boundary():
    """R4 edge case: `<thi` then `nk>` is text until the tag completes, then
    reclassified. The classifier must not emit the partial tag as answer."""
    out, _ = collect([
        chunk(content="before <thi"),
        chunk(content="nk>inside</think>after"),
    ])
    # "before " is answer, "inside" is thinking, "after" is answer
    kinds = [k for k, _ in out]
    texts = [t for _, t in out]
    assert "before " in texts
    assert "inside" in texts
    assert "after" in texts
    assert kinds.count("thinking") >= 1
    assert kinds.count("answer") >= 2


def test_tag_unclosed_at_end_is_thinking():
    """Covers AE6 / R4: stream ending inside <think> routes everything after
    the open tag as thinking; classifier signals incomplete."""
    c = ThinkingClassifier()
    out = []
    for ch in [chunk(content="<think>"), chunk(content="partial reasoning")]:
        out.extend(c.feed(ch))
    out.extend(c.finalize())  # iterate to fire side-effects
    assert any(t == "partial reasoning" for _, t in out)
    assert c.incomplete is True


def test_tag_thinking_variant_recognized():
    """R4: <thinking>...</thinking> is treated the same as <think>...</think>."""
    out, _ = collect([
        chunk(content="<thinking>brain</thinking>done"),
    ])
    assert ("thinking", "brain") in out
    assert ("answer", "done") in out


def test_tag_reasoning_variant_recognized():
    """R4: <reasoning>...</reasoning> is treated the same as <think>...</think>."""
    out, _ = collect([
        chunk(content="<reasoning>logic</reasoning>output"),
    ])
    assert ("thinking", "logic") in out
    assert ("answer", "output") in out


# -- Non-thinking model ----------------------------------------------------

def test_non_thinking_model_answer_only():
    """Covers AE3 / R5: chunks with only content produce only answer tuples;
    no thinking tuples are emitted."""
    out, c = collect([
        chunk(content="just "),
        chunk(content="an answer"),
    ])
    assert all(k == "answer" for k, _ in out)
    assert "".join(t for _, t in out) == "just an answer"
    assert c.incomplete is False


def test_non_thinking_no_empty_tuples_leak():
    """No empty ('answer', '') tuples leak through when chunks are skipped."""
    out, _ = collect([
        chunk(content="a"),
        chunk(),  # empty delta — should yield nothing
        chunk(content="b"),
    ])
    assert out == [("answer", "a"), ("answer", "b")]


def test_empty_chunk_does_not_set_mode():
    """The very first chunk being empty does not pin mode; the next chunk
    decides."""
    c = ThinkingClassifier()
    out = []
    out.extend(c.feed(chunk()))  # nothing
    out.extend(c.feed(chunk(content="answer text")))
    assert out == [("answer", "answer text")]


# -- Multiple think blocks -------------------------------------------------

def test_multiple_think_blocks():
    """Two think/answer pairs in sequence route correctly."""
    out, _ = collect([
        chunk(content="<think>r1</think>a1"),
        chunk(content=" "),
        chunk(content="<think>r2</think>a2"),
    ])
    thinking_texts = [t for k, t in out if k == "thinking"]
    answer_texts = [t for k, t in out if k == "answer"]
    assert "r1" in thinking_texts and "r2" in thinking_texts
    assert "a1" in "".join(answer_texts)
    assert "a2" in "".join(answer_texts)

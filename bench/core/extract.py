"""Robust parsers for LLM output: thinking-token stripping, code extraction,
JSON extraction, and text normalization.

These are deliberately conservative: they yield *candidates* in decreasing
order of confidence and let the pipeline try each one downstream.
"""

from __future__ import annotations

import ast
import json
import re
import unicodedata

# ---------------------------------------------------------------------------
# Thinking-token stripping
# ---------------------------------------------------------------------------

_THINK_TAG_RE = re.compile(
    r"<(think|thinking|seed:think|reasoning)>.*?</\1>", re.DOTALL | re.IGNORECASE
)
# Harmony / GPT-OSS channel format
_HARMONY_RES = [
    re.compile(r"<\|start\|>assistant<\|channel\|>(analysis|commentary)<\|message\|>.*?<\|end\|>", re.DOTALL),
    re.compile(r"<\|channel\|>(analysis|commentary)<\|message\|>.*?<\|end\|>", re.DOTALL),
]


def strip_thinking(text: str) -> str:
    """Remove reasoning/thinking segments from a model response.

    Handles <think>...</think> (and variants), Harmony analysis channels, and
    the degenerate case of a response that *opens* a think tag but never
    closes it (common with truncation) — in that case, if a closing tag
    appears nowhere, we keep the text as-is unless the whole response starts
    with the tag, in which case we drop the tag itself.
    """
    if not isinstance(text, str):
        return text
    out = _THINK_TAG_RE.sub("", text)
    for rx in _HARMONY_RES:
        out = rx.sub("", out)
    # Unclosed think tag at the start of the response: keep the content but
    # drop the marker so downstream heuristics still work.
    m = re.match(r"\s*<(think|thinking|seed:think|reasoning)>", out, re.IGNORECASE)
    if m and "</" + m.group(1).lower() + ">" not in out.lower():
        out = out[m.end():]
    return out


# ---------------------------------------------------------------------------
# Unicode / whitespace normalization
# ---------------------------------------------------------------------------

_UNICODE_MAP = str.maketrans({
    " ": " ", " ": " ", " ": " ",
    "‐": "-", "‑": "-", "‒": "-", "–": "-",
    "—": "-", "−": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"',
})


def normalize_for_extraction(text: str) -> str:
    if not isinstance(text, str):
        return text
    text = strip_thinking(text)
    text = unicodedata.normalize("NFKC", text).translate(_UNICODE_MAP)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def normalize_for_comparison(text: str) -> str:
    if not isinstance(text, str):
        return text
    text = normalize_for_extraction(text)
    return re.sub(r"[ \t]+", " ", text)


# ---------------------------------------------------------------------------
# Fenced code blocks
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(
    r"^(?P<fence>```+|~~~+)[ \t]*(?P<lang>[\w#+.-]*)[ \t]*\n"
    r"(?P<body>.*?)"
    r"^(?P=fence)[ \t]*$",
    re.DOTALL | re.MULTILINE,
)
# An opening fence that never closes (truncated responses).
_OPEN_FENCE_RE = re.compile(
    r"^(```+|~~~+)[ \t]*(?P<lang>[\w#+.-]*)[ \t]*\n(?P<body>.*)\Z",
    re.DOTALL | re.MULTILINE,
)

_LANG_ALIASES = {
    "python": {"python", "py", "python3"},
    "c": {"c"},
    "cpp": {"cpp", "c++", "cxx", "cc"},
    "rust": {"rust", "rs"},
    "swift": {"swift"},
    "bash": {"bash", "sh", "shell", "zsh", "console"},
    "sql": {"sql", "sqlite", "sqlite3"},
    "javascript": {"javascript", "js", "node"},
    "html": {"html", "htm", "xml", "svg"},
    "json": {"json", "jsonc", "json5"},
    "assembly": {"assembly", "asm"},
}


def _lang_matches(tag: str, want: str) -> bool:
    tag = (tag or "").lower()
    want = (want or "").lower()
    if not want:
        return True
    for canon, aliases in _LANG_ALIASES.items():
        if want in aliases or want == canon:
            return tag in aliases or tag == canon
    return tag == want


def fenced_blocks(text: str) -> list[tuple[str, str]]:
    """Return (lang_tag, body) for every fenced block, including a trailing
    unterminated one."""
    blocks = [(m.group("lang"), m.group("body").strip("\n"))
              for m in _FENCE_RE.finditer(text)]
    # look for a dangling open fence after the last closed block
    tail_start = 0
    for m in _FENCE_RE.finditer(text):
        tail_start = m.end()
    tail = text[tail_start:]
    m = _OPEN_FENCE_RE.search(tail)
    if m and m.group("body").strip():
        blocks.append((m.group("lang"), m.group("body").strip("\n")))
    return blocks


# ---------------------------------------------------------------------------
# Heuristic "does this line look like code / prose"
# ---------------------------------------------------------------------------

_ASSEMBLY_OPS = {
    "SET", "ADD", "SUB", "MUL", "DIV", "MOD", "EQ", "NEQ", "LT", "LTE",
    "GT", "GTE", "INC", "DEC", "JMP", "JT", "JF", "LOAD", "STORE", "HCF",
}

_CODE_START_RE = re.compile(
    r"^(?:from|import|def|class|return|if|for|while|try|except|with|async"
    r"|fn|let|const|var|use|mod|impl|pub"
    r"|public|private|static|template|typedef|struct|enum|union"
    r"|SELECT|INSERT|UPDATE|DELETE|CREATE|DROP|ALTER|BEGIN|END|PRAGMA"
    r"|#!/|#include|#define|package|func)\b"
)

_SHELL_INVOCATION_RE = re.compile(
    r"^(?:\$\s+)?(?:pip3?|python3?|uv|cargo|rustc|gcc|g\+\+|clang|swiftc?"
    r"|node|npm|pnpm|yarn|make|cmake|git)\s"
)


def _looks_like_code_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return True
    if s.startswith("```") or s.startswith("~~~"):
        return False
    if s.startswith(("#", "//", "/*", "*/", "--", ";")):
        return True
    if re.match(r"^[A-Za-z_][\w]*:\s*(?:;.*)?$", s):  # labels
        return True
    if _CODE_START_RE.match(s):
        return True
    first = s.replace(",", " ").split()[0]
    if first.upper() in _ASSEMBLY_OPS:
        return True
    if any(tok in s for tok in ("{", "}", "();", " = ", "->", "::",
                                "<html", "</", "println!", "printf(", "=>",
                                ");", "&&", "||")):
        return True
    # bare call / statement: print('x'), foo.bar(baz);
    if re.match(r"^[A-Za-z_][\w.]*\(.*\)[;:]?\s*$", s):
        return True
    return False


def _looks_like_prose_line(line: str) -> bool:
    s = line.strip()
    if not s:
        return False
    if s.startswith("|") and s.endswith("|"):
        return True
    if re.match(r"^[*+-]\s+\w", s) and " = " not in s:
        return True
    if re.match(r"^\d+\.\s+[A-Z]", s):
        return True
    if _SHELL_INVOCATION_RE.match(s):
        return True
    if _looks_like_code_line(s):
        return False
    words = re.findall(r"[A-Za-z]{3,}", s)
    return len(words) >= 4 and s.endswith((".", ":", "!", "?"))


def _unfenced_candidate(text: str) -> str:
    """Best-effort extraction of a code region from unfenced prose."""
    lines = text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if not line.strip():
            continue
        if _looks_like_code_line(line) and not _looks_like_prose_line(line):
            start_idx = idx
            break
    if start_idx is None:
        return ""
    out, prose_streak = [], 0
    for line in lines[start_idx:]:
        if line.strip().startswith(("```", "~~~")):
            break
        if not line.strip():
            out.append(line)
            prose_streak = 0
            continue
        if _looks_like_prose_line(line):
            prose_streak += 1
            if prose_streak >= 2:
                break
            continue
        prose_streak = 0
        out.append(line)
    return "\n".join(out).strip("\n")


# ---------------------------------------------------------------------------
# Python helpers
# ---------------------------------------------------------------------------

_PY_MARKERS = [
    r"^\s*def\s+\w+", r"^\s*class\s+\w+", r"^\s*from\s+[\w.]+\s+import",
    r"^\s*import\s+\w+", r"^\s*@\w", r"^\s*if\s+__name__\s*==",
    r"^\s*async\s+def\s+\w+",
]


def looks_like_python(candidate: str) -> bool:
    if not isinstance(candidate, str) or not candidate.strip():
        return False
    return any(re.search(m, candidate, re.MULTILINE) for m in _PY_MARKERS)


def has_python_definition(candidate: str) -> bool:
    return bool(re.search(r"^\s*(?:async\s+def|def|class)\b", candidate, re.MULTILINE))


def _is_main_guard(node: ast.AST) -> bool:
    if not isinstance(node, ast.If):
        return False
    t = node.test
    return (
        isinstance(t, ast.Compare)
        and len(t.ops) == 1 and isinstance(t.ops[0], ast.Eq)
        and isinstance(t.left, ast.Name) and t.left.id == "__name__"
        and len(t.comparators) == 1
        and isinstance(t.comparators[0], ast.Constant)
        and t.comparators[0].value == "__main__"
    )


def strip_python_main_blocks(candidate: str) -> str:
    """Remove `if __name__ == "__main__":` blocks (so appended test cases run)."""
    try:
        tree = ast.parse(candidate)
    except SyntaxError:
        return candidate
    ranges = [(n.lineno, n.end_lineno) for n in tree.body
              if _is_main_guard(n) and getattr(n, "end_lineno", None)]
    if not ranges:
        return candidate
    lines = candidate.splitlines()
    kept = [l for i, l in enumerate(lines, start=1)
            if not any(a <= i <= b for a, b in ranges)]
    return "\n".join(kept).strip("\n")


# ---------------------------------------------------------------------------
# Code candidate extraction (main entry)
# ---------------------------------------------------------------------------

MAX_CANDIDATES = 6


def extract_code_candidates(text: str, lang: str | None = None) -> list[str]:
    """Return candidate code strings, best-first.

    Order of preference:
      1. fenced blocks whose language tag matches `lang`
      2. untagged fenced blocks
      3. concatenation of all matching fenced blocks (multi-part answers)
      4. any other fenced block
      5. heuristic unfenced extraction
      6. the whole normalized text, if it plausibly is bare code
    """
    normalized = normalize_for_extraction(text)
    blocks = fenced_blocks(normalized)

    matching, untagged, others = [], [], []
    for tag, body in blocks:
        if not body.strip():
            continue
        if lang and _lang_matches(tag, lang) and tag:
            matching.append(body)
        elif not tag:
            untagged.append(body)
        else:
            others.append(body)

    candidates: list[str] = []
    candidates.extend(matching)
    candidates.extend(untagged)
    if len(matching) > 1:
        candidates.append("\n\n".join(matching))
    if not lang:
        candidates.extend(others)
    else:
        # blocks tagged with a *different* language are last-resort
        candidates.extend(others)

    unfenced = _unfenced_candidate(normalized)
    if unfenced:
        candidates.append(unfenced)

    if not blocks and normalized.strip() and normalized.strip() not in candidates:
        candidates.append(normalized.strip())

    # dedupe preserving order
    seen, out = set(), []
    for c in candidates:
        c = c.strip("\n")
        if c and c not in seen:
            out.append(c)
            seen.add(c)
    return out[:MAX_CANDIDATES]


# ---------------------------------------------------------------------------
# JSON extraction
# ---------------------------------------------------------------------------

_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _try_parse_json(snippet: str):
    try:
        return json.loads(snippet)
    except json.JSONDecodeError:
        pass
    # trailing commas
    fixed = _TRAILING_COMMA_RE.sub(r"\1", snippet)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        pass
    # Python-literal style ({'a': True, ...})
    try:
        obj = ast.literal_eval(snippet)
        if isinstance(obj, (dict, list)):
            return obj
    except (ValueError, SyntaxError):
        pass
    return None


def extract_json_candidates(text: str) -> list[str]:
    """Return serialized-JSON candidates found in the text, best-first."""
    normalized = normalize_for_extraction(text)
    candidates: list[str] = []

    # fenced ```json blocks first
    for tag, body in fenced_blocks(normalized):
        if _lang_matches(tag, "json") or not tag:
            obj = _try_parse_json(body.strip())
            if obj is not None:
                candidates.append(json.dumps(obj))

    # balanced scan from every { or [
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\[{]", normalized):
        snippet = normalized[m.start():].lstrip()
        try:
            parsed, _end = decoder.raw_decode(snippet)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, (dict, list)):
            candidates.append(json.dumps(parsed))

    # tolerant whole-text parse
    obj = _try_parse_json(normalized.strip())
    if obj is not None:
        candidates.append(json.dumps(obj))

    seen, out = set(), []
    for c in candidates:
        if c not in seen:
            out.append(c)
            seen.add(c)
    # Prefer the largest top-level object: models often emit a small example
    # first and the real answer later. Stable-sort by length descending.
    out.sort(key=len, reverse=True)
    return out[:MAX_CANDIDATES]


# ---------------------------------------------------------------------------
# Final-answer extraction (for judge context)
# ---------------------------------------------------------------------------

def _unwrap_markdown_inline(text: str) -> str:
    value = text.strip()
    prev = None
    while value != prev and value:
        prev = value
        value = re.sub(r"^\*\*(.*?)\*\*$", r"\1", value.strip(), flags=re.DOTALL)
        value = re.sub(r"^\*(.*?)\*$", r"\1", value.strip(), flags=re.DOTALL)
        value = re.sub(r"^`(.*?)`$", r"\1", value.strip(), flags=re.DOTALL)
    return value.strip()


def extract_final_answer(text: str) -> str:
    if not isinstance(text, str):
        return ""
    normalized = normalize_for_extraction(text).strip()
    if not normalized:
        return ""
    match = None
    for m in re.finditer(r"(?:final answer|answer)\s*[:=]\s*", normalized, re.IGNORECASE):
        match = m
    if match is None:
        return ""
    candidate = normalized[match.end():].strip()
    if not candidate:
        return ""
    first_line = candidate.splitlines()[0].strip()
    # Drop a single leading list/quote marker ("- ", "* ", "+ ", "> ") but not
    # a "**bold**" opener, so bulleted-and-bold answers still unwrap cleanly.
    first_line = re.sub(r"^\s*[>\-+*]\s+", "", first_line)
    return _unwrap_markdown_inline(first_line).strip()

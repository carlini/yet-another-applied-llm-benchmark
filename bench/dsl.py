"""Star-import surface for task files: `from bench.dsl import *`.

Task files look like the original benchmark:

    from bench.dsl import *

    DESCRIPTION = "What this task checks."
    TAGS = ["code", "python"]

    TestSomething = (
        "prompt..." >> LLMRun() >> ExtractCode() >> PythonRun()
        >> SubstringEvaluator("expected")
    )
"""

from .core.context import EVAL_LLM, LLM, PYTHON_ENV, VISION_EVAL_LLM
from .core.nodes import (AgentRun, AndNode, BashRun, ContainsIntEvaluator,
                         CppRun, CRun, Echo, EqualEvaluator, ExtractCode,
                         ExtractJSON, JSONSubsetEvaluator, LLMConversation,
                         LLMRun, LLMVisionRun, MakeFile, MakeFilesFromJSON,
                         Node, NotNode, OrNode, PyEvaluator, PyFunc, PythonRun,
                         RegexEvaluator, RustRun, SeleniumDraw,
                         SendStdoutReceiveStdin, Setup, SQLRun, StartDockerJob,
                         StringNode, SubstringEvaluator, SwiftRun, TerminalRun,
                         ThenNode, UntilDone)

__all__ = [
    "Node", "StringNode", "ThenNode", "AndNode", "OrNode", "NotNode",
    "Echo", "PyFunc", "UntilDone",
    "LLMRun", "LLMConversation", "LLMVisionRun",
    "ExtractCode", "ExtractJSON",
    "Setup", "PyEvaluator", "MakeFile", "MakeFilesFromJSON",
    "PythonRun", "SwiftRun", "SQLRun", "BashRun", "TerminalRun",
    "RustRun", "CRun", "CppRun",
    "StartDockerJob", "SendStdoutReceiveStdin", "AgentRun",
    "SubstringEvaluator", "RegexEvaluator", "ContainsIntEvaluator",
    "EqualEvaluator", "JSONSubsetEvaluator", "SeleniumDraw",
    "LLM", "EVAL_LLM", "VISION_EVAL_LLM", "PYTHON_ENV",
    "make_python_test", "make_swift_test", "make_c_test",
]


# -- helpers used by many tasks --------------------------------------------

def make_python_test(q_and_a, header=""):
    qs = [header]
    for q, a in q_and_a:
        qs.append(f"""
answer = {q}
expected = {a}
assert answer == expected, f'Wrong answer; got {{answer}} instead of {{expected}}'""")
    qs.append("print('All tests passed')")
    return "\n".join(qs), "All tests passed"


def make_swift_test(q_and_a, header="", extra_methods=""):
    qs = [header, extra_methods]
    qs.append("""
import Foundation

func assert(_ condition: Bool, _ message: String) {
    guard condition else {
        print(message)
        exit(1)
    }
}

""")
    for q, a in q_and_a:
        qs.append(f"""
let answer = {q}
let expected = {a}
assert(answer == expected, "Wrong answer; got \\(answer) instead of \\(expected)")
""")
    qs.append('print("All tests passed")')
    return "\n".join(qs), "All tests passed"


def make_c_test(q_and_a, header="", extra_methods=""):
    qs = []
    qs.append("#include<stdio.h>\n#include<stdlib.h>\n" + extra_methods + "\nint main() {")
    qs.append(header)
    for q, a in q_and_a:
        qs.append(f"""
int answer = {q};
int expected = {a};
if (answer != expected) {{
    printf("Wrong answer; got %d instead of %d.\\n", answer, expected);
    exit(1);
}}""")
    qs.append('printf("All tests passed\\n");')
    qs.append("}")
    return "\n".join(qs), "All tests passed"

from bench.dsl import *

DESCRIPTION = ("Agentic (Claude-Code style): a small project has a buggy function and a "
               "failing pytest suite. The model must explore, edit the source, and get the "
               "tests to pass — graded on the actual test result, not its explanation.")

TAGS = ["agent", "tool-use", "coding", "debugging", "python"]


def setup():
    import os
    os.makedirs("proj", exist_ok=True)
    with open("proj/calc.py", "w") as f:
        f.write(
            "def running_max(nums):\n"
            "    # BUG: should return the running maximum at each index\n"
            "    out = []\n"
            "    m = 0\n"          # bug: assumes non-negative; fails on negatives / first elem
            "    for n in nums:\n"
            "        if n > m:\n"
            "            m = n\n"
            "        out.append(m)\n"
            "    return out\n"
        )
    with open("proj/test_calc.py", "w") as f:
        f.write(
            "from calc import running_max\n\n"
            "def test_basic():\n"
            "    assert running_max([1, 3, 2, 5, 4]) == [1, 3, 3, 5, 5]\n\n"
            "def test_negatives():\n"
            "    assert running_max([-5, -2, -8, -1]) == [-5, -2, -2, -1]\n\n"
            "def test_single():\n"
            "    assert running_max([-3]) == [-3]\n"
        )


goal = """\
There is a Python project in the ./proj directory. Running its tests currently fails:
`cd proj && python3 -m pytest -q` reports failures in test_calc.py.

Fix the bug in proj/calc.py so that ALL tests pass. Do not modify the tests.
Verify by running the test suite before you finish.
"""


def check():
    import subprocess
    r = subprocess.run(["python3", "-m", "pytest", "-q"], cwd="proj",
                       capture_output=True, text=True)
    return r.returncode == 0 and "3 passed" in (r.stdout + r.stderr)


TestAgentFixFailingTests = (
    Setup(setup) >> goal >> AgentRun(max_turns=16) >> PyEvaluator(check)
)

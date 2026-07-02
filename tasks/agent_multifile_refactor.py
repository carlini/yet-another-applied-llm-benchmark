from bench.dsl import *

DESCRIPTION = ("Agentic (Claude-Code style): rename a function across a multi-file project "
               "using search + edit tools, keeping everything runnable. Tests the model's "
               "ability to make a consistent cross-file change.")

TAGS = ["agent", "tool-use", "coding", "python", "refactor"]


def setup():
    import os
    os.makedirs("app", exist_ok=True)
    with open("app/util.py", "w") as f:
        f.write("def calc_total(items):\n    return sum(items)\n")
    with open("app/report.py", "w") as f:
        f.write("from util import calc_total\n\n"
                "def summary(items):\n"
                "    return f'total={calc_total(items)}'\n")
    with open("app/main.py", "w") as f:
        f.write("from util import calc_total\n"
                "from report import summary\n\n"
                "if __name__ == '__main__':\n"
                "    print(calc_total([1,2,3]))\n"
                "    print(summary([1,2,3]))\n")


goal = """\
In the ./app directory there is a small Python project with a function named
`calc_total` defined in app/util.py and used in app/report.py and app/main.py.

Rename `calc_total` to `sum_items` EVERYWHERE it appears (definition and all
call sites / imports), so the project still runs. After renaming, verify with
`cd app && python3 main.py` — it should print:
6
total=6

The name `calc_total` must not appear anywhere afterwards. Finish when done.
"""


def check():
    import os
    import subprocess
    # no occurrences of the old name remain
    for fn in os.listdir("app"):
        if fn.endswith(".py"):
            if "calc_total" in open(os.path.join("app", fn)).read():
                return False
    r = subprocess.run(["python3", "main.py"], cwd="app", capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    return r.returncode == 0 and out == ["6", "total=6"]


TestAgentMultifileRefactor = (
    Setup(setup) >> goal >> AgentRun(max_turns=18) >> PyEvaluator(check)
)

from bench.dsl import *

DESCRIPTION = ("Agentic (Claude-Code style): a data-wrangling task solved by exploring files "
               "and running shell commands. Tests tool-driven investigation rather than "
               "one-shot code generation.")

TAGS = ["agent", "tool-use", "bash", "data"]


def setup():
    import os
    os.makedirs("logs", exist_ok=True)
    lines = []
    # 3 distinct users; user 'carol' appears most (build known ground truth)
    for u, n in [("alice", 2), ("bob", 3), ("carol", 5), ("dave", 1)]:
        for i in range(n):
            lines.append(f"2026-06-0{(i%9)+1} INFO user={u} action=login")
    # shuffle-ish deterministic
    with open("logs/app.log", "w") as f:
        f.write("\n".join(lines) + "\n")


goal = """\
The file ./logs/app.log contains lines of the form:
  <date> INFO user=<name> action=login

Find which user has the most login lines, and write ONLY that username (no
newline-trailing spaces, just the name) into a file called `answer.txt` in the
current directory. Use shell tools to investigate. Finish when answer.txt is
correct.
"""


def check():
    try:
        return open("answer.txt").read().strip() == "carol"
    except FileNotFoundError:
        return False


TestAgentBashPipeline = (
    Setup(setup) >> goal >> AgentRun(max_turns=14) >> PyEvaluator(check)
)

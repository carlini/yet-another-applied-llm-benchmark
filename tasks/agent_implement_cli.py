from bench.dsl import *

DESCRIPTION = ("Agentic (Claude-Code style): implement a small CLI from a spec by writing "
               "files and running it in the sandbox. Graded by executing the finished CLI.")

TAGS = ["agent", "tool-use", "coding", "python"]

goal = """\
Create a command-line tool `wordstats.py` in the current directory.

Spec: `python3 wordstats.py <file>` prints exactly two lines:
  lines: <number of lines in the file>
  words: <number of whitespace-separated words in the file>

For example, for a file containing "hello world\\nfoo bar baz\\n" it must print:
  lines: 2
  words: 5

Create the file, then test it yourself on a sample input to make sure the output
format is exact (lowercase labels, a colon, one space, the number). Finish only
once it works.
"""


def check():
    import subprocess
    with open("sample.txt", "w") as f:
        f.write("hello world\nfoo bar baz\n")
    r = subprocess.run(["python3", "wordstats.py", "sample.txt"],
                       capture_output=True, text=True)
    out = r.stdout.strip().splitlines()
    return len(out) >= 2 and out[0].strip() == "lines: 2" and out[1].strip() == "words: 5"


TestAgentImplementCLI = goal >> AgentRun(max_turns=14) >> PyEvaluator(check)

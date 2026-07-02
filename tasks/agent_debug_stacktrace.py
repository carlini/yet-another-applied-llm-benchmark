from bench.dsl import *

DESCRIPTION = ("Agentic (Claude-Code style): a script crashes with a traceback. The model "
               "must run it, read the error, locate and fix the root cause, and get it to "
               "produce the correct output.")

TAGS = ["agent", "tool-use", "coding", "debugging", "python"]


def setup():
    with open("etl.py", "w") as f:
        f.write(
            "DATA = [\n"
            "    {'name': 'a', 'value': '10'},\n"
            "    {'name': 'b', 'value': '20'},\n"
            "    {'name': 'c'},              # missing 'value' -> KeyError\n"
            "    {'name': 'd', 'value': '5'},\n"
            "]\n\n"
            "def total():\n"
            "    # Should sum the integer 'value' of every row, treating a missing\n"
            "    # value as 0. Currently crashes.\n"
            "    return sum(int(row['value']) for row in DATA)\n\n"
            "if __name__ == '__main__':\n"
            "    print('TOTAL', total())\n"
        )


goal = """\
The script ./etl.py crashes when you run `python3 etl.py`.

Fix etl.py so it runs cleanly and prints `TOTAL 35` (rows missing a 'value'
should count as 0). Keep the DATA list unchanged. Run the script to confirm the
output before finishing.
"""


def check():
    import subprocess
    r = subprocess.run(["python3", "etl.py"], capture_output=True, text=True)
    return r.returncode == 0 and "TOTAL 35" in r.stdout


TestAgentDebugStacktrace = (
    Setup(setup) >> goal >> AgentRun(max_turns=14) >> PyEvaluator(check)
)

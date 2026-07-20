"""Claude-Code-style agentic tool-use loop.

`AgentRun` gives the model under test a set of filesystem/shell tools and lets
it work autonomously in its sandbox container until it declares itself done or
hits a turn limit — exactly the agentic coding loop these models are used for
in practice. It is portable across any OpenAI-compatible endpoint because tool
calls use a simple JSON-in-a-fenced-block protocol rather than provider-
specific function-calling APIs (which local vLLM builds often don't expose).

The task is graded on the *end state* of the workspace by a following
evaluator node (e.g. PyEvaluator), not on what the model says — mirroring how
Claude Code work is judged by whether the tests pass.
"""

from __future__ import annotations

import json
import re

from .context import Context, StepRecord

DEFAULT_MAX_TURNS = 18
OBS_LIMIT = 6000            # truncate each tool observation fed back to the model
WORKDIR = "/usr/src/app"

TOOLS_DOC = """\
You are an autonomous coding agent working inside a Linux sandbox. You complete \
the task by calling tools, one per turn. Your entire reply each turn MUST be a \
single fenced ```json block containing exactly one tool call, and nothing else:

```json
{"tool": "<name>", "args": { ... }}
```

Available tools:
- bash        args: {"cmd": "<shell command>"}        run a shell command (cwd is the project dir)
- read_file   args: {"path": "<path>"}                 print a file's contents
- write_file  args: {"path": "<path>", "content": "…"} create/overwrite a file
- edit_file   args: {"path": "<path>", "old": "…", "new": "…"}  replace the first exact occurrence of `old` with `new`
- list_files  args: {}                                 list files in the project dir (recursive)
- finish      args: {}                                 declare the task complete

Rules:
- Reply with ONLY the json block — no prose, no explanation outside it.
- Take one step at a time and use tool observations to decide the next step.
- When the task is fully done and verified, call finish.
"""


def _parse_tool_call(text: str) -> dict | None:
    """Extract the last {"tool": ...} object from the model's reply."""
    from . import extract as ex
    candidates = ex.extract_json_candidates(text)
    # extract_json_candidates sorts by size; re-scan for ones that have a tool key
    for cand in candidates:
        try:
            obj = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "tool" in obj:
            return obj
    # last resort: a bare {"tool": "..."} regex
    m = None
    for m in re.finditer(r'\{[^{}]*"tool"[^{}]*\}', text, re.DOTALL):
        pass
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            return None
    return None


def _truncate(text: str, limit: int = OBS_LIMIT) -> str:
    if len(text) > limit:
        return text[:limit] + f"\n[... {len(text) - limit} more chars truncated]"
    return text


def run_agent(ctx: Context, goal: str, max_turns: int = DEFAULT_MAX_TURNS,
              extra_tools: dict | None = None) -> str:
    """Run the tool-use loop. Returns a transcript summary string."""
    sandbox = ctx.require_sandbox()
    sandbox.ensure_started()

    history: list[str] = []          # user/assistant alternation for the model
    opening = f"{TOOLS_DOC}\n\n# Task\n{goal}"
    history.append(opening)

    transcript: list[str] = []
    turns_used = 0

    for turn in range(max_turns):
        ctx.check_abort()
        turns_used = turn + 1
        reply = ctx.llm(list(history))          # recorded as an llm step by LLMHandle
        history.append(reply)

        call = _parse_tool_call(reply)
        if call is None:
            observation = ('ERROR: no valid tool call found. Reply with exactly one '
                           '```json {"tool": "...", "args": {...}} ``` block.')
            ctx.record(StepRecord("tool", "agent:parse_error", reply[:500], observation, ok=False))
            history.append(observation)
            transcript.append(f"[turn {turn+1}] (unparseable reply)")
            continue

        tool = str(call.get("tool", "")).strip()
        args = call.get("args") or {}
        if not isinstance(args, dict):
            args = {}
        # Accept the flat shape {"tool":"bash","cmd":"..."} that many models
        # emit in addition to the documented nested shape
        # {"tool":"bash","args":{"cmd":"..."}}. Explicit `args` wins over
        # top-level fallback so mixed payloads stay unambiguous. Skip "tool"
        # and "args" — they're call envelope keys, not tool arguments, and
        # hoisting "args" would re-insert the args dict into itself.
        for k, v in call.items():
            if k not in ("tool", "args") and k not in args:
                args[k] = v

        if tool == "finish":
            ctx.record(StepRecord("tool", "agent:finish", reply[:300],
                                  f"agent finished after {turn+1} turns", ok=True))
            transcript.append(f"[turn {turn+1}] finish")
            break

        observation, ok = _dispatch_tool(ctx, sandbox, tool, args, extra_tools)
        observation = _truncate(observation)
        ctx.record(StepRecord("tool", f"agent:{tool}", json.dumps(args)[:2000],
                              observation, ok=ok))
        transcript.append(f"[turn {turn+1}] {tool}({_short_args(args)}) -> {observation[:80]!r}")
        history.append(f"Observation:\n{observation}")
    else:
        ctx.record(StepRecord("tool", "agent:max_turns", "",
                              f"hit turn limit ({max_turns}) without finishing", ok=False))

    return f"Agent ran {turns_used} turn(s).\n" + "\n".join(transcript[-max_turns:])


def _short_args(args: dict) -> str:
    parts = []
    for k, v in args.items():
        sv = str(v)
        parts.append(f"{k}={sv[:40]!r}" if len(sv) > 40 else f"{k}={sv!r}")
    return ", ".join(parts)


def _dispatch_tool(ctx, sandbox, tool: str, args: dict, extra_tools) -> tuple[str, bool]:
    if extra_tools and tool in extra_tools:
        try:
            return str(extra_tools[tool](sandbox, args)), True
        except Exception as e:  # noqa: BLE001
            return f"ERROR in custom tool {tool}: {e}", False

    if tool == "bash":
        cmd = args.get("cmd", "")
        if not cmd:
            return "ERROR: bash requires a 'cmd' argument", False
        out = sandbox.run({}, ["bash", "-lc", cmd])
        return (out if out.strip() else "(no output)"), True

    if tool == "write_file":
        path = args.get("path")
        content = args.get("content", "")
        if not path:
            return "ERROR: write_file requires a 'path'", False
        if isinstance(content, (dict, list)):
            content = json.dumps(content, indent=2)
        sandbox.put_files({path: str(content).encode()})
        return f"wrote {len(str(content))} chars to {path}", True

    if tool == "read_file":
        path = args.get("path")
        if not path:
            return "ERROR: read_file requires a 'path'", False
        out = sandbox.run({}, ["bash", "-lc", f"cat -- {_q(path)}"])
        return out, True

    if tool == "edit_file":
        path = args.get("path")
        old = args.get("old", "")
        new = args.get("new", "")
        if not path:
            return "ERROR: edit_file requires a 'path'", False
        # read, replace first occurrence, write back — done in a tiny python one-liner
        # inside the container to avoid shell-escaping the payloads.
        script = (
            "import sys\n"
            f"p = {path!r}\n"
            f"old = {old!r}\n"
            f"new = {new!r}\n"
            "data = open(p).read()\n"
            "if old not in data:\n"
            "    print('ERROR: old text not found in file'); sys.exit(0)\n"
            "open(p,'w').write(data.replace(old, new, 1))\n"
            "print('edited ' + p)\n"
        )
        out = sandbox.run({"__edit__.py": script.encode()}, ["python3", "__edit__.py"])
        return out, ("ERROR" not in out)

    if tool == "list_files":
        out = sandbox.run({}, ["bash", "-lc",
                               "find . -type f -not -path '*/.*' -not -name '__edit__.py' | sort"])
        return (out if out.strip() else "(empty)"), True

    return (f"ERROR: unknown tool {tool!r}. Valid tools: bash, read_file, write_file, "
            "edit_file, list_files, finish.", False)


def _q(s: str) -> str:
    import shlex
    return shlex.quote(str(s))

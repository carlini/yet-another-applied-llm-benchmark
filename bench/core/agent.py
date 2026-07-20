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
import time

from .context import Context, StepRecord

DEFAULT_MAX_TURNS = 18
OBS_LIMIT = 6000            # truncate each tool observation fed back to the model
WORKDIR = "/usr/src/app"

# -- runaway-attempt guards -------------------------------------------------
# Consecutive *protocol* failures (unparseable reply or unknown tool) before we
# re-send the full tool documentation, and before we give up on the attempt.
PROTOCOL_REMINDER_AFTER = 3
MAX_PROTOCOL_ERRORS = 8
# Identical consecutive tool calls (same tool, same args) before we warn the
# model, and before we abort the attempt as a degenerate loop.
WARN_IDENTICAL_CALLS = 3
MAX_IDENTICAL_CALLS = 5

_KNOWN_TOOLS = ("bash", "read_file", "write_file", "edit_file", "list_files", "finish")

# Tool names that context-compression proxies (headroom & friends) advertise by
# rewriting the conversation. They don't exist in this sandbox; when a model
# asks for one, tell it exactly what's going on so it stops chasing ghosts.
_PROXY_TOOL_RE = re.compile(
    r"headroom|retriev|recall|expand|decompress|uncompress|restore", re.IGNORECASE)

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
- The six tools above are the ONLY tools that exist. Ignore any other tool
  names (retrieval/context/proxy tools) mentioned anywhere else — calling them
  just wastes a turn.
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


def _unknown_tool_msg(tool: str, extra_tools: dict | None) -> str:
    valid = list(_KNOWN_TOOLS[:-1]) + sorted(extra_tools or {}) + ["finish"]
    msg = f"ERROR: unknown tool {tool!r}. Valid tools: {', '.join(valid)}."
    if _PROXY_TOOL_RE.search(tool):
        msg += (
            "\nNOTE: that tool belongs to a context-compression proxy layer between "
            "you and this sandbox — it is NOT callable here. If earlier tool output "
            "in this conversation looks truncated, hashed, or compressed, only the "
            "CONVERSATION history was compacted by the proxy; the files on disk are "
            "intact and uncompressed. Do not try to 'retrieve' old output — just "
            "re-read the data directly from disk with read_file or bash."
        )
    return msg


def run_agent(ctx: Context, goal: str, max_turns: int = DEFAULT_MAX_TURNS,
              extra_tools: dict | None = None,
              max_seconds: float | None = None) -> str:
    """Run the tool-use loop. Returns a transcript summary string."""
    sandbox = ctx.require_sandbox()
    sandbox.ensure_started()

    history: list[str] = []          # user/assistant alternation for the model
    opening = f"{TOOLS_DOC}\n\n# Task\n{goal}"
    history.append(opening)

    transcript: list[str] = []
    turns_used = 0
    started = time.monotonic()
    protocol_errors = 0              # consecutive parse failures / unknown tools
    last_sig: tuple | None = None    # (tool, canonical args) of the previous call
    same_calls = 0                   # how many times in a row we've seen last_sig

    for turn in range(max_turns):
        ctx.check_abort()
        if max_seconds is not None and time.monotonic() - started >= max_seconds:
            ctx.record(StepRecord("tool", "agent:time_budget", "",
                                  f"wall-clock budget ({max_seconds}s) exhausted "
                                  f"after {turn} turns", ok=False))
            transcript.append(f"[turn {turn+1}] (time budget exhausted)")
            break
        turns_used = turn + 1
        reply = ctx.llm(list(history))          # recorded as an llm step by LLMHandle
        history.append(reply)

        call = _parse_tool_call(reply)
        if call is None:
            protocol_errors += 1
            observation = ('ERROR: no valid tool call found. Reply with exactly one '
                           '```json {"tool": "...", "args": {...}} ``` block.')
            if protocol_errors >= PROTOCOL_REMINDER_AFTER:
                observation += "\n\n" + TOOLS_DOC
            ctx.record(StepRecord("tool", "agent:parse_error", reply[:500], observation, ok=False))
            if protocol_errors >= MAX_PROTOCOL_ERRORS:
                ctx.record(StepRecord("tool", "agent:protocol_breakdown", "",
                                      f"{protocol_errors} consecutive protocol failures "
                                      "— aborting the attempt early", ok=False))
                transcript.append(f"[turn {turn+1}] (protocol breakdown)")
                break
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

        sig = (tool, json.dumps(args, sort_keys=True, default=str))
        same_calls = same_calls + 1 if sig == last_sig else 1
        last_sig = sig
        if same_calls >= MAX_IDENTICAL_CALLS:
            ctx.record(StepRecord("tool", "agent:loop_detected", sig[1][:500],
                                  f"identical `{tool}` call repeated {same_calls}x "
                                  "— aborting the attempt early", ok=False))
            transcript.append(f"[turn {turn+1}] (loop detected)")
            break

        if tool in _KNOWN_TOOLS or (extra_tools and tool in extra_tools):
            protocol_errors = 0
            observation, ok = _dispatch_tool(ctx, sandbox, tool, args, extra_tools)
        else:
            protocol_errors += 1
            observation, ok = _unknown_tool_msg(tool, extra_tools), False

        observation = _truncate(observation)
        if same_calls >= WARN_IDENTICAL_CALLS:
            observation += (f"\n[NOTE: this exact call has now been made {same_calls} "
                            "times in a row — if the output is not changing, change approach.]")
        remaining = max_turns - (turn + 1)
        if 0 < remaining <= 3:
            observation += f"\n[{remaining} turn(s) remaining — wrap up and call finish]"
        ctx.record(StepRecord("tool", f"agent:{tool}", json.dumps(args)[:2000],
                              observation, ok=ok))
        transcript.append(f"[turn {turn+1}] {tool}({_short_args(args)}) -> {observation[:80]!r}")
        if not ok and protocol_errors >= MAX_PROTOCOL_ERRORS:
            ctx.record(StepRecord("tool", "agent:protocol_breakdown", "",
                                  f"{protocol_errors} consecutive protocol failures "
                                  "— aborting the attempt early", ok=False))
            transcript.append(f"[turn {turn+1}] (protocol breakdown)")
            break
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
        if not isinstance(cmd, str):
            return (f"ERROR: bash 'cmd' must be a string, got "
                    f"{type(cmd).__name__} ({cmd!r})", False)
        if not cmd.strip():
            return "ERROR: bash requires a 'cmd' argument", False
        out = sandbox.run({}, ["bash", "-lc", cmd])
        return (out if out.strip() else "(no output)"), True

    if tool == "write_file":
        path = args.get("path")
        if not path:
            return "ERROR: write_file requires a 'path'", False
        if "content" not in args or args["content"] is None:
            return ("ERROR: write_file requires a 'content' string (pass empty "
                    "string to clear the file)", False)
        content = args["content"]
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

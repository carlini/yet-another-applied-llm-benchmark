"""CLI entry point.

    python -m bench serve [--port 8123] [--host 127.0.0.1] [--config config.yaml]
    python -m bench run --model NAME [--attempts N] [--concurrency N] [--tags a,b]
    python -m bench list-tasks
"""

from __future__ import annotations

import argparse
import logging
import signal as _signal
import os as _os
import threading as _threading
import sys


def install_serve_signal_handler(runner, grace_timeout=10):
    """Install SIGINT/SIGTERM handler for serve mode.

    First signal: calls runner.shutdown() and schedules forced exit.
    Second signal (or grace timeout): os._exit(0).

    Returns a dict ``{"shutting_down": bool}`` for test inspection.
    """
    _state = {"shutting_down": False}

    def _handler(signum, frame):
        sig_name = {7: "SIGBUS", 10: "SIGUSR1", 11: "SIGSEGV", 12: "SIGUSR2",
                    13: "SIGPIPE", 14: "SIGALRM", 15: "SIGTERM"}.get(
            signum, f"signal-{signum}")
        if _state["shutting_down"]:
            _os._exit(0)

        _state["shutting_down"] = True
        print(f"\nReceived {sig_name}, shutting down...")
        runner.shutdown()

        def _force_exit():
            _threading.Event().wait(grace_timeout)
            _os._exit(0)
        timer = _threading.Thread(target=_force_exit, daemon=True)
        timer.start()

    _signal.signal(_signal.SIGINT, _handler)
    _signal.signal(_signal.SIGTERM, _handler)
    return _state


def main() -> int:
    parser = argparse.ArgumentParser(prog="bench")
    parser.add_argument("--config", default=None, help="path to config.yaml")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="start the web app")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8123)

    p_run = sub.add_parser("run", help="headless run (results land in the same DB)")
    p_run.add_argument("--model", required=True)
    p_run.add_argument("--attempts", type=int, default=None)
    p_run.add_argument("--concurrency", type=int, default=None)
    p_run.add_argument("--tags", default=None, help="comma-separated tag filter")
    p_run.add_argument("--tasks", default=None, help="comma-separated task names")

    sub.add_parser("list-tasks", help="print discovered tasks")

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    if args.cmd == "serve":
        import uvicorn

        from .web.app import create_app
        app = create_app(args.config)

        # --- SIGINT / SIGTERM handler (defense-in-depth for serve mode) ---
        _state = install_serve_signal_handler(app.state.runner)
        # ------------------------------------------------------------------

        print(f"\n  ⚡ Benchmark UI:  http://{args.host}:{args.port}\n")
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return 0

    if args.cmd == "list-tasks":
        from .registry import Registry
        reg = Registry().load()
        for t in reg.tasks.values():
            marks = ("🐳" if t.needs_sandbox else " ") + ("👁" if t.needs_vision else " ")
            print(f"{marks} {t.name:55s} {','.join(t.tags)}")
        if reg.errors:
            print(f"\n{len(reg.errors)} module(s) failed to import:", file=sys.stderr)
            for name, err in reg.errors.items():
                print(f"  {name}: {err}", file=sys.stderr)
        return 0

    if args.cmd == "run":
        import time

        from .config import load_config
        from .events import EventBus
        from .registry import Registry
        from .runner import Runner
        from .store import Store

        config = load_config(args.config)
        store = Store(config.db_path)
        store.mark_interrupted()
        registry = Registry().load()
        runner = Runner(store, registry, config, EventBus())
        run_id = runner.create_run(
            name="", model=args.model,
            attempts=args.attempts or config.defaults.attempts,
            concurrency=args.concurrency or config.defaults.concurrency,
            task_names=args.tasks.split(",") if args.tasks else None,
            tags=args.tags.split(",") if args.tags else None)
        runner.start(run_id)
        print(f"run {run_id} started — Ctrl-C pauses (resume from the web UI)")
        try:
            while True:
                run = store.get_run(run_id)
                summary = store.run_summary(run_id)
                c = summary["counts"]
                print(f"\r  {run['status']}: "
                      f"✓{c.get('passed', 0)} ✗{c.get('failed', 0)} "
                      f"err {c.get('error', 0)} run {c.get('running', 0)} "
                      f"queued {c.get('queued', 0)}   ", end="", flush=True)
                if run["status"] in ("completed", "stopped", "paused"):
                    break
                time.sleep(2)
        except KeyboardInterrupt:
            print("\npausing (in-flight attempts will finish)…")
            runner.pause(run_id)
            while store.get_run(run_id)["status"] not in ("paused", "completed", "stopped"):
                time.sleep(1)
        print()
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())

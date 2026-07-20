"""FastAPI application: REST API + SSE live events + static SPA."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from ..config import load_config
from ..core import streaming as streaming_mod
from ..events import EventBus
from ..registry import Registry
from ..runner import Runner
from ..store import Store

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"


class NewRun(BaseModel):
    name: str = ""
    model: str
    attempts: int = 1
    concurrency: int = 4
    tasks: list[str] | None = None
    tags: list[str] | None = None
    eval_model: str | None = None
    hparams: dict | None = None
    thinking: bool | None = None   # None = model default, True/False = force vLLM enable_thinking
    autostart: bool = True


class Patch(BaseModel):
    concurrency: int | None = None


def create_app(config_path: str | None = None, base_dir: str | None = None) -> FastAPI:
    config = load_config(config_path, base_dir)
    store = Store(config.db_path)
    interrupted = store.mark_interrupted()
    if interrupted:
        log.info("Marked %d in-flight attempts as interrupted from previous session",
                 interrupted)
    registry = Registry().load()
    bus = EventBus()
    runner = Runner(store, registry, config, bus)

    app = FastAPI(title="Applied LLM Benchmark", version="2.0")
    app.state.runner = runner
    app.state.store = store
    app.state.registry = registry
    app.state.config = config
    app.state.bus = bus

    # ------------------------------------------------------------------
    # meta
    # ------------------------------------------------------------------

    @app.get("/api/state")
    def state():
        warnings = []
        if not config.defaults.eval_model:
            judge_tasks = sum(
                1 for t in registry.tasks.values()
                if any(getattr(n, "which_llm", None) == "eval_llm" for n in t.pipeline.walk()))
            if judge_tasks:
                warnings.append(
                    f"No judge model configured (defaults.eval_model). "
                    f"{judge_tasks} tasks use an LLM judge and will grade the model "
                    f"under test with itself — set a different eval_model for trustworthy scores.")
        if not config.defaults.vision_eval_model:
            vision_tasks = sum(1 for t in registry.tasks.values() if t.needs_vision)
            if vision_tasks:
                warnings.append(
                    f"No vision_eval_model configured — {vision_tasks} visual tasks will be skipped.")
        return {
            "models": config.model_names(),
            "eval_model": config.defaults.eval_model,
            "vision_eval_model": config.defaults.vision_eval_model,
            "defaults": {"attempts": config.defaults.attempts,
                         "concurrency": config.defaults.concurrency},
            "tags": registry.all_tags(),
            "task_count": len(registry.tasks),
            "task_errors": registry.errors,
            "warnings": warnings,
        }

    @app.get("/api/tasks")
    def tasks():
        return [t.to_dict() for t in registry.tasks.values()]

    @app.post("/api/tasks/reload")
    def reload_tasks():
        import importlib
        import sys
        for mod in [m for m in sys.modules if m.startswith("tasks")]:
            importlib.reload(sys.modules[mod]) if mod != "tasks" else None
        registry.load()
        return {"task_count": len(registry.tasks), "errors": registry.errors}

    # ------------------------------------------------------------------
    # runs
    # ------------------------------------------------------------------

    @app.get("/api/runs")
    def list_runs():
        return store.list_runs()

    @app.post("/api/runs")
    def create_run(body: NewRun):
        try:
            run_id = runner.create_run(
                name=body.name, model=body.model, attempts=body.attempts,
                concurrency=body.concurrency, task_names=body.tasks,
                tags=body.tags, eval_model=body.eval_model,
                hparams_override=body.hparams, thinking=body.thinking)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if body.autostart:
            runner.start(run_id)
        return {"run_id": run_id}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "run not found")
        return {
            "run": run,
            "summary": store.run_summary(run_id),
            "attempts": store.run_attempts(run_id),
            "live": runner.active_state(run_id),
        }

    @app.post("/api/runs/{run_id}/start")
    @app.post("/api/runs/{run_id}/resume")
    def start_run(run_id: int):
        if not store.get_run(run_id):
            raise HTTPException(404, "run not found")
        runner.start(run_id)
        return {"ok": True}

    @app.post("/api/runs/{run_id}/pause")
    def pause_run(run_id: int):
        runner.pause(run_id)
        return {"ok": True}

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: int):
        runner.stop(run_id)
        return {"ok": True}

    @app.post("/api/runs/{run_id}/force-stop")
    def force_stop_run(run_id: int):
        runner.force_stop(run_id)
        return {"ok": True}

    @app.patch("/api/runs/{run_id}")
    def patch_run(run_id: int, body: Patch):
        if body.concurrency is not None:
            runner.set_concurrency(run_id, body.concurrency)
        return {"ok": True}

    @app.post("/api/runs/{run_id}/sync")
    def sync_run(run_id: int):
        """Reconcile the run against the current task set (reload registry first
        so freshly-edited/added task files are picked up)."""
        registry.load()
        try:
            return runner.sync_run(run_id)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: int):
        run = store.get_run(run_id)
        if run and run["status"] in ("running", "pausing"):
            raise HTTPException(400, "pause or stop the run before deleting it")
        store.delete_run(run_id)
        return {"ok": True}

    # ------------------------------------------------------------------
    # attempts
    # ------------------------------------------------------------------

    @app.get("/api/attempts/{attempt_id}")
    def get_attempt(attempt_id: int):
        attempt = store.get_attempt(attempt_id)
        if not attempt:
            raise HTTPException(404, "attempt not found")
        task = registry.get(attempt["task"])
        return {
            "attempt": attempt,
            "task": task.to_dict() if task else {"name": attempt["task"]},
            "steps": store.attempt_steps(attempt_id),
        }

    @app.post("/api/attempts/{attempt_id}/retry")
    def retry_attempt(attempt_id: int):
        runner.retry_attempt(attempt_id)
        return {"ok": True}

    # ------------------------------------------------------------------
    # streaming snapshots (polled by the UI for live thinking display)
    # ------------------------------------------------------------------

    @app.get("/api/steps/{step_id}/streaming")
    def step_streaming(step_id: int):
        """Snapshot of an in-flight or completed step's thinking/answer.

        Resolution order:
        1. Live entry in the process-wide accumulator (running, partial
           text accumulated so far).
        2. Finalized accumulator entry (running:false, done:true; the
           snapshot stays readable until release()).
        3. No accumulator entry — fall back to the persisted step row's
           meta.thinking and output_text. Done:true when ok is True or
           False; done:false when the row is still NULL (ambiguous: the
           row pre-exists but we have no live state).

        The endpoint does no streaming of its own — it is a snapshot
        reader polled by the browser.
        """
        snap = streaming_mod.ACCUMULATOR.get(step_id)
        if snap is not None:
            return {
                "step_id": step_id,
                "running": snap["running"],
                "done": not snap["running"],
                "thinking": snap["thinking"],
                "answer": snap["answer"],
                "error": snap.get("error"),
                "ok": None,
            }
        # No live entry — read the row.
        row = store._conn().execute(
            "SELECT ok, output_text, meta FROM steps WHERE id=?",
            (step_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "step not found")
        try:
            meta = json.loads(row["meta"]) if row["meta"] else {}
        except (ValueError, TypeError):
            meta = {}
        ok_raw = row["ok"]
        ok = None if ok_raw is None else bool(ok_raw)
        done = ok_raw is not None  # NULL ok = pre-inserted/ambiguous
        return {
            "step_id": step_id,
            "running": False,
            "done": done,
            "thinking": meta.get("thinking", ""),
            "answer": row["output_text"] or "",
            "error": meta.get("error"),
            "ok": ok,
            "partial": meta.get("partial", False),
        }

    # ------------------------------------------------------------------
    # comparison
    # ------------------------------------------------------------------

    @app.get("/api/compare")
    def compare(runs: str):
        try:
            ids = [int(x) for x in runs.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(400, "runs must be comma-separated ids")
        return store.compare(ids)

    # ------------------------------------------------------------------
    # live events (SSE)
    # ------------------------------------------------------------------

    @app.get("/api/events")
    async def events(request: Request, run_id: int | None = None):
        q = bus.subscribe()

        async def stream():
            try:
                yield "retry: 2000\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await asyncio.wait_for(q.get(), timeout=15)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    if run_id is not None and payload.get("run_id") not in (run_id, None):
                        continue
                    yield EventBus.sse_format(payload)
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache",
                                          "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------
    # static SPA
    # ------------------------------------------------------------------

    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    return app

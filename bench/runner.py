"""Run orchestration: worker threads, live concurrency control, graceful
pause/resume, per-task attempts.

Life of a run:
  create_run() writes one row per (task, attempt) to the DB.
  start() spawns a dispatcher thread which feeds attempts to a thread pool,
  never exceeding the run's current `concurrency` (adjustable mid-run).
  pause() stops dispatching; in-flight attempts finish, then the run is
  'paused'. resume() picks the queue back up — completed attempts are never
  re-run, so a restart of the whole server is also just a resume.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from .config import Config
from .core.context import AttemptAborted, Context
from .core.nodes import run_pipeline
from .core.sandbox import Sandbox
from .events import EventBus
from .llm import build_model
from .llm.client import LLMAborted
from .registry import Registry
from .store import Store

log = logging.getLogger(__name__)

MAX_WORKERS = 32
STEP_PREVIEW = 600


def _deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge override into a copy of base (dicts merge, scalars
    replace). Needed so a thinking-mode toggle sets
    extra_body.chat_template_kwargs.enable_thinking without wiping sibling keys."""
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _thinking_override(thinking: bool) -> dict:
    """vLLM Qwen3-style toggle: pass chat_template_kwargs.enable_thinking via
    extra_body. Harmless for models that ignore it."""
    return {"extra_body": {"chat_template_kwargs": {"enable_thinking": bool(thinking)}}}


class RunControl:
    def __init__(self, run_id: int, concurrency: int):
        self.run_id = run_id
        self.concurrency = max(1, int(concurrency))
        self.pause_requested = threading.Event()
        self.abort_event = threading.Event()      # force-stop in-flight work
        self.stopping = False                     # run was stopped: dispatcher exits
        self.active = 0
        self.cond = threading.Condition()
        self.dispatcher: threading.Thread | None = None
        self.models: dict = {}


class Runner:
    def __init__(self, store: Store, registry: Registry, config: Config,
                 bus: EventBus):
        self.store = store
        self.registry = registry
        self.config = config
        self.bus = bus
        self.executor = ThreadPoolExecutor(max_workers=MAX_WORKERS,
                                           thread_name_prefix="attempt")
        self._controls: dict[int, RunControl] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # public API
    # ------------------------------------------------------------------

    def create_run(self, name: str, model: str, attempts: int, concurrency: int,
                   task_names: list[str] | None, tags: list[str] | None,
                   eval_model: str | None = None,
                   hparams_override: dict | None = None,
                   thinking: bool | None = None) -> int:
        tasks = self.registry.select(names=task_names, tags=tags)
        if not tasks:
            raise ValueError("No tasks match the given filter")
        eval_model = eval_model or self.config.defaults.eval_model
        override = dict(hparams_override or {})
        if thinking is not None:
            override = _deep_merge(override, _thinking_override(thinking))
        auto_name = name or f"{model} · {time.strftime('%Y-%m-%d %H:%M')}"
        if not name and thinking is not None:
            auto_name += " · " + ("thinking" if thinking else "no-think")
        run_id = self.store.create_run(
            name=auto_name,
            model=model, eval_model=eval_model,
            attempts=max(1, attempts), concurrency=max(1, concurrency),
            config={"tags": tags or [], "tasks": task_names or [],
                    "hparams_override": override, "thinking": thinking},
            tasks=[t.name for t in tasks],
            fingerprints={t.name: t.fingerprint for t in tasks})
        self.bus.publish("run", {"run_id": run_id, "status": "created"})
        return run_id

    def start(self, run_id: int) -> None:
        run = self.store.get_run(run_id)
        if not run:
            raise ValueError(f"run {run_id} not found")
        with self._lock:
            ctl = self._controls.get(run_id)
            if ctl and ctl.dispatcher and ctl.dispatcher.is_alive():
                # resume: dispatcher parks itself while paused
                ctl.stopping = False
                ctl.abort_event.clear()
                ctl.pause_requested.clear()
                with ctl.cond:
                    ctl.cond.notify_all()
                return
            ctl = RunControl(run_id, run["concurrency"])
            self._controls[run_id] = ctl
            ctl.dispatcher = threading.Thread(
                target=self._dispatch, args=(ctl,), daemon=True,
                name=f"dispatch-{run_id}")
            ctl.dispatcher.start()

    def pause(self, run_id: int) -> None:
        ctl = self._controls.get(run_id)
        if not ctl:
            return
        ctl.pause_requested.set()
        with ctl.cond:
            in_flight = ctl.active
            ctl.cond.notify_all()
        self._set_run_status(run_id, "pausing" if in_flight else "paused")

    def resume(self, run_id: int) -> None:
        self.start(run_id)

    def stop(self, run_id: int) -> None:
        """Graceful stop: skip everything still queued, let in-flight finish."""
        ctl = self._controls.get(run_id)
        for attempt in self.store.queued_attempts(run_id):
            self.store.update_attempt(attempt["id"], status="skipped",
                                      detail="run stopped")
        if ctl:
            ctl.stopping = True
            ctl.pause_requested.set()
            with ctl.cond:
                in_flight = ctl.active
                ctl.cond.notify_all()
            self._set_run_status(run_id, "pausing" if in_flight else "stopped")
        else:
            self._set_run_status(run_id, "stopped")

    def force_stop(self, run_id: int) -> None:
        """Abort in-flight attempts at the next node boundary; they re-queue."""
        ctl = self._controls.get(run_id)
        if ctl:
            ctl.abort_event.set()
            ctl.pause_requested.set()
            with ctl.cond:
                ctl.cond.notify_all()

    def shutdown(self) -> None:
        """Signal every active run to abort — process-wide shutdown."""
        for ctl in self._controls.values():
            ctl.abort_event.set()
            ctl.pause_requested.set()
            ctl.stopping = True
            with ctl.cond:
                ctl.cond.notify_all()

    def set_concurrency(self, run_id: int, value: int) -> None:
        value = max(1, min(int(value), MAX_WORKERS))
        self.store.update_run(run_id, concurrency=value)
        ctl = self._controls.get(run_id)
        if ctl:
            with ctl.cond:
                ctl.concurrency = value
                ctl.cond.notify_all()
        self.bus.publish("run", {"run_id": run_id, "concurrency": value})

    def retry_attempt(self, attempt_id: int) -> None:
        attempt = self.store.get_attempt(attempt_id)
        if not attempt or attempt["status"] == "running":
            return
        self.store.reset_attempt(attempt_id)
        self.bus.publish("attempt", {"run_id": attempt["run_id"],
                                     "attempt_id": attempt_id,
                                     "task": attempt["task"],
                                     "idx": attempt["idx"],
                                     "status": "queued"})

    def sync_run(self, run_id: int) -> dict:
        """Reconcile a run against the current task set: add attempts for new
        tasks, requeue tasks whose source changed, drop tasks that no longer
        exist. Completed unchanged tasks are left untouched. Does not start the
        run — the caller resumes when ready.

        Returns {"added": [...], "changed": [...], "removed": [...],
                 "unchanged": N}.
        """
        run = self.store.get_run(run_id)
        if not run:
            raise ValueError(f"run {run_id} not found")
        if run["status"] in ("running", "pausing"):
            raise ValueError("pause the run before syncing tasks")

        cfg = {}
        try:
            cfg = json.loads(run["config"]) or {}
        except Exception:
            pass
        target = self.registry.select(names=cfg.get("tasks") or None,
                                      tags=cfg.get("tags") or None)
        target_by_name = {t.name: t for t in target}
        stored = self.store.run_task_fingerprints(run_id)

        added, changed, unchanged = [], [], 0
        for name, task in target_by_name.items():
            if name not in stored:
                self.store.add_task_attempts(run_id, name, run["attempts"], task.fingerprint)
                added.append(name)
            elif stored[name] == "":
                # legacy attempt with no recorded fingerprint (pre-sync run):
                # stamp it without re-running, so future edits are detected.
                self.store.stamp_task_fingerprint(run_id, name, task.fingerprint)
                unchanged += 1
            elif stored[name] != task.fingerprint:
                self.store.reset_task_attempts(run_id, name, task.fingerprint)
                changed.append(name)
            else:
                unchanged += 1

        # tasks in the run that are no longer part of the current selection: drop
        removed = [name for name in stored if name not in target_by_name]
        for name in removed:
            self.store.delete_task_attempts(run_id, name)

        if (added or changed or removed) and run["status"] in ("completed", "stopped"):
            # re-open so the user can Resume
            self._set_run_status(run_id, "paused")
        self.bus.publish("run", {"run_id": run_id, "synced": {
            "added": len(added), "changed": len(changed), "removed": len(removed)}})
        return {"added": added, "changed": changed, "removed": removed,
                "unchanged": unchanged}

    def active_state(self, run_id: int) -> dict:
        ctl = self._controls.get(run_id)
        return {
            "dispatcher_alive": bool(ctl and ctl.dispatcher and ctl.dispatcher.is_alive()),
            "in_flight": ctl.active if ctl else 0,
        }

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _set_run_status(self, run_id: int, status: str) -> None:
        self.store.update_run(run_id, status=status)
        self.bus.publish("run", {"run_id": run_id, "status": status})

    def _dispatch(self, ctl: RunControl) -> None:
        run_id = ctl.run_id
        try:
            run = self.store.get_run(run_id)
            ctl.concurrency = run["concurrency"]
            self._build_models(ctl, run)
        except Exception as e:
            log.exception("run %d: model setup failed", run_id)
            self._set_run_status(run_id, "paused")
            self.bus.publish("log", {"run_id": run_id,
                                     "message": f"Model setup failed: {e}"})
            return

        self._set_run_status(run_id, "running")
        while True:
            if ctl.pause_requested.is_set():
                self._drain(ctl)
                if ctl.stopping:
                    self._set_run_status(run_id, "stopped")
                    return
                self._set_run_status(run_id, "paused")
                # park until resumed (or stopped while paused)
                with ctl.cond:
                    while ctl.pause_requested.is_set() and not ctl.stopping:
                        ctl.cond.wait(timeout=1.0)
                if ctl.stopping:
                    self._set_run_status(run_id, "stopped")
                    return
                self._set_run_status(run_id, "running")
                continue

            queue = self.store.queued_attempts(run_id)
            if not queue:
                self._drain(ctl)
                # a retry may have re-queued something while we drained
                if not self.store.queued_attempts(run_id):
                    if not ctl.pause_requested.is_set():
                        self._set_run_status(run_id, "completed")
                        return
                continue

            for attempt in queue:
                # wait for a free slot / not-paused
                with ctl.cond:
                    while (ctl.active >= ctl.concurrency
                           and not ctl.pause_requested.is_set()):
                        ctl.cond.wait(timeout=1.0)
                    if ctl.pause_requested.is_set():
                        break
                    ctl.active += 1
                if attempt["status"] == "interrupted":
                    self.store.reset_attempt(attempt["id"])
                self.executor.submit(self._run_attempt, ctl, attempt["id"])
            # wait for this wave before re-reading the queue (avoids
            # double-submitting attempts whose status hasn't flipped yet)
            if not ctl.pause_requested.is_set():
                self._drain(ctl)

    def _drain(self, ctl: RunControl) -> None:
        with ctl.cond:
            while ctl.active > 0:
                ctl.cond.wait(timeout=1.0)

    def _build_models(self, ctl: RunControl, run: dict) -> None:
        cfg = self.config
        override = {}
        try:
            override = (json.loads(run["config"]) or {}).get("hparams_override") or {}
        except Exception:
            pass

        def make(name):
            spec = cfg.model_spec(name)
            if spec is None:
                # allow ad-hoc "name@http://host:port/v1" strings
                if name and "@" in name:
                    n, base = name.split("@", 1)
                    spec = {"name": n, "api_base": base}
                else:
                    raise ValueError(f"model '{name}' not found in config.yaml")
            if override:
                spec = {**spec, "hparams": _deep_merge(spec.get("hparams") or {}, override)}
            return build_model(spec, cfg.system_prompt)

        ctl.models["main"] = make(run["model"])
        ctl.models["eval"] = (make(run["eval_model"])
                              if run["eval_model"] and run["eval_model"] != run["model"]
                              else ctl.models["main"])
        vname = cfg.defaults.vision_eval_model
        ctl.models["vision"] = make(vname) if vname else None

    # -- attempt execution ----------------------------------------------

    def _run_attempt(self, ctl: RunControl, attempt_id: int) -> None:
        try:
            self._run_attempt_inner(ctl, attempt_id)
        except Exception:
            log.exception("attempt %d crashed the worker", attempt_id)
        finally:
            with ctl.cond:
                ctl.active -= 1
                ctl.cond.notify_all()

    def _run_attempt_inner(self, ctl: RunControl, attempt_id: int) -> None:
        attempt = self.store.get_attempt(attempt_id)
        if not attempt:
            return
        run_id = attempt["run_id"]
        task = self.registry.get(attempt["task"])

        def emit(status, **extra):
            self.bus.publish("attempt", {
                "run_id": run_id, "attempt_id": attempt_id,
                "task": attempt["task"], "idx": attempt["idx"],
                "status": status, **extra})

        if task is None:
            self.store.update_attempt(attempt_id, status="error",
                                      detail="task no longer exists",
                                      finished_at=time.time())
            emit("error")
            return
        if task.needs_vision and ctl.models.get("vision") is None:
            self.store.update_attempt(attempt_id, status="skipped",
                                      detail="requires a vision eval model; none configured",
                                      finished_at=time.time())
            emit("skipped")
            return

        started = time.time()
        self.store.update_attempt(attempt_id, status="running", started_at=started)
        emit("running")

        step_counter = {"i": 0}

        def on_step_start(kind, node, input_text):
            """Pre-insert a 'running' step row (ok=NULL) so the UI can show
            in-flight work — including live thinking — before the step
            completes. Returns the new step id; the matching on_step call
            finalizes the row via Store.update_step."""
            step_counter["i"] += 1
            step_id = self.store.add_step(attempt_id, step_counter["i"], kind,
                                          node, None, input_text, "", {}, 0)
            self.bus.publish("step", {
                "run_id": run_id, "attempt_id": attempt_id,
                "task": attempt["task"], "idx": step_counter["i"],
                "kind": kind, "node": node, "ok": None,
                "preview": "",
            })
            return step_id

        def on_step(step, step_id=None):
            if step_id is not None:
                # Finalize the pre-inserted running row in place.
                self.store.update_step(step_id, ok=step.ok,
                                       output_text=step.output_text,
                                       meta=step.meta, duration_ms=step.duration_ms)
            else:
                # Legacy path (no on_step_start wired): insert the completed row.
                step_id = self.store.add_step(attempt_id, step_counter["i"],
                                              step.kind, step.node, step.ok,
                                              step.input_text, step.output_text,
                                              step.meta, step.duration_ms)
            self.bus.publish("step", {
                "run_id": run_id, "attempt_id": attempt_id,
                "task": attempt["task"], "idx": step_counter["i"],
                "kind": step.kind, "node": step.node, "ok": step.ok,
                "preview": (step.output_text or "")[:STEP_PREVIEW],
            })

        sandbox = None
        if task.needs_sandbox:
            sc = self.config.sandbox
            sandbox = Sandbox(backend=sc.backend, image=sc.image,
                              build_path=sc.build_path, network=sc.network)

        ctx = Context(model=ctl.models["main"], eval_model=ctl.models["eval"],
                      vision_model=ctl.models.get("vision"), sandbox=sandbox,
                      on_step=on_step, on_step_start=on_step_start,
                      abort_event=ctl.abort_event)
        try:
            passed, _last = run_pipeline(task.pipeline, ctx)
            status = "passed" if passed else "failed"
            detail = None
        except AttemptAborted:
            status, detail = "interrupted", "force-stopped"
        except LLMAborted:
            status, detail = "interrupted", "abort during backoff"
        except Exception as e:  # noqa: BLE001
            status = "error"
            detail = f"{type(e).__name__}: {e}\n{traceback.format_exc()[-2000:]}"
        finally:
            if sandbox is not None:
                try:
                    sandbox.stop()
                except Exception:
                    pass

        self.store.update_attempt(
            attempt_id, status=status, detail=detail,
            prompt_tokens=ctx.prompt_tokens,
            completion_tokens=ctx.completion_tokens,
            finished_at=time.time())
        emit(status, duration=round(time.time() - started, 1))

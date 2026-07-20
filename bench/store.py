"""SQLite persistence: runs, attempts, steps.

WAL mode + per-thread connections make this safe for the threaded runner.
Everything the UI shows comes from here, so a run survives restarts and can
be inspected while it is still going.
"""

from __future__ import annotations

import json
import math
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    model       TEXT NOT NULL,
    eval_model  TEXT,
    status      TEXT NOT NULL DEFAULT 'created',
    -- created | running | pausing | paused | completed | stopped
    attempts    INTEGER NOT NULL DEFAULT 1,
    concurrency INTEGER NOT NULL DEFAULT 4,
    config      TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task        TEXT NOT NULL,
    idx         INTEGER NOT NULL,           -- attempt number, 0-based
    status      TEXT NOT NULL DEFAULT 'queued',
    -- queued | running | passed | failed | error | skipped | interrupted
    detail      TEXT,                        -- error message / skip reason
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL DEFAULT '',     -- task source hash when this attempt ran
    started_at  REAL,
    finished_at REAL,
    UNIQUE(run_id, task, idx)
);

CREATE TABLE IF NOT EXISTS steps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id  INTEGER NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    node        TEXT NOT NULL,
    ok          INTEGER,                     -- null = informational
    input_text  TEXT NOT NULL DEFAULT '',
    output_text TEXT NOT NULL DEFAULT '',
    meta        TEXT NOT NULL DEFAULT '{}',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attempts_run ON attempts(run_id);
CREATE INDEX IF NOT EXISTS idx_steps_attempt ON steps(attempt_id);
"""

MAX_TEXT = 400_000  # per-field cap so a runaway output can't bloat the db


def _clip(text) -> str:
    if text is None:
        return ""
    if isinstance(text, bytes):
        return f"<{len(text)} bytes>"
    s = str(text)
    if len(s) > MAX_TEXT:
        return s[:MAX_TEXT] + f"\n\n[... clipped, {len(s)} chars total]"
    return s


class Store:
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._local = threading.local()
        with self._conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Additive migrations for DBs created by older versions."""
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(attempts)")}
        if "fingerprint" not in cols:
            conn.execute("ALTER TABLE attempts ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''")

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    # ------------------------------------------------------------------
    # runs
    # ------------------------------------------------------------------

    def create_run(self, name: str, model: str, eval_model: str | None,
                   attempts: int, concurrency: int, config: dict,
                   tasks: list[str], fingerprints: dict | None = None) -> int:
        now = time.time()
        fingerprints = fingerprints or {}
        conn = self._conn()
        with conn:
            cur = conn.execute(
                "INSERT INTO runs(name, model, eval_model, status, attempts, concurrency,"
                " config, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (name, model, eval_model, "created", attempts, concurrency,
                 json.dumps(config), now, now))
            run_id = cur.lastrowid
            rows = [(run_id, task, i, fingerprints.get(task, ""))
                    for task in tasks for i in range(attempts)]
            conn.executemany(
                "INSERT INTO attempts(run_id, task, idx, fingerprint) VALUES(?,?,?,?)", rows)
        return run_id

    def get_run(self, run_id: int) -> dict | None:
        row = self._conn().execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self) -> list[dict]:
        rows = self._conn().execute(
            "SELECT r.*, "
            " (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id) AS total_attempts,"
            " (SELECT COUNT(*) FROM attempts a WHERE a.run_id = r.id"
            "   AND a.status IN ('passed','failed','error','skipped')) AS done_attempts,"
            " (SELECT COUNT(DISTINCT task) FROM attempts a WHERE a.run_id = r.id"
            "   AND a.status='passed') AS passed_tasks,"
            " (SELECT COUNT(DISTINCT task) FROM attempts a WHERE a.run_id = r.id) AS total_tasks"
            " FROM runs r ORDER BY r.id DESC").fetchall()
        return [dict(r) for r in rows]

    def update_run(self, run_id: int, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = time.time()
        keys = ", ".join(f"{k}=?" for k in fields)
        with self._conn() as conn:
            conn.execute(f"UPDATE runs SET {keys} WHERE id=?",
                         (*fields.values(), run_id))

    def delete_run(self, run_id: int) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM runs WHERE id=?", (run_id,))

    # ------------------------------------------------------------------
    # task sync (re-run only new/changed tasks in an existing run)
    # ------------------------------------------------------------------

    def run_task_fingerprints(self, run_id: int) -> dict[str, str]:
        """Current stored fingerprint per task in the run (one row per task)."""
        rows = self._conn().execute(
            "SELECT task, fingerprint FROM attempts WHERE run_id=? GROUP BY task",
            (run_id,)).fetchall()
        return {r["task"]: r["fingerprint"] for r in rows}

    def add_task_attempts(self, run_id: int, task: str, count: int, fingerprint: str) -> None:
        with self._conn() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO attempts(run_id, task, idx, fingerprint) VALUES(?,?,?,?)",
                [(run_id, task, i, fingerprint) for i in range(count)])

    def reset_task_attempts(self, run_id: int, task: str, fingerprint: str) -> None:
        """Requeue every attempt of a task (clearing steps) and stamp the new
        fingerprint — used when the task's source changed."""
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM steps WHERE attempt_id IN"
                " (SELECT id FROM attempts WHERE run_id=? AND task=?)", (run_id, task))
            conn.execute(
                "UPDATE attempts SET status='queued', detail=NULL, prompt_tokens=0,"
                " completion_tokens=0, started_at=NULL, finished_at=NULL, fingerprint=?"
                " WHERE run_id=? AND task=?", (fingerprint, run_id, task))

    def delete_task_attempts(self, run_id: int, task: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM attempts WHERE run_id=? AND task=?", (run_id, task))

    def stamp_task_fingerprint(self, run_id: int, task: str, fingerprint: str) -> None:
        """Record a fingerprint on a task's attempts without touching results
        (used to backfill legacy runs on their first sync)."""
        with self._conn() as conn:
            conn.execute("UPDATE attempts SET fingerprint=? WHERE run_id=? AND task=?",
                         (fingerprint, run_id, task))

    # ------------------------------------------------------------------
    # attempts
    # ------------------------------------------------------------------

    def queued_attempts(self, run_id: int) -> list[dict]:
        rows = self._conn().execute(
            "SELECT * FROM attempts WHERE run_id=? AND status IN ('queued','interrupted')"
            " ORDER BY idx, id", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def run_attempts(self, run_id: int) -> list[dict]:
        rows = self._conn().execute(
            "SELECT id, run_id, task, idx, status, detail, prompt_tokens,"
            " completion_tokens, started_at, finished_at,"
            " (SELECT COUNT(*) FROM steps s WHERE s.attempt_id = attempts.id) AS steps"
            " FROM attempts WHERE run_id=? ORDER BY task, idx", (run_id,)).fetchall()
        return [dict(r) for r in rows]

    def get_attempt(self, attempt_id: int) -> dict | None:
        row = self._conn().execute("SELECT * FROM attempts WHERE id=?",
                                   (attempt_id,)).fetchone()
        return dict(row) if row else None

    def update_attempt(self, attempt_id: int, **fields) -> None:
        keys = ", ".join(f"{k}=?" for k in fields)
        with self._conn() as conn:
            conn.execute(f"UPDATE attempts SET {keys} WHERE id=?",
                         (*fields.values(), attempt_id))

    def reset_attempt(self, attempt_id: int) -> None:
        """Requeue an attempt and clear its recorded steps."""
        with self._conn() as conn:
            conn.execute("DELETE FROM steps WHERE attempt_id=?", (attempt_id,))
            conn.execute(
                "UPDATE attempts SET status='queued', detail=NULL, prompt_tokens=0,"
                " completion_tokens=0, started_at=NULL, finished_at=NULL WHERE id=?",
                (attempt_id,))

    def mark_interrupted(self) -> int:
        """At boot: any attempt still 'running' was cut off by a restart."""
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE attempts SET status='interrupted' WHERE status='running'")
            conn.execute(
                "UPDATE runs SET status='paused', updated_at=? WHERE status IN"
                " ('running','pausing')", (time.time(),))
            return cur.rowcount

    # ------------------------------------------------------------------
    # steps
    # ------------------------------------------------------------------

    def add_step(self, attempt_id: int, idx: int, kind: str, node: str,
                 ok, input_text, output_text, meta: dict, duration_ms: int) -> int:
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO steps(attempt_id, idx, kind, node, ok, input_text,"
                " output_text, meta, duration_ms, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (attempt_id, idx, kind, node,
                 None if ok is None else int(bool(ok)),
                 _clip(input_text), _clip(output_text),
                 json.dumps(meta or {}), duration_ms, time.time()))
            return cur.lastrowid

    def update_step(self, step_id: int, **fields) -> int:
        """Update a step row by id. Accepts ok, output_text, meta,
        duration_ms — same coercion as add_step. Other keys are ignored.
        Returns rows affected (0 if step_id not found).

        Used by the runner to finalize a pre-inserted running row
        (ok=NULL) into a terminal state (ok=True/False) with the
        accumulated thinking persisted in meta.
        """
        allowed = {"ok", "output_text", "meta", "duration_ms"}
        updates = {}
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "ok":
                v = None if v is None else int(bool(v))
            elif k == "meta":
                v = json.dumps(v or {})
            elif k == "output_text":
                v = _clip(v)
            updates[k] = v
        if not updates:
            return 0
        set_clause = ", ".join(f"{k}=?" for k in updates)
        params = list(updates.values()) + [step_id]
        with self._conn() as conn:
            cur = conn.execute(
                f"UPDATE steps SET {set_clause} WHERE id=?", params)
            return cur.rowcount

    def attempt_steps(self, attempt_id: int) -> list[dict]:
        rows = self._conn().execute(
            "SELECT * FROM steps WHERE attempt_id=? ORDER BY idx, id",
            (attempt_id,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # aggregates
    # ------------------------------------------------------------------

    def run_summary(self, run_id: int) -> dict:
        conn = self._conn()
        counts = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM attempts WHERE run_id=? GROUP BY status",
            (run_id,))}
        tasks = conn.execute(
            "SELECT task,"
            " SUM(status='passed') AS passed,"
            " SUM(status='failed') AS failed,"
            " SUM(status='error') AS errors,"
            " SUM(status IN ('queued','interrupted')) AS queued,"
            " SUM(status='running') AS running,"
            " SUM(status='skipped') AS skipped,"
            " COUNT(*) AS total"
            " FROM attempts WHERE run_id=? GROUP BY task ORDER BY task",
            (run_id,)).fetchall()
        tokens = conn.execute(
            "SELECT COALESCE(SUM(prompt_tokens),0) AS p,"
            " COALESCE(SUM(completion_tokens),0) AS c FROM attempts WHERE run_id=?",
            (run_id,)).fetchone()
        return {
            "counts": counts,
            "tasks": [dict(t) for t in tasks],
            "tokens": {"prompt": tokens["p"], "completion": tokens["c"]},
        }

    @staticmethod
    def _percentile(values: list, p: float):
        """Nearest-rank percentile over ascending-sorted values (None if empty)."""
        if not values:
            return None
        xs = sorted(values)
        rank = math.ceil(p / 100 * len(xs)) - 1
        rank = max(0, min(rank, len(xs) - 1))
        return xs[rank]

    @staticmethod
    def _stats(values: list[int]) -> dict:
        """{n, median_ms, p90_ms} over per-attempt values (nearest-rank)."""
        return {"n": len(values),
                "median_ms": Store._percentile(values, 50),
                "p90_ms": Store._percentile(values, 90)}

    def compare(self, run_ids: list[int]) -> dict:
        """Cross-run comparison keyed by task, with additive timing analytics.

        Existing keys (passed/done/total/errors, runs[] id/name/model/status/
        attempts) keep their exact meaning; timing/token fields are additive.
        See specs/timing-analytics.md. Read-only.
        """
        conn = self._conn()
        runs = {}
        table: dict[str, dict[int, dict]] = {}
        for rid in run_ids:
            run = self.get_run(rid)
            if not run:
                continue
            try:
                thinking = json.loads(run["config"]).get("thinking")
            except (ValueError, TypeError, AttributeError):
                thinking = None
            runs[rid] = {
                "id": rid, "name": run["name"], "model": run["model"],
                "status": run["status"], "attempts": run["attempts"],
                "thinking": thinking, "eval_model": run["eval_model"],
                "concurrency": run["concurrency"],
            }
            for row in conn.execute(
                    "SELECT task, SUM(status='passed') AS passed,"
                    " SUM(status IN ('passed','failed','error')) AS done,"
                    " COUNT(*) AS total,"
                    " SUM(status='error') AS errors"
                    " FROM attempts WHERE run_id=? GROUP BY task", (rid,)):
                table.setdefault(row["task"], {})[rid] = {
                    "passed": row["passed"], "done": row["done"],
                    "total": row["total"], "errors": row["errors"],
                }

            # One grouped pass per run over INCLUDED attempts (avoid N+1):
            # status IN ('passed','failed') AND started_at IS NOT NULL.
            per_task: dict[str, dict[str, list]] = {}
            run_gen: list[int] = []
            run_total: list[int] = []
            run_judge: list[int] = []
            run_sandbox: list[int] = []
            run_prompt: list[int] = []
            run_completion: list[int] = []
            prompt_total = 0
            completion_total = 0
            for a in conn.execute(
                    "SELECT a.task, a.started_at, a.finished_at,"
                    " a.prompt_tokens, a.completion_tokens,"
                    " COALESCE(SUM(CASE WHEN s.kind='llm' AND s.node='LLM[test]'"
                    "                   THEN s.duration_ms END),0) AS gen_ms,"
                    " COALESCE(SUM(CASE WHEN s.node IN ('LLM[eval]','LLM[vision]')"
                    "                   THEN s.duration_ms END),0) AS judge_ms,"
                    " COALESCE(SUM(CASE WHEN s.kind='run'"
                    "                   THEN s.duration_ms END),0) AS sandbox_ms"
                    " FROM attempts a LEFT JOIN steps s ON s.attempt_id=a.id"
                    " WHERE a.run_id=? AND a.status IN ('passed','failed')"
                    " AND a.started_at IS NOT NULL"
                    " GROUP BY a.id", (rid,)):
                gen_ms = a["gen_ms"]
                total_ms = round((a["finished_at"] - a["started_at"]) * 1000)
                bucket = per_task.setdefault(
                    a["task"], {"gen": [], "total": [], "completion": []})
                run_total.append(total_ms)
                run_judge.append(a["judge_ms"])
                run_sandbox.append(a["sandbox_ms"])
                run_prompt.append(a["prompt_tokens"])
                run_completion.append(a["completion_tokens"])
                prompt_total += a["prompt_tokens"]
                completion_total += a["completion_tokens"]
                bucket["total"].append(total_ms)
                bucket["completion"].append(a["completion_tokens"])
                # gen aggregate excludes zero-generation attempts.
                if gen_ms > 0:
                    run_gen.append(gen_ms)
                    bucket["gen"].append(gen_ms)

            runs[rid]["timing"] = {
                "gen": self._stats(run_gen),
                "total": self._stats(run_total),
                "judge_median_ms": self._percentile(run_judge, 50),
                "sandbox_median_ms": self._percentile(run_sandbox, 50),
            }
            runs[rid]["tokens"] = {
                "prompt_median": self._percentile(run_prompt, 50),
                "completion_median": self._percentile(run_completion, 50),
                "prompt_total": prompt_total,
                "completion_total": completion_total,
            }
            for task, cell in table.items():
                if rid not in cell:
                    continue
                b = per_task.get(task, {"gen": [], "total": [], "completion": []})
                # Nest under "timing" so the timing-total stat never collides
                # with the existing integer attempt-count "total" key.
                cell[rid]["timing"] = {
                    "gen": self._stats(b["gen"]),
                    "total": self._stats(b["total"]),
                    "completion_median": self._percentile(b["completion"], 50),
                }
        return {"runs": list(runs.values()), "tasks": table}

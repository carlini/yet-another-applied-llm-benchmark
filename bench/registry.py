"""Task discovery: scan the tasks/ package for pipeline definitions.

A task module defines module-level `DESCRIPTION`, `TAGS`, and one or more
attributes named `Test*` bound to Node pipelines. The task name is
`<module>.<TestAttr>`; when a module has exactly one Test* the short module
name is used for display.
"""

from __future__ import annotations

import hashlib
import importlib
import logging
import pkgutil
from dataclasses import dataclass, field

from .core.nodes import Node, requires_sandbox, requires_vision

log = logging.getLogger(__name__)


def _fingerprint_source(path: str | None) -> str:
    """Content hash of a task's source file. Used to detect when a task's
    definition changed so a run can re-run only what's new or modified."""
    if not path:
        return ""
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:16]
    except OSError:
        return ""


@dataclass
class TaskDef:
    name: str                 # unique id, e.g. "print_hello.TestPrintHello"
    module: str
    attr: str
    pipeline: Node
    description: str = ""
    tags: list[str] = field(default_factory=list)
    needs_sandbox: bool = False
    needs_vision: bool = False
    fingerprint: str = ""     # hash of source file; changes when the task is edited

    @property
    def display_name(self) -> str:
        return self.name

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "module": self.module,
            "description": self.description,
            "tags": self.tags,
            "needs_sandbox": self.needs_sandbox,
            "needs_vision": self.needs_vision,
            "fingerprint": self.fingerprint,
        }


class Registry:
    def __init__(self, package: str = "tasks"):
        self.package = package
        self.tasks: dict[str, TaskDef] = {}
        self.errors: dict[str, str] = {}

    def load(self) -> "Registry":
        self.tasks.clear()
        self.errors.clear()
        try:
            pkg = importlib.import_module(self.package)
        except ImportError as e:
            log.error("Cannot import task package %r: %s", self.package, e)
            self.errors[self.package] = str(e)
            return self

        for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
            if info.name.startswith("_"):
                continue
            full = f"{self.package}.{info.name}"
            try:
                module = importlib.import_module(full)
            except Exception as e:  # noqa: BLE001 — a broken task must not kill discovery
                log.warning("Task module %s failed to import: %s", full, e)
                self.errors[info.name] = f"{type(e).__name__}: {e}"
                continue
            tests = [(attr, obj) for attr, obj in vars(module).items()
                     if attr.startswith("Test") and isinstance(obj, Node)]
            if not tests:
                continue
            desc = getattr(module, "DESCRIPTION", "")
            tags = list(getattr(module, "TAGS", []))
            fingerprint = _fingerprint_source(getattr(module, "__file__", None))
            for attr, pipeline in tests:
                name = f"{info.name}.{attr}"
                self.tasks[name] = TaskDef(
                    name=name, module=full, attr=attr, pipeline=pipeline,
                    description=desc, tags=tags,
                    needs_sandbox=requires_sandbox(pipeline),
                    needs_vision=requires_vision(pipeline),
                    fingerprint=fingerprint,
                )
        log.info("Registry: %d tasks from %s (%d module errors)",
                 len(self.tasks), self.package, len(self.errors))
        return self

    def get(self, name: str) -> TaskDef | None:
        return self.tasks.get(name)

    def select(self, names: list[str] | None = None,
               tags: list[str] | None = None) -> list[TaskDef]:
        tasks = list(self.tasks.values())
        if names:
            wanted = set(names)
            tasks = [t for t in tasks if t.name in wanted or t.name.split(".")[0] in wanted]
        if tags:
            wanted_tags = set(tags)
            tasks = [t for t in tasks if wanted_tags & set(t.tags)]
        return tasks

    def all_tags(self) -> list[str]:
        tags = set()
        for t in self.tasks.values():
            tags.update(t.tags)
        return sorted(tags)

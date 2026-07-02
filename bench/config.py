"""Configuration loading (config.yaml)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

DEFAULT_CONFIG_PATHS = ["config.yaml", "config.yml"]


@dataclass
class SandboxConfig:
    backend: str = "auto"          # docker | podman | auto
    image: str = "llm-benchmark-image"
    network: bool = True
    build_path: str = "."


@dataclass
class Defaults:
    attempts: int = 1
    concurrency: int = 4
    eval_model: str | None = None
    vision_eval_model: str | None = None


@dataclass
class Config:
    models: list[dict] = field(default_factory=list)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    defaults: Defaults = field(default_factory=Defaults)
    system_prompt: str = ""
    db_path: str = "results/bench.db"
    raw: dict = field(default_factory=dict)

    def model_spec(self, name: str) -> dict | None:
        for spec in self.models:
            if spec.get("name") == name:
                return spec
        return None

    def model_names(self) -> list[str]:
        return [m.get("name", "?") for m in self.models]


def _migrate_legacy(raw: dict) -> dict:
    """Best-effort support for the old config.yaml layout (llms: {...})."""
    if "models" in raw or "llms" not in raw:
        return raw
    models = []
    llms = raw.get("llms") or {}
    hparams = raw.get("hparams") or {}
    for key, spec in llms.items():
        spec = spec or {}
        api_base = spec.get("api_base")
        if not api_base:
            continue  # cloud providers in old format need explicit new-format entries
        models.append({
            "name": key,
            "model": spec.get("model", ""),
            "api_base": api_base,
            "api_key": spec.get("api_key", "not-needed"),
            "hparams": {**hparams, **(spec.get("hparams") or {})},
        })
    raw = dict(raw)
    raw["models"] = models
    if raw.get("container"):
        raw.setdefault("sandbox", {})["backend"] = raw["container"]
    return raw


def load_config(path: str | None = None, base_dir: str | None = None) -> Config:
    base = Path(base_dir or os.getcwd())
    raw: dict = {}
    candidates = [path] if path else DEFAULT_CONFIG_PATHS
    for cand in candidates:
        if cand and (base / cand).exists():
            with open(base / cand) as f:
                raw = yaml.safe_load(f) or {}
            break

    raw = _migrate_legacy(raw)

    sb = raw.get("sandbox") or {}
    sandbox = SandboxConfig(
        backend=sb.get("backend", raw.get("container", "auto") or "auto"),
        image=sb.get("image", "llm-benchmark-image"),
        network=bool(sb.get("network", True)),
        build_path=str(base),
    )
    d = raw.get("defaults") or {}
    defaults = Defaults(
        attempts=int(d.get("attempts", 1)),
        concurrency=int(d.get("concurrency", 4)),
        eval_model=d.get("eval_model"),
        vision_eval_model=d.get("vision_eval_model"),
    )
    return Config(
        models=list(raw.get("models") or []),
        sandbox=sandbox,
        defaults=defaults,
        system_prompt=raw.get("system_prompt", "") or "",
        db_path=str(base / (raw.get("db_path") or "results/bench.db")),
        raw=raw,
    )

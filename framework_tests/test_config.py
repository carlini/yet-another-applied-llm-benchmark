"""Config loading + legacy (llms:) migration."""

import textwrap

from bench.config import load_config


def _write(tmp_path, text):
    (tmp_path / "config.yaml").write_text(textwrap.dedent(text))
    return load_config(base_dir=str(tmp_path))


def test_new_format_basic(tmp_path):
    cfg = _write(tmp_path, """
        models:
          - name: qwen
            model: Qwen/x
            api_base: http://h:8000/v1
        defaults:
          attempts: 3
          concurrency: 6
          eval_model: judge
        sandbox:
          backend: podman
    """)
    assert cfg.model_names() == ["qwen"]
    assert cfg.defaults.attempts == 3 and cfg.defaults.concurrency == 6
    assert cfg.defaults.eval_model == "judge"
    assert cfg.sandbox.backend == "podman"


def test_model_spec_lookup(tmp_path):
    cfg = _write(tmp_path, """
        models:
          - name: a
            api_base: http://h/v1
    """)
    assert cfg.model_spec("a")["api_base"] == "http://h/v1"
    assert cfg.model_spec("missing") is None


def test_legacy_llms_migrated(tmp_path):
    cfg = _write(tmp_path, """
        container: docker
        hparams:
          max_tokens: 4096
        llms:
          openai_local:
            api_base: http://192.168.0.24:8080/v1
            hparams:
              temperature: 0.2
          anthropic:
            api_key: sk-xxx
    """)
    # only entries with an api_base become models (cloud-only ones skipped)
    names = cfg.model_names()
    assert "openai_local" in names
    assert "anthropic" not in names  # no api_base -> skipped
    spec = cfg.model_spec("openai_local")
    # global hparams merged with per-model
    assert spec["hparams"]["max_tokens"] == 4096
    assert spec["hparams"]["temperature"] == 0.2
    # container -> sandbox.backend
    assert cfg.sandbox.backend == "docker"


def test_defaults_when_empty(tmp_path):
    cfg = _write(tmp_path, "models: []\n")
    assert cfg.defaults.attempts == 1
    assert cfg.defaults.concurrency == 4
    assert cfg.sandbox.backend == "auto"


def test_missing_config_file(tmp_path):
    cfg = load_config(base_dir=str(tmp_path))  # no config.yaml
    assert cfg.models == []
    assert cfg.defaults.concurrency == 4


def test_db_path_resolved_under_base(tmp_path):
    cfg = _write(tmp_path, "models: []\ndb_path: results/x.db\n")
    assert cfg.db_path.endswith("results/x.db")
    assert str(tmp_path) in cfg.db_path

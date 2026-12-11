"""Configuration loading and precedence tests (python_backend/config.py)."""

import os

import python_backend.config as config


def test_workspace_dir_honors_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    assert config.workspace_dir() == os.path.abspath(str(tmp_path))


def test_workspace_dir_default_when_unset(monkeypatch):
    monkeypatch.delenv("AGENT_WORK_DIR", raising=False)
    expected = os.path.abspath(str(config.PROJECT_ROOT / "workspace"))
    assert config.workspace_dir() == expected


def test_checkpoint_db_honors_env(tmp_path, monkeypatch):
    monkeypatch.setenv("CHECKPOINT_DB", str(tmp_path / "cp.sqlite"))
    assert config.checkpoint_db_path() == os.path.abspath(str(tmp_path / "cp.sqlite"))


def test_checkpoint_db_default_when_unset(monkeypatch):
    monkeypatch.delenv("CHECKPOINT_DB", raising=False)
    expected = os.path.abspath(
        str(config.PROJECT_ROOT / "python_backend" / "storage" / "checkpoints.sqlite")
    )
    assert config.checkpoint_db_path() == expected


def test_load_environment_is_idempotent():
    first = config.load_environment()
    second = config.load_environment()
    assert first == second == config.PROJECT_ROOT
    assert config._loaded is True


def test_real_env_var_wins_over_config_json(tmp_path, monkeypatch):
    json_file = tmp_path / "config.json"
    json_file.write_text(
        '{"COGNITREE_TEST_ENV_WINS": "from_json", "COGNITREE_TEST_JSON_ONLY": "from_json"}'
    )
    monkeypatch.setenv("COGNITREE_TEST_ENV_WINS", "from_env")
    monkeypatch.setattr(config, "_CONFIG_JSON", json_file)
    monkeypatch.setattr(config, "_ENV_FILE", tmp_path / "nonexistent.env")

    config.load_environment(force=True)

    # A variable already present in the process environment is never overridden.
    assert os.environ["COGNITREE_TEST_ENV_WINS"] == "from_env"
    # Variables only present in config.json are applied via setdefault.
    assert os.environ["COGNITREE_TEST_JSON_ONLY"] == "from_json"

    os.environ.pop("COGNITREE_TEST_JSON_ONLY", None)


def test_dotenv_file_values_are_loaded(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("COGNITREE_TEST_DOTENV=from_dotenv\n")
    monkeypatch.setattr(config, "_ENV_FILE", env_file)
    monkeypatch.setattr(config, "_CONFIG_JSON", tmp_path / "nonexistent.json")
    os.environ.pop("COGNITREE_TEST_DOTENV", None)

    config.load_environment(force=True)
    assert os.environ.get("COGNITREE_TEST_DOTENV") == "from_dotenv"

    os.environ.pop("COGNITREE_TEST_DOTENV", None)


def test_invalid_config_json_is_skipped_not_raised(tmp_path, monkeypatch):
    bad = tmp_path / "config.json"
    bad.write_text("{definitely not json")
    monkeypatch.setattr(config, "_CONFIG_JSON", bad)
    monkeypatch.setattr(config, "_ENV_FILE", tmp_path / "nonexistent.env")

    config.load_environment(force=True)  # must not raise

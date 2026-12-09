"""
config.py — Centralized configuration loading for CogniTree.

Priority (highest first):
  1. Real environment variables already present in the process.
  2. Values from a local ``.env`` file (loaded via python-dotenv).
  3. Values from ``config.json`` (copy of ``config.template.json``).

``config.json`` and ``.env`` are git-ignored so secrets never get committed.
Import ``load_environment()`` once, as early as possible, before modules read
``os.environ`` (e.g. the security workspace jail, model selection, etc.).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

from python_backend.logger import setup_logger

logger = setup_logger("cognitree.config")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
_CONFIG_JSON = PROJECT_ROOT / "config.json"
_ENV_FILE = PROJECT_ROOT / ".env"

_loaded = False


def _set_defaults(values: Dict[str, Any]) -> None:
    for key, value in values.items():
        if value is None:
            continue
        if isinstance(value, (dict, list)):
            value = json.dumps(value)
        # Environment variables always win over file-based config.
        os.environ.setdefault(str(key), str(value))


def load_environment(force: bool = False) -> Path:
    """Load ``.env`` + ``config.json`` into ``os.environ`` (idempotent)."""
    global _loaded
    if _loaded and not force:
        return PROJECT_ROOT

    try:
        from dotenv import load_dotenv

        if _ENV_FILE.exists():
            load_dotenv(_ENV_FILE, override=False)
            logger.info("Loaded environment from %s", _ENV_FILE)
    except Exception as exc:  # pragma: no cover - dotenv is optional at runtime
        logger.debug("python-dotenv unavailable or failed: %s", exc)

    if _CONFIG_JSON.exists():
        try:
            data = json.loads(_CONFIG_JSON.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _set_defaults(data)
                logger.info("Loaded defaults from %s", _CONFIG_JSON)
        except Exception as exc:
            logger.warning("Could not parse %s: %s", _CONFIG_JSON, exc)

    _loaded = True
    return PROJECT_ROOT


def workspace_dir() -> str:
    """Absolute path of the agent workspace jail."""
    load_environment()
    return os.path.abspath(os.getenv("AGENT_WORK_DIR", str(PROJECT_ROOT / "workspace")))


def checkpoint_db_path() -> str:
    """Absolute path of the SQLite checkpoint database."""
    load_environment()
    default = str(PROJECT_ROOT / "python_backend" / "storage" / "checkpoints.sqlite")
    return os.path.abspath(os.getenv("CHECKPOINT_DB", default))

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SETTINGS = PROJECT_ROOT / "config" / "settings.yaml"


def load_settings(path: str | Path | None = None) -> dict[str, Any]:
    load_dotenv(PROJECT_ROOT / ".env")
    settings_path = Path(path) if path else DEFAULT_SETTINGS
    with settings_path.open("r", encoding="utf-8") as handle:
        settings = yaml.safe_load(handle) or {}
    storage = settings.setdefault("storage", {})
    for key in ("root", "lake_root", "runtime_root", "duckdb_path"):
        value = Path(storage.get(key, f"./data/{key}"))
        storage[key] = str((PROJECT_ROOT / value).resolve() if not value.is_absolute() else value)
    return settings


def env_value(name: str, default: str = "") -> str:
    return os.getenv(name, default)

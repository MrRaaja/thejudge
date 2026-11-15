"""Load config/config.toml (falling back to config.example.toml) and .env."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]


def load_dotenv(path: Path | None = None) -> dict[str, str]:
    """Minimal .env reader: KEY=VALUE lines, # comments. Does not touch os.environ."""
    path = path or REPO_ROOT / ".env"
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def secret(name: str) -> str | None:
    """A secret from the process environment first, then .env. Empty counts as unset."""
    value = os.environ.get(name) or load_dotenv().get(name)
    return value or None


def load_config(path: Path | None = None) -> dict[str, Any]:
    if path is None:
        path = REPO_ROOT / "config" / "config.toml"
        if not path.exists():
            path = REPO_ROOT / "config" / "config.example.toml"
    with path.open("rb") as fh:
        return tomllib.load(fh)


def resolve_path(value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else REPO_ROOT / p

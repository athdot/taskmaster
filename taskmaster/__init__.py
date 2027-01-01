"""Taskmaster: a self-hosted tracker for work and life."""

import os
from pathlib import Path

# Keep in step with pyproject.toml (tests check it). Bump on every release-worthy change.
__version__ = "0.5.3"


def load_env_file(path: str | None = None) -> list[str]:
    """Read KEY=VALUE lines from .env (in the current folder) into the environment.

    Variables already set win, so Docker's env_file and explicit settings are unaffected.
    TASKMASTER_ENV_FILE picks another file; set it to an empty string to skip this."""
    name = os.environ.get("TASKMASTER_ENV_FILE", ".env") if path is None else path
    if not name or not Path(name).is_file():
        return []
    loaded = []
    for line in Path(name).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


load_env_file()

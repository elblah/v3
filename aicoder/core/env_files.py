"""Env files read at startup (`.aicoder/env`, then the user-level env file).

Lives in core, not in a plugin, because the values must be in the process
environment BEFORE the API client class is bound: the provider dialect
(`API_PROVIDER`) is read at import time. The config wizard plugin writes
these files and re-exports the helpers below.
"""

import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional


def env_file_candidates() -> List[Path]:
    """Env files that are read at startup, in priority order."""
    return [
        Path.cwd() / ".aicoder" / "env",
        Path.home() / ".config" / "aicoder-v3" / "env",
    ]


def parse_env_file(text: str) -> Dict[str, str]:
    """Parse KEY=VALUE lines. Comments, blanks and malformed lines are skipped."""
    values: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or not all(c.isalnum() or c == "_" for c in key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def load_env_files(
    env: Optional[Dict[str, str]] = None,
    candidates: Optional[Iterable[Path]] = None,
) -> List[Path]:
    """Export env files into the process environment without overriding
    variables that are already set. Returns the paths that were read."""
    env = os.environ if env is None else env
    paths = env_file_candidates() if candidates is None else candidates
    loaded: List[Path] = []
    for path in paths:
        try:
            if not path.is_file():
                continue
            values = parse_env_file(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        for key, value in values.items():
            env.setdefault(key, value)
        loaded.append(path)
    return loaded

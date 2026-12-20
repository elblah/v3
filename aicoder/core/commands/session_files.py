"""
Named-session file helpers shared by /save and /load.

A plain name argument (no path separators or extension) maps to
.aicoder/sessions/<name>.json; anything else is treated as a literal
path, keeping the historical /save <file> and /load <file> behavior.
"""

import re
from pathlib import Path

SESSIONS_DIR = Path(".aicoder") / "sessions"
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def is_session_name(arg):
    """True if arg looks like a session name rather than a file path."""
    return bool(arg) and _NAME_RE.match(arg) is not None


def named_session_path(name):
    """Path /save writes for a named session."""
    return SESSIONS_DIR / f"{name}.json"


def find_named_session(name):
    """Existing file for a named session (.json preferred), or None."""
    for suffix in (".json", ".jsonl"):
        candidate = SESSIONS_DIR / f"{name}{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def list_named_sessions():
    """Named session files, newest first. One entry per name stem."""
    if not SESSIONS_DIR.is_dir():
        return []
    by_stem = {}
    for pattern in ("*.json", "*.jsonl"):
        for path in SESSIONS_DIR.glob(pattern):
            if path.is_file():
                by_stem.setdefault(path.stem, path)
    return sorted(by_stem.values(), key=_mtime, reverse=True)


def ensure_sessions_dir():
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)

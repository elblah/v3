"""Registry of paths that plugins reserve for themselves.

A plugin that keeps secrets in a config file (API tokens, credentials) can
declare the file off-limits to the AI file tools:

    from aicoder.utils.protected_paths import register_protected_path
    register_protected_path(".aicoder/env", "API credentials (config wizard)")

Entries use the same syntax as AICODER_PROTECT_FILES: `~` is expanded, a
relative entry is resolved against the working directory, a plain path
protects the file and everything under it when it is a directory, and a
pattern with glob characters (`* ? [`) is matched with fnmatch.

The file_guard plugin merges this registry into its rules, so the AI read /
write tools (read_file, write_file, edit_file, grep, list_directory) are
refused and the shell command seatbelt covers `cat`/`rg`; `/guard` lists the
entries with the reason given here.

Registrations live for the whole process: call register_protected_path()
when the plugin is created, the guard reads the registry on every access.
"""

from typing import Dict, List, Tuple

# entry -> reason, insertion ordered so `/guard` output stays stable.
_registry: Dict[str, str] = {}


def register_protected_path(entry: str, reason: str = "") -> None:
    """Reserve a path (rule syntax of AICODER_PROTECT_FILES) for a plugin.

    Blank and non-string entries are ignored. Registering the same entry
    twice replaces the reason but keeps its original position.
    """
    if not isinstance(entry, str):
        return
    entry = entry.strip()
    if not entry:
        return
    _registry[entry] = str(reason or "").strip()


def registered_protected_paths() -> List[Tuple[str, str]]:
    """Snapshot of the registered (entry, reason) pairs in register order."""
    return list(_registry.items())


def clear_protected_paths() -> None:
    """Forget every registration (tests, plugin reloads)."""
    _registry.clear()

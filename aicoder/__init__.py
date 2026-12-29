"""
AI Coder - Fast, lightweight AI-assisted development that runs anywhere
"""

import importlib
from typing import Any

__version__ = "2.0.0"

# Attributes are imported on first use. Eager imports here would run
# `aicoder.core.aicoder`, which binds the API client class from API_PROVIDER
# at import time - before the env files have been read.
_LAZY_ATTRS = {
    "AICoder": ("aicoder.core.aicoder", "AICoder"),
    "Config": ("aicoder.core.config", "Config"),
    "Stats": ("aicoder.core.stats", "Stats"),
    "ToolManager": ("aicoder.core.tool_manager", "ToolManager"),
    "MessageHistory": ("aicoder.core.message_history", "MessageHistory"),
}

__all__ = list(_LAZY_ATTRS)


def __getattr__(name: str) -> Any:
    try:
        module_name, attr = _LAZY_ATTRS[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), attr)
    globals()[name] = value
    return value

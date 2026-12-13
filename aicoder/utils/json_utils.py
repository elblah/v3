"""
JSON utilities for cross-platform file operations
Stateless module functions - no classes needed
"""

import json
from typing import Any, Dict, Union, Optional, TypeVar, Generic

T = TypeVar("T")


def write_file(path: str, data: Any) -> str:
    """Write pretty-formatted JSON without exposing a partial rewrite."""
    content = json.dumps(data, indent=2)
    import os
    import stat
    import tempfile

    temp_path = None
    try:
        # Resolve symlinks to preserve the old open(path, "w") behavior.
        target = os.path.realpath(path)
        directory = os.path.dirname(target)
        os.makedirs(directory, exist_ok=True)
        fd, temp_path = tempfile.mkstemp(
            prefix=f".{os.path.basename(target)}.", dir=directory
        )
        try:
            if os.path.exists(target):
                os.chmod(temp_path, stat.S_IMODE(os.stat(target).st_mode))
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, target)
            temp_path = None
        finally:
            if temp_path is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
                os.unlink(temp_path)
    except Exception as error:
        raise Exception(f"Error writing file '{path}': {error}") from error

    bytes_count = len(content.encode("utf-8"))
    lines_count = len(content.split("\n"))
    return f"Successfully wrote {bytes_count} bytes ({lines_count} lines) to {path}"


def read_file(path: str, default_type: type = dict) -> Any:
    """Read and parse JSON from file"""
    from aicoder.utils.file_utils import read_file as file_read

    content = file_read(path)
    return json.loads(content)


def read_file_safe(path: str, default: Any = None) -> Any:
    """Read and parse JSON from file (safe version)"""
    try:
        from aicoder.utils.file_utils import read_file as file_read

        content = file_read(path)
        return json.loads(content)
    except Exception:
        return default


def is_valid(json_string: str) -> bool:
    """Validate JSON string"""
    try:
        json.loads(json_string)
        return True
    except Exception:
        return False


def parse_safe(json_string: str, default: Any = None) -> Any:
    """Parse JSON string safely"""
    try:
        return json.loads(json_string)
    except Exception:
        return default

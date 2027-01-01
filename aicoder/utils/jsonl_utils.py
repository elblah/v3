"""JSONL utilities for session persistence"""

import json
import os
import stat
from typing import List, Dict, Any


def read_file(path: str) -> List[Dict[str, Any]]:
    """Read JSONL file"""
    messages = []
    invalid_lines = []
    try:
        with open(path, "r") as f:
            for line_number, line in enumerate(f, 1):
                line = line.strip()
                if line:
                    try:
                        msg = json.loads(line)
                        if isinstance(msg, dict):
                            messages.append(msg)
                        else:
                            invalid_lines.append(line_number)
                    except json.JSONDecodeError:
                        invalid_lines.append(line_number)
        if invalid_lines:
            from aicoder.utils.log import LogUtils
            LogUtils.warn(
                f"[!] Skipped {len(invalid_lines)} invalid JSONL message line(s) "
                f"in {path}: {', '.join(map(str, invalid_lines))}"
            )
    except FileNotFoundError:
        pass  # Return empty list if file doesn't exist
    except Exception as e:
        raise Exception(f"Error reading JSONL file {path}: {e}")
    
    return messages


def write_file(path: str, messages: List[Dict[str, Any]]) -> None:
    """Write messages to JSONL file without exposing a partial rewrite."""
    temp_path = None
    try:
        # Lazy import: tempfile pulls shutil, bz2 and lzma (~50ms) which
        # nothing else at startup needs.
        import tempfile

        # Resolve symlinks to preserve the old open(path, "w") behavior.
        target = os.path.realpath(path)
        directory = os.path.dirname(target)
        fd, temp_path = tempfile.mkstemp(
            prefix=f".{os.path.basename(target)}.", dir=directory
        )
        try:
            if os.path.exists(target):
                os.chmod(temp_path, stat.S_IMODE(os.stat(target).st_mode))
            with os.fdopen(fd, "w") as f:
                for msg in messages:
                    f.write(json.dumps(msg, ensure_ascii=False) + "\n")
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
    except Exception as e:
        raise Exception(f"Error writing JSONL file {path}: {e}")


def append_file(path: str, message: Dict[str, Any]) -> None:
    """Append a single message to a JSONL file"""
    try:
        with open(path, "a") as f:
            f.write(json.dumps(message, ensure_ascii=False) + "\n")
    except Exception as e:
        raise Exception(f"Error appending to JSONL file {path}: {e}")

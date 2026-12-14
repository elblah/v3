"""Lightweight schemas for internal tools, loaded before their implementations."""

from aicoder.core.config import Config


TOOL_DEFINITIONS = {
    "read_file": {
        "type": "internal",
        "auto_approved": True,
        "approval_excludes_arguments": False,
        "description": "Reads the content from a specified file path.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "The file system path to read from.",
                },
                "offset": {
                    "type": "integer",
                    "description": "The line number to start reading from (default: 0).",
                    "default": 0,
                },
                "limit": {
                    "type": "integer",
                    "description": f"The number of lines to read (default: {Config.default_read_limit()}, can be increased to read more).",
                    "default": Config.default_read_limit(),
                },
            },
            "required": ["path"],
        },
    },
    "write_file": {
        "type": "internal",
        "auto_approved": False,
        "approval_excludes_arguments": False,
        "description": "Writes complete content to a file, creating directories as needed.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the file system path where to write the content.",
                },
                "content": {
                    "type": "string",
                    "description": "The content to write to the file.",
                },
            },
            "required": ["path", "content"],
        },
    },
    "edit_file": {
        "type": "internal",
        "auto_approved": False,
        "approval_excludes_arguments": False,
        "description": "Edits a file by replacing exact text matches.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to the file to edit"},
                "old_string": {
                    "type": "string",
                    "description": "Text to replace (exact match required)",
                },
                "new_string": {
                    "type": "string",
                    "description": "New text to insert (deletes if empty or omitted)",
                },
            },
            "required": ["path", "old_string"],
        },
    },
    "run_shell_command": {
        "type": "internal",
        "auto_approved": False,
        "approval_excludes_arguments": False,
        "description": "Execute bash command with timeout",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "bash command to execute"},
                "timeout": {
                    "type": "integer",
                    "description": f"Timeout in seconds (default: {Config.default_shell_timeout()}). IMPORTANT: For slow environments or compilation tasks (go build, cargo build, make, npm install, etc.), use much larger timeouts like 3600 (1 hour) to avoid wasting time on repeated timeout failures.",
                    "default": Config.default_shell_timeout(),
                },
                "cwd": {
                    "type": "string",
                    "description": "Working directory (optional)",
                    "default": None,
                },
                "live_output": {
                    "type": "boolean",
                    "description": "Show output live in user's terminal (default: false). Set true for long-running commands where user wants to see progress.",
                    "default": False,
                },
            },
            "required": ["command"],
        },
    },
    "grep": {
        "type": "internal",
        "auto_approved": True,
        "approval_excludes_arguments": False,
        "approval_key_exclude_arguments": [],
        "hide_results": False,
        "description": "Search text in files using ripgrep with line numbers. The text is a regular expression (ripgrep syntax) - escape metacharacters like ( ) [ ] | to match them literally. Path defaults to current directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to search for (regular expression - escape metacharacters to match literally)."},
                "path": {
                    "type": "string",
                    "description": "Directory path to search in (defaults to current directory).",
                },
                "max_results": {
                    "type": "number",
                    "description": f"Maximum number of results (defaults to {Config.default_grep_max_results()}).",
                },
                "context": {
                    "type": "number",
                    "description": "Number of lines to show before/after match (defaults to 2).",
                },
            },
            "required": ["text"],
            "additionalProperties": False,
        },
    },
    "list_directory": {
        "type": "internal",
        "auto_approved": True,
        "approval_excludes_arguments": False,
        "approval_key_exclude_arguments": [],
        "hide_results": False,
        "description": "List files and directories recursively with optional pattern matching",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path to list (defaults to current directory)",
                },
                "pattern": {
                    "type": "string",
                    "description": "Optional glob pattern to filter files (e.g., '*.py', 'test_*.json')",
                },
                "max_depth": {
                    "type": "integer",
                    "description": "Maximum directory depth to list (default: 1 = current level only). max_depth=2 includes one level of subdirectories, etc.",
                    "default": 1,
                },
            },
            "additionalProperties": False,
        },
    },
}

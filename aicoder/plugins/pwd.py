"""
Show the current working directory.

Commands:
  /pwd   — Print the current working directory
"""

import os


def _handle_pwd(args_str: str) -> str:
    """Handle /pwd — one-line absolute path"""
    return os.getcwd()


def create_plugin(ctx):
    """Print the current working directory with /pwd"""
    ctx.register_command("pwd", _handle_pwd, "Print the current working directory")
    return {}

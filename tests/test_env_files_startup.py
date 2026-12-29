"""Env files must reach the process environment before the API client is bound.

`aicoder.core.aicoder` picks the client class from API_PROVIDER at import time,
so a dialect written into `.aicoder/env` by the config wizard only takes effect
when the env files are read first.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from aicoder.core.env_files import env_file_candidates, load_env_files, parse_env_file

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_parse_env_file_handles_export_and_quotes():
    text = '# comment\nexport API_PROVIDER="responses"\nAPI_MODEL=model-x\nbroken line\n'
    assert parse_env_file(text) == {"API_PROVIDER": "responses", "API_MODEL": "model-x"}


def test_load_env_files_honours_explicit_candidates(tmp_path):
    env_file = tmp_path / "env"
    env_file.write_text("API_PROVIDER=responses\n", encoding="utf-8")
    env = {"API_PROVIDER": "anthropic"}
    assert load_env_files(env, candidates=[env_file]) == [env_file]
    # An already exported variable always wins.
    assert env["API_PROVIDER"] == "anthropic"


def test_env_file_candidates_points_at_the_project_and_user_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates = env_file_candidates()
    assert candidates[0] == tmp_path / ".aicoder" / "env"
    assert candidates[0].exists() is False


def _run_import_script(tmp_path, script):
    """Run a script in a subprocess whose cwd is tmp_path."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(REPO_ROOT),
    }
    return subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def test_startup_bound_client_follows_the_env_file_dialect(tmp_path):
    """A dialect stored on disk drives the client class on the next start."""
    env_dir = tmp_path / ".aicoder"
    env_dir.mkdir()
    (env_dir / "env").write_text("API_PROVIDER=responses\n", encoding="utf-8")

    result = _run_import_script(
        tmp_path,
        "import main\n"
        "import aicoder.core.aicoder as a\n"
        "print(a.ApiClient.__name__)\n",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "ResponsesClient"


def test_startup_bound_client_defaults_to_the_chat_client(tmp_path):
    """Without a provider in the environment nothing changes."""
    result = _run_import_script(
        tmp_path,
        "import main\n"
        "import aicoder.core.aicoder as a\n"
        "print(a.ApiClient.__name__)\n",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "StreamingClient"


def test_package_attributes_still_resolve_and_unknown_ones_raise():
    import aicoder

    assert aicoder.Config.__name__ == "Config"
    assert aicoder.AICoder.__name__ == "AICoder"
    with pytest.raises(AttributeError):
        aicoder.does_not_exist

"""End-to-end tests: a real v3 process driven by the mock LLM server.

These spawn ``main.py`` in non-interactive (piped stdin) mode, so the whole
production path runs: config, provider client, message history, tool loop,
retries and session shutdown. The mock server lives in the test process; v3
reaches it over loopback inside the same sandbox network namespace.

Every provider client (openai chat, anthropic messages, responses) is exercised
for the same set of operations so a gap in one wire format shows up as a
failure instead of a surprise in production.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from tests.integration.mock_llm_server import MockLLMServer  # noqa: E402

PYTHON = str(REPO / ".venv" / "bin" / "python")
MAIN = str(REPO / "main.py")

OPENAI = ("openai", None, "/v1/chat/completions")
ANTHROPIC = ("anthropic", "anthropic", "/v1/messages")
RESPONSES = ("responses", "responses", "/v1/responses")
ALL_PROVIDERS = [OPENAI, ANTHROPIC, RESPONSES]
PROVIDER_IDS = [item[0] for item in ALL_PROVIDERS]


def _v3_env(server, provider, endpoint_suffix, workdir, overrides):
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("AICODER_")
    }
    for key in (
        "API_PROVIDER",
        "API_KEY",
        "OPENAI_API_KEY",
        "AICODER_RETRY_STATUS_CODES",
        "API_ENDPOINT",
        "API_BASE_URL",
        "OPENAI_BASE_URL",
        "MAX_RETRIES",
        "MAX_BACKOFF_SECONDS",
    ):
        env.pop(key, None)

    base = server.base_url
    env.update(
        {
            "API_BASE_URL": base,
            "OPENAI_BASE_URL": base,
            "API_ENDPOINT": base + endpoint_suffix,
            "OPENAI_API_KEY": "mock-key",
            "API_KEY": "mock-key",
            "OPENAI_MODEL": "mock-model",
            "API_MODEL": "mock-model",
            "AICODER_STREAM": "1",
            "MAX_RETRIES": "1",
            "MAX_BACKOFF_SECONDS": "0",
            # The empty-reply retry plugin sleeps 10s by default; keep the
            # suite fast without changing behaviour under test.
            "AICODER_EMPTY_RETRY_DELAY": "1",
            "AICODER_DEBUG": "0",
            "TOTAL_TIMEOUT": "60",
            "PYTHONPATH": str(REPO),
            "HOME": workdir,
        }
    )
    if provider:
        env["API_PROVIDER"] = provider
    env.update(overrides or {})
    return env


def run_v3(server, workdir, prompt, provider=None, overrides=None):
    """Run one v3 session against the mock; returns (proc, output)."""
    name, provider_env, suffix = provider or OPENAI
    proc = subprocess.run(
        [PYTHON, MAIN],
        input=prompt,
        capture_output=True,
        text=True,
        timeout=240,
        cwd=str(workdir),
        env=_v3_env(server, provider_env, suffix, str(workdir), overrides),
    )
    return proc, proc.stdout + proc.stderr


# --------------------------------------------------------------------------- #
# Text
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_text_turn_end_to_end(tmp_path, provider):
    name, _provider_env, suffix = provider
    with MockLLMServer() as server:
        server.reply(text="mock reply OK")
        proc, output = run_v3(server, tmp_path, "say hi\n", provider)

        assert proc.returncode == 0, output[-2000:]
        assert "mock reply OK" in output
        assert len(server.requests) == 1
        assert server.requests[0]["path"] == suffix


@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_non_streaming_turn_end_to_end(tmp_path, provider):
    with MockLLMServer() as server:
        server.reply(text="json reply OK")
        proc, output = run_v3(
            server, tmp_path, "say hi\n", provider, {"AICODER_STREAM": "0"}
        )

        assert proc.returncode == 0, output[-2000:]
        assert "json reply OK" in output
        assert len(server.requests) == 1


@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_multiple_prompts_accumulate(tmp_path, provider):
    """Piped mode batches every stdin line into ONE turn (by design).

    The contract to protect: no line is silently dropped, and the answer comes
    back for the combined prompt.
    """
    with MockLLMServer() as server:
        server.reply(text="combined answer")
        proc, output = run_v3(server, tmp_path, "first line\nsecond line\n", provider)

        assert proc.returncode == 0, output[-2000:]
        assert "combined answer" in output
        assert len(server.requests) == 1
        body = server.requests[0]["body"]
        assert "first line" in body
        assert "second line" in body


@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_unicode_text_roundtrip(tmp_path, provider):
    text = "zażółć — ✓ 日本語"
    with MockLLMServer() as server:
        server.reply(text=text)
        proc, output = run_v3(server, tmp_path, "unicode please\n", provider)

        assert proc.returncode == 0, output[-2000:]
        assert "日本語" in output
        assert "zażółć" in output


# --------------------------------------------------------------------------- #
# Tool calls
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_tool_call_loop_end_to_end(tmp_path, provider):
    target = tmp_path / "target.txt"
    marker = "TOOL_MARKER_12345"
    target.write_text(marker + "\n", encoding="utf-8")

    with MockLLMServer() as server:
        server.queue(
            {"tool_calls": [{"name": "read_file", "arguments": {"path": str(target)}}]},
            {"text": "TOOL LOOP DONE"},
        )
        proc, output = run_v3(server, tmp_path, "read the target file\n", provider)

        assert proc.returncode == 0, output[-2000:]
        assert "read_file" in output
        assert "TOOL LOOP DONE" in output
        bodies = [request["body"] for request in server.requests]
        assert len(bodies) == 2, output[-2000:]
        # The tool result has to be fed back into the follow-up request.
        assert marker in bodies[1]


@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_parallel_tool_calls(tmp_path, provider):
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    first.write_text("MARKER_A\n", encoding="utf-8")
    second.write_text("MARKER_B\n", encoding="utf-8")

    with MockLLMServer() as server:
        server.queue(
            {
                "tool_calls": [
                    {"name": "read_file", "arguments": {"path": str(first)}},
                    {"name": "read_file", "arguments": {"path": str(second)}},
                ]
            },
            {"text": "BOTH DONE"},
        )
        proc, output = run_v3(server, tmp_path, "read both files\n", provider)

        assert proc.returncode == 0, output[-2000:]
        assert "BOTH DONE" in output
        bodies = [request["body"] for request in server.requests]
        assert len(bodies) == 2, output[-2000:]
        assert "MARKER_A" in bodies[1]
        assert "MARKER_B" in bodies[1]


# --------------------------------------------------------------------------- #
# Fault handling
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("provider", ALL_PROVIDERS, ids=PROVIDER_IDS)
def test_retry_after_429(tmp_path, provider):
    with MockLLMServer() as server:
        server.fail_next(2, 429)
        server.reply(text="recovered")
        proc, output = run_v3(
            server,
            tmp_path,
            "say hi\n",
            provider,
            {"MAX_RETRIES": "3", "MAX_BACKOFF_SECONDS": "0"},
        )

        assert proc.returncode == 0, output[-2000:]
        assert "recovered" in output
        assert len(server.requests) == 3


def test_truncated_stream_survives(tmp_path):
    with MockLLMServer() as server:
        server.reply(text="abcdefgh", chunks=2, truncate_after=2)
        proc, output = run_v3(server, tmp_path, "say hi\n")

        # A cut stream must not kill the session: partial text, clean exit.
        assert proc.returncode == 0, output[-2000:]
        assert "abcd" in output
        assert "efgh" not in output


def test_server_error_is_reported_then_recovers(tmp_path):
    """A 500 must surface as an error, and the empty-reply retry recovers."""
    with MockLLMServer() as server:
        server.fail_next(1, 500, error="mock upstream boom")
        server.reply(text="recovered after error")
        proc, output = run_v3(server, tmp_path, "say hi\n")

        assert proc.returncode == 0, output[-2000:]
        # The failure is reported, not silently swallowed.
        assert "mock upstream boom" in output
        assert "All 1 attempts failed" in output
        # The blank reply triggers one empty-retry turn that then succeeds.
        assert "recovered after error" in output
        assert len(server.requests) == 2, output[-2000:]

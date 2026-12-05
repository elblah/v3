"""End-to-end tests for ``mock_llm_server`` driven through aicoder's own clients.

These tests exercise the mock server the way production does: over a real TCP
socket, with the real ``StreamingClient`` / ``AnthropicClient`` /
``ResponsesClient`` reading ``API_ENDPOINT`` from the environment.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest

from aicoder.core.config import Config
from tests.integration.mock_llm_server import (
    FORMAT_ANTHROPIC,
    FORMAT_OPENAI,
    FORMAT_RESPONSES,
    MockLLMServer,
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

@pytest.fixture(autouse=True)
def _clean_config(monkeypatch):
    """Isolate env + runtime config overrides for every test."""
    for name in (
        "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
        "http_proxy", "https_proxy", "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AICODER_DEBUG", "0")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_MODEL", "mock-model")
    monkeypatch.setenv("AICODER_STREAM", "1")
    monkeypatch.setenv("TOTAL_TIMEOUT", "20")
    monkeypatch.delenv("AICODER_RETRY_STATUS_CODES", raising=False)
    monkeypatch.delenv("API_PROVIDER", raising=False)
    Config.set_runtime_max_retries(None)
    Config.set_runtime_max_backoff(None)
    yield
    Config.set_runtime_max_retries(None)
    Config.set_runtime_max_backoff(None)


@pytest.fixture
def mock():
    with MockLLMServer() as server:
        yield server


def point_at(monkeypatch, mock, fmt):
    monkeypatch.setenv("API_ENDPOINT", mock.endpoint(fmt))


def collect(client, **kwargs):
    """Drain a client generator into a list (clients need a consumer to run)."""
    return list(client.stream_request([{"role": "user", "content": "hello"}], **kwargs))


def joined_text(chunks):
    out = []
    for chunk in chunks:
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("content"):
                out.append(delta["content"])
    return "".join(out)


def tool_calls(chunks):
    out = []
    for chunk in chunks:
        for choice in chunk.get("choices") or []:
            for call in (choice.get("delta") or {}).get("tool_calls") or []:
                out.append(call)
    return out


def raw_post(url, payload, headers=None):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, method="POST",
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        # Error statuses are part of the contract under test.
        return exc.code, exc.headers, exc.read()


# --------------------------------------------------------------------------- #
# Lifecycle / addressing
# --------------------------------------------------------------------------- #

def test_lifecycle_and_ephemeral_port():
    server = MockLLMServer()
    server.start()
    try:
        assert server.port > 0
        assert server.base_url.startswith("http://127.0.0.1:")
        assert server.endpoint(FORMAT_OPENAI).endswith("/v1/chat/completions")
        assert server.endpoint(FORMAT_ANTHROPIC).endswith("/v1/messages")
        assert server.endpoint(FORMAT_RESPONSES).endswith("/v1/responses")
        assert server.get_url("v1/messages").startswith(server.base_url + "/v1/")
    finally:
        server.stop()


def test_head_and_get_health(mock):
    req = urllib.request.Request(mock.base_url + "/health", method="GET")
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert resp.status == 200
        payload = json.loads(resp.read().decode())
    assert payload["ok"] is True
    assert payload["service"] == "mock-llm-server"


# --------------------------------------------------------------------------- #
# OpenAI chat completions
# --------------------------------------------------------------------------- #

def test_openai_stream_text(mock, monkeypatch):
    mock.reply(text="hello world", chunks=3)
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True)
    assert joined_text(chunks) == "hello world"
    assert mock.request_count == 1
    assert mock.last_request["format"] == FORMAT_OPENAI
    assert mock.last_request["streaming"] is True


def test_openai_stream_tool_call_split_arguments(mock, monkeypatch):
    mock.reply(tool_calls=[{"name": "read_file", "arguments": {"path": "a.txt"}}], args_chunks=4)
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True)
    calls = tool_calls(chunks)
    assert calls, "expected at least one tool call chunk"
    assert calls[0]["function"]["name"] == "read_file"
    joined = "".join(c["function"].get("arguments") or "" for c in calls if "function" in c)
    assert json.loads(joined) == {"path": "a.txt"}


def test_openai_non_streaming(mock, monkeypatch):
    mock.reply(text="plain reply")
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=False)
    assert joined_text(chunks) == "plain reply"
    assert mock.last_request["streaming"] is False


def test_openai_stream_thinking_and_text(mock, monkeypatch):
    mock.reply(text="answer", reasoning="because")
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True)
    reasoning = "".join(
        (choice.get("delta") or {}).get("reasoning_content") or ""
        for chunk in chunks
        for choice in chunk.get("choices") or []
    )
    assert reasoning == "because"
    assert joined_text(chunks) == "answer"


# --------------------------------------------------------------------------- #
# Anthropic messages
# --------------------------------------------------------------------------- #

def test_anthropic_stream_text_and_thinking(mock, monkeypatch):
    mock.reply(text="anth reply", thinking="pondering")
    point_at(monkeypatch, mock, FORMAT_ANTHROPIC)

    from aicoder.core.anthropic_client import AnthropicClient

    chunks = collect(AnthropicClient(), stream=True)
    thinking = "".join(
        (choice.get("delta") or {}).get("thinking") or ""
        for chunk in chunks
        for choice in chunk.get("choices") or []
    )
    assert thinking == "pondering"
    assert joined_text(chunks) == "anth reply"


def test_anthropic_stream_tool_call(mock, monkeypatch):
    mock.reply(tool_calls=[{"name": "read_file", "arguments": {"path": "b.txt"}}])
    point_at(monkeypatch, mock, FORMAT_ANTHROPIC)

    from aicoder.core.anthropic_client import AnthropicClient

    chunks = collect(AnthropicClient(), stream=True)
    calls = tool_calls(chunks)
    assert calls, "expected anthropic tool call"
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "b.txt"}


def test_anthropic_parallel_tool_calls(mock, monkeypatch):
    """Two tool_use blocks must both survive; only the last used to be kept."""
    mock.reply(tool_calls=[
        {"name": "read_file", "arguments": {"path": "a.txt"}},
        {"name": "read_file", "arguments": {"path": "b.txt"}},
    ])
    point_at(monkeypatch, mock, FORMAT_ANTHROPIC)

    from aicoder.core.anthropic_client import AnthropicClient

    chunks = collect(AnthropicClient(), stream=True)
    calls = tool_calls(chunks)
    assert len(calls) == 2, calls
    assert [json.loads(call["function"]["arguments"])["path"] for call in calls] == [
        "a.txt",
        "b.txt",
    ]
    assert calls[0]["index"] != calls[1]["index"]
    assert calls[0]["id"] != calls[1]["id"]


def test_anthropic_non_streaming(mock, monkeypatch):
    mock.reply(text="anth plain")
    point_at(monkeypatch, mock, FORMAT_ANTHROPIC)

    from aicoder.core.anthropic_client import AnthropicClient

    chunks = collect(AnthropicClient(), stream=False)
    assert joined_text(chunks) == "anth plain"


# --------------------------------------------------------------------------- #
# Responses API
# --------------------------------------------------------------------------- #

def test_responses_stream_text(mock, monkeypatch):
    mock.reply(text="resp reply", chunks=4)
    point_at(monkeypatch, mock, FORMAT_RESPONSES)

    from aicoder.core.responses_client import ResponsesClient

    chunks = collect(ResponsesClient(), stream=True)
    assert joined_text(chunks) == "resp reply"


def test_responses_stream_tool_call(mock, monkeypatch):
    mock.reply(tool_calls=[{"name": "read_file", "arguments": {"path": "c.txt"}}])
    point_at(monkeypatch, mock, FORMAT_RESPONSES)

    from aicoder.core.responses_client import ResponsesClient

    chunks = collect(ResponsesClient(), stream=True)
    calls = tool_calls(chunks)
    assert calls, "expected responses tool call"
    assert calls[0]["function"]["name"] == "read_file"
    assert json.loads(calls[0]["function"]["arguments"]) == {"path": "c.txt"}


# --------------------------------------------------------------------------- #
# Fault injection
# --------------------------------------------------------------------------- #

def test_429_ladder_then_success(mock, monkeypatch):
    mock.fail_next(2, status=429, error="slow down")
    mock.reply(text="finally")
    point_at(monkeypatch, mock, FORMAT_OPENAI)
    Config.set_runtime_max_retries(3)
    Config.set_runtime_max_backoff(0)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True)
    assert joined_text(chunks) == "finally"
    assert mock.request_count == 3


def test_queue_is_consumed_in_order(mock, monkeypatch):
    mock.queue({"text": "one"}, {"text": "two"})
    mock.reply(text="default")
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    client = StreamingClient()
    assert joined_text(collect(client)) == "one"
    assert joined_text(collect(client)) == "two"
    assert joined_text(collect(client)) == "default"


def test_rules_match_prompt_text(mock, monkeypatch):
    mock.on("deploy", text="deploy reply")
    mock.reply(text="fallback")
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    client = StreamingClient()
    assert joined_text(collect(client)) == "fallback"
    chunks = list(client.stream_request([{"role": "user", "content": "please deploy"}]))
    assert joined_text(chunks) == "deploy reply"


def test_truncated_stream_yields_partial_text(mock, monkeypatch):
    # "abcdefgh" in two content chunks -> role, "abcd", "efgh", finish, [DONE].
    mock.reply(text="abcdefgh", chunks=2, truncate_after=2)
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True, throw_on_error=True)
    text = joined_text(chunks)
    assert text == "abcd"  # cut after the first content chunk


def test_malformed_chunk_is_tolerated(mock, monkeypatch):
    mock.reply(text="ok", malformed_after="{not json")
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True, throw_on_error=True)
    assert joined_text(chunks) == "ok"


def test_dropped_done_marker(mock, monkeypatch):
    mock.reply(text="nodone", send_done=False)
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    chunks = collect(StreamingClient(), stream=True, throw_on_error=True)
    assert joined_text(chunks) == "nodone"


def test_close_early_raises_on_throw(mock, monkeypatch):
    mock.queue({"close_early": True})
    mock.reply(text="never")
    point_at(monkeypatch, mock, FORMAT_OPENAI)
    Config.set_runtime_max_retries(1)
    Config.set_runtime_max_backoff(0)

    from aicoder.core.streaming_client import StreamingClient

    with pytest.raises(Exception):
        collect(StreamingClient(), stream=True, throw_on_error=True)


@pytest.mark.parametrize("fmt", [FORMAT_OPENAI, FORMAT_ANTHROPIC, FORMAT_RESPONSES])
def test_error_bodies_are_provider_shaped(mock, fmt):
    mock.fail_next(1, status=500, error="boom")
    status, headers, body = raw_post(mock.endpoint(fmt), {"model": "m", "stream": False})
    assert status >= 500
    payload = json.loads(body)
    assert "error" in payload


def test_http_error_raises_with_error_body(mock, monkeypatch):
    mock.fail_next(1, status=500, error="exploded")
    point_at(monkeypatch, mock, FORMAT_OPENAI)
    Config.set_runtime_max_retries(1)
    Config.set_runtime_max_backoff(0)

    from aicoder.core.streaming_client import StreamingClient

    with pytest.raises(Exception) as excinfo:
        collect(StreamingClient(), stream=True, throw_on_error=True)
    assert "500" in str(excinfo.value)


def test_delay_before_stream(mock, monkeypatch):
    import time as _time

    mock.reply(text="slow", delay_before=0.2)
    point_at(monkeypatch, mock, FORMAT_OPENAI)

    from aicoder.core.streaming_client import StreamingClient

    started = _time.time()
    chunks = collect(StreamingClient(), stream=True)
    elapsed = _time.time() - started
    assert joined_text(chunks) == "slow"
    assert elapsed >= 0.15


# --------------------------------------------------------------------------- #
# Wire-level details
# --------------------------------------------------------------------------- #

def test_raw_sse_passthrough(mock):
    raw = b"data: {\"choices\": [{\"delta\": {\"content\": \"raw\"}}]}\n\ndata: [DONE]\n\n"
    mock.reply(raw_sse=raw)
    status, headers, body = raw_post(mock.endpoint(FORMAT_OPENAI), {"stream": True})
    assert status == 200
    assert headers.get("Content-Type").startswith("text/event-stream")
    assert body == raw


def test_format_detected_from_path(mock):
    mock.reply(text="by path")
    assert mock.state.api_format is None
    raw_post(mock.get_url("/v1/messages"), {"model": "m", "stream": False,
                                            "messages": [{"role": "user", "content": "x"}]})
    assert mock.last_request["format"] == FORMAT_ANTHROPIC

    raw_post(mock.get_url("/v1/responses"), {"model": "m", "stream": False, "input": "x"})
    assert mock.last_request["format"] == FORMAT_RESPONSES

    raw_post(mock.get_url("/anything/chat/completions"), {"model": "m", "stream": False})
    assert mock.last_request["format"] == FORMAT_OPENAI


def test_custom_headers_are_sent(mock):
    mock.reply(text="h", headers={"X-Mock": "yes"})
    status, headers, body = raw_post(mock.endpoint(FORMAT_OPENAI), {"stream": False})
    assert headers.get("X-Mock") == "yes"


def test_wait_for_requests_and_reset(mock):
    mock.reply(text="w")
    raw_post(mock.endpoint(FORMAT_OPENAI), {"stream": False})
    assert mock.wait_for_requests(1, timeout=2)
    assert not mock.wait_for_requests(5, timeout=0.2)
    assert mock.request_count == 1
    mock.reset()
    assert mock.request_count == 0


def test_chunked_request_body(mock):
    """Clients may send Transfer-Encoding: chunked; the body must still parse."""
    mock.reply(text="chunked")
    payload = json.dumps({"model": "m", "stream": False}).encode()
    connection_url = mock.endpoint(FORMAT_OPENAI)
    from urllib.parse import urlsplit
    parts = urlsplit(connection_url)

    import socket

    sock = socket.create_connection((parts.hostname, parts.port), timeout=10)
    try:
        head = (
            "POST %s HTTP/1.1\r\n"
            "Host: %s:%d\r\n"
            "Content-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\n"
            "Connection: close\r\n\r\n" % (parts.path, parts.hostname, parts.port)
        )
        sock.sendall(head.encode())
        sock.sendall(b"%x\r\n" % len(payload) + payload + b"\r\n0\r\n\r\n")
        response = b""
        while True:
            data = sock.recv(65536)
            if not data:
                break
            response += data
    finally:
        sock.close()

    assert b"200" in response.split(b"\r\n", 1)[0]
    body = json.loads(response.split(b"\r\n\r\n", 1)[1])
    assert body["choices"][0]["message"]["content"] == "chunked"


def test_option_request(mock):
    req = urllib.request.Request(mock.base_url + "/v1/messages", method="OPTIONS")
    with urllib.request.urlopen(req, timeout=10) as resp:
        assert resp.status == 204


def test_requests_admin_endpoint(mock):
    mock.reply(text="admin")
    raw_post(mock.endpoint(FORMAT_OPENAI), {"stream": False})
    with urllib.request.urlopen(mock.get_url("/__admin/requests"), timeout=10) as resp:
        payload = json.loads(resp.read().decode())
    assert payload["requests"][0]["path"].endswith("/chat/completions")


def test_standalone_cli_module_importable():
    """The module must be runnable as a script (drives external clients)."""
    import importlib

    module = importlib.import_module("tests.integration.mock_llm_server")
    assert callable(module.main)
    assert module.FORMAT_OPENAI == "openai"

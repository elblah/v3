"""Chat-completions encrypted reasoning continuity.

Gateways transliterating the Responses API (e.g. Muse Ember via
opencode-go) return reasoning only as encrypted blobs in
``reasoning_details`` deltas. AICoder must capture them, store them on the
assistant message, and replay them on the next request.
"""
from unittest.mock import Mock, patch

import pytest

from aicoder.core.stream_processor import StreamProcessor
from aicoder.core.streaming_client import StreamingClient


@pytest.fixture(autouse=True)
def _config_mocks():
    with patch("aicoder.core.stream_processor.Config.get_reasoning_field", return_value=None), \
         patch("aicoder.core.stream_processor.Config.get_possible_reasoning_fields",
               return_value=["reasoning_content", "reasoning", "thinking", "reasoning_text"]):
        yield


def _processor_with_chunks(chunks):
    client = Mock()
    client.process_with_colorization.side_effect = lambda text: text
    client.stream_request.return_value = iter(chunks)
    return StreamProcessor(client), client


def _chunk(delta, usage=None):
    chunk = {"choices": [{"delta": delta, "finish_reason": None}]}
    if usage:
        chunk["usage"] = usage
    return chunk


DETAIL = {
    "format": "openai-responses-v1",
    "id": "rs_test:rs_1",
    "type": "reasoning.encrypted",
    "data": "ENCRYPTED_BLOB",
}


def test_stream_processor_captures_reasoning_details_as_items():
    chunks = [
        _chunk({"reasoning_details": [DETAIL]}),
        _chunk({"content": "5"}, usage={"prompt_tokens": 1, "completion_tokens": 2}),
    ]
    proc, _ = _processor_with_chunks(chunks)
    result = proc.process_stream(
        [{"role": "user", "content": "ball?"}], lambda: True, lambda c: None
    )
    assert result["full_response"] == "5"
    assert result["reasoning_items"] == [
        {"type": "reasoning", "encrypted_content": "ENCRYPTED_BLOB", "id": "rs_test:rs_1"}
    ]
    # Verbatim capture too — gateway rejects replay without id/format echo
    assert result["reasoning_details"] == [DETAIL]


def test_stream_processor_keeps_nonencrypted_details():
    other = {"type": "reasoning.text", "data": "plain"}
    chunks = [_chunk({"reasoning_details": [other], "content": "hi"})]
    proc, _ = _processor_with_chunks(chunks)
    result = proc.process_stream(
        [{"role": "user", "content": "x"}], lambda: True, lambda c: None
    )
    assert result["reasoning_items"] == []
    assert result["reasoning_details"] == [other]


def test_debug_reasoning_status_encrypted_not_off(capsys):
    """Debug line reports what was received: encrypted-only reasoning must
    read ON (encrypted), not the misleading OFF (effort: ...)."""
    chunks = [
        _chunk({"reasoning_details": [DETAIL]}),
        _chunk({"content": "5"}),
    ]
    proc, _ = _processor_with_chunks(chunks)
    with patch("aicoder.core.stream_processor.Config.debug", return_value=True), \
         patch("aicoder.core.stream_processor.Config.reasoning_effort", return_value="minimal"), \
         patch("aicoder.core.stream_processor.Config.show_reasoning", return_value=False):
        proc.process_stream(
            [{"role": "user", "content": "ball?"}], lambda: True, lambda c: None
        )
    out = capsys.readouterr().out
    assert "Reasoning: ON (encrypted only, no readable text) (effort: minimal)" in out


def test_debug_reasoning_status_none_received(capsys):
    chunks = [_chunk({"content": "5"})]
    proc, _ = _processor_with_chunks(chunks)
    with patch("aicoder.core.stream_processor.Config.debug", return_value=True), \
         patch("aicoder.core.stream_processor.Config.reasoning_effort", return_value="minimal"), \
         patch("aicoder.core.stream_processor.Config.show_reasoning", return_value=False):
        proc.process_stream(
            [{"role": "user", "content": "ball?"}], lambda: True, lambda c: None
        )
    out = capsys.readouterr().out
    assert "Reasoning: OFF (none received) (effort: minimal)" in out


def test_format_messages_replays_reasoning_details():
    client = StreamingClient.__new__(StreamingClient)
    msg = {
        "role": "assistant",
        "content": "5",
        "reasoning_items": [
            {"type": "reasoning", "encrypted_content": "BLOB_A", "id": "rs_1"},
            {"type": "reasoning"},  # no encrypted_content: skipped
        ],
    }
    with patch("aicoder.core.streaming_client.Config.clear_thinking", return_value=True):
        out = client._format_messages([msg])
    assert out[0]["reasoning_details"] == [
        {"type": "reasoning.encrypted", "data": "BLOB_A", "id": "rs_1",
         "format": "openai-responses-v1"}
    ]


def test_responses_include_sent_without_explicit_effort():
    """Model reasons by default; encrypted items must be requested even
    when no effort is set, or continuity is silently lost."""
    from aicoder.core.responses_client import ResponsesClient

    client = ResponsesClient.__new__(ResponsesClient)
    client.tool_manager = None
    client._plugin_system = None
    msgs = [{"role": "user", "content": "hi"}]
    with patch("aicoder.core.responses_client.Config.reasoning_effort", return_value=None), \
         patch("aicoder.core.responses_client.Config.thinking", return_value="on"), \
         patch("aicoder.core.responses_client.Config.effective_max_tokens", return_value=1000):
        data = client._prepare_request_data(msgs, send_tools=False, stream=True)
    assert data["include"] == ["reasoning.encrypted_content"]
    assert "reasoning" not in data


def test_responses_include_absent_when_thinking_off():
    from aicoder.core.responses_client import ResponsesClient

    client = ResponsesClient.__new__(ResponsesClient)
    client.tool_manager = None
    client._plugin_system = None
    msgs = [{"role": "user", "content": "hi"}]
    with patch("aicoder.core.responses_client.Config.reasoning_effort", return_value="high"), \
         patch("aicoder.core.responses_client.Config.thinking", return_value="off"), \
         patch("aicoder.core.responses_client.Config.effective_max_tokens", return_value=1000):
        data = client._prepare_request_data(msgs, send_tools=False, stream=True)
    assert "include" not in data
    assert "reasoning" not in data


def test_format_messages_replays_stored_reasoning_details():
    client = StreamingClient.__new__(StreamingClient)
    msg = {
        "role": "assistant",
        "content": "5",
        "reasoning_details": [DETAIL, {"type": "reasoning.text", "data": "plain"}],
    }
    with patch("aicoder.core.streaming_client.Config.clear_thinking", return_value=True):
        out = client._format_messages([msg])
    assert out[0]["reasoning_details"] == [DETAIL, {"type": "reasoning.text", "data": "plain"}]

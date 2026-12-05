"""Mock LLM API server - speaks every provider dialect aicoder can talk to.

One stdlib-only HTTP server that fakes:

  * OpenAI Chat Completions ....... POST .../chat/completions   (SSE + JSON)
  * Anthropic Messages ............ POST .../v1/messages         (SSE + JSON)
  * OpenAI Responses .............. POST .../v1/responses        (SSE + JSON)

It is deliberately protocol-faithful, not just "returns json": it emits the real
event sequences (``message_start``/``content_block_delta``/``message_stop`` for
Anthropic, ``response.output_text.delta``/``response.completed`` for Responses),
supports streaming and non-streaming, tool calls, thinking blocks, usage, and
per-request fault injection (429 ladders, truncated streams, dropped ``[DONE]``,
malformed chunks, delays, connection resets).

Why a standalone file instead of extending ``mock_server.py``: this server is
meant to be the shared fixture for *every* client we test against it - the
Python clients in this repo, a Lua client in another process, or curl. It must
therefore be a real socket server with no in-process coupling, and it must be
able to answer any path.

Basic use::

    from tests.integration.mock_llm_server import MockLLMServer

    with MockLLMServer(api_format="anthropic") as mock:
        mock.reply(text="hello", tool_calls=[{"name": "read_file",
                                              "arguments": {"path": "a.txt"}}])
        # point the client at mock.base_url
        # auth_clients: API_PROVIDER=anthropic API_ENDPOINT=mock.url("/v1/messages")

Wire format is chosen in this order (first hit wins):

  1. ``api_format`` passed to the constructor / ``set_format()``
  2. the request path (``/messages`` -> anthropic, ``/responses`` -> responses)
  3. the request body shape (``input`` -> responses, top-level ``system`` -> anthropic)

Streaming vs JSON is chosen from the request body's ``stream`` flag, unless
``mode`` is forced to ``"sse"`` or ``"json"``.

Standalone (e.g. to drive a Lua client)::

    python mock_llm_server.py --port 8899 --format auto
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

FORMAT_OPENAI = "openai"
FORMAT_ANTHROPIC = "anthropic"
FORMAT_RESPONSES = "responses"
ALL_FORMATS = (FORMAT_OPENAI, FORMAT_ANTHROPIC, FORMAT_RESPONSES)

MODE_AUTO = "auto"
MODE_SSE = "sse"
MODE_JSON = "json"
ALL_MODES = (MODE_AUTO, MODE_SSE, MODE_JSON)

DEFAULT_USAGE = {
    FORMAT_OPENAI: {
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "total_tokens": 30,
    },
    FORMAT_ANTHROPIC: {
        "input_tokens": 10,
        "output_tokens": 20,
    },
    FORMAT_RESPONSES: {
        "input_tokens": 10,
        "output_tokens": 20,
        "total_tokens": 30,
    },
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def sse_event(data: Any, event: Optional[str] = None) -> bytes:
    """Encode one SSE event. ``data`` may be a dict/str; str is passed through."""
    chunk = ""
    if event:
        chunk += "event: %s\n" % event
    if isinstance(data, str):
        chunk += "data: %s\n\n" % data
    else:
        chunk += "data: %s\n\n" % json.dumps(data)
    return chunk.encode("utf-8")


def split_text(text: str, parts: int) -> List[str]:
    """Split ``text`` into ``parts`` non-empty slices (best effort, order kept)."""
    if not text:
        return []
    parts = max(1, int(parts))
    if parts == 1 or len(text) <= parts:
        return [text]
    step = len(text) // parts
    out = []
    pos = 0
    for i in range(parts - 1):
        out.append(text[pos:pos + step])
        pos += step
    out.append(text[pos:])
    return [p for p in out if p]


def normalize_tool_calls(tool_calls: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Accept several convenient shapes, return [{'id','name','arguments'(str)}]."""
    out: List[Dict[str, Any]] = []
    for i, tc in enumerate(tool_calls or []):
        if not isinstance(tc, dict):
            continue
        # Accept {"name","arguments"} or {"function": {"name","arguments"}} (openai shape)
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
        name = fn.get("name") or tc.get("name") or ""
        args = fn.get("arguments", tc.get("arguments", {}))
        if isinstance(args, (dict, list)):
            args = json.dumps(args)
        elif args is None:
            args = ""
        elif not isinstance(args, str):
            args = json.dumps(args)
        out.append({
            "id": tc.get("id") or fn.get("id") or "call_%d" % i,
            "name": name,
            "arguments": args,
        })
    return out


def extract_prompt_text(body: Any) -> str:
    """Best-effort extraction of the conversation text from any request body.

    Used for pattern matching, so it covers all three dialects and tolerates
    malformed bodies (falls back to the raw string).
    """
    if isinstance(body, str):
        return body
    if not isinstance(body, dict):
        return str(body)

    pieces: List[str] = []

    system = body.get("system")
    if isinstance(system, str):
        pieces.append(system)
    elif isinstance(system, list):
        pieces.extend(_text_from_blocks(system))

    inp = body.get("input")
    if isinstance(inp, str):
        pieces.append(inp)
    elif isinstance(inp, list):
        for item in inp:
            if isinstance(item, dict):
                content = item.get("content")
                if isinstance(content, str):
                    pieces.append(content)
                else:
                    pieces.extend(_text_from_blocks(content))

    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            pieces.append(content)
        else:
            pieces.extend(_text_from_blocks(content))

    return "\n".join(p for p in pieces if p)


def _text_from_blocks(blocks: Any) -> List[str]:
    out: List[str] = []
    if not isinstance(blocks, list):
        return out
    for block in blocks:
        if isinstance(block, str):
            out.append(block)
        elif isinstance(block, dict):
            for key in ("text", "content", "thinking"):
                val = block.get(key)
                if isinstance(val, str):
                    out.append(val)
    return out


def detect_format(path: str, body: Any) -> str:
    """Infer the wire dialect from the request path, then the body shape."""
    low = (path or "").lower()
    if "/messages" in low:
        return FORMAT_ANTHROPIC
    if "/responses" in low:
        return FORMAT_RESPONSES
    if "/chat/completions" in low or "/completions" in low:
        return FORMAT_OPENAI

    if isinstance(body, dict):
        if "input" in body and "messages" not in body:
            return FORMAT_RESPONSES
        if "system" in body and "messages" in body:
            return FORMAT_ANTHROPIC
    return FORMAT_OPENAI


def error_body(fmt: str, message: str, status: int = 500, code: Optional[str] = None) -> Dict[str, Any]:
    """Provider-shaped error payload."""
    if fmt == FORMAT_ANTHROPIC:
        return {
            "type": "error",
            "error": {
                "type": code or _anthropic_error_type(status),
                "message": message,
            },
        }
    if fmt == FORMAT_RESPONSES:
        return {"error": {"code": code or str(status), "message": message}}
    return {
        "error": {
            "message": message,
            "type": code or ("rate_limit_error" if status == 429 else "api_error"),
            "code": status,
        }
    }


def _anthropic_error_type(status: int) -> str:
    return {
        400: "invalid_request_error",
        401: "authentication_error",
        403: "permission_error",
        404: "not_found_error",
        413: "request_too_large",
        429: "rate_limit_error",
        500: "api_error",
        529: "overloaded_error",
    }.get(status, "api_error")


# --------------------------------------------------------------------------- #
# Reply normalization
# --------------------------------------------------------------------------- #

def normalize_reply(spec: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Fill defaults in a reply spec so the builders can rely on the keys."""
    spec = dict(spec or {})
    reply: Dict[str, Any] = {
        "id": spec.get("id"),
        "model": spec.get("model", "mock-model"),
        "text": spec.get("text", ""),
        "thinking": spec.get("thinking", ""),
        "tool_calls": normalize_tool_calls(spec.get("tool_calls")),
        "usage": spec.get("usage"),
        "stop_reason": spec.get("stop_reason"),
        "chunks": max(1, int(spec.get("chunks", 1) or 1)),
        "args_chunks": max(1, int(spec.get("args_chunks", 1) or 1)),
        "delay_before": float(spec.get("delay_before", 0.0) or 0.0),
        "delay_between": float(spec.get("delay_between", 0.0) or 0.0),
        "raw_sse": spec.get("raw_sse"),
        "status": int(spec.get("status", 200) or 200),
        "error": spec.get("error"),
        "headers": spec.get("headers") or {},
        "send_done": spec.get("send_done", True),
        "truncate_after": spec.get("truncate_after"),
        "close_early": bool(spec.get("close_early", False)),
        "malformed_after": spec.get("malformed_after"),
        "content_type": spec.get("content_type"),
        "reasoning": spec.get("reasoning", ""),
    }
    if reply["text"] is None:
        reply["text"] = ""
    return reply


def _usage_for(reply: Dict[str, Any], fmt: str) -> Dict[str, Any]:
    usage = reply.get("usage")
    if isinstance(usage, dict) and usage:
        merged = dict(DEFAULT_USAGE[fmt])
        merged.update(usage)
        return merged
    return dict(DEFAULT_USAGE[fmt])


def _stop_reason(reply: Dict[str, Any], fmt: str) -> str:
    explicit = reply.get("stop_reason")
    if explicit:
        return explicit
    if fmt == FORMAT_ANTHROPIC:
        return "tool_use" if reply["tool_calls"] else "end_turn"
    if fmt == FORMAT_RESPONSES:
        return "tool_calls" if reply["tool_calls"] else "stop"
    return "tool_calls" if reply["tool_calls"] else "stop"


# --------------------------------------------------------------------------- #
# OpenAI Chat Completions
# --------------------------------------------------------------------------- #

def openai_json_body(reply: Dict[str, Any]) -> Dict[str, Any]:
    message: Dict[str, Any] = {"role": "assistant", "content": reply["text"]}
    if reply["reasoning"]:
        message["reasoning_content"] = reply["reasoning"]
    if reply["tool_calls"]:
        message["tool_calls"] = [
            {
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": tc["arguments"]},
            }
            for tc in reply["tool_calls"]
        ]
    return {
        "id": reply["id"] or "chatcmpl-mock",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": reply["model"],
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": _stop_reason(reply, FORMAT_OPENAI),
        }],
        "usage": _usage_for(reply, FORMAT_OPENAI),
    }


def openai_stream_events(reply: Dict[str, Any]) -> List[bytes]:
    base = {
        "id": reply["id"] or "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": reply["model"],
    }

    def chunk(delta: Dict[str, Any], finish: Optional[str] = None, extra: Optional[Dict[str, Any]] = None) -> bytes:
        payload = dict(base)
        payload["choices"] = [{"index": 0, "delta": delta, "finish_reason": finish}]
        if extra:
            payload.update(extra)
        return sse_event(payload)

    events: List[bytes] = [chunk({"role": "assistant"})]

    if reply["reasoning"]:
        for piece in split_text(reply["reasoning"], reply["chunks"]):
            events.append(chunk({"reasoning_content": piece}))

    for piece in split_text(reply["text"], reply["chunks"]):
        events.append(chunk({"content": piece}))

    for idx, tc in enumerate(reply["tool_calls"]):
        events.append(chunk({
            "tool_calls": [{
                "index": idx,
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": ""},
            }]
        }))
        for piece in split_text(tc["arguments"], reply["args_chunks"]):
            events.append(chunk({
                "tool_calls": [{
                    "index": idx,
                    "function": {"arguments": piece},
                }]
            }))

    events.append(chunk({}, _stop_reason(reply, FORMAT_OPENAI), {"usage": _usage_for(reply, FORMAT_OPENAI)}))
    if reply["send_done"]:
        events.append(sse_event("[DONE]"))
    return events


# --------------------------------------------------------------------------- #
# Anthropic Messages
# --------------------------------------------------------------------------- #

def anthropic_json_body(reply: Dict[str, Any]) -> Dict[str, Any]:
    content: List[Dict[str, Any]] = []
    if reply["thinking"]:
        content.append({"type": "thinking", "thinking": reply["thinking"], "signature": "sig-mock"})
    if reply["text"]:
        content.append({"type": "text", "text": reply["text"]})
    for tc in reply["tool_calls"]:
        try:
            parsed = json.loads(tc["arguments"]) if tc["arguments"] else {}
        except (json.JSONDecodeError, TypeError):
            parsed = {}
        content.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": parsed})
    if not content:
        content.append({"type": "text", "text": ""})

    usage = _usage_for(reply, FORMAT_ANTHROPIC)
    return {
        "id": reply["id"] or "msg_mock",
        "type": "message",
        "role": "assistant",
        "model": reply["model"],
        "content": content,
        "stop_reason": _stop_reason(reply, FORMAT_ANTHROPIC),
        "stop_sequence": None,
        "usage": usage,
    }


def anthropic_stream_events(reply: Dict[str, Any]) -> List[bytes]:
    msg_id = reply["id"] or "msg_mock"
    usage = _usage_for(reply, FORMAT_ANTHROPIC)
    events: List[bytes] = [
        sse_event({
            "type": "message_start",
            "message": {
                "id": msg_id,
                "type": "message",
                "role": "assistant",
                "model": reply["model"],
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": usage.get("input_tokens", 10), "output_tokens": 1},
            },
        }, "message_start"),
        sse_event({"type": "ping"}, "ping"),
    ]

    index = 0
    if reply["thinking"]:
        events.append(sse_event({
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "thinking", "thinking": ""},
        }, "content_block_start"))
        for piece in split_text(reply["thinking"], reply["chunks"]):
            events.append(sse_event({
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "thinking_delta", "thinking": piece},
            }, "content_block_delta"))
        events.append(sse_event({
            "type": "content_block_delta",
            "index": index,
            "delta": {"type": "signature_delta", "signature": "sig-mock"},
        }, "content_block_delta"))
        events.append(sse_event({"type": "content_block_stop", "index": index}, "content_block_stop"))
        index += 1

    if reply["text"] or not reply["tool_calls"]:
        events.append(sse_event({
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "text", "text": ""},
        }, "content_block_start"))
        for piece in split_text(reply["text"], reply["chunks"]):
            events.append(sse_event({
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "text_delta", "text": piece},
            }, "content_block_delta"))
        events.append(sse_event({"type": "content_block_stop", "index": index}, "content_block_stop"))
        index += 1

    for tc in reply["tool_calls"]:
        events.append(sse_event({
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": {}},
        }, "content_block_start"))
        for piece in split_text(tc["arguments"], reply["args_chunks"]):
            events.append(sse_event({
                "type": "content_block_delta",
                "index": index,
                "delta": {"type": "input_json_delta", "partial_json": piece},
            }, "content_block_delta"))
        events.append(sse_event({"type": "content_block_stop", "index": index}, "content_block_stop"))
        index += 1

    events.append(sse_event({
        "type": "message_delta",
        "delta": {"stop_reason": _stop_reason(reply, FORMAT_ANTHROPIC), "stop_sequence": None},
        "usage": {"output_tokens": usage.get("output_tokens", 20)},
    }, "message_delta"))
    events.append(sse_event({"type": "message_stop"}, "message_stop"))
    return events


# --------------------------------------------------------------------------- #
# OpenAI Responses
# --------------------------------------------------------------------------- #

def responses_json_body(reply: Dict[str, Any]) -> Dict[str, Any]:
    output: List[Dict[str, Any]] = []
    if reply["text"]:
        output.append({
            "id": "msg_mock",
            "type": "message",
            "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": reply["text"], "annotations": []}],
        })
    for tc in reply["tool_calls"]:
        output.append({
            "id": "fc_" + tc["id"],
            "type": "function_call",
            "call_id": tc["id"],
            "name": tc["name"],
            "arguments": tc["arguments"],
            "status": "completed",
        })
    usage = _usage_for(reply, FORMAT_RESPONSES)
    return {
        "id": reply["id"] or "resp_mock",
        "object": "response",
        "created_at": int(time.time()),
        "status": "completed",
        "model": reply["model"],
        "output": output,
        "usage": usage,
    }


def responses_stream_events(reply: Dict[str, Any]) -> List[bytes]:
    resp_id = reply["id"] or "resp_mock"
    events: List[bytes] = [
        sse_event({
            "type": "response.created",
            "response": {
                "id": resp_id,
                "object": "response",
                "status": "in_progress",
                "model": reply["model"],
                "output": [],
            },
        }, "response.created"),
    ]

    output_index = 0
    if reply["text"] or not reply["tool_calls"]:
        item_id = "msg_mock"
        events.append(sse_event({
            "type": "response.output_item.added",
            "output_index": output_index,
            "item": {
                "id": item_id,
                "type": "message",
                "role": "assistant",
                "status": "in_progress",
                "content": [],
            },
        }, "response.output_item.added"))
        events.append(sse_event({
            "type": "response.content_part.added",
            "item_id": item_id,
            "output_index": output_index,
            "content_index": 0,
            "part": {"type": "output_text", "text": "", "annotations": []},
        }, "response.content_part.added"))
        for piece in split_text(reply["text"], reply["chunks"]):
            events.append(sse_event({
                "type": "response.output_text.delta",
                "item_id": item_id,
                "output_index": output_index,
                "content_index": 0,
                "delta": piece,
            }, "response.output_text.delta"))
        events.append(sse_event({
            "type": "response.output_text.done",
            "item_id": item_id,
            "output_index": output_index,
            "content_index": 0,
            "text": reply["text"],
        }, "response.output_text.done"))
        events.append(sse_event({
            "type": "response.content_part.done",
            "item_id": item_id,
            "output_index": output_index,
            "content_index": 0,
            "part": {"type": "output_text", "text": reply["text"], "annotations": []},
        }, "response.content_part.done"))
        events.append(sse_event({
            "type": "response.output_item.done",
            "output_index": output_index,
            "item": {
                "id": item_id,
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": reply["text"], "annotations": []}],
            },
        }, "response.output_item.done"))
        output_index += 1

    for tc in reply["tool_calls"]:
        item_id = "fc_" + tc["id"]
        events.append(sse_event({
            "type": "response.output_item.added",
            "output_index": output_index,
            "item": {
                "id": item_id,
                "type": "function_call",
                "call_id": tc["id"],
                "name": tc["name"],
                "arguments": "",
                "status": "in_progress",
            },
        }, "response.output_item.added"))
        for piece in split_text(tc["arguments"], reply["args_chunks"]):
            events.append(sse_event({
                "type": "response.function_call_arguments.delta",
                "item_id": item_id,
                "output_index": output_index,
                "delta": piece,
            }, "response.function_call_arguments.delta"))
        events.append(sse_event({
            "type": "response.function_call_arguments.done",
            "item_id": item_id,
            "output_index": output_index,
            "arguments": tc["arguments"],
        }, "response.function_call_arguments.done"))
        events.append(sse_event({
            "type": "response.output_item.done",
            "output_index": output_index,
            "item": {
                "id": item_id,
                "type": "function_call",
                "call_id": tc["id"],
                "name": tc["name"],
                "arguments": tc["arguments"],
                "status": "completed",
            },
        }, "response.output_item.done"))
        output_index += 1

    events.append(sse_event({
        "type": "response.completed",
        "response": {
            "id": resp_id,
            "object": "response",
            "status": "completed",
            "model": reply["model"],
            "output": responses_json_body(reply)["output"],
            "usage": _usage_for(reply, FORMAT_RESPONSES),
        },
    }, "response.completed"))
    return events


# --------------------------------------------------------------------------- #
# Builder dispatch
# --------------------------------------------------------------------------- #

def build_json_body(reply: Dict[str, Any], fmt: str) -> Dict[str, Any]:
    if reply.get("error"):
        return error_body(fmt, str(reply["error"]), reply["status"])
    if fmt == FORMAT_ANTHROPIC:
        return anthropic_json_body(reply)
    if fmt == FORMAT_RESPONSES:
        return responses_json_body(reply)
    return openai_json_body(reply)


def build_stream_events(reply: Dict[str, Any], fmt: str) -> List[bytes]:
    if reply.get("error"):
        return [sse_event(error_body(fmt, str(reply["error"]), reply["status"]))]
    if reply.get("raw_sse") is not None:
        raw = reply["raw_sse"]
        return [raw if isinstance(raw, bytes) else str(raw).encode("utf-8")]
    if fmt == FORMAT_ANTHROPIC:
        return anthropic_stream_events(reply)
    if fmt == FORMAT_RESPONSES:
        return responses_stream_events(reply)
    return openai_stream_events(reply)



# --------------------------------------------------------------------------- #
# Shared server state
# --------------------------------------------------------------------------- #

class MockState:
    """Mutable state shared between the test thread and the HTTP handler."""

    def __init__(self, api_format: Optional[str] = None, mode: str = MODE_AUTO):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.api_format: Optional[str] = api_format
        self.mode: str = mode
        self.default_reply: Dict[str, Any] = {}
        self.rules: List[Tuple[Any, Dict[str, Any]]] = []
        self.queue: List[Dict[str, Any]] = []
        self.faults: List[Dict[str, Any]] = []
        self.requests: List[Dict[str, Any]] = []
        self.request_count = 0

    # -- recording ---------------------------------------------------------- #

    def record(self, entry: Dict[str, Any]) -> None:
        with self.cond:
            self.requests.append(entry)
            self.request_count += 1
            self.cond.notify_all()

    # -- resolution --------------------------------------------------------- #

    def resolve(self, body: Any) -> Dict[str, Any]:
        """Pop the next reply spec: faults, then queue, then rules, then default."""
        text = extract_prompt_text(body)
        with self.lock:
            if self.faults:
                return dict(self.faults.pop(0))
            if self.queue:
                return dict(self.queue.pop(0))
            for matcher, spec in self.rules:
                if _rule_matches(matcher, text, body):
                    return dict(spec)
            return dict(self.default_reply)


def _rule_matches(matcher: Any, text: str, body: Any) -> bool:
    if callable(matcher) and not hasattr(matcher, "search"):
        try:
            return bool(matcher(text, body))
        except TypeError:
            return bool(matcher(text))
    pattern = getattr(matcher, "pattern", matcher)
    if pattern is None:
        return False
    if hasattr(matcher, "search"):
        return matcher.search(text) is not None
    return str(pattern) in text


def _wants_stream(spec: Dict[str, Any], body: Any, mode: str) -> bool:
    if mode == MODE_SSE:
        return True
    if mode == MODE_JSON:
        return False
    if spec.get("raw_sse") is not None:
        return True
    if spec.get("stream") is not None:
        return bool(spec["stream"])
    if isinstance(body, dict):
        return bool(body.get("stream"))
    return False


def _resolve_format(state: MockState, path: str, body: Any) -> str:
    if state.api_format in ALL_FORMATS:
        return state.api_format
    return detect_format(path, body)


# --------------------------------------------------------------------------- #
# HTTP server
# --------------------------------------------------------------------------- #

class _MockServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: Tuple[str, int], state: MockState):
        self.state = state
        super().__init__(addr, _Handler)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "MockLLMServer/1.0"
    sys_version = ""

    # -- plumbing ----------------------------------------------------------- #

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401 - silence
        pass

    @property
    def state(self) -> MockState:
        return self.server.state  # type: ignore[attr-defined]

    def _read_body(self) -> bytes:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            return self._read_chunked()
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        try:
            return self.rfile.read(int(length))
        except (ValueError, OSError):
            return b""

    def _read_chunked(self) -> bytes:
        out = bytearray()
        while True:
            line = self.rfile.readline(65536)
            if not line:
                break
            size_str = line.split(b";")[0].strip()
            try:
                size = int(size_str, 16)
            except ValueError:
                break
            if size == 0:
                # Consume trailers.
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            out += self.rfile.read(size)
            self.rfile.read(2)  # trailing CRLF
        return bytes(out)

    # -- verbs -------------------------------------------------------------- #

    def do_GET(self) -> None:
        self._handle_meta()

    def do_HEAD(self) -> None:
        self._handle_meta(head=True)

    def do_POST(self) -> None:
        self._handle_completion()

    def do_PUT(self) -> None:
        self._handle_completion()

    def do_PATCH(self) -> None:
        self._handle_completion()

    def do_DELETE(self) -> None:
        self._handle_completion()

    def do_OPTIONS(self) -> None:
        self.close_connection = True
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    # -- meta --------------------------------------------------------------- #

    def _handle_meta(self, head: bool = False) -> None:
        self.close_connection = True
        path = self.path.split("?")[0]
        with self.state.lock:
            payload = {
                "ok": True,
                "service": "mock-llm-server",
                "format": self.state.api_format or "auto",
                "mode": self.state.mode,
                "requests": [r["path"] for r in self.state.requests],
                "request_count": self.state.request_count,
                "pending_faults": len(self.state.faults),
                "pending_queue": len(self.state.queue),
                "rules": len(self.state.rules),
            }
        if path.endswith("/requests"):
            with self.state.lock:
                payload = {
                    "ok": True,
                    "requests": _serializable(self.state.requests),
                    "request_count": len(self.state.requests),
                }
        elif path.endswith("/reset"):
            self.reset()
            payload = {"ok": True, "reset": True}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if not head:
            self._safe_write(body)

    def reset(self) -> None:
        with self.state.cond:
            self.state.faults.clear()
            self.state.queue.clear()
            self.state.rules.clear()
            self.state.requests.clear()
            self.state.request_count = 0

    # -- completions -------------------------------------------------------- #

    def _handle_completion(self) -> None:
        self.close_connection = True
        raw = self._read_body()
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            body = raw.decode("utf-8", "replace")

        fmt = _resolve_format(self.state, self.path, body)
        raw_spec = self.state.resolve(body)
        streaming = _wants_stream(raw_spec, body, self.state.mode)
        reply = normalize_reply(raw_spec)

        self.state.record({
            "method": self.command,
            "path": self.path,
            "body": raw.decode("utf-8", "replace"),
            "json": body if isinstance(body, dict) else None,
            "headers": dict(self.headers.items()),
            "time": time.time(),
            "format": fmt,
            "streaming": streaming,
        })

        if reply["close_early"]:
            self._hard_close()
            return

        if reply["error"] or reply["status"] >= 400:
            self._send_error(reply, fmt)
            return

        if streaming:
            self._send_stream(reply, fmt)
        else:
            self._send_json(reply, fmt)

    # -- responses ---------------------------------------------------------- #

    def _send_error(self, reply: Dict[str, Any], fmt: str) -> None:
        payload = error_body(
            fmt,
            str(reply["error"] or "mock error"),
            reply["status"] if reply["status"] >= 400 else 500,
        )
        self._send_json_bytes(
            payload,
            status=reply["status"] if reply["status"] >= 400 else 500,
            content_type=reply["content_type"] or "application/json",
            headers=reply["headers"],
        )

    def _send_json(self, reply: Dict[str, Any], fmt: str) -> None:
        self._send_json_bytes(
            build_json_body(reply, fmt),
            status=reply["status"],
            content_type=reply["content_type"] or "application/json",
            headers=reply["headers"],
        )

    def _send_json_bytes(self, payload: Any, status: int = 200,
                         content_type: str = "application/json",
                         headers: Optional[Dict[str, Any]] = None) -> None:
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        for key, value in (headers or {}).items():
            self.send_header(str(key), str(value))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self._safe_write(data)

    def _send_stream(self, reply: Dict[str, Any], fmt: str) -> None:
        events = build_stream_events(reply, fmt)
        truncate_after = reply["truncate_after"]
        if isinstance(truncate_after, int) and truncate_after >= 0:
            events = events[:truncate_after]

        if reply["delay_before"] > 0:
            time.sleep(reply["delay_before"])

        self.send_response(200)
        self.send_header("Content-Type", reply["content_type"] or "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")
        for key, value in reply["headers"].items():
            self.send_header(str(key), str(value))
        self.send_header("Connection", "close")
        self.end_headers()

        for index, event in enumerate(events):
            if index and reply["delay_between"] > 0:
                time.sleep(reply["delay_between"])
            if not self._safe_write(event):
                return
            self._flush()

        if reply["malformed_after"] is not None:
            junk = reply["malformed_after"]
            if isinstance(junk, (dict, list)):
                junk = json.dumps(junk)
            if not isinstance(junk, bytes):
                junk = str(junk).encode("utf-8")
            self._safe_write(junk if junk.endswith(b"\n\n") else junk + b"\n\n")
            self._flush()

        self._hard_close(graceful=True)

    # -- low level ---------------------------------------------------------- #

    def _safe_write(self, data: bytes) -> bool:
        try:
            self.wfile.write(data)
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def _flush(self) -> None:
        try:
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _hard_close(self, graceful: bool = False) -> None:
        """Simulate an abruptly cut connection (truncated stream)."""
        self._flush()
        if not graceful:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.close_connection = True
        try:
            self.connection.close()
        except OSError:
            pass


def _serializable(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for item in items:
        entry = dict(item)
        entry.pop("headers", None)
        out.append(entry)
    return out


# --------------------------------------------------------------------------- #
# Public facade
# --------------------------------------------------------------------------- #

class MockLLMServer:
    """A controllable fake LLM API.

    Example::

        with MockLLMServer(api_format="anthropic") as mock:
            mock.reply(text="hi", thinking="pondering")
            client = AnthropicClient(base_url=mock.base_url)
    """

    def __init__(self, api_format: Optional[str] = None, mode: str = MODE_AUTO,
                 port: Optional[int] = None, host: str = "127.0.0.1"):
        if api_format not in (None,) + ALL_FORMATS:
            raise ValueError("api_format must be one of %r or None" % (ALL_FORMATS,))
        if mode not in ALL_MODES:
            raise ValueError("mode must be one of %r" % (ALL_MODES,))
        self.state = MockState(api_format=api_format, mode=mode)
        self.host = host
        self._requested_port = port
        self._httpd: Optional[_MockServer] = None
        self._thread: Optional[threading.Thread] = None

    # -- lifecycle ---------------------------------------------------------- #

    def start(self, port: Optional[int] = None) -> "MockLLMServer":
        if self._httpd is not None:
            return self
        chosen = port if port is not None else self._requested_port
        self._httpd = _MockServer((self.host, chosen or 0), self.state)
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.05},
            name="mock-llm-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        httpd = self._httpd
        if httpd is None:
            return
        self._httpd = None
        httpd.shutdown()
        httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def __enter__(self) -> "MockLLMServer":
        return self.start()

    def __exit__(self, *exc_info: Any) -> None:
        self.stop()

    # -- addressing --------------------------------------------------------- #

    @property
    def port(self) -> int:
        if self._httpd is None:
            raise RuntimeError("server not started")
        return self._httpd.server_address[1]

    def get_port(self) -> int:
        return self.port

    @property
    def base_url(self) -> str:
        return "http://%s:%d" % (self.host, self.port)

    def get_url(self, path: str = "/") -> str:
        if not path.startswith("/"):
            path = "/" + path
        return self.base_url + path

    url = get_url

    def get_api_base(self, path: str = "/v1") -> str:
        return self.get_url(path)

    def endpoint(self, fmt: Optional[str] = None) -> str:
        """Full endpoint URL for a dialect."""
        fmt = fmt or (self.state.api_format or FORMAT_OPENAI)
        path = {
            FORMAT_OPENAI: "/v1/chat/completions",
            FORMAT_ANTHROPIC: "/v1/messages",
            FORMAT_RESPONSES: "/v1/responses",
        }[fmt]
        return self.get_url(path)

    # -- configuration ------------------------------------------------------ #

    def reply(self, **spec: Any) -> "MockLLMServer":
        """Set the default reply used when no fault/queue/rule matches."""
        with self.state.lock:
            self.state.default_reply = dict(spec)
        return self

    def on(self, pattern: Any, **spec: Any) -> "MockLLMServer":
        """Register a rule: substring, compiled regex, or callable(text, body)."""
        with self.state.lock:
            self.state.rules.append((pattern, dict(spec)))
        return self

    def queue(self, *replies: Dict[str, Any]) -> "MockLLMServer":
        """Queue replies returned in order (one per request) before falling back."""
        with self.state.lock:
            for item in replies:
                self.state.queue.append(dict(item))
        return self

    def fail_next(self, n: int = 1, status: int = 429,
                  error: Optional[str] = None, code: Optional[str] = None) -> "MockLLMServer":
        """Push ``n`` error responses in front of everything else."""
        message = error or ("rate limited" if status == 429 else "mock error")
        faults = []
        for _ in range(max(1, int(n))):
            spec: Dict[str, Any] = {"status": status, "error": message}
            if code:
                spec["code"] = code
            faults.append(spec)
        return self.push_faults(faults)

    def push_faults(self, faults: List[Dict[str, Any]]) -> "MockLLMServer":
        with self.state.lock:
            for item in faults:
                self.state.faults.append(dict(item))
        return self

    def clear(self) -> "MockLLMServer":
        with self.state.lock:
            self.state.faults.clear()
            self.state.queue.clear()
            self.state.rules.clear()
            self.state.default_reply = {}
        return self

    def clear_requests(self) -> "MockLLMServer":
        with self.state.cond:
            self.state.requests.clear()
            self.state.request_count = 0
        return self

    def reset(self) -> "MockLLMServer":
        self.clear()
        self.clear_requests()
        return self

    def set_format(self, fmt: Optional[str]) -> "MockLLMServer":
        if fmt not in (None,) + ALL_FORMATS:
            raise ValueError("unknown format %r" % (fmt,))
        self.state.api_format = fmt
        return self

    def set_mode(self, mode: str) -> "MockLLMServer":
        if mode not in ALL_MODES:
            raise ValueError("unknown mode %r" % (mode,))
        self.state.mode = mode
        return self

    # -- introspection ------------------------------------------------------ #

    @property
    def requests(self) -> List[Dict[str, Any]]:
        with self.state.lock:
            return list(self.state.requests)

    def get_requests(self) -> List[Dict[str, Any]]:
        return self.requests

    @property
    def last_request(self) -> Optional[Dict[str, Any]]:
        with self.state.lock:
            return self.state.requests[-1] if self.state.requests else None

    @property
    def request_count(self) -> int:
        return self.state.request_count

    def wait_for_requests(self, count: int = 1, timeout: float = 5.0) -> bool:
        deadline = time.time() + timeout
        with self.state.cond:
            while self.state.request_count < count:
                remaining = deadline - time.time()
                if remaining <= 0:
                    return False
                self.state.cond.wait(remaining)
            return True


# --------------------------------------------------------------------------- #
# Standalone entry point
# --------------------------------------------------------------------------- #

def main(argv: Optional[List[str]] = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Mock LLM API server.")
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--format", default="auto", choices=["auto"] + list(ALL_FORMATS))
    parser.add_argument("--mode", default=MODE_AUTO, choices=list(ALL_MODES))
    parser.add_argument("--text", default="mock reply")
    args = parser.parse_args(argv)

    mock = MockLLMServer(
        api_format=None if args.format == "auto" else args.format,
        mode=args.mode,
        port=args.port,
        host=args.host,
    )
    mock.reply(text=args.text).start()
    print("mock LLM server listening on %s" % mock.base_url)
    print("  openai    : %s" % mock.get_url("/v1/chat/completions"))
    print("  anthropic : %s" % mock.get_url("/v1/messages"))
    print("  responses : %s" % mock.get_url("/v1/responses"))
    sys.stdout.flush()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        mock.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

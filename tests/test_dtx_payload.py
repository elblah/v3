"""Tests for the dtx plugin @payload framing (optional payload param)."""

import subprocess

import pytest

from aicoder.plugins import dtx


class FakeResult:
    def __init__(self, returncode=0, stdout=b"", stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def fake_nc(monkeypatch):
    """Replace subprocess.run; records (args, kwargs) of the last call."""
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if kwargs.get("text"):
            return FakeResult(0, stdout="ok\n", stderr="")
        return FakeResult(0, stdout=b"ok\n", stderr=b"")

    monkeypatch.setattr(dtx.subprocess, "run", fake_run)
    return calls


def test_payload_framing(fake_nc):
    out = dtx._request("archive add notes X --file", payload="# hi\n")
    assert out == "ok"
    args, kwargs = fake_nc[-1]
    assert kwargs["input"] == b"archive add notes X --file @payload 5\n# hi\n"
    assert not kwargs.get("text")


def test_no_payload_unchanged(fake_nc):
    out = dtx._request("help")
    assert out == "ok"
    args, kwargs = fake_nc[-1]
    assert kwargs["input"] == "help\n"
    assert kwargs.get("text") is True


def test_payload_too_large(fake_nc, monkeypatch):
    monkeypatch.setattr(dtx, "MAX_PAYLOAD_BYTES", 2)
    with pytest.raises(ValueError):
        dtx._request("cmd", payload="abc")
    assert fake_nc == []


class FakeCtx:
    def __init__(self):
        self.tool = None
        self.schema = None
        self.description = None

    def register_tool(self, name, fn, description, schema, **kw):
        self.tool = fn
        self.schema = schema
        self.description = description

    def register_command(self, name, fn, description):
        pass


@pytest.fixture
def make_tool(fake_nc, monkeypatch):
    monkeypatch.setattr(dtx, "_socket_alive", lambda *a, **k: True)
    ctx = FakeCtx()
    dtx.create_plugin(ctx)
    return ctx, fake_nc


def test_tool_payload_passthrough(make_tool):
    ctx, calls = make_tool
    res = ctx.tool({"command": "archive add notes X --file", "payload": "body"})
    assert res["friendly"] == "ok"
    assert calls[-1][1]["input"] == b"archive add notes X --file @payload 4\nbody"


def test_tool_without_payload(make_tool):
    ctx, calls = make_tool
    res = ctx.tool({"command": "help"})
    assert res["friendly"] == "ok"
    assert calls[-1][1]["input"] == "help\n"


def test_tool_schema_has_payload(make_tool):
    ctx, _ = make_tool
    assert "payload" in ctx.schema["properties"]
    assert ctx.schema["required"] == ["command"]
    assert "payload" in ctx.description


def test_tool_bad_payload_type(make_tool):
    ctx, _ = make_tool
    with pytest.raises(TypeError):
        ctx.tool({"command": "help", "payload": 123})


def test_plugin_load_does_not_query_the_socket(monkeypatch):
    """Loading the plugin must not talk to dtx: a 'list' round trip costs up
    to half a second of startup on a slow box."""
    monkeypatch.setattr(dtx, "_socket_alive", lambda *a, **k: True)

    def boom(*a, **k):
        raise AssertionError("plugin load must not call dtx")

    monkeypatch.setattr(dtx.subprocess, "run", boom)
    ctx = FakeCtx()
    dtx.create_plugin(ctx)
    assert ctx.tool is not None
    assert "snapshot" not in ctx.description
    assert "help" in ctx.description

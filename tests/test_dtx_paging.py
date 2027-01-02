"""Tests for dtx paging: oversized results are cached and served page by page.

The full output of a long dtx command stays in the plugin cache; a later
`page` call reads from there and NEVER re-runs the command (dtx commands can
take minutes). Page size follows the live tool-result cap.
"""

import pytest

from aicoder.plugins import dtx


class FakeResult:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


@pytest.fixture
def fake_nc(monkeypatch):
    """subprocess.run stand-in returning a controllable body; counts calls."""
    state = {"body": "small", "calls": 0}

    def fake_run(args, **kwargs):
        state["calls"] += 1
        if kwargs.get("text"):
            return FakeResult(0, stdout=state["body"], stderr="")
        return FakeResult(0, stdout=state["body"].encode(), stderr=b"")

    monkeypatch.setattr(dtx.subprocess, "run", fake_run)
    return state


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


@pytest.fixture
def capped(monkeypatch):
    """Set the tool-result cap (what /tools cap writes to the environment)."""
    monkeypatch.setenv("MAX_TOOL_RESULT_SIZE", "1000")


def _body(lines=200):
    return "\n".join(f"line {i:04d} padding" for i in range(lines))


def test_small_output_unchanged_no_cache(make_tool):
    ctx, state = make_tool
    state["body"] = "ok"
    res = ctx.tool({"command": "help"})
    assert res["detailed"] == "ok"
    assert res["friendly"] == "ok"
    assert "page" not in res["detailed"]


def test_oversized_output_gets_ordered_pages(make_tool, capped):
    ctx, state = make_tool
    state["body"] = _body()
    res = ctx.tool({"command": "youtube abc --subtitles"})
    detailed = res["detailed"]
    assert "[dtx page 1/" in detailed
    assert "page=2" in detailed
    # page 1 stays under the cap, so ToolManager._check_size never fires
    assert len(detailed) <= 1000 - (1000 // 100)
    # friendly keeps the complete output for the terminal
    assert res["friendly"] == state["body"]

    # reading the rest must NOT re-run the command
    calls_after_first = state["calls"]
    page2 = ctx.tool({"command": "youtube abc --subtitles", "page": 2})
    assert state["calls"] == calls_after_first
    assert "[dtx page 2/" in page2["detailed"]
    assert "line 0000" not in page2["detailed"]


def test_pages_cover_the_whole_output_without_gaps(make_tool, capped):
    ctx, state = make_tool
    state["body"] = _body(120)
    res = ctx.tool({"command": "dump"})
    collected = []
    page_no = 1
    while True:
        text = res["detailed"]
        body, footer = text.rsplit("\n", 1)
        collected.append(body)
        assert f"page {page_no}/" in footer
        if "last page]" in footer:
            break
        page_no += 1
        res = ctx.tool({"command": "dump", "page": page_no})
    assert "".join(collected) == state["body"]


def test_slices_cut_at_newlines(make_tool, capped):
    ctx, state = make_tool
    state["body"] = _body()
    res = ctx.tool({"command": "dump"})
    body, footer = res["detailed"].rsplit("\n", 1)
    assert body.endswith("\n")  # cut at a newline, never mid-line
    assert body.split("\n")[-2].startswith("line ")
    assert body.split("\n")[-2].endswith("padding")
    # contiguity: every page starts on a fresh line
    page2 = ctx.tool({"command": "dump", "page": 2})["detailed"]
    assert page2.split("\n")[0].startswith("line ")


def test_page_beyond_range_reports_and_does_not_run(make_tool, capped):
    ctx, state = make_tool
    state["body"] = _body()
    ctx.tool({"command": "dump"})
    calls = state["calls"]
    res = ctx.tool({"command": "dump", "page": 999})
    assert state["calls"] == calls
    assert "out of range" in res["detailed"]


def test_cache_miss_tells_model_to_rerun_without_page(make_tool, capped):
    ctx, state = make_tool
    res = ctx.tool({"command": "never-ran", "page": 3})
    assert state["calls"] == 0
    assert "no cached result" in res["detailed"]
    assert "WITHOUT 'page'" in res["detailed"]


def test_page_size_follows_live_cap(make_tool, monkeypatch):
    ctx, state = make_tool
    state["body"] = _body()
    monkeypatch.setenv("MAX_TOOL_RESULT_SIZE", "1000")
    small = ctx.tool({"command": "dump"})
    assert len(small["detailed"]) <= 990
    monkeypatch.setenv("MAX_TOOL_RESULT_SIZE", "4000")
    big = ctx.tool({"command": "dump"})
    assert len(big["detailed"]) <= 3960
    assert len(big["detailed"]) > 990


def test_bad_page_values(make_tool):
    ctx, _ = make_tool
    with pytest.raises(ValueError):
        ctx.tool({"command": "help", "page": 0})
    with pytest.raises(Exception):  # coerce_int raises a plain Exception
        ctx.tool({"command": "help", "page": "abc"})


def test_page_never_triggers_tool_manager_truncation(make_tool, capped):
    """The page (body + footer) must land under the cap, so the real
    ToolManager._check_size leaves it untouched (no truncation warning)."""
    from aicoder.core.tool_manager import ToolManager

    ctx, state = make_tool
    state["body"] = _body()
    for page in (1, 2, 3):
        detailed = ctx.tool({"command": "dump", "page": page})["detailed"]
        checked = ToolManager._check_size(None, detailed, {}, "dtx")
        assert "too large" not in checked
        assert checked == detailed


def test_schema_has_page(make_tool):
    ctx, _ = make_tool
    assert "page" in ctx.schema["properties"]
    assert ctx.schema["required"] == ["command"]
    assert "page" in ctx.description.lower()


def test_payload_key_separates_cache_entries(make_tool, capped):
    ctx, state = make_tool
    state["body"] = _body()
    ctx.tool({"command": "archive add notes T --file", "payload": "one"})
    calls = state["calls"]
    # same command line, different payload -> different cache key -> miss
    res = ctx.tool(
        {"command": "archive add notes T --file", "payload": "two", "page": 2}
    )
    assert "no cached result" in res["detailed"]
    assert state["calls"] == calls


def test_cache_is_bounded(make_tool, capped, monkeypatch):
    ctx, state = make_tool
    monkeypatch.setattr(dtx, "PAGE_CACHE_MAX_ENTRIES", 2)
    state["body"] = _body()
    for name in ("a", "b", "c"):
        ctx.tool({"command": name})
    # oldest evicted: 'a' can no longer be paged
    res = ctx.tool({"command": "a", "page": 2})
    assert "no cached result" in res["detailed"]
    assert "page 2/" in ctx.tool({"command": "c", "page": 2})["detailed"]

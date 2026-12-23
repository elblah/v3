"""Tests for the Tier 1/2/3 web_search cascade in the web_search plugin.

Tier 1 = baked-in JSON providers (Tavily/Exa/Firecrawl, keyless by default).
Tier 2 = HTML providers from WEB_SEARCH_PROVIDERS (default, no prefix).
Tier 3 = HTML providers prefixed "3:" (last resort, lower quality bar).

All network access is stubbed at urllib.request.urlopen; no real calls.
"""

import io
import json
import urllib.error
import urllib.request

import pytest

LONG = "alpha beta gamma delta epsilon zeta eta theta " * 6  # >200 chars

GOOD_HTML = (
    "<html><body>"
    f'<p><a href="https://example.com/good-result">Good Result</a> {LONG}</p>'
    f"<p>{LONG}</p><p>{LONG}</p>"
    "</body></html>"
)
BLOCKED_HTML = (
    "<html><body><p>Please complete the following challenge below.</p>"
    f"<p>{LONG}</p></body></html>"
)
JUNK_HTML = "<p>hi</p>"


class _Resp:
    def __init__(self, body: bytes, status=200):
        class _Headers(dict):
            def get_content_charset(self):
                return "utf-8"

        self.headers = _Headers()
        self.status = status
        self._body = body

    def read(self, size=-1):
        if size is None or size < 0:
            data, self._body = self._body, b""
            return data
        data, self._body = self._body[:size], self._body[size:]
        return data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _json_resp(obj):
    return _Resp(json.dumps(obj).encode("utf-8"))


class Router:
    """Fake urlopen routing by host. Modes: ok | error | 429."""

    def __init__(self):
        self.tavily_mode = "ok"
        self.exa_mode = "ok"  # covers MCP and direct API
        self.firecrawl_mode = "ok"
        self.html_bodies = {}  # host substring -> html string or Exception
        self.calls = []  # (url, lowered-headers dict, data bytes|None)
        self.sleeps = []

    def count(self, substr):
        return sum(1 for url, _h, _d in self.calls if substr in url)

    def find(self, substr):
        for url, headers, data in self.calls:
            if substr in url:
                return headers, data
        return {}, None

    def urlopen(self, req, timeout=None):
        url = req.full_url
        headers = {k.lower(): v for k, v in dict(req.headers).items()}
        self.calls.append((url, headers, req.data))

        if "api.tavily.com" in url:
            if self.tavily_mode == "error":
                raise urllib.error.URLError("boom")
            if self.tavily_mode == "429":
                hdrs = _msg_headers({"Retry-After": "120"})
                raise urllib.error.HTTPError(
                    url, 429, "Too Many Requests", hdrs,
                    io.BytesIO(b'{"detail":"rate limited"}'),
                )
            return _json_resp({"results": [
                {"title": "Tavily Title",
                 "url": "https://example.com/tavily-result",
                 "content": LONG},
            ]})

        if "mcp.exa.ai" in url:
            if self.exa_mode == "error":
                raise urllib.error.URLError("boom")
            text = f"https://example.com/exa-result\n{LONG}"
            obj = {"jsonrpc": "2.0", "id": 1,
                   "result": {"content": [{"type": "text", "text": text}]}}
            return _Resp(f"event: message\ndata: {json.dumps(obj)}\n\n".encode())

        if "api.exa.ai" in url:
            if self.exa_mode == "error":
                raise urllib.error.URLError("boom")
            return _json_resp({"results": [
                {"title": "Exa Title",
                 "url": "https://example.com/exa-direct",
                 "text": LONG},
            ]})

        if "api.firecrawl.dev" in url:
            if self.firecrawl_mode == "error":
                raise urllib.error.URLError("boom")
            return _json_resp({"success": True, "data": {"web": [
                {"title": "Firecrawl Title",
                 "url": "https://example.com/firecrawl-result",
                 "description": LONG},
            ]}})

        for host, body in self.html_bodies.items():
            if host in url:
                if isinstance(body, Exception):
                    raise body
                return _Resp(body.encode("utf-8"))
        raise urllib.error.URLError(f"no stub for {url}")


def _msg_headers(pairs):
    import email.message

    msg = email.message.Message()
    for k, v in pairs.items():
        msg[k] = v
    return msg


def _make_ctx():
    class Ctx:
        def __init__(self):
            self.registered = {}
            self.hooks = {}

        def register_tool(self, name, fn, **kwargs):
            self.registered[name] = {"fn": fn, **kwargs}

        def register_hook(self, name, fn):
            self.hooks.setdefault(name, []).append(fn)

    return Ctx()


def make_search(monkeypatch, providers=None, router=None, clock=None):
    """Create plugin with stubbed network/lynx/sleep; return (fn, router)."""
    import shutil
    import time as time_mod

    monkeypatch.delenv("WEB_SEARCH_SCRIPT", raising=False)
    for key in ("TAVILY_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    if providers is None:
        monkeypatch.delenv("WEB_SEARCH_PROVIDERS", raising=False)
    else:
        monkeypatch.setenv("WEB_SEARCH_PROVIDERS", providers)

    router = router or Router()
    monkeypatch.setattr(shutil, "which", lambda _x: None)
    monkeypatch.setattr(time_mod, "sleep", lambda s: router.sleeps.append(s))
    if clock is not None:
        monkeypatch.setattr(time_mod, "time", lambda: clock[0])
    monkeypatch.setattr(urllib.request, "urlopen", router.urlopen)

    from aicoder.plugins import web_search

    made = _make_ctx()
    web_search.create_plugin(made)
    return made.registered["web_search"]["fn"], router


def _tier1_all_error(router):
    router.tavily_mode = "error"
    router.exa_mode = "error"
    router.firecrawl_mode = "error"
    return router


# --------------------------------------------------------------------- tests


def test_tier1_first_keyless_and_no_html_calls(monkeypatch):
    fn, router = make_search(
        monkeypatch,
        providers="3:Bing,https://bing.example/?q=;2:DDG,https://ddg.example/?q=",
    )
    res = fn({"query": "hello world"})
    assert "via Tavily" in res["friendly"]
    # AI-visible text names provider + live/cached (format_for_ai gets detailed only)
    assert "via Tavily, live" in res["detailed"]
    assert router.count("ddg.example") == 0
    assert router.count("bing.example") == 0
    headers, data = router.find("api.tavily.com")
    assert headers.get("x-tavily-access-mode") == "keyless"
    assert "api_key" not in json.loads(data)


def test_tavily_429_falls_through_to_exa_mcp(monkeypatch):
    router = Router()
    router.tavily_mode = "429"
    fn, _ = make_search(monkeypatch, router=router)
    res = fn({"query": "hello world"})
    assert "via Exa" in res["friendly"]
    assert router.count("mcp.exa.ai") == 1
    assert router.count("api.firecrawl.dev") == 0


def test_tavily_api_key_sent_in_body(monkeypatch):
    fn, router = make_search(monkeypatch)
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-key")
    res = fn({"query": "hello world"})
    assert "via Tavily" in res["friendly"]
    headers, data = router.find("api.tavily.com")
    assert json.loads(data)["api_key"] == "tvly-test-key"
    assert "x-tavily-access-mode" not in headers


def test_no_providers_env_tier1_still_works(monkeypatch):
    fn, _router = make_search(monkeypatch, providers=None)
    res = fn({"query": "zero config search"})
    assert "via Tavily" in res["friendly"]


def test_blocked_tier2_cools_down_tier3_wins_and_sticks(monkeypatch):
    router = _tier1_all_error(Router())
    router.html_bodies = {"ddg.example": BLOCKED_HTML, "bing.example": GOOD_HTML}
    fn, _ = make_search(
        monkeypatch,
        providers="2:DDG,https://ddg.example/?q=;3:Bing,https://bing.example/?q=",
        router=router,
    )

    first = fn({"query": "first query"})
    assert "via Bing" in first["friendly"]
    assert router.count("ddg.example") == 1
    assert router.count("bing.example") == 1

    # Different query: DDG still cooling (skipped), Bing sticky.
    second = fn({"query": "second query"})
    assert "via Bing" in second["friendly"]
    assert router.count("ddg.example") == 1
    assert router.count("bing.example") == 2
    # Tier 3 success pacing gap applied before the repeat live call.
    assert any(s > 4 for s in router.sleeps)

    # Same query again: cache hit, no new calls.
    third = fn({"query": "first query"})
    assert "via Bing, cached" in third["friendly"]
    assert "via Bing, cached" in third["detailed"]
    assert router.count("bing.example") == 2


def test_junk_html_rejected_by_quality_gate(monkeypatch):
    router = _tier1_all_error(Router())
    router.html_bodies = {"ddg.example": JUNK_HTML, "bing.example": GOOD_HTML}
    fn, _ = make_search(
        monkeypatch,
        providers="2:DDG,https://ddg.example/?q=;3:Bing,https://bing.example/?q=",
        router=router,
    )
    res = fn({"query": "junk gate query"})
    assert "via Bing" in res["friendly"]
    assert router.count("ddg.example") == 1


def test_all_providers_failed_lists_every_reason(monkeypatch):
    router = _tier1_all_error(Router())
    router.html_bodies = {
        "ddg.example": BLOCKED_HTML,
        "bing.example": urllib.error.URLError("down"),
    }
    fn, _ = make_search(
        monkeypatch,
        providers="2:DDG,https://ddg.example/?q=;3:Bing,https://bing.example/?q=",
        router=router,
    )
    res = fn({"query": "doomed query"})
    assert res["friendly"] == "[!] All search providers failed"
    for name in ("Tavily", "Exa", "Firecrawl", "DDG", "Bing"):
        assert name in res["detailed"]


def test_cooldown_expiry_retries_provider(monkeypatch):
    clock = [1000.0]
    router = _tier1_all_error(Router())
    router.html_bodies = {"ddg.example": BLOCKED_HTML}
    fn, _ = make_search(
        monkeypatch,
        providers="2:DDG,https://ddg.example/?q=",
        router=router,
        clock=clock,
    )

    res = fn({"query": "retry me"})
    assert res["friendly"] == "[!] All search providers failed"
    assert router.count("ddg.example") == 1

    # Still cooling immediately after: skipped, no new DDG call.
    fn({"query": "retry me too"})
    assert router.count("ddg.example") == 1

    # After block cooldown (300s) expires and provider recovers: retried.
    clock[0] += 301
    router.html_bodies["ddg.example"] = GOOD_HTML
    res = fn({"query": "retry me"})
    assert "via DDG" in res["friendly"]
    assert router.count("ddg.example") == 2


def test_tier2_success_cooldown_spreads_to_next_tier2(monkeypatch):
    clock = [1000.0]
    router = _tier1_all_error(Router())
    router.html_bodies = {"ddg.example": GOOD_HTML, "brave.example": GOOD_HTML}
    fn, _ = make_search(
        monkeypatch,
        providers="2:DDG,https://ddg.example/?q=;2:Brave,https://brave.example/?q=",
        router=router,
        clock=clock,
    )

    first = fn({"query": "first query"})
    assert "via DDG" in first["friendly"]
    assert router.count("ddg.example") == 1
    assert router.count("brave.example") == 0

    # DDG just succeeded: skipped (success cooldown), Brave wins instead.
    second = fn({"query": "second query"})
    assert "via Brave" in second["friendly"]
    assert router.count("ddg.example") == 1
    assert router.count("brave.example") == 1

    # After the success cooldown expires, DDG rejoins at its position.
    clock[0] += 31
    third = fn({"query": "third query"})
    assert "via DDG" in third["friendly"]
    assert router.count("ddg.example") == 2


def test_tier1_has_no_success_cooldown(monkeypatch):
    fn, router = make_search(monkeypatch, providers="2:DDG,https://ddg.example/?q=")
    first = fn({"query": "first query"})
    second = fn({"query": "second query"})
    assert "via Tavily" in first["friendly"]
    assert "via Tavily" in second["friendly"]
    assert router.count("api.tavily.com") == 2
    assert router.count("ddg.example") == 0


# --- search-gateway script: exit-code propagation (stubbed nc + socket) ---


def _run_gateway_script(tmp_path, monkeypatch, exit_code):
    """Run examples/search-gateway against a fake nc emitting a canned dtx reply."""
    import shutil
    import socket as socket_mod
    import subprocess
    from pathlib import Path

    if not shutil.which("bash"):
        pytest.skip("bash required")

    repo = Path(__file__).resolve().parent.parent
    script = repo / "examples" / "search-gateway"
    assert script.exists()

    # Fake nc: -h prints usage containing -U; otherwise prints canned reply.
    bindir = tmp_path / "bin"
    bindir.mkdir()
    nc = bindir / "nc"
    nc.write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do [ "$a" = "-h" ] && { echo "usage: nc -U socket"; exit 0; }; done\n'
        f'echo "Exit code: {exit_code}"\n'
        'echo ""\n'
        'echo "Output:"\n'
        'echo "# Search: \\"q\\""\n'
        'echo ""\n'
        'echo "Stderr:"\n'
        'echo "gobrow: all search providers failed"\n'
    )
    nc.chmod(0o755)

    # Real unix socket file so the script's [ -S "$SOCKET" ] check passes.
    sock_path = str(tmp_path / "fake.sock")
    server = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
    server.bind(sock_path)
    server.listen(1)
    try:
        env = {
            "PATH": f"{bindir}:/usr/bin:/bin",
            "DTX_SOCKET": sock_path,
        }
        return subprocess.run(
            ["bash", str(script), "search", "q", "8000"],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
    finally:
        server.close()


def test_gateway_script_propagates_nonzero_exit(tmp_path, monkeypatch):
    result = _run_gateway_script(tmp_path, monkeypatch, exit_code=1)
    assert result.returncode == 1
    # Output still printed for logging; plugin ignores it on nonzero exit.
    assert "# Search:" in result.stdout


def test_gateway_script_zero_exit_on_success(tmp_path, monkeypatch):
    result = _run_gateway_script(tmp_path, monkeypatch, exit_code=0)
    assert result.returncode == 0
    assert "# Search:" in result.stdout

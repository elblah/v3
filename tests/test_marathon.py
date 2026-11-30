"""Tests for the marathon plugin (long-horizon session autonomy).

The plugin owns the two things the AI cannot do for itself:
- reset the context between units (message_history.clear(), then hand back a feed)
- grade the work by running the unit's checks instead of believing a note

These tests drive the service directly with a fake app/history, so they need no
provider, no network and no subprocess.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from aicoder.plugins import marathon as M


class FakeHistory:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class FakeToolManager:
    def __init__(self):
        self.tools = {}


class FakeApp:
    def __init__(self):
        self.message_history = FakeHistory()
        self.tool_manager = FakeToolManager()
        self.tool_token_runs = 0
        self.prompt_rebuilds = 0

    def _calculate_tool_tokens(self):
        self.tool_token_runs += 1

    def rebuild_system_prompt(self):
        self.prompt_rebuilds += 1


class FakeCtx:
    """Records what the plugin registers. A disabled plugin must register no tool."""

    def __init__(self, app):
        self.app = app
        self.tools = {}
        self.commands = {}
        self.hooks = {}

    def register_tool(self, name, fn, description, parameters, auto_approved=False,
                      format_arguments=None, generate_preview=None):
        self.tools[name] = fn

    def register_command(self, name, fn, description=""):
        self.commands[name] = fn

    def register_hook(self, name, fn):
        self.hooks[name] = fn


THREE_UNITS = {
    "goal": "Marathon test goal",
    "standards": "English only.",
    "max_attempts": 2,
    "units": [
        {"id": "one", "title": "Write a.txt", "scope": ["./a.txt"],
         "acceptance": ["a.txt says hello"], "checks": ["test -f a.txt && grep -q hello a.txt"]},
        {"id": "two", "title": "Write b.txt", "scope": ["./b.txt"],
         "acceptance": ["b.txt says bye"], "checks": ["grep -q bye b.txt"], "depends_on": ["one"]},
        {"id": "three", "title": "Write c.txt", "scope": ["./c.txt"],
         "acceptance": ["c.txt says c"], "checks": ["grep -q c c.txt"], "depends_on": ["two"]},
    ],
}

GOOD_NOTE = "# {title}\n\n## Tried\nwrote the file\n\n## Next step\nnone\n"


@pytest.fixture()
def svc(tmp_path):
    """Point the plugin at a throwaway state dir and a throwaway project root."""
    state = tmp_path / "state"
    work = tmp_path / "project"
    state.mkdir()
    work.mkdir()
    saved = (M.MARATHON_DIR, M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE,
             M.UNITS_DIR, M.PROJECT_ROOT)
    M.MARATHON_DIR = str(state)
    M.PLAN_FILE = str(state / "plan.json")
    M.FROZEN_FILE = str(state / "plan.frozen.json")
    M.LEDGER_FILE = str(state / "ledger.jsonl")
    M.UNITS_DIR = str(state / "units")
    M.PROJECT_ROOT = str(work)
    M.MarathonService.reset()
    M.MarathonService.app = FakeApp()
    try:
        yield M.MarathonService, work
    finally:
        M.MarathonService.reset()
        (M.MARATHON_DIR, M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE,
         M.UNITS_DIR, M.PROJECT_ROOT) = saved


def _arm(service, plan=None):
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(plan or THREE_UNITS, handle)
    service.arm(None, 60)


def _write(work, name, text):
    (work / name).write_text(text, encoding="utf-8")


def _note(service, unit_id, title):
    Path(service.note_path(unit_id)).write_text(
        GOOD_NOTE.format(title=title), encoding="utf-8"
    )


# ------------------------------------------------------------------ validation


def test_validate_plan_reports_every_problem():
    bad = {
        "goal": "",
        "units": [
            {"id": "a", "title": "x", "scope": ["."], "acceptance": ["a"],
             "checks": ["true"]},
            {"id": "a", "title": "", "scope": [], "acceptance": [],
             "checks": [], "depends_on": ["zz", "a"]},
        ],
    }
    errors = M.validate_plan(bad)
    assert len(errors) >= 6, errors
    # "true" always passes, so it would grade nothing.
    assert any("always succeeds" in e for e in errors), errors


def test_validate_plan_detects_dependency_cycle():
    plan = {
        "goal": "g",
        "units": [
            {"id": "a", "title": "A", "scope": ["a"], "acceptance": ["a"],
             "checks": ["ls a"], "depends_on": ["b"]},
            {"id": "b", "title": "B", "scope": ["b"], "acceptance": ["b"],
             "checks": ["ls b"], "depends_on": ["a"]},
        ],
    }
    errors = M.validate_plan(plan)
    assert any("cycle" in e.lower() for e in errors), errors


def test_good_plan_is_accepted(svc):
    service, _ = svc
    assert M.validate_plan(THREE_UNITS) == []


# ------------------------------------------------------------------- the run


def test_arm_freezes_plan_and_hands_back_a_feed(svc):
    service, _ = svc
    _arm(service)

    assert service.active is True
    assert Path(M.FROZEN_FILE).is_file(), "frozen plan must survive a context reset"
    assert any(e["t"] == "arm" for e in M.Ledger.replay())

    feed = service.position()
    assert feed.startswith("[MARATHON FEED]")
    assert service.app.message_history.cleared == 1
    assert "UNIT one" in feed
    assert "unit 1 of 3" in feed
    assert service.current == "one"
    assert Path(service.note_path("one")).is_file(), "handover note must be pre-seeded"


def test_a_note_without_an_artifact_is_rejected(svc):
    service, _ = svc
    _arm(service)
    service.position()

    _note(service, "one", "Write a.txt")
    ok, reason = service.check_note(service.unit("one"))
    assert ok, reason

    feed = service.handle_done(ok, reason)

    # The check ran against the real tree and failed: same unit, attempt 2.
    assert service.current == "one"
    assert service.attempts.get("one") == 2
    assert "FAILED ATTEMPT" in feed
    assert "## Tried" in feed


def test_a_real_artifact_passes_and_advances(svc):
    service, work = svc
    _arm(service)
    service.position()

    _write(work, "a.txt", "hello\n")
    _note(service, "one", "Write a.txt")
    ok, reason = service.check_note(service.unit("one"))
    feed = service.handle_done(ok, reason)

    assert service.verdicts.get("one") == "pass"
    assert service.current == "two"
    assert "UNIT two" in feed
    assert "one" in feed, "the next feed must carry what the previous unit produced"


def test_exhausted_attempts_block_and_dependents_cascade(svc):
    service, _ = svc
    _arm(service)
    service.position()

    # Unit "one" never produces a.txt, so every attempt fails.
    guard = 0
    while service.active and guard < 10:
        guard += 1
        unit = service.unit(service.current or "")
        if unit is None:
            break
        _note(service, unit["id"], unit["title"])
        ok, reason = service.check_note(unit)
        service.handle_done(ok, reason)

    assert service.active is False, "run must stop instead of looping forever"
    state = service.replay_state()
    assert state["verdicts"].get("one") == "blocked", state["verdicts"]
    assert state["verdicts"].get("two") == "blocked", "dependent must cascade"
    assert state["verdicts"].get("three") == "blocked", "dependent must cascade"
    assert state["stop_reason"]


def test_report_survives_the_stop(svc):
    service, _ = svc
    _arm(service)
    service.position()
    service.block(service.unit("one"), "no way forward")

    # finish() resets the live state on purpose; the report must come off disk.
    assert service.active is False
    report = service.report()
    assert report.startswith("MARATHON report")
    assert "one:" in report
    assert "stop reason" in report
    assert "NOT running" in service.status()


def test_ledger_is_append_only_and_ends_with_stop(svc):
    service, work = svc
    _arm(service)
    service.position()
    _write(work, "a.txt", "hello\n")
    _note(service, "one", "Write a.txt")
    ok, reason = service.check_note(service.unit("one"))
    service.handle_done(ok, reason)
    service.block(service.unit("two"), "gave up")

    kinds = [e["t"] for e in M.Ledger.replay()]
    for expected in ("arm", "unit_start", "check", "verdict", "stop"):
        assert expected in kinds, kinds
    assert kinds[-1] == "stop", kinds[-3:]


def test_restore_does_not_resurrect_a_finished_run(svc):
    service, _ = svc
    _arm(service)
    service.position()
    service.block(service.unit("one"), "gave up")
    service.reset()

    service.restore()

    assert service.active is False


def test_disarm_returns_a_report(svc):
    service, _ = svc
    _arm(service)

    text = service.disarm("test")

    assert "MARATHON report" in text
    assert service.active is False


# ------------------------------------------------------------------ the switch


@pytest.fixture()
def harness(tmp_path, monkeypatch):
    """Load the plugin the way the app does, with the switch state in tmp."""
    monkeypatch.delenv("AICODER_MARATHON", raising=False)
    state = tmp_path / "state"
    work = tmp_path / "project"
    state.mkdir()
    work.mkdir()
    saved = (M.MARATHON_DIR, M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE,
             M.UNITS_DIR, M.ENABLED_FILE, M.PROJECT_ROOT)
    M.MARATHON_DIR = str(state)
    M.PLAN_FILE = str(state / "plan.json")
    M.FROZEN_FILE = str(state / "plan.frozen.json")
    M.LEDGER_FILE = str(state / "ledger.jsonl")
    M.UNITS_DIR = str(state / "units")
    M.ENABLED_FILE = str(state / "enabled")
    M.PROJECT_ROOT = str(work)
    M.MarathonService.reset()
    M.MarathonSwitch.enabled = False
    M.MarathonSwitch.source = "default (off)"
    app = FakeApp()
    ctx = FakeCtx(app)
    M.create_plugin(ctx)
    try:
        yield ctx, app, work
    finally:
        M.MarathonService.reset()
        M.MarathonSwitch.enabled = False
        M.MarathonSwitch.source = "default (off)"
        (M.MARATHON_DIR, M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE,
         M.UNITS_DIR, M.ENABLED_FILE, M.PROJECT_ROOT) = saved


def test_the_tool_survives_a_plugin_deepcopy(harness):
    """confidence_monitor deepcopies every tool definition on each request.

    A bound method as "execute" made that copy drag the whole app along, so the
    copy raised "cannot pickle 'socket' object" the moment the switch was
    turned on at runtime.
    """
    import copy
    import socket

    ctx, app, _ = harness
    ctx.commands["marathon"]("enable")
    # The real app holds live sockets; reachable from the tool definition only
    # if "execute" is a bound method.
    app.socket_like = socket.socket()
    try:
        copied = copy.deepcopy(app.tool_manager.tools)
    finally:
        app.socket_like.close()

    assert "harness" in copied
    assert copied["harness"]["execute"]({"action": "status"})["tool"] == "harness"


def test_the_context_bar_shows_progress_while_a_run_is_live(harness):
    ctx, _app, _work = harness
    bar = ctx.hooks["on_context_bar"]

    assert bar() is None, "disabled plugin must not touch the bar"

    ctx.commands["marathon"]("enable")
    assert bar() is None, "enabled but nothing armed: still silent"

    _arm(M.MarathonService)
    M.MarathonService.start_unit(M.MarathonService.unit("one"))
    text = bar()
    assert "mar 0/3" in text
    assert "one" in text
    assert "blocked" not in text

    M.MarathonService.verdicts["one"] = "pass"
    M.MarathonService.verdicts["two"] = "blocked"
    text = bar()
    assert "mar 1/3" in text
    assert "blocked:1" in text


def test_the_system_prompt_says_nothing_while_the_switch_is_off(harness):
    ctx, _app, _work = harness
    note = ctx.hooks["on_system_prompt_append"]

    assert not note(), "a disabled plugin must not spend prompt tokens"

    ctx.commands["marathon"]("enable")
    text = note()
    assert "Long-horizon harness" in text
    assert "harness" in text
    assert "one-way" in text

    ctx.commands["marathon"]("disable")
    assert not note()


def test_enabling_mid_session_rebuilds_the_prompt(harness):
    """The prompt is built once at startup, so the switch flip has to re-fire it."""
    ctx, app, _work = harness

    ctx.commands["marathon"]("enable")
    assert app.prompt_rebuilds == 1

    ctx.commands["marathon"]("disable")
    assert app.prompt_rebuilds == 2


class _HookBridge:
    """Minimal PluginSystem stand-in: only the prompt-append hook matters here."""

    def __init__(self, hooks):
        self._hooks = hooks

    def call_hooks(self, name, *args, **kwargs):
        fn = self._hooks.get(name)
        if fn is None:
            return []
        result = fn()
        return [result] if result else []


def test_the_rendered_prompt_grows_when_the_switch_flips(harness):
    """A hook that returns a string is worthless if the built prompt ignores it.

    Also guards against the note being appended twice: the tool description is
    already in the prompt, the note costs its own tokens every session.
    """
    from aicoder.core.prompt_builder import PromptBuilder

    ctx, _app, _work = harness
    bridge = _HookBridge(ctx.hooks)

    before = PromptBuilder.build_complete_system_prompt(bridge, {})
    assert M.SYSTEM_PROMPT_NOTE not in before

    ctx.commands["marathon"]("enable")
    after = PromptBuilder.build_complete_system_prompt(bridge, {})

    assert len(after) == len(before) + len(M.SYSTEM_PROMPT_NOTE) + 1
    assert after.count(M.SYSTEM_PROMPT_NOTE) == 1


def test_the_prompt_text_states_the_contract_and_not_a_task_list(harness):
    """Generic wording only.

    Task categories and counter-arguments to a model's excuses get stale the moment
    a different model or job shows up, and they cost prompt tokens in every
    session. The contract plus one applicability condition is the whole message.
    """
    _ctx, _app, _work = harness

    for text in (M.TOOL_DESCRIPTION, M.SYSTEM_PROMPT_NOTE):
        assert "will not finish within a single context" in text
        assert "ONLY for a task" not in text
        for leaked in ("port, rewrite", "first milestone", "babysitting"):
            assert leaked not in text, leaked


def test_switch_is_off_by_default(harness):
    ctx, app, _ = harness

    assert M.MarathonSwitch.enabled is False
    # No tool for the model, not even a disabled-but-visible one.
    assert "harness" not in app.tool_manager.tools
    assert "harness" not in ctx.tools
    assert ctx.commands["marathon"]("status").startswith("Switch: DISABLED")
    assert not Path(M.ENABLED_FILE).exists(), "a disabled plugin must not litter the project"


def test_enable_creates_the_tool_and_disable_removes_it(harness):
    ctx, app, _ = harness

    assert "ENABLED" in ctx.commands["marathon"]("enable")
    tool = app.tool_manager.tools["harness"]
    assert tool["parameters"]["required"] == ["action"]
    assert tool["auto_approved"] is True
    assert callable(tool["execute"])
    assert app.tool_token_runs >= 1, "token display must be refreshed after a runtime switch"

    assert "DISABLED" in ctx.commands["marathon"]("disable")
    assert "harness" not in app.tool_manager.tools
    assert Path(M.ENABLED_FILE).read_text().strip() == "off"


def test_the_stored_switch_survives_a_restart(harness):
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")

    # Simulate a fresh process: state is dropped, only files remain.
    M.MarathonSwitch.enabled = False
    M.MarathonService.reset()
    app = FakeApp()
    M.create_plugin(FakeCtx(app))

    assert M.MarathonSwitch.enabled is True
    assert "harness" in app.tool_manager.tools


def test_env_overrides_the_stored_switch(harness, monkeypatch):
    M.MarathonSwitch.save(False)
    monkeypatch.setenv("AICODER_MARATHON", "on")
    assert M.MarathonSwitch.load() is True
    assert M.MarathonSwitch.source == "AICODER_MARATHON"

    M.MarathonSwitch.save(True)
    monkeypatch.setenv("AICODER_MARATHON", "off")
    assert M.MarathonSwitch.load() is False


def test_disabled_hooks_are_inert(harness):
    _, app, _ = harness
    M.MarathonService.active = True
    M.MarathonService.current = "one"
    hooks = M.MarathonHooks(app)

    assert hooks.after_ai_processing(False) is None
    assert "disabled" in hooks.tool({"action": "status"})["friendly"].lower()


def test_disable_stops_an_active_run(harness):
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(THREE_UNITS, handle)
    M.MarathonService.arm(None, 60)
    assert M.MarathonService.active is True

    ctx.commands["marathon"]("disable")

    assert M.MarathonService.active is False
    assert [e.get("t") for e in M.Ledger.replay()][-1] == "stop"


def test_enable_resumes_a_run_left_in_the_ledger(harness):
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(THREE_UNITS, handle)
    M.MarathonService.arm(None, 60)
    M.MarathonService.reset()  # process died mid-run; the ledger kept the truth

    ctx.commands["marathon"]("enable")

    assert M.MarathonService.active is True
    assert len(M.MarathonService.units()) == 3


# ------------------------------------------------------- clearing a run's data


def test_stop_leaves_the_run_data_on_disk(harness):
    """disarm ends the run, it does not tidy up: that is what clear is for."""
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(THREE_UNITS, handle)
    M.MarathonService.arm(None, 60)
    Path(M.UNITS_DIR).mkdir(parents=True, exist_ok=True)
    Path(M.UNITS_DIR, "one.md").write_text("note", encoding="utf-8")

    ctx.commands["marathon"]("stop")

    assert M.MarathonService.active is False
    for path in (M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE):
        assert Path(path).is_file(), path
    assert Path(M.UNITS_DIR, "one.md").is_file()


def test_clear_wipes_the_run_data_but_keeps_the_switch(harness):
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(THREE_UNITS, handle)
    M.MarathonService.arm(None, 60)
    M.MarathonService.position()
    assert Path(M.UNITS_DIR).is_dir()
    assert Path(M.LEDGER_FILE).is_file()

    text = ctx.commands["marathon"]("clear")

    for path in (M.PLAN_FILE, M.FROZEN_FILE, M.LEDGER_FILE):
        assert not Path(path).exists(), path
    assert list(Path(M.UNITS_DIR).iterdir()) == []
    assert M.MarathonSwitch.enabled is True, "clearing a run must not remove the tool"
    assert Path(M.ENABLED_FILE).is_file()
    assert M.MarathonService.active is False
    assert "plan.json" in text and "ledger.jsonl" in text


def test_clear_stops_an_active_run_before_wiping(harness):
    ctx, _, _ = harness
    ctx.commands["marathon"]("enable")
    with open(M.PLAN_FILE, "w", encoding="utf-8") as handle:
        json.dump(THREE_UNITS, handle)
    M.MarathonService.arm(None, 60)
    M.MarathonService.position()

    ctx.commands["marathon"]("clear")

    assert M.MarathonService.active is False
    assert M.MarathonService.current is None
    assert M.Ledger.replay() == []


def test_clear_on_an_empty_project_is_harmless(harness):
    ctx, _, _ = harness
    text = ctx.commands["marathon"]("clear")
    assert "nothing was on disk" in text
    assert M.MarathonService.active is False

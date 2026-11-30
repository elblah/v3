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


class FakeApp:
    def __init__(self):
        self.message_history = FakeHistory()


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

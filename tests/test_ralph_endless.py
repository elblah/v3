"""Tests for the Ralph plugin loop flags (--endless, --forever, --continuous)."""

from aicoder.plugins.ralph import RalphCommand, RalphService


def _cmd():
    # _parse_args and _build_prompt_with_instructions do not touch the app
    return RalphCommand(None)


def test_endless_sets_unlimited_and_continuous():
    args = _cmd()._parse_args("grind on the backlog --endless")

    assert args["max_iterations"] == 0
    assert args["continuous"] is True
    assert args["prompt"] == "grind on the backlog"


def test_forever_keeps_promise_stop():
    args = _cmd()._parse_args("refactor --forever")

    assert args["max_iterations"] == 0
    assert args["continuous"] is False


def test_continuous_keeps_default_max():
    args = _cmd()._parse_args("refactor --continuous")

    assert args["continuous"] is True
    assert args["max_iterations"] == 10


def test_endless_prompt_does_not_mention_promise():
    RalphService.start_loop(prompt="task", continuous=True, max_iterations=0)
    try:
        text = _cmd()._build_prompt_with_instructions("task")
        assert "<promise>" not in text
        assert "no completion signal" in text
    finally:
        RalphService.stop_loop()


def test_normal_prompt_mentions_promise():
    RalphService.start_loop(prompt="task", continuous=False, max_iterations=5)
    try:
        text = _cmd()._build_prompt_with_instructions("task")
        assert "<promise>DONE</promise>" in text
    finally:
        RalphService.stop_loop()

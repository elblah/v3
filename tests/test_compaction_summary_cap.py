"""Tests for the compaction summary size cap.

The summary becomes the dominant part of the post-compaction context when it
is unbounded (observed: a 92 KB / 543-line summary, ~60% of the retained
context). A configured budget is stated in every compaction demand and
enforced by truncation on the stored message.
"""

import pytest

from aicoder.core.compaction_service import CompactionService, MessageGroup
from aicoder.plugins import cache_compact


@pytest.fixture
def budget(monkeypatch):
    def _set(value):
        monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MAX_TOKENS", str(value))
    return _set


def test_budget_default():
    # 10000 tokens, converted to chars at 4 chars/token
    assert cache_compact._summary_budget_chars() == 40000


def test_budget_env_override(budget):
    budget(2000)  # tokens
    assert cache_compact._summary_budget_chars() == 8000


def test_budget_zero_is_unlimited(budget):
    budget(0)
    text = "a" * 50000
    assert cache_compact._cap_summary(text) == text
    assert "HARD LIMIT" not in cache_compact._instruction_body()


def test_short_summary_untouched():
    text = "[SUMMARY] short one"
    assert cache_compact._cap_summary(text) == text


def test_cap_truncates_on_line_boundary(budget):
    budget(125)  # tokens -> 500 chars
    text = "\n".join(f"line {i} " + "x" * 40 for i in range(50))
    capped = cache_compact._cap_summary(text)
    assert "[summary truncated at 500 chars]" in capped
    assert len(capped) <= 500 + 60
    body = capped.split("\n\n[summary truncated")[0]
    # No half lines: the kept part ends where a line ended.
    assert body.endswith("x")


def test_cap_falls_back_to_word_boundary(budget):
    budget(50)  # tokens -> 200 chars
    text = "word " * 500  # single long line, no newlines
    capped = cache_compact._cap_summary(text)
    body = capped.split("\n\n[summary truncated")[0]
    assert len(body) <= 200
    assert not body.endswith("wor")


def test_instruction_states_limit(budget):
    budget(3000)  # tokens -> 12000 chars
    body = cache_compact._instruction_body()
    assert "HARD LIMIT" in body
    assert "3000 tokens" in body
    assert "12000 characters" in body
    assert "HARD LIMIT" in cache_compact._force_compact_instruction(2)
    assert "HARD LIMIT" in cache_compact.USER_COMPACT_INSTRUCTION


class _FakeStreamingClient:
    """Minimal stand-in: records the prompt, streams one summary chunk."""

    def __init__(self, text):
        self.text = text
        self.last_messages = None

    def stream_request(self, messages, stream=None, throw_on_error=False,
                       send_tools=True):
        self.last_messages = messages
        yield {"choices": [{"delta": {"content": self.text}}]}


def _group(messages):
    return MessageGroup(messages=messages, is_summary=False, is_user_turn=False)


def test_service_prompt_carries_limit(budget):
    budget(4000)
    client = _FakeStreamingClient("summary text " * 20)
    service = CompactionService(client)
    out = service._get_ai_summary([_group([
        {"role": "user", "content": "do the thing"},
        {"role": "assistant", "content": "done"},
    ])])
    assert out
    prompt = client.last_messages[-1]["content"]
    assert "4000 tokens" in prompt
    assert "16000 characters" in prompt


def test_service_message_is_capped(budget):
    budget(75)  # tokens -> 300 chars
    service = CompactionService(_FakeStreamingClient("unused"))
    msg = service._create_summary_message("y" * 5000)
    assert msg["content"].startswith("[SUMMARY] ")
    assert "[summary truncated at 300 chars]" in msg["content"]
    assert len(msg["content"]) <= 300 + 80


def test_proportional_to_basis(budget):
    # 65k context at trigger, 10% -> 6500 tokens -> 26000 chars
    budget(10000)
    assert cache_compact._summary_budget_chars(65000) == 26000
    assert "6500 tokens" in cache_compact._instruction_body(65000)


def test_proportional_floor(monkeypatch):
    # 20k context -> nominal 2000 tokens, lifted to the 4000 floor
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MIN_TOKENS", "4000")
    assert cache_compact._summary_budget_chars(20000) == 16000


def test_proportional_ceiling(monkeypatch):
    # 200k context -> nominal 20000 tokens, clamped to the 10000 ceiling
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MAX_TOKENS", "10000")
    assert cache_compact._summary_budget_chars(200000) == 40000


def test_percent_zero_uses_fixed_cap(monkeypatch):
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_PERCENT", "0")
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MAX_TOKENS", "10000")
    assert cache_compact._summary_budget_chars(65000) == 40000


def test_service_uses_basis(budget):
    budget(10000)
    client = _FakeStreamingClient("summary text " * 20)
    service = CompactionService(client)
    service._basis_tokens = 65000
    service._get_ai_summary([_group([
        {"role": "user", "content": "do the thing"},
        {"role": "assistant", "content": "done"},
    ])])
    prompt = client.last_messages[-1]["content"]
    assert "6500 tokens" in prompt
    assert "26000 characters" in prompt


@pytest.mark.parametrize("method", ["force_compact_messages", "force_compact_rounds"])
def test_forced_compaction_uses_live_proportional_budget(monkeypatch, method):
    """compact_strategy reaches these paths; they must not use the fallback cap."""
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_PERCENT", "10")
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MIN_TOKENS", "4000")
    monkeypatch.setenv("CACHE_COMPACT_SUMMARY_MAX_TOKENS", "10000")
    client = _FakeStreamingClient("summary text " * 20)
    service = CompactionService(client)
    monkeypatch.setattr(service, "_estimate_tokens", lambda messages: 90768)
    messages = [
        {"role": "system", "content": "system"},
        {"role": "user", "content": "old request"},
        {"role": "assistant", "content": "old response"},
        {"role": "user", "content": "recent request"},
        {"role": "assistant", "content": "recent response"},
    ]

    getattr(service, method)(messages, 1)

    prompt = client.last_messages[-1]["content"]
    assert "9076 tokens" in prompt
    assert "36304 characters" in prompt

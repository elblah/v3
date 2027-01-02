"""
cache_compact.py - Cache-aware compaction

One injection path: after_assistant_message_added.
- [COMPACT_SUMMARY] tag detected -> compact.
- No tag + context past threshold -> inject an EMERGENCY user-voice nudge into
  history; re-injected (escalating) on every non-complying reply. AI must
  comply. User voice is deliberate: reminder-voice <system-reminder> nudges
  get deprioritized by the model and were ignored in practice.
- Continuation turn after a fulfilled compaction -> guard cleared, no re-inject.

Second path: before_user_prompt (auto-fire).
- If the AI ended its turn past the threshold and nothing else queued a prompt,
  the pending request is converted into an IMMEDIATE automatic turn
  (set_next_prompt) instead of waiting for the user to come back. The hot
  provider cache is what makes this cheap: 10 minutes later it is gone.
- Bounded: CACHE_COMPACT_AUTOFIRE_MAX attempts per cycle; a compaction resets
  the counter. After that the history nudge path is used as before.
- After an auto-fired compaction no continuation prompt is set: the session
  goes back to waiting for the user.

User command:
- /ccr - request a compaction summary now: injects the forced instruction as a
  user message regardless of how full the context is; the AI must comply next turn.

Env:
- CACHE_COMPACT_THRESHOLD   trigger % of context size (default 65, 0 = disabled)
- CACHE_COMPACT_KEEP_PERCENT  keep N% of recent context after [SUMMARY] (default 15)
- CACHE_COMPACT_AUTOFIRE_MAX  immediate compaction turns per cycle (default 2, 0 = off)
- CACHE_COMPACT_SUMMARY_PERCENT  summary budget as % of the context size at
  compaction time (default 10, 0 = use the fixed ceiling only)
- CACHE_COMPACT_SUMMARY_MIN_TOKENS  floor of the proportional budget
  (default 4000, 0 = no floor)
- CACHE_COMPACT_SUMMARY_MAX_TOKENS  absolute ceiling of the summary size in
  tokens (default 10000, 0 = no ceiling; converted to chars at 4 chars/token).
  Stated in the compaction demand and enforced by truncation on a line boundary.
- CACHE_COMPACT_STREAM_SUPPRESS  1 = hide live output after a genuine
  [COMPACT_SUMMARY] tag (default 0 = stream it normally). Runtime toggle:
  /cache-compact output on|off|status; /cache-compact summary prints the last one
- CACHE_COMPACT_DEBUG=1     verbose log: injection events
"""

import os
import re

from aicoder.core.config import Config
from aicoder.core.nudges import add_nudge, clear_nudges, own_line_tags
from aicoder.utils.bool_utils import env_bool
from aicoder.utils.log import LogUtils

SUMMARY_TAG = "[SUMMARY]"
COMPACT_TAG = "[COMPACT_SUMMARY]"

PASSIVE_INSTRUCTION = """If you're at a natural breakpoint and the conversation feels long, you may optionally begin your response with [COMPACT_SUMMARY] as your VISIBLE reply text (never inside your reasoning/thinking). If you do, follow with a summary of task, progress, decisions, files, next steps. This replaces everything else in context with just that summary. Use rarely — only when genuinely helpful to save space."""

# Normalize the detected leading tag -> [SUMMARY] (whitespace prefix tolerated;
# match is strict anyway since detection now requires the unwrapped tag)
_RE_COMPACT_TAG_LEADING = re.compile(r"^[*_`#\s]*(\[COMPACT_SUMMARY\])")
_RE_SYSTEM_REMINDER = re.compile(r"\n\n<system-reminder>.*?</system-reminder>", re.DOTALL)

def _summary_budget_chars(basis_tokens: int = 0) -> int:
    """Summary budget in characters for this compaction (0 = unlimited).

    basis_tokens is the context size at request time; the budget is a
    percentage of it (see Config.compact_summary_budget_tokens)."""
    try:
        return Config.compact_summary_max_chars(basis_tokens)
    except Exception:
        return 0


def _budget_line(basis_tokens: int = 0) -> str:
    """Instruction line stating the hard size limit of the summary."""
    limit = _summary_budget_chars(basis_tokens)
    if limit <= 0:
        return ""
    tokens = Config.compact_summary_budget_tokens(basis_tokens)
    return (
        f"6. HARD LIMIT: at most ~{tokens} tokens ({limit} characters). Ceiling, "
        "not a target - stop when the facts are covered. Anything longer is "
        "truncated. Terse bullets, paths and line numbers only "
        "- no code blocks, no transcripts, no restating of system/developer rules "
        "(they are already in context). Detail that must outlive this summary "
        "belongs in memory or in a file on disk - reference the path here instead "
        "of inlining the content\n"
    )


def _instruction_body(basis_tokens: int = 0) -> str:
    """Compaction demand body carrying the summary size limit."""
    return (
        "Your next message must BE the compaction summary:\n"
        "1. Do NOT call any tools\n"
        "2. Begin your VISIBLE reply with [COMPACT_SUMMARY] — never put the tag or "
        "summary inside your reasoning/thinking block; the visible message must "
        "contain the full summary text\n"
        "3. Write a self-contained summary of the ENTIRE conversation above\n"
        "4. Include: task, progress, key decisions with rationale, file paths and line numbers, "
        "current state, failed approaches, next steps\n"
        "5. This summary becomes your ENTIRE memory — omit nothing critical\n"
        + _budget_line(basis_tokens)
        + "\nOUTPUT ONLY THE SUMMARY AS YOUR REPLY. DO NOT CONTINUE WORKING. COMPLY NOW."
    )


FORCE_COMPACT_INSTRUCTION = (
    "EMERGENCY: context is almost full. YOU MUST COMPACT NOW.\n\n"
    + _instruction_body()
)


def _force_compact_instruction(remind_count: int, basis_tokens: int = 0) -> str:
    """Escalating demand: every ignored reminder comes back louder."""
    if remind_count <= 1:
        return (
            "EMERGENCY: context is almost full. YOU MUST COMPACT NOW.\n\n"
            + _instruction_body(basis_tokens)
        )
    return (
        f"EMERGENCY — DEMAND #{remind_count}: you did NOT comply. "
        "YOU MUST COMPACT NOW. This is not optional.\n\n"
        + _instruction_body(basis_tokens)
    )


NUDGE_MARKER = "[NUDGE:COMPACTION]"


def _autofire_instruction(remind_count: int, basis_tokens: int = 0) -> str:
    """Immediate-turn variant: same demand, carried as a next_prompt.

    The trailing marker keeps the message recognisable as a plugin-injected
    compaction request (recent-window exclusion + clear_nudges)."""
    return (
        _force_compact_instruction(remind_count, basis_tokens)
        + "\n\n"
        + NUDGE_MARKER
    )


# Manual route (/ccr): same demand, but sourced from the user, not the threshold.
def _user_compact_instruction(basis_tokens: int = 0) -> str:
    return (
        "COMPACT NOW — direct user command. This is not optional.\n\n"
        + _instruction_body(basis_tokens)
    )


USER_COMPACT_INSTRUCTION = _user_compact_instruction()


def _cap_summary(text: str, basis_tokens: int = 0) -> str:
    """Enforce the summary budget on a generated summary.

    The prompt asks the model to stay under the limit, this guarantees it:
    truncation happens on a line boundary (fallback: word boundary) and the cut
    is marked, so the next compaction knows content was dropped."""
    limit = _summary_budget_chars(basis_tokens)
    if limit <= 0 or len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    if cut < limit // 2:
        cut = text.rfind(" ", 0, limit)
    if cut <= 0:
        cut = limit
    return text[:cut].rstrip() + f"\n\n[summary truncated at {limit} chars]"


def _basis_tokens(app, messages=None) -> int:
    """Live context size in tokens — the basis of the proportional summary cap.

    Prefers the size the provider last reported; falls back to estimating the
    current history. 0 means unknown (the fixed ceiling is used instead)."""
    try:
        current = getattr(app.stats, "current_prompt_size", 0) or 0
    except Exception:
        current = 0
    if current > 0:
        return int(current)
    if messages is None:
        try:
            messages = app.message_history.get_messages()
        except Exception:
            return 0
    try:
        from aicoder.core.token_estimator import message_tokens
        return sum(message_tokens(m) for m in messages)
    except Exception:
        return 0


# Regex to find [COMPACT_SUMMARY] at line start. Strict: leading whitespace
# only, tag followed by whitespace or EOL. Same-line summaries like
# "[COMPACT_SUMMARY] <summary>" are accepted.
# Deliberately NO markdown-wrapper allowance (*_`#): a backtick- or
# bold-quoted tag at line start is byte-identical to a wrapped tag, so
# quoting "[COMPACT_SUMMARY]" in an explanation would false-positive and
# destroy the conversation. False negatives are safe (nudge re-injects);
# false positives are not.
_RE_COMPACT_TAG_LINE = re.compile(r"(?m)^\s*\[COMPACT_SUMMARY\](?=\s|$)")


def _content_str(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                return item.get("text", "")
    return ""


def _is_compaction_request(msg) -> bool:
    """True for plugin-injected compaction requests: a standalone wrapped
    <system-reminder> or a user-voice nudge carrying the own-line marker. The
    marker is a protocol token, so its position in the message is irrelevant
    (other plugins append reminder blocks after it). Kept out of the recent
    window so a fulfilled request isn't re-executed every turn.
    """
    if msg.get("role") != "user":
        return False
    content = msg.get("content")
    if not isinstance(content, str):
        return False
    if content.strip().startswith("<system-reminder>"):
        return True
    return "COMPACTION" in own_line_tags(content)


def _find_compact_tag(text: str) -> int:
    """Find [COMPACT_SUMMARY] at line start. Returns position of the tag, or -1."""
    if COMPACT_TAG not in text:
        return -1
    m = _RE_COMPACT_TAG_LINE.search(text)
    return m.start() if m else -1


def _reasoning_fields() -> list:
    """Field names that may hold provider reasoning content."""
    override = Config.get_reasoning_field()
    fields = [override] if override else []
    for field in Config.get_possible_reasoning_fields():
        if field not in fields:
            fields.append(field)
    return fields


def _reasoning_tag_text(message) -> str:
    """Return reasoning content carrying [COMPACT_SUMMARY], or ''."""
    for field in _reasoning_fields():
        value = message.get(field)
        if not value:
            continue
        text = value if isinstance(value, str) else _content_str(value)
        if text and _find_compact_tag(text) != -1:
            return text
    return ""


def _strip_before_tag(content: str) -> str:
    """Strip everything before the line containing [COMPACT_SUMMARY]."""
    idx = _find_compact_tag(content)
    if idx > 0:
        return content[idx:]
    return content


def _is_summary_first_printable(text: str) -> bool:
    """True if [COMPACT_SUMMARY] starts a line (own line or same-line summary)."""
    return _find_compact_tag(text) != -1


def _select_recent_by_percent(messages, keep_percent, max_tokens):
    """Select recent messages by token percentage. Keeps complete rounds."""
    if keep_percent <= 0 or not messages:
        return []

    target_tokens = int(max_tokens * (keep_percent / 100))
    from aicoder.core.token_estimator import _message_cache

    selected = []  # (msg, tokens) pairs
    kept_tokens = 0
    for msg in reversed(messages):
        if msg.get("role") == "system":
            continue
        tokens = _message_cache.get(id(msg), 0)
        if selected and kept_tokens + tokens > target_tokens:
            break
        selected.insert(0, (msg, tokens))
        kept_tokens += tokens

    # Trim orphaned tool responses at start (no preceding assistant with tool_calls)
    while selected and selected[0][0].get("role") == "tool":
        selected.pop(0)

    # Build copies with system-reminders stripped from user messages
    result = []
    for msg, _ in selected:
        m = dict(msg)
        if m.get("role") == "user":
            content = m.get("content")
            if isinstance(content, str):
                m["content"] = _RE_SYSTEM_REMINDER.sub("", content)
        result.append(m)
    return result


def _finish_compaction(app, state):
    """Post-compaction state + continuation prompt.

    An auto-fired compaction (see before_user_prompt hook) gets NO continuation
    prompt: the session goes back to waiting for the user instead of burning a
    turn on "resume your task" right after a summary."""
    # A fulfilled demand is stale: any [NUDGE:COMPACTION] still sitting in
    # history would be re-read by the AI as a live order to compact again.
    # after_compaction only fires for the core compaction paths — our own
    # rebuilds go through set_messages, so clear here too.
    clear_nudges(app, "COMPACTION")
    if not state.get("auto_active", False):
        app.set_next_prompt(
            "<system-reminder>\n"
            "SYSTEM: Context was compacted. The [SUMMARY] above is YOUR OWN summary "
            "from a previous context window — you wrote it, not the user. "
            "The compaction request has been fulfilled — do NOT compact again. "
            "This is an automatic continuation prompt, not a user message. "
            "Resume your task from where you left off.\n"
            "</system-reminder>"
        )
    state["cont_prompt"] = True  # continuation prompt pending — guard re-compaction
    state["remind_count"] = 0  # compaction fulfilled — fresh escalation cycle
    state["auto_fires"] = 0  # fresh auto-fire budget
    state["auto_active"] = False


def _compact(messages, app, state, keep_percent=0, from_reasoning=False):
    """Replace history with [system, summary, ...recent], reset state."""
    system_msg = messages[0] if messages[0].get("role") == "system" else None
    basis = _basis_tokens(app, messages)
    # If there's already a [SUMMARY] user message, keep it as-is
    last = messages[-1]
    summary_content = _content_str(last.get("content", ""))
    summary_content = _strip_before_tag(summary_content)
    # Normalize: convert [COMPACT_SUMMARY] → [SUMMARY]
    # so prune_old_summaries can find it on subsequent compactions
    m = _RE_COMPACT_TAG_LEADING.match(summary_content)
    if m:
        summary_content = SUMMARY_TAG + summary_content[m.end(1):]
    else:
        summary_content = f"{SUMMARY_TAG} {summary_content}"
    summary_content = _cap_summary(summary_content, basis)
    summary_msg = {"role": "user", "content": summary_content}
    recent = []
    if keep_percent > 0 and len(messages) > 2:
        candidates = [
            m for m in messages[1:-1] if not _is_compaction_request(m)
        ]
        recent = _select_recent_by_percent(
            candidates, keep_percent, Config.context_size()
        )
    new_msgs = ([system_msg, summary_msg] if system_msg else [summary_msg]) + recent
    before = len(messages)
    app.message_history.set_messages(new_msgs)
    app.message_history.prune_old_summaries()
    app.message_history.increment_compaction_count()
    _finish_compaction(app, state)
    c = Config.colors
    keep_info = f", kept {len(recent)} recent" if recent else ""
    source = " (from reasoning)" if from_reasoning else ""
    LogUtils.print(
        f"\n\n{c['bold']}{c['green']}[cache_compact] accepted [COMPACT_SUMMARY]"
        f"{source} -> {before} to {len(new_msgs)} msgs{keep_info}{c['reset']}\n"
    )


def _compact_keep_assistant(
    app, state, assistant_msg, keep_percent=0, from_reasoning=False
):
    """Compact old messages but keep the assistant message (with tool_calls) intact."""
    messages = app.message_history.get_messages()
    basis = _basis_tokens(app, messages)
    system_msg = (
        messages[0] if messages and messages[0].get("role") == "system" else None
    )
    recent = []
    if keep_percent > 0 and len(messages) > 2:
        # Messages between system and the assistant summary
        idx = -1
        for i, m in enumerate(messages):
            if m is assistant_msg:
                idx = i
                break
        if idx > 1:
            candidates = [
                m for m in messages[1:idx] if not _is_compaction_request(m)
            ]
            recent = _select_recent_by_percent(
                candidates, keep_percent, Config.context_size()
            )
    prefix = [system_msg] if system_msg else []
    # Normalize assistant message: [COMPACT_SUMMARY] → [SUMMARY] for internal storage
    normalized = dict(assistant_msg)
    raw = _content_str(normalized.get("content", ""))
    raw = _strip_before_tag(raw)
    m = _RE_COMPACT_TAG_LEADING.match(raw)
    if m:
        normalized["content"] = _cap_summary(SUMMARY_TAG + raw[m.end(1):], basis)
    else:
        normalized["content"] = _cap_summary(raw, basis)
    new_msgs = prefix + recent + [normalized]
    before = len(messages)
    app.message_history.set_messages(new_msgs)
    app.message_history.prune_old_summaries()
    app.message_history.increment_compaction_count()
    _finish_compaction(app, state)
    c = Config.colors
    keep_info = f", kept {len(recent)} recent" if recent else ""
    source = " (from reasoning)" if from_reasoning else ""
    LogUtils.print(
        f"\n\n{c['bold']}{c['green']}[cache_compact] accepted [COMPACT_SUMMARY]"
        f"{source} (with tool_calls) -> {before} to {len(new_msgs)} msgs"
        f"{keep_info}{c['reset']}\n"
    )


def create_plugin(ctx):
    app = ctx.app

    cfg = {
        "threshold": int(os.environ.get("CACHE_COMPACT_THRESHOLD", "65")),
        "keep_percent": int(os.environ.get("CACHE_COMPACT_KEEP_PERCENT", "15")),
        "autofire_max": int(os.environ.get("CACHE_COMPACT_AUTOFIRE_MAX", "2")),
        "stream_suppress": env_bool("CACHE_COMPACT_STREAM_SUPPRESS", False),
    }

    # auto_fires: immediate turns already fired in this compaction cycle
    # auto_active: the pending compaction turn was fired by us (no continuation)
    state = {"cont_prompt": False, "remind_count": 0,
             "auto_fires": 0, "auto_active": False,
             "stream_suppressed": False, "stream_content": "",
             "stream_chars": 0, "stream_last_status": 0}

    def _context_pct():
        current = app.stats.current_prompt_size or 0
        max_size = Config.context_size()
        return (current / max_size * 100) if max_size else 0

    def _on_after_compaction():
        """Any compaction (compact_strategy, core auto-compact, /compact)
        fulfilled context pressure. Remove all [NUDGE:COMPACTION] reminders —
        they are stale: the AI may comply and re-compact. Also guard like our
        own _compact: a summary in response to a stale reminder is refused and
        dropped, and the next normal reply clears the guard without injecting."""
        clear_nudges(app, "COMPACTION")
        state["cont_prompt"] = True
        state["remind_count"] = 0  # compaction fulfilled — fresh escalation cycle
        state["auto_fires"] = 0  # fresh auto-fire budget
        state["auto_active"] = False

    def _on_before_user_prompt():
        """Fired right after an AI turn, before the session blocks for input.

        If the AI ended past the threshold, convert the pending history nudge
        into an IMMEDIATE automatic turn. Waiting for the user to come back
        (minutes later) means the provider cache has expired, so the same
        compaction is paid at full context price instead of the cached one.
        Bounded by autofire_max so an AI that ignores the demand cannot spin.
        """
        if cfg["threshold"] <= 0 or cfg["autofire_max"] <= 0:
            return
        # Never clobber a prompt another plugin already queued.
        if getattr(app, "has_next_prompt", lambda: False)():
            return
        if state["auto_fires"] >= cfg["autofire_max"]:
            return
        if _context_pct() < cfg["threshold"]:
            return
        clear_nudges(app, "COMPACTION")
        msgs = app.message_history.get_messages()
        if not msgs or msgs[-1].get("role") != "assistant":
            return  # no completed AI turn to follow
        state["auto_fires"] += 1
        state["remind_count"] += 1
        state["cont_prompt"] = False  # new compaction cycle — reset loop guard
        state["auto_active"] = True
        app.set_next_prompt(
            _autofire_instruction(state["remind_count"], _basis_tokens(app))
        )
        if os.environ.get("CACHE_COMPACT_DEBUG"):
            c = Config.colors
            LogUtils.print(
                f"{c['bold']}{c['cyan']}[cache_compact] {_context_pct():.0f}% context "
                f"-> compaction fired now, hot cache "
                f"(demand #{state['remind_count']}){c['reset']}"
            )

    def _on_system_prompt_append():
        if cfg["threshold"] > 0:
            return PASSIVE_INSTRUCTION
        return None

    def _on_empty_assistant_message(reasoning_content=None, reasoning_field=None,
                                    thinking_signature=None):
        """Accept a summary that the provider returned only in reasoning.

        Empty-reply handling runs before an assistant history message exists, so
        the normal promotion path cannot see this response. Add the promoted
        message here; add_assistant_message invokes the normal cache hook.
        """
        if cfg["threshold"] <= 0:
            return None
        reasoning = "\n".join(
            part for part in (reasoning_content or "", reasoning_field or "") if part
        )
        tag = _find_compact_tag(reasoning)
        if tag == -1:
            return None

        message = {"content": reasoning[tag:]}
        if thinking_signature:
            message["thinking_signature"] = thinking_signature
        app.message_history.add_assistant_message(message)
        return True

    def _on_assistant_message_added(message):
        """after_assistant_message_added hook - detect [COMPACT_SUMMARY] tag."""
        if cfg["threshold"] <= 0:
            return
        content = _content_str(message.get("content", ""))
        is_summary = content and _is_summary_first_printable(content)
        from_reasoning = False
        if not is_summary:
            reasoning = _reasoning_tag_text(message)
            if reasoning:
                promoted = reasoning[_find_compact_tag(reasoning):]
                if content:
                    promoted += "\n\n" + content
                message["content"] = promoted
                for field in _reasoning_fields():
                    message.pop(field, None)
                content = promoted
                is_summary = True
                from_reasoning = True
                c = Config.colors
                LogUtils.print(
                    f"\n{c['bold']}{c['brightYellow']}[cache_compact]{c['reset']} "
                    f"summary found in reasoning field (show-reasoning may be "
                    f"off) — promoted to visible content:\n{promoted}"
                )
        if is_summary:
            if state["cont_prompt"]:
                # Summary right after a fulfilled compaction = AI re-compacting
                # in response to the continuation prompt (14->13->... loop).
                # Refuse and drop the junk message. Guard stays set: a stale
                # reminder compliance or empty-retry must not unlock a fresh
                # injection cycle — only a real (non-summary) reply clears it.
                if not message.get("tool_calls"):
                    msgs = app.message_history.get_messages()
                    if msgs and msgs[-1] is message:
                        app.message_history.set_messages(msgs[:-1])
                return
            if message.get("tool_calls"):
                _compact_keep_assistant(
                    app, state, message, cfg["keep_percent"], from_reasoning
                )
            else:
                _compact(
                    app.message_history.get_messages(), app, state,
                    cfg["keep_percent"], from_reasoning
                )
        else:
            if state["cont_prompt"]:
                # Continuation turn after a fulfilled compaction — done. Clear
                # the guard so future compactions still work. Do NOT inject:
                # context was just compacted, and re-injecting would re-request
                # a compaction the AI already fulfilled.
                state["cont_prompt"] = False
                return

            # Inject a standalone request when context is past threshold.
            # Fires per assistant reply — covers user turns and tool loops alike.
            # No stand-down: the AI must comply.
            current = app.stats.current_prompt_size or 0
            max_size = Config.context_size()
            pct = (current / max_size * 100) if max_size else 0

            if pct < cfg["threshold"]:
                return

            state["remind_count"] += 1
            add_nudge(
                app, "COMPACTION",
                _force_compact_instruction(
                    state["remind_count"], _basis_tokens(app)
                ),
                user_voice=True,
            )
            state["cont_prompt"] = False  # new compaction cycle — reset loop guard
            if os.environ.get("CACHE_COMPACT_DEBUG"):
                c = Config.colors
                LogUtils.print(
                    f"{c['bold']}{c['cyan']}[cache_compact] {pct:.0f}% context "
                    f"-> injected compaction request "
                    f"(demand #{state['remind_count']}){c['reset']}"
                )

    def _on_ccr_command(args: str) -> str:
        """ccr - manual compaction request: inject the forced instruction now."""
        c = Config.colors
        if cfg["threshold"] <= 0:
            return (
                f"{c['brightYellow']}[ccr] cache_compact is disabled "
                f"(CACHE_COMPACT_THRESHOLD=0) — no request to make.{c['reset']}"
            )
        current = app.stats.current_prompt_size or 0
        max_size = Config.context_size()
        pct = (current / max_size * 100) if max_size else 0
        # One request only: drop any pending (threshold-injected) reminder first.
        clear_nudges(app, "COMPACTION")
        add_nudge(
            app, "COMPACTION", _user_compact_instruction(_basis_tokens(app))
        )
        # A summary asked for right after a fulfilled compaction would otherwise
        # be refused as re-compaction junk — the guard is the caller's intent now.
        state["cont_prompt"] = False
        state["remind_count"] = 0  # /ccr starts a fresh cycle
        state["auto_active"] = False  # explicit request -> normal continuation
        return (
            f"{c['bold']}[ccr] compaction requested{c['reset']} "
            f"({pct:.0f}% of context) — the AI must reply with [COMPACT_SUMMARY] "
            f"on its next turn."
        )

    def _on_cache_compact_command(args: str) -> str:
        """Control cache_compact live summary output at runtime."""
        c = Config.colors
        parts = (args or "").strip().lower().split()

        def _output_state() -> str:
            if cfg["stream_suppress"]:
                return f"{c['dim']}off (summary output suppressed){c['reset']}"
            return f"{c['brightGreen']}on (summary streams live){c['reset']}"

        if not parts or parts[0] in ("status", "help"):
            return (
                f"{c['bold']}[cache-compact]{c['reset']} output: {_output_state()}\n"
                f"Usage: /cache-compact output on|off|status | summary"
            )
        if parts[0] == "summary":
            try:
                msgs = app.message_history.get_messages()
            except Exception:
                msgs = []
            for msg in reversed(msgs or []):
                if msg.get("role") != "assistant":
                    continue
                text = _content_str(msg.get("content", "")).strip()
                if text.startswith(SUMMARY_TAG) or text.startswith(COMPACT_TAG):
                    return (
                        f"{c['bold']}[cache-compact] last summary{c['reset']}\n"
                        f"{text}"
                    )
            return (
                f"{c['brightYellow']}[cache-compact] no summary in history "
                f"(no compaction yet).{c['reset']}"
            )
        if parts[0] == "output" and len(parts) == 1:
            return f"{c['bold']}[cache-compact]{c['reset']} output: {_output_state()}"
        if parts[0] == "output":
            sub = parts[1]
        else:
            sub = parts[0]
        if sub in ("on", "1", "true"):
            cfg["stream_suppress"] = False
            return (
                f"{c['bold']}[cache-compact]{c['reset']} summary output: "
                f"{_output_state()}"
            )
        if sub in ("off", "0", "false"):
            cfg["stream_suppress"] = True
            return (
                f"{c['bold']}[cache-compact]{c['reset']} summary output: "
                f"{_output_state()}"
            )
        return (
            f"Unknown command: {args.strip()}\n"
            f"Usage: /cache-compact output on|off|status | summary"
        )

    def _on_info(sub: str) -> None:
        if sub == "config":
            c = Config.colors
            enabled = cfg["threshold"] > 0
            print(
                f"{c['bold']}cache_compact:{c['reset']} {'enabled' if enabled else 'disabled'}"
            )
            if enabled:
                print(
                    f"  threshold: {cfg['threshold']}%  keep: {cfg['keep_percent']}%  "
                    f"autofire: {cfg['autofire_max']}  mode: force  cmd: /ccr"
                )

    def _on_stream_start():
        state["stream_suppressed"] = False
        state["stream_content"] = ""
        state["stream_chars"] = 0
        state["stream_last_status"] = 0

    def _print_stream_status(prefix):
        chars = state["stream_chars"]
        tokens = chars // 4
        c = Config.colors
        LogUtils.print(
            f"\n{c['dim']}[cache_compact] {prefix}: {chars} chars "
            f"(~{tokens} tokens){c['reset']}"
        )

    def _on_stream_display(channel, text):
        """Hide live summary output after a genuine [COMPACT_SUMMARY] tag."""
        if (cfg["threshold"] <= 0 or not cfg["stream_suppress"]
                or channel != "content"):
            return False
        if state["stream_suppressed"]:
            state["stream_chars"] += len(text)
            if state["stream_chars"] - state["stream_last_status"] >= 16000:
                state["stream_last_status"] = state["stream_chars"]
                _print_stream_status("summary streaming")
            return True
        state["stream_content"] += text
        if _find_compact_tag(state["stream_content"]) == -1:
            return False
        state["stream_suppressed"] = True
        state["stream_chars"] = len(state["stream_content"])
        state["stream_last_status"] = state["stream_chars"]
        state["stream_content"] = ""
        _print_stream_status("summary detected — live output suppressed")
        return True

    ctx.register_hook("on_stream_start", _on_stream_start)
    ctx.register_hook("on_stream_display", _on_stream_display)
    ctx.register_hook("on_info", _on_info)
    ctx.register_hook("after_compaction", _on_after_compaction)
    ctx.register_hook("before_user_prompt", _on_before_user_prompt)
    ctx.register_hook("on_system_prompt_append", _on_system_prompt_append)
    ctx.register_hook("on_empty_assistant_message", _on_empty_assistant_message)
    ctx.register_hook("after_assistant_message_added", _on_assistant_message_added)

    ctx.register_command(
        "ccr",
        _on_ccr_command,
        "Request a compaction summary now (injects the forced instruction)",
    )
    ctx.register_command(
        "cache-compact",
        _on_cache_compact_command,
        "Cache compaction controls: output on|off|status | summary (print last summary)",
    )

    if Config.debug():
        enabled = cfg["threshold"] > 0
        LogUtils.print(
            f"[+] cache_compact plugin loaded ({'enabled' if enabled else 'disabled'})"
        )
        if enabled:
            LogUtils.print(
                f"  - threshold: {cfg['threshold']}%  keep: {cfg['keep_percent']}%  "
                f"autofire: {cfg['autofire_max']}  mode: force"
            )

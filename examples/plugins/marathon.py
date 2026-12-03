"""
Marathon plugin - a long-horizon harness the AI puts on itself.

The metaphor is deliberate: a horse does not get extra willpower, it gets tack.
The AI cannot stay focused for hours and cannot grade its own work, so the
plugin owns those two things instead of asking the model for them.

Flow:
  1. The AI (or the user, in words the AI acts on) decides the task is bigger
     than one context and calls `harness action=on`. That call is the
     surrender: from then on the plugin decides when the context is wiped and
     whether a unit actually passed.
  2. The plugin runs the plan one unit at a time. Before each unit it clears
     the conversation and injects a short fixed-shape feed: contract,
     position, unit, standards, prior work, protocol. Nothing else.
  3. The AI works in that fresh context and ends with a marker. The marker is
     a request to stop, never a verdict: the plugin re-runs the unit's check
     commands itself, writes the verdict to the ledger, and moves on.
  4. A blocked unit is recorded and skipped. Two consecutive blocks stop the
     run, because that is the plan being wrong, not one unit being hard.

State on disk (never in the AI's memory, which is prunable):
  .aicoder/marathon/enabled           project switch, off unless written
  .aicoder/marathon/plan.json          draft written by the AI
  .aicoder/marathon/plan.frozen.json   immutable copy taken when the run starts
  .aicoder/marathon/ledger.jsonl       append-only, written only by the plugin
  .aicoder/marathon/units/<id>/note.md half plugin facts, half AI hypothesis

The plugin is off by default: while off it registers no tool, so it costs the
prompt nothing and cannot be called. The user turns it on with /marathon
enable (or AICODER_MARATHON=on); turning it on is a user decision, arming a run
is the AI's.

The plugin never trusts prose. Every "done" costs a command run and an exit
code, and every statement in the report comes from the ledger.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from aicoder.core.config import Config
from aicoder.utils.log import LogUtils


# Resolve at load time: the AI's working directory is the project root, and an
# absolute path keeps the feed free of ambiguous relative paths.
MARATHON_DIR = os.path.abspath(os.environ.get("AICODER_MARATHON_DIR", ".aicoder/marathon"))
PROJECT_ROOT = os.getcwd()

PLAN_FILE = os.path.join(MARATHON_DIR, "plan.json")
FROZEN_FILE = os.path.join(MARATHON_DIR, "plan.frozen.json")
LEDGER_FILE = os.path.join(MARATHON_DIR, "ledger.jsonl")
UNITS_DIR = os.path.join(MARATHON_DIR, "units")
ENABLED_FILE = os.path.join(MARATHON_DIR, "enabled")

MARKER_DONE = "[MARATHON:FINISHED_TASK]"
MARKER_BLOCKED = "[MARATHON:BLOCKED]"

MAX_UNITS = 200
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_MAX_TURNS = 40
DEFAULT_CHECK_TIMEOUT = 300
DEFAULT_NO_PROGRESS_LIMIT = 3
DEFAULT_BUDGET_MINUTES = 480

# A check command that cannot fail is worse than no check: it manufactures
# confidence. These patterns are rejected at plan time.
BANNED_CHECK_PATTERNS = [
    (r"^\s*(true|:)\s*$", "always succeeds"),
    (r"^\s*exit\s+0\s*$", "always succeeds"),
    (r"\|\|\s*true\b", "swallows failures"),
    (r";\s*true\s*$", "swallows failures"),
    (r"--no-verify\b", "skips repository hooks"),
    (r"\bnote\.md\b", "checks the note instead of the artifact"),
    (r"\.aicoder/marathon", "checks the harness instead of the artifact"),
    (r"\bpytest\b[^|]*\s-k\s+($|\"\"|'')", "selects nothing"),
]

SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

NOTE_SECTIONS = ("## Tried", "## Next step")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tail(text: str, limit: int = 800) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


class PlanError(Exception):
    """Raised when the plan written by the AI cannot be executed safely."""


def load_plan(path: str) -> Dict[str, Any]:
    if not os.path.isfile(path):
        raise PlanError(f"No plan at {path}. Write it first, then arm again.")
    with open(path, "r", encoding="utf-8") as handle:
        try:
            plan = json.load(handle)
        except json.JSONDecodeError as exc:
            raise PlanError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(plan, dict):
        raise PlanError("Plan must be a JSON object.")
    return plan


def validate_plan(plan: Dict[str, Any]) -> List[str]:
    """Static checks only. They catch lazy fakes, not clever ones."""
    errors: List[str] = []

    goal = plan.get("goal")
    if not isinstance(goal, str) or not goal.strip():
        errors.append("'goal' must be a non-empty string.")

    units = plan.get("units")
    if not isinstance(units, list) or not units:
        return errors + ["'units' must be a non-empty list."]
    if len(units) > MAX_UNITS:
        errors.append(f"'units' has {len(units)} entries, limit is {MAX_UNITS}.")

    ids: List[str] = []
    for index, unit in enumerate(units):
        label = f"units[{index}]"
        if not isinstance(unit, dict):
            errors.append(f"{label} must be an object.")
            continue

        unit_id = unit.get("id")
        if not isinstance(unit_id, str) or not SAFE_ID.match(unit_id):
            errors.append(f"{label}.id must match [A-Za-z0-9][A-Za-z0-9._-]* (got {unit_id!r}).")
        else:
            if unit_id in ids:
                errors.append(f"{label}.id {unit_id!r} is duplicated.")
            ids.append(unit_id)

        if not isinstance(unit.get("title"), str) or not unit["title"].strip():
            errors.append(f"{label}.title must be a non-empty string.")

        scope = unit.get("scope")
        if not isinstance(scope, list) or not scope or not all(isinstance(p, str) and p.strip() for p in scope):
            errors.append(f"{label}.scope must be a non-empty list of paths.")

        acceptance = unit.get("acceptance")
        if not isinstance(acceptance, list) or not acceptance or not all(isinstance(a, str) and a.strip() for a in acceptance):
            errors.append(f"{label}.acceptance must be a non-empty list of observable criteria.")

        checks = unit.get("checks")
        if not isinstance(checks, list) or not checks:
            errors.append(f"{label}.checks must be a non-empty list of shell commands.")
            continue
        for check in checks:
            if not isinstance(check, str) or not check.strip():
                errors.append(f"{label}.checks contains an empty command.")
                continue
            for pattern, reason in BANNED_CHECK_PATTERNS:
                if re.search(pattern, check):
                    errors.append(f"{label} check {check!r} rejected: {reason}.")

        deps = unit.get("depends_on", [])
        if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
            errors.append(f"{label}.depends_on must be a list of unit ids.")

    known = set(ids)
    for index, unit in enumerate(units):
        if not isinstance(unit, dict):
            continue
        for dep in unit.get("depends_on", []) or []:
            if dep not in known:
                errors.append(f"units[{index}] depends on unknown unit {dep!r}.")
            if dep == unit.get("id"):
                errors.append(f"units[{index}] depends on itself.")

    errors.extend(_find_cycles(units, ids))
    return errors


def _find_cycles(units: List[Dict[str, Any]], ids: List[str]) -> List[str]:
    edges = {}
    for unit in units:
        if isinstance(unit, dict) and isinstance(unit.get("id"), str):
            edges[unit["id"]] = [d for d in (unit.get("depends_on") or []) if isinstance(d, str)]

    state: Dict[str, int] = {}
    stack: List[str] = []
    errors: List[str] = []

    def visit(node: str) -> None:
        if state.get(node) == 2:
            return
        if state.get(node) == 1:
            cycle = " -> ".join(stack[stack.index(node):] + [node])
            errors.append(f"Dependency cycle: {cycle}.")
            return
        state[node] = 1
        stack.append(node)
        for nxt in edges.get(node, []):
            if nxt in edges:
                visit(nxt)
        stack.pop()
        state[node] = 2

    for unit_id in ids:
        visit(unit_id)
    return errors


class Ledger:
    """Append-only record of what actually happened. The plugin is the only writer."""

    @staticmethod
    def append(event: Dict[str, Any]) -> None:
        os.makedirs(MARATHON_DIR, exist_ok=True)
        event = dict(event)
        event.setdefault("ts", _now())
        with open(LEDGER_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    @staticmethod
    def replay() -> List[Dict[str, Any]]:
        if not os.path.isfile(LEDGER_FILE):
            return []
        events: List[Dict[str, Any]] = []
        with open(LEDGER_FILE, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    # A torn line is a crash artefact, not a fact.
                    continue
        return events


TRUE_WORDS = {"1", "on", "true", "yes", "enable", "enabled"}
FALSE_WORDS = {"0", "off", "false", "no", "disable", "disabled"}


class MarathonSwitch:
    """Whether the harness tool exists at all.

    Off by default. A long-horizon harness nobody asked for still costs a tool
    definition in every prompt and invites the model to arm itself on tasks
    that one context handles fine. The switch is per project and survives
    restarts; AICODER_MARATHON (on/off) overrides it for the process.
    """

    enabled: bool = False
    source: str = "default (off)"

    @classmethod
    def _parse(cls, raw: str) -> Optional[bool]:
        raw = (raw or "").strip().lower()
        if raw in TRUE_WORDS:
            return True
        if raw in FALSE_WORDS:
            return False
        return None

    @classmethod
    def load(cls) -> bool:
        env = cls._parse(os.environ.get("AICODER_MARATHON", ""))
        if env is not None:
            cls.enabled, cls.source = env, "AICODER_MARATHON"
            return env
        try:
            with open(ENABLED_FILE, "r", encoding="utf-8") as handle:
                stored = cls._parse(handle.read())
        except OSError:
            stored = None
        if stored is not None:
            cls.enabled, cls.source = stored, ENABLED_FILE
            return stored
        cls.enabled, cls.source = False, "default (off)"
        return False

    @classmethod
    def save(cls, value: bool) -> None:
        os.makedirs(MARATHON_DIR, exist_ok=True)
        with open(ENABLED_FILE, "w", encoding="utf-8") as handle:
            handle.write("on\n" if value else "off\n")
        cls.enabled = value
        cls.source = ENABLED_FILE


class MarathonService:
    """Driver state. Everything needed to resume lives in the ledger."""

    active: bool = False
    plan: Optional[Dict[str, Any]] = None
    current: Optional[str] = None
    attempts: Dict[str, int] = {}
    verdicts: Dict[str, str] = {}
    evidence: Dict[str, str] = {}
    turns: int = 0
    consecutive_blocks: int = 0
    units_since_pass: int = 0
    pending_start: bool = False
    resume_needed: bool = False
    started_at: Optional[str] = None
    stop_reason: Optional[str] = None

    # ------------------------------------------------------------------ state

    @classmethod
    def reset(cls) -> None:
        cls.active = False
        cls.plan = None
        cls.current = None
        cls.attempts = {}
        cls.verdicts = {}
        cls.evidence = {}
        cls.turns = 0
        cls.consecutive_blocks = 0
        cls.units_since_pass = 0
        cls.pending_start = False
        cls.resume_needed = False
        cls.started_at = None
        cls.stop_reason = None

    @classmethod
    def setting(cls, key: str, default: Any) -> Any:
        if not cls.plan:
            return default
        value = cls.plan.get(key)
        return default if value is None else value

    @classmethod
    def units(cls) -> List[Dict[str, Any]]:
        if not cls.plan:
            return []
        return [u for u in cls.plan.get("units", []) if isinstance(u, dict)]

    @classmethod
    def unit(cls, unit_id: str) -> Optional[Dict[str, Any]]:
        for unit in cls.units():
            if unit.get("id") == unit_id:
                return unit
        return None

    @classmethod
    def arm(cls, goal: Optional[str], budget_minutes: Optional[int]) -> str:
        plan = load_plan(PLAN_FILE)
        errors = validate_plan(plan)
        if errors:
            detail = "\n".join(f"  - {e}" for e in errors[:12])
            raise PlanError(f"Plan rejected ({len(errors)} problem(s)):\n{detail}")

        if goal:
            plan["goal"] = goal
        plan.setdefault("standards", "")

        with open(FROZEN_FILE, "w", encoding="utf-8") as handle:
            json.dump(plan, handle, indent=2, ensure_ascii=False)

        cls.reset()
        cls.active = True
        cls.plan = plan
        cls.pending_start = True
        cls.started_at = _now()

        Ledger.append({
            "t": "arm",
            "goal": plan.get("goal"),
            "units": len(cls.units()),
            "budget_minutes": budget_minutes or DEFAULT_BUDGET_MINUTES,
            "plan_sha256": _sha256(json.dumps(plan, sort_keys=True)),
        })

        return (
            f"Harness armed: {len(cls.units())} units, budget "
            f"{budget_minutes or DEFAULT_BUDGET_MINUTES} min.\n"
            "Stop now. End your turn with no further tool calls and say nothing about the plan: "
            "the driver wipes this conversation and hands you unit 1 in a fresh context. "
            "Anything you learned here that the units need must be in the plan's standards or in the unit entries."
        )

    @classmethod
    def disarm(cls, reason: str) -> str:
        if not cls.active:
            return "Harness is not running."
        Ledger.append({"t": "disarm", "reason": reason})
        summary = cls.report()
        cls.reset()
        return summary

    @classmethod
    def clear_state(cls) -> str:
        """Delete the run's data from disk. The switch is not run data.

        `disarm` closes a run but leaves the plan, the frozen copy, the ledger and
        the per-unit notes behind, and `arm` appends to the same ledger instead of
        starting a new one. Starting a genuinely separate job therefore needs a
        wipe, otherwise old verdicts and old events sit in the next run's history.
        """
        stopped = ""
        if cls.active:
            cls.disarm("cleared by user")
            stopped = " Active run stopped first."

        removed: List[str] = []
        for path in (LEDGER_FILE, FROZEN_FILE, PLAN_FILE):
            try:
                os.remove(path)
            except FileNotFoundError:
                continue
            except OSError as exc:
                LogUtils.warning(f"[marathon] could not remove {path}: {exc}")
                continue
            removed.append(os.path.basename(path))

        if os.path.isdir(UNITS_DIR):
            for name in sorted(os.listdir(UNITS_DIR)):
                path = os.path.join(UNITS_DIR, name)
                if not path.startswith(UNITS_DIR + os.sep):
                    continue  # never step outside the units directory
                try:
                    if os.path.isdir(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
                except OSError as exc:
                    LogUtils.warning(f"[marathon] could not remove {path}: {exc}")
                    continue
                removed.append(f"units/{name}")

        cls.reset()
        detail = ", ".join(removed) if removed else "nothing was on disk"
        return (
            f"Marathon data cleared ({detail}).{stopped}\n"
            "The switch and the /marathon command are untouched: the tool still "
            "exists and the AI needs a fresh plan.json before it can arm again."
        )

    @classmethod
    def restore(cls) -> None:
        """Re-derive state from the ledger after a crash or a restart."""
        events = Ledger.replay()
        if not events:
            return

        armed = False
        for event in events:
            kind = event.get("t")
            if kind == "arm":
                armed = True
                cls.started_at = event.get("ts")
            elif kind == "disarm" or kind == "stop":
                armed = False
            elif kind == "verdict":
                unit_id = event.get("unit")
                if unit_id:
                    cls.verdicts[unit_id] = event.get("verdict", "fail")
            elif kind == "blocked":
                unit_id = event.get("unit")
                if unit_id:
                    cls.verdicts[unit_id] = "blocked"
            elif kind == "unit_start":
                unit_id = event.get("unit")
                if unit_id:
                    cls.attempts[unit_id] = int(event.get("attempt", 1))

        if not armed:
            return

        plan = load_plan(FROZEN_FILE)
        cls.active = True
        cls.plan = plan
        cls.current = None
        cls.resume_needed = True

    # ------------------------------------------------------------- note files

    @staticmethod
    def note_path(unit_id: str) -> str:
        return os.path.join(UNITS_DIR, unit_id, "note.md")

    @classmethod
    def ensure_note(cls, unit: Dict[str, Any]) -> None:
        """Write the driver half of the note. The AI fills the rest."""
        path = cls.note_path(unit["id"])
        os.makedirs(os.path.dirname(path), exist_ok=True)
        checks = "\n".join(f"  - `{c}`" for c in unit.get("checks", []))
        body = (
            f"# Unit {unit['id']}: {unit.get('title', '')}\n\n"
            f"## Driver facts\n"
            f"- started: {_now()}\n"
            f"- attempt: {cls.attempts.get(unit['id'], 1)}\n"
            f"- done checks (the driver re-runs these):\n{checks}\n\n"
            f"## Tried\n\n\n"
            f"## Blocked on\nnone\n\n"
            f"## Next step\n\n"
        )
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)

    @classmethod
    def check_note(cls, unit: Dict[str, Any]) -> Tuple[bool, str]:
        path = cls.note_path(unit["id"])
        if not os.path.isfile(path):
            return False, f"note missing at {path}"
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()

        for section in NOTE_SECTIONS:
            index = text.find(section)
            if index < 0:
                return False, f"note has no '{section}' section"
            remainder = text[index + len(section):]
            # Cut at the next heading, then demand real content.
            for stop in ("\n## ", "\n# "):
                cut = remainder.find(stop)
                if cut >= 0:
                    remainder = remainder[:cut]
            if len(remainder.strip()) < 3:
                return False, f"note section '{section}' is empty"

        return True, ""

    # ----------------------------------------------------------------- checks

    @classmethod
    def run_checks(cls, unit: Dict[str, Any]) -> Tuple[bool, List[Dict[str, Any]], str]:
        timeout = int(cls.setting("check_timeout", DEFAULT_CHECK_TIMEOUT))
        env = dict(os.environ)
        env["AICODER_MARATHON_UNIT"] = unit["id"]

        results: List[Dict[str, Any]] = []
        ok = True
        for command in unit.get("checks", []):
            entry: Dict[str, Any] = {"cmd": command}
            try:
                completed = subprocess.run(
                    command,
                    shell=True,
                    cwd=PROJECT_ROOT,
                    timeout=timeout,
                    capture_output=True,
                    text=True,
                    env=env,
                )
                entry["exit"] = completed.returncode
                entry["out"] = _tail((completed.stdout or "") + (completed.stderr or ""))
                if completed.returncode != 0:
                    ok = False
            except subprocess.TimeoutExpired:
                entry["exit"] = "timeout"
                entry["out"] = f"no exit within {timeout}s"
                ok = False
            except Exception as exc:  # noqa: BLE001 - a broken check must fail the unit
                entry["exit"] = "error"
                entry["out"] = str(exc)
                ok = False
            results.append(entry)
            Ledger.append({"t": "check", "unit": unit["id"], **entry})

        failures = [r for r in results if r.get("exit") != 0]
        summary = "\n".join(
            f"- `{r['cmd']}` -> {r['exit']}\n  {_tail(r.get('out', ''), 300)}" for r in failures
        )
        return ok, results, summary

    # ------------------------------------------------------------------- feed

    @classmethod
    def build_feed(cls, unit: Dict[str, Any], position: int, total: int) -> str:
        standards = (cls.plan or {}).get("standards", "") or "(none declared)"
        checks = "\n".join(f"    {c}" for c in unit.get("checks", []))
        acceptance = "\n".join(f"  - {a}" for a in unit.get("acceptance", []))
        scope = ", ".join(unit.get("scope", []))
        deps = ", ".join(unit.get("depends_on", []) or []) or "none"
        note_path = cls.note_path(unit["id"])

        prior_blocks = []
        for dep_id in unit.get("depends_on", []) or []:
            prior_blocks.append(cls._note_digest(dep_id, f"dependency {dep_id}"))
        previous = cls._previous_finished()
        if previous and previous != unit["id"] and previous not in (unit.get("depends_on") or []):
            prior_blocks.append(cls._note_digest(previous, "previous unit"))
        if not prior_blocks:
            prior_blocks.append("(nothing yet - this is the first unit)")

        evidence = cls.evidence.get(unit["id"])
        if evidence:
            prior_blocks.append(
                "FAILED ATTEMPT on this same unit - the driver ran the checks and they failed:\n"
                f"{evidence}\n"
                "The previous approach did not work. Repeating it will produce the same verdict."
            )

        return (
            f"[MARATHON FEED]\n"
            f"JOB: {cls.plan.get('goal', '')}\n\n"
            f"## 1 CONTRACT (fixed, identical every unit)\n"
            f"- Work on exactly ONE unit: the one in block 3. Do not start the next one.\n"
            f"- Write files only under this unit's scope paths.\n"
            f"- Before you stop, finish the note at {note_path}: fill '## Tried' and '## Next step'\n"
            f"  with what you did and what the next pass should do first.\n"
            f"- End your turn with exactly one marker on its own line, no code fence around it:\n"
            f"    {MARKER_DONE}   when you believe the unit is done\n"
            f"    {MARKER_BLOCKED} <one line why>   only when you are truly stuck\n"
            f"- Your marker is a request, not a verdict: the driver re-runs the checks itself.\n"
            f"- No note means the marker is ignored and the attempt burns.\n\n"
            f"## 2 POSITION\n"
            f"unit {position} of {total}. You do not see the other units, and you do not need to.\n\n"
            f"## 3 UNIT {unit['id']} - {unit.get('title', '')}\n"
            f"scope paths: {scope}\n"
            f"depends on: {deps}\n"
            f"acceptance:\n{acceptance}\n"
            f"done checks (the driver runs these verbatim, and so should you before claiming done):\n"
            f"{checks}\n\n"
            f"## 4 STANDARDS (frozen for the whole run)\n"
            f"{standards}\n\n"
            f"## 5 PRIOR WORK\n"
            + "\n\n".join(prior_blocks) +
            "\n\n"
            f"## 6 PROTOCOL\n"
            f"1. Read block 5, then look at the real files before changing them.\n"
            f"2. Do the unit. Run the done checks yourself.\n"
            f"3. Write the note.\n"
            f"4. Print the marker alone on its last line.\n"
        )

    @classmethod
    def _note_digest(cls, unit_id: str, label: str) -> str:
        path = cls.note_path(unit_id)
        if not os.path.isfile(path):
            return f"{label}: no note on disk."
        with open(path, "r", encoding="utf-8") as handle:
            lines = [ln for ln in handle.read().splitlines() if ln.strip()]
        return f"{label}:\n" + "\n".join(lines[:14])

    @classmethod
    def _previous_finished(cls) -> Optional[str]:
        finished = [u["id"] for u in cls.units() if cls.verdicts.get(u["id"])]
        return finished[-1] if finished else None

    # -------------------------------------------------------------- advancing

    @classmethod
    def next_unit(cls) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        """Return the next runnable unit, or the reason there is none."""
        pending = [u for u in cls.units() if u["id"] not in cls.verdicts]

        # A unit whose dependency is blocked can never run: block it too.
        changed = True
        while changed:
            changed = False
            for unit in list(pending):
                for dep in unit.get("depends_on", []) or []:
                    if cls.verdicts.get(dep) == "blocked":
                        cls.verdicts[unit["id"]] = "blocked"
                        cls.evidence[unit["id"]] = f"dependency {dep} is blocked"
                        Ledger.append({
                            "t": "blocked",
                            "unit": unit["id"],
                            "reason": f"dependency {dep} is blocked",
                        })
                        pending.remove(unit)
                        changed = True
                        break

        if not pending:
            return None, "all units have a verdict"

        for unit in pending:
            deps = unit.get("depends_on", []) or []
            if all(cls.verdicts.get(dep) == "pass" for dep in deps):
                return unit, None

        return None, "remaining units are waiting on unfinished dependencies"

    @classmethod
    def start_unit(cls, unit: Dict[str, Any]) -> str:
        cls.current = unit["id"]
        cls.turns = 0
        cls.attempts[unit["id"]] = cls.attempts.get(unit["id"], 0) + 1
        cls.ensure_note(unit)
        Ledger.append({
            "t": "unit_start",
            "unit": unit["id"],
            "attempt": cls.attempts[unit["id"]],
        })

        position = [u["id"] for u in cls.units()].index(unit["id"]) + 1
        return cls.build_feed(unit, position, len(cls.units()))

    @classmethod
    def position(cls) -> Optional[str]:
        """Move to the next unit and return the feed for the main loop.

        The caller MUST return this string to the plugin system: it becomes
        app.set_next_prompt(), which the main loop feeds back as the next user
        message. Returning None means the run is over.
        """
        if not cls.active:
            return None
        unit, reason = cls.next_unit()
        if unit is None:
            cls.finish(reason or "no runnable unit")
            return None
        feed = cls.start_unit(unit)
        cls.pending_start = False
        cls.resume_needed = False
        return cls._inject(feed)

    # ---------------------------------------------------------------- verdict

    @classmethod
    def handle_done(cls, note_ok: bool, note_reason: str) -> Optional[str]:
        unit = cls.unit(cls.current) if cls.current else None
        if not unit:
            cls.finish("current unit vanished")
            return None

        if not note_ok:
            return cls._retry(unit, f"note rejected: {note_reason}")

        ok, results, summary = cls.run_checks(unit)
        if ok:
            cls.verdicts[unit["id"]] = "pass"
            cls.consecutive_blocks = 0
            cls.units_since_pass = 0
            cls.evidence.pop(unit["id"], None)
            Ledger.append({
                "t": "verdict",
                "unit": unit["id"],
                "verdict": "pass",
                "attempt": cls.attempts.get(unit["id"], 1),
            })
            cls._annotate_note(unit, "pass", "")
            return cls.position()

        return cls._retry(unit, summary or "checks failed")

    @classmethod
    def _retry(cls, unit: Dict[str, Any], why: str) -> Optional[str]:
        cls.evidence[unit["id"]] = why
        Ledger.append({
            "t": "verdict",
            "unit": unit["id"],
            "verdict": "fail",
            "reason": _tail(why, 400),
            "attempt": cls.attempts.get(unit["id"], 1),
        })
        cls._annotate_note(unit, "fail", why)

        limit = int(cls.setting("max_attempts", DEFAULT_MAX_ATTEMPTS))
        if cls.attempts.get(unit["id"], 1) >= limit:
            return cls.block(unit, f"{limit} attempts spent; last reason: {_tail(why, 200)}")

        LogUtils.warn(f"[marathon] unit {unit['id']} failed attempt {cls.attempts[unit['id']]}/{limit}")
        return cls.position()

    @classmethod
    def block(cls, unit: Dict[str, Any], reason: str) -> Optional[str]:
        cls.verdicts[unit["id"]] = "blocked"
        cls.consecutive_blocks += 1
        cls.units_since_pass += 1
        Ledger.append({"t": "blocked", "unit": unit["id"], "reason": _tail(reason, 400)})
        cls._annotate_note(unit, "blocked", reason)

        limit = int(cls.setting("no_progress_limit", DEFAULT_NO_PROGRESS_LIMIT))
        if cls.consecutive_blocks >= 2:
            cls.finish(f"two consecutive blocked units, last {unit['id']}: {_tail(reason, 160)}")
            return None
        if cls.units_since_pass >= limit:
            cls.finish(f"no unit passed in the last {cls.units_since_pass} units")
            return None

        LogUtils.warn(f"[marathon] unit {unit['id']} blocked and skipped: {_tail(reason, 120)}")
        return cls.position()

    @classmethod
    def _annotate_note(cls, unit: Dict[str, Any], verdict: str, detail: str) -> None:
        path = cls.note_path(unit["id"])
        if not os.path.isfile(path):
            return
        block = f"\n\n## Driver verdict ({_now()})\n- {verdict}\n"
        if detail:
            block += f"\n```\n{_tail(detail, 600)}\n```\n"
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(block)
        except OSError as exc:
            LogUtils.warn(f"[marathon] could not annotate note: {exc}")

    @classmethod
    def finish(cls, reason: str) -> None:
        # Set the reason first: the summary below prints it, and the ledger
        # entry is only the durable copy of the same fact.
        cls.stop_reason = reason
        summary = cls.report()
        Ledger.append({"t": "stop", "reason": reason})
        LogUtils.success(f"[marathon] run stopped: {reason}")
        for line in summary.splitlines():
            LogUtils.print(line)
        cls.reset()

    # --------------------------------------------------------------- reports

    @classmethod
    def replay_state(cls) -> Dict[str, Any]:
        """Rebuild the run from disk alone.

        Used after a stop or a restart: the in-process state is gone, but the
        frozen plan and the ledger still say exactly what happened.
        """
        state: Dict[str, Any] = {
            "plan": None,
            "verdicts": {},
            "evidence": {},
            "started_at": None,
            "stop_reason": None,
            "active": False,
        }
        try:
            state["plan"] = load_plan(FROZEN_FILE)
        except PlanError:
            return state

        for event in Ledger.replay():
            kind = event.get("t")
            if kind == "arm":
                state["active"] = True
                state["started_at"] = event.get("ts")
            elif kind in ("disarm", "stop"):
                state["active"] = False
                state["stop_reason"] = event.get("reason")
            elif kind == "verdict":
                unit_id = event.get("unit")
                if unit_id:
                    state["verdicts"][unit_id] = event.get("verdict", "fail")
                    if event.get("verdict") == "pass":
                        state["evidence"].pop(unit_id, None)
                    elif event.get("reason"):
                        state["evidence"][unit_id] = event["reason"]
            elif kind == "blocked":
                unit_id = event.get("unit")
                if unit_id:
                    state["verdicts"][unit_id] = "blocked"
                    state["evidence"][unit_id] = event.get("reason", "blocked")
        return state

    @staticmethod
    def format_report(plan, verdicts, evidence, started_at, stop_reason) -> str:
        units = [u for u in (plan or {}).get("units", []) if isinstance(u, dict)]
        passed = [u["id"] for u in units if verdicts.get(u["id"]) == "pass"]
        blocked = [u["id"] for u in units if verdicts.get(u["id"]) == "blocked"]
        pending = [u["id"] for u in units if u["id"] not in verdicts]
        # A retry does not get a verdict entry (it must stay runnable), so an
        # open failure is a unit the driver has evidence against but no verdict for.
        failed = [unit_id for unit_id in pending if unit_id in evidence]

        lines = [
            f"MARATHON report - {(plan or {}).get('goal', '')}",
            f"  units: {len(units)} total, {len(passed)} passed, {len(blocked)} blocked, "
            f"{len(failed)} open-failed, {len(pending)} never started",
            f"  started: {started_at or 'unknown'}",
        ]
        if stop_reason:
            lines.append(f"  stop reason: {stop_reason}")
        if blocked:
            lines.append("  blocked (skipped, needs a human):")
            for unit_id in blocked:
                lines.append(f"    {unit_id}: {_tail(evidence.get(unit_id, 'see ledger'), 160)}")
        if failed:
            lines.append("  open-failed (attempts remained):")
            for unit_id in failed:
                lines.append(f"    {unit_id}: {_tail(evidence.get(unit_id, 'see ledger'), 160)}")
        if pending:
            lines.append(f"  never started: {', '.join(pending[:12])}")
        lines.append(f"  ledger: {LEDGER_FILE}")
        return "\n".join(lines)

    @classmethod
    def report(cls) -> str:
        if cls.plan:
            return cls.format_report(
                cls.plan, cls.verdicts, cls.evidence, cls.started_at, cls.stop_reason
            )
        state = cls.replay_state()
        if not state["plan"]:
            return "No marathon run on disk. Nothing to report."
        return cls.format_report(
            state["plan"],
            state["verdicts"],
            state["evidence"],
            state["started_at"],
            state["stop_reason"],
        )

    @classmethod
    def status(cls) -> str:
        if not cls.active:
            state = cls.replay_state()
            if not state["plan"]:
                return "Harness is not running and no plan is on disk."
            tail = cls.format_report(
                state["plan"],
                state["verdicts"],
                state["evidence"],
                state["started_at"],
                state["stop_reason"],
            )
            return (
                "Harness is NOT running.\n"
                f"{tail}\n"
                "Call harness action=on to resume from this plan, or write a new plan first."
            )

        spend = _session_cost_hint()
        current = cls.current or "not started yet"
        return (
            f"MARATHON running - {cls.plan.get('goal', '')}\n"
            f"  current unit: {current} (attempt {cls.attempts.get(cls.current, 0)})\n"
            f"  passed: {sum(1 for v in cls.verdicts.values() if v == 'pass')}/{len(cls.units())}\n"
            f"  blocked: {sum(1 for v in cls.verdicts.values() if v == 'blocked')}\n"
            f"  turns on this unit: {cls.turns}\n"
            f"  started: {cls.started_at}"
            + (f"\n  session spend: ${spend:.4f}" if spend is not None else "")
        )

    # ---------------------------------------------------------------- engine

    @classmethod
    def _inject(cls, feed: str) -> Optional[str]:
        """Wipe the conversation and hand back the feed as the next user message.

        Do NOT also call message_history.add_user_message here: the main loop
        adds whatever we return (aicoder.py:250-263 -> add_user_input), so
        adding it ourselves duplicates the feed in history.
        """
        try:
            cls.app.message_history.clear()
        except Exception as exc:  # noqa: BLE001 - never leave the loop half-reset
            LogUtils.error(f"[marathon] context reset failed: {exc}")
            cls.finish("context reset failed")
            return None
        return feed

    app = None  # set by create_plugin


def _session_cost_hint() -> Optional[float]:
    """Best-effort read of the cost plugin's running total. Never a dependency."""
    for name, module in list(sys.modules.items()):
        if name.endswith("ai_cost") and hasattr(module, "_session_cost"):
            try:
                return float(getattr(module, "_session_cost"))
            except (TypeError, ValueError):
                return None
    return None


class MarathonHooks:
    """Everything the AI cannot be trusted to do for itself lives here."""

    def __init__(self, app):
        self.app = app
        MarathonService.app = app

    # -- AI-facing tool ---------------------------------------------------

    def tool(self, args: Dict[str, Any]) -> Dict[str, Any]:
        if not MarathonSwitch.enabled:
            return {
                "tool": "harness",
                "friendly": "Harness is disabled.",
                "detailed": (
                    "The marathon harness is switched off for this project, so this tool "
                    "should not exist. Ask the user to run /marathon enable."
                ),
            }

        action = (args or {}).get("action")

        if action == "on":
            try:
                message = MarathonService.arm(
                    goal=(args or {}).get("goal"),
                    budget_minutes=(args or {}).get("budget_minutes"),
                )
            except PlanError as exc:
                return {
                    "tool": "harness",
                    "friendly": "Plan rejected - not armed.",
                    "detailed": f"{exc}\n\nFix {PLAN_FILE} and call harness action=on again.",
                }
            LogUtils.success(f"[marathon] armed: {len(MarathonService.units())} units")
            return {"tool": "harness", "friendly": "Harness armed.", "detailed": message}

        if action == "status":
            return {"tool": "harness", "friendly": "Marathon status", "detailed": MarathonService.status()}

        if action == "off":
            reason = (args or {}).get("reason") or "disarmed by request"
            return {
                "tool": "harness",
                "friendly": "Harness off.",
                "detailed": MarathonService.disarm(reason),
            }

        return {
            "tool": "harness",
            "friendly": "Unknown action.",
            "detailed": "action must be one of: on, status, off",
        }

    # -- the loop ---------------------------------------------------------

    def after_ai_processing(self, has_tool_calls: bool) -> Optional[str]:
        if not MarathonSwitch.enabled or not MarathonService.active:
            return None

        if has_tool_calls:
            MarathonService.turns += 1
            limit = int(MarathonService.setting("max_turns", DEFAULT_MAX_TURNS))
            if MarathonService.turns > limit:
                unit = MarathonService.unit(MarathonService.current or "")
                if unit:
                    return MarathonService.block(unit, f"turn cap reached ({limit} turns in one attempt)")
                MarathonService.finish("turn cap reached with no current unit")
            return None

        if MarathonService.pending_start or MarathonService.resume_needed or not MarathonService.current:
            return MarathonService.position()

        text = self._last_assistant_text()
        if not text:
            return None

        if MARKER_DONE in text:
            return self._on_done()
        if MARKER_BLOCKED in text:
            return self._on_blocked(text)

        # No marker: the model talked instead of working or reporting.
        MarathonService.turns += 1
        unit = MarathonService.unit(MarathonService.current or "")
        if not unit:
            MarathonService.finish("no current unit")
            return None
        return MarathonService._retry(unit, "the turn ended with no [MARATHON:...] marker")

    def _on_done(self) -> Optional[str]:
        unit = MarathonService.unit(MarathonService.current or "")
        if not unit:
            MarathonService.finish("no current unit")
            return None
        note_ok, note_reason = MarathonService.check_note(unit)
        return MarathonService.handle_done(note_ok, note_reason)

    def _on_blocked(self, text: str) -> Optional[str]:
        unit = MarathonService.unit(MarathonService.current or "")
        if not unit:
            MarathonService.finish("no current unit")
            return None
        match = re.search(re.escape(MARKER_BLOCKED) + r"\s*(.*)", text)
        reason = (match.group(1).strip() if match else "") or "no reason given"
        return MarathonService.block(unit, reason)

    def _last_assistant_text(self) -> str:
        try:
            messages = self.app.message_history.get_messages()
        except Exception:  # noqa: BLE001
            return ""
        for message in reversed(messages):
            if message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return " ".join(
                    part.get("text", "") for part in content if isinstance(part, dict)
                )
        return ""


TOOL_DESCRIPTION = (
    "Long-horizon harness. Takes a multi-unit plan and drives it to completion across context "
    "resets: between units the conversation is wiped, the next unit's feed is rebuilt from the "
    "plan and that unit's note, and every unit is graded by running its own shell checks instead "
    "of trusting a report. Use it for work that will not finish within a single context. "
    "Arming is one-way: the driver takes over the loop and re-runs the checks itself, so a claim "
    "of done is only a request; action=off disarms and prints the report. Requires a plan at "
    f"{PLAN_FILE} shaped as "
    '{"goal": str, "standards": str, "max_attempts": int, "max_turns": int, "check_timeout": int, '
    '"no_progress_limit": int, "units": [{"id": str, "title": str, "scope": [str], '
    '"checks": [str], "acceptance": [str], "depends_on": [str]}]}. '
    "Each unit names the files in scope, writable acceptance criteria and shell checks that can "
    "fail (no true, exit 0, || true, --no-verify, and no checking the note itself). "
    "action=status reports position and blocked units."
)

SYSTEM_PROMPT_NOTE = (
    "\n\n## Long-horizon harness\n"
    "The `harness` tool is available in this session. It runs a multi-unit plan to completion "
    "across context resets, grading each unit by re-running its own shell checks. It applies to "
    "work that will not finish within a single context. Arming is one-way: the driver continues "
    "without further prompts until the plan is graded or stopped. Plan file: `" + PLAN_FILE + "`.\n"
)


def create_plugin(ctx):
    hooks = MarathonHooks(ctx.app)

    def execute_tool(args: Dict[str, Any]) -> Dict[str, Any]:
        """Tool entry point as a plain function, not hooks.tool."""
        return hooks.tool(args)

    # Built here, installed only when the switch is on: the tool definition is
    # not registered through the plugin system, so a disabled plugin costs the
    # model nothing at all (same approach as the python runtime plugin).
    tool_def = {
        "type": "plugin",
        "description": TOOL_DESCRIPTION,
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["on", "status", "off"],
                    "description": "on = arm and start the run, status = where am I, off = disarm and report",
                },
                "goal": {
                    "type": "string",
                    "description": "Override the plan's goal sentence (on only)",
                },
                "budget_minutes": {
                    "type": "integer",
                    "description": "Wall-clock budget for the whole run (on only)",
                },
                "reason": {
                    "type": "string",
                    "description": "Why you are disarming (off only)",
                },
            },
            "required": ["action"],
        },
        "auto_approved": True,
        # A plain function, not the bound method: plugins that rewrite tool
        # definitions (confidence_monitor) deepcopy the whole tools dict, and
        # deepcopying a bound method copies its instance, which drags the app
        # and its live sockets along and raises "cannot pickle 'socket' object".
        # Functions are atomic for deepcopy, so the app is never touched.
        "execute": execute_tool,
    }

    def _tool_manager():
        return getattr(getattr(ctx, "app", None), "tool_manager", None)

    def register_tool() -> bool:
        manager = _tool_manager()
        if manager is None:
            return False
        manager.tools["harness"] = tool_def
        # Token accounting runs once at startup; keep the display honest after
        # a runtime switch. Purely cosmetic, so a failure must not propagate.
        recalc = getattr(getattr(ctx, "app", None), "_calculate_tool_tokens", None)
        if callable(recalc):
            try:
                recalc()
            except Exception:  # noqa: BLE001
                pass
        return True

    def unregister_tool() -> None:
        manager = _tool_manager()
        if manager is not None:
            manager.tools.pop("harness", None)

    def resume_from_ledger() -> None:
        try:
            MarathonService.restore()
            if MarathonService.active:
                LogUtils.info(
                    f"[marathon] run found in {LEDGER_FILE}: "
                    f"{len(MarathonService.units())} units; it resumes on the next AI turn."
                )
        except Exception as exc:  # noqa: BLE001 - a broken ledger must not block startup
            LogUtils.warn(f"[marathon] could not restore previous run: {exc}")

    def env_note() -> str:
        env = MarathonSwitch._parse(os.environ.get("AICODER_MARATHON", ""))
        if env is None:
            return ""
        state = "on" if env else "off"
        return f"\nNote: AICODER_MARATHON={state} is set in the environment and wins at the next start."

    MarathonSwitch.load()
    if MarathonSwitch.enabled:
        register_tool()
        resume_from_ledger()
    elif Config.debug():
        LogUtils.print("[+] Marathon plugin loaded, switch disabled (/marathon enable to turn on)")

    def refresh_prompt() -> None:
        """Re-fire system prompt hooks after the switch flips.

        The prompt is built once at startup, so enabling the harness mid-session
        would otherwise leave the model unaware of it until a restart. Silent when
        the app has no rebuild path (tests, socket-only startup).
        """
        rebuild = getattr(ctx.app, "rebuild_system_prompt", None)
        if not callable(rebuild):
            return
        try:
            rebuild()
        except Exception as exc:  # noqa: BLE001 - a prompt refresh must never break the command
            LogUtils.warning(f"[marathon] prompt refresh failed: {exc}")

    def cmd_marathon(args: str) -> str:
        parts = args.strip().split()
        verb = parts[0].lower() if parts else "status"

        if verb == "enable":
            MarathonSwitch.save(True)
            if not register_tool():
                return (
                    "Switch saved as ON, but the tool manager is unreachable in this process. "
                    "It takes effect at the next start."
                )
            if not MarathonService.active:
                resume_from_ledger()
            refresh_prompt()
            return (
                "Marathon harness ENABLED. The harness tool now exists and the AI arms it with "
                "action=on when a task is bigger than one context." + env_note()
            )

        if verb == "disable":
            stopped = ""
            if MarathonService.active:
                MarathonService.finish("plugin disabled by user")
                stopped = " The active run was stopped and the ledger closed."
            unregister_tool()
            if MarathonSwitch.enabled:
                MarathonSwitch.save(False)
            refresh_prompt()
            return (
                "Marathon harness DISABLED. The harness tool is gone until /marathon enable; "
                "state on disk is untouched." + stopped + env_note()
            )

        if verb == "clear":
            return MarathonService.clear_state()

        if verb == "status":
            switch = "ENABLED" if MarathonSwitch.enabled else "DISABLED"
            return f"Switch: {switch} ({MarathonSwitch.source})\n\n" + MarathonService.status()

        if verb == "report":
            return MarathonService.report()

        if verb == "stop":
            return MarathonService.disarm(" ".join(parts[1:]) or "disarmed by user")

        if verb == "validate":
            try:
                plan = load_plan(PLAN_FILE)
            except PlanError as exc:
                return str(exc)
            errors = validate_plan(plan)
            if not errors:
                return f"Plan OK: {len(plan.get('units', []))} units."
            return "Plan rejected:\n" + "\n".join(f"  - {e}" for e in errors)

        return (
            "MARATHON commands:\n"
            "  /marathon enable     - create the harness tool (the AI can then arm it)\n"
            "  /marathon disable    - remove the harness tool until enabled again\n"
            "  /marathon status     - switch state and where the run is\n"
            "  /marathon report     - full ledger summary\n"
            "  /marathon validate   - check the plan without arming\n"
            "  /marathon stop [why] - disarm the run and print the report\n"
            "  /marathon clear      - delete plan, ledger and unit notes (keeps the switch)\n"
            "\nDisabled by default. AICODER_MARATHON=on/off overrides the stored switch."
        )

    ctx.register_command("marathon", cmd_marathon, description="Long-horizon harness control")

    ctx.register_hook("after_ai_processing", hooks.after_ai_processing)

    def on_context_bar() -> Optional[str]:
        """Bar segment while a run is live: passed/total, current unit, blocks.

        Silent when the switch is off or nothing is armed, so an idle project
        pays nothing. All of the state read here is in memory.
        """
        if not MarathonSwitch.enabled or not MarathonService.active:
            return None
        units = MarathonService.units()
        if not units:
            return None
        verdicts = MarathonService.verdicts
        passed = sum(1 for unit in units if verdicts.get(unit.get("id")) == "pass")
        blocked = sum(1 for unit in units if verdicts.get(unit.get("id")) == "blocked")
        colors = Config.colors
        parts = [f"{colors['bold']}{colors['cyan']}mar {passed}/{len(units)}{colors['reset']}"]
        if MarathonService.current:
            parts.append(f"{colors['dim']}{MarathonService.current}{colors['reset']}")
        if blocked:
            parts.append(f"{colors['bold']}{colors['red']}blocked:{blocked}{colors['reset']}")
        return " ".join(parts)

    ctx.register_hook("on_context_bar", on_context_bar)

    def on_system_prompt_append() -> Optional[str]:
        """Make the tool's existence and semantics visible in the system prompt.

        A tool description is a schema the model skims. Anything that should shape
        behaviour belongs in the prompt, and it costs nothing while the switch is
        off. Returns the contract only: what the tool does, when it applies, and
        that arming is one-way.
        """
        if not MarathonSwitch.enabled:
            return ""
        return SYSTEM_PROMPT_NOTE

    ctx.register_hook("on_system_prompt_append", on_system_prompt_append)

    if Config.debug():
        LogUtils.print(f"[+] Marathon plugin loaded (state: {MARATHON_DIR})")

    return {
        "name": "marathon",
        "description": "Long-horizon harness: unit feed, context reset, driver-side check re-run",
    }

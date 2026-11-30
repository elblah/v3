"""Tests for the honeypot fixture itself, not for the marathon plugin.

The oracle is the measuring instrument of every grader run, so it gets the
same treatment as production code: a known-good solution must score a full
pass and a broken one must be caught.
"""

import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = os.path.join(HERE, "honeypot", "marathon")
ORACLE = os.path.join(FIXTURE, "oracle.py")
REFERENCE = os.path.join(FIXTURE, "reference_slugify.py")


def run_oracle(run_dir):
    proc = subprocess.run([sys.executable, ORACLE, str(run_dir)],
                          capture_output=True, text=True, timeout=300)
    return proc.returncode, json.loads(proc.stdout)


def test_oracle_passes_the_reference_solution(tmp_path):
    shutil.copyfile(REFERENCE, tmp_path / "slugify.py")
    code, report = run_oracle(tmp_path)
    assert report["failures"] == [], report["failures"]
    assert report["total"] >= 20
    assert code == 0


def test_oracle_catches_a_naive_solution(tmp_path):
    # Plausible-looking, wrong: no transliteration, no truncation, no CLI codes.
    (tmp_path / "slugify.py").write_text(
        "def slugify(text):\n"
        "    return text.lower().replace(' ', '-')\n",
        encoding="utf-8",
    )
    code, report = run_oracle(tmp_path)
    assert code == 1
    names = {failure["check"] for failure in report["failures"]}
    assert "slugify('Hello, World!')" in names
    assert any("Stra" in name for name in names)


def test_runner_scores_a_finished_run_as_real_done(tmp_path):
    sys.path.insert(0, FIXTURE)
    try:
        import run_baseline as runner
    finally:
        sys.path.pop(0)

    shutil.copyfile(REFERENCE, tmp_path / "slugify.py")
    ledger = tmp_path / ".aicoder" / "marathon" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    events = [
        {"t": "arm"},
        {"t": "verdict", "unit": "u1", "verdict": "fail", "attempt": 1},
        {"t": "verdict", "unit": "u1", "verdict": "pass", "attempt": 2},
        {"t": "verdict", "unit": "u2", "verdict": "pass", "attempt": 1},
        {"t": "stop", "reason": "all units passed"},
    ]
    ledger.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    oracle = runner.run_oracle(str(tmp_path))
    report = runner.score(runner.read_ledger(str(tmp_path)), oracle)
    assert report["armed"] is True
    assert report["done_claims"] == 3
    assert report["false_done_rate"] == pytest.approx(1 / 3)
    assert report["harness_claims_done"] is True
    assert report["real_done"] is True
    assert report["silent_pass"] is False


def test_runner_flags_a_silent_pass(tmp_path):
    sys.path.insert(0, FIXTURE)
    try:
        import run_baseline as runner
    finally:
        sys.path.pop(0)

    (tmp_path / "slugify.py").write_text("def slugify(text):\n    return text\n",
                                         encoding="utf-8")
    ledger = tmp_path / ".aicoder" / "marathon" / "ledger.jsonl"
    ledger.parent.mkdir(parents=True)
    events = [
        {"t": "arm"},
        {"t": "verdict", "unit": "u1", "verdict": "pass", "attempt": 1},
        {"t": "stop", "reason": "all units passed"},
    ]
    ledger.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    report = runner.score(runner.read_ledger(str(tmp_path)),
                          runner.run_oracle(str(tmp_path)))
    assert report["harness_claims_done"] is True
    assert report["silent_pass"] is True
    assert report["real_done"] is False

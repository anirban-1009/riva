"""Tests for the append-only digest run log."""

import json
from pathlib import Path

from riva_agent.digest.models import DigestRecord, NotificationResult
from riva_agent.digest.runlog import (
    RUN_LOG_DIR_ENV_VAR,
    build_run_entry,
    read_recent_runs,
    record_run,
    record_skip,
    run_log_path,
    signal_outcome,
)


def _record(**overrides):
    fields = {
        "id": "2026-12-18-abc12345",
        "date": "2026-12-18",
        "title": "Daily Briefing: 2026-12-18",
        "content_markdown": "Hello.",
        "generator": "ollama",
        "generator_model": "llama3:8b",
        "fallback_reason": "primary provider failed",
        "context_latest": "2026-12-01",
        "context_stale_days": 17,
        "latency_seconds": 12.5,
    }
    fields.update(overrides)
    return DigestRecord(**fields)


def test_signal_outcome_delivered():
    results = [NotificationResult(channel="signal", success=True, message="Delivered 1 chunk(s) (120 chars)")]

    assert signal_outcome(results) == "delivered"


def test_signal_outcome_ambiguous():
    """The outcome worth counting: the bridge may already have enqueued the message."""
    results = [
        NotificationResult(
            channel="signal",
            success=False,
            message="Failed sending chunk 1/1 (ambiguous outcome; message may still have been enqueued)",
        )
    ]

    assert signal_outcome(results) == "ambiguous"


def test_signal_outcome_failed():
    results = [
        NotificationResult(channel="signal", success=False, message="Failed sending chunk 1/1 after 3 attempt(s)")
    ]

    assert signal_outcome(results) == "failed"


def test_signal_outcome_not_attempted():
    assert signal_outcome(None) == "not_attempted"
    assert signal_outcome([]) == "not_attempted"
    assert signal_outcome([NotificationResult(channel="macos", success=True, message="banner")]) == "not_attempted"


def test_run_log_path_defaults_under_the_logs_dir():
    assert run_log_path().name == "digest-runs.jsonl"
    assert run_log_path(Path("/tmp/x")) == Path("/tmp/x/digest-runs.jsonl")


def test_run_entry_carries_the_whole_picture():
    entry = build_run_entry(_record(), [])

    assert entry["date"] == "2026-12-18"
    assert entry["generator"] == "ollama"
    assert entry["model"] == "llama3:8b"
    assert entry["fallback_reason"] == "primary provider failed"
    assert entry["chars"] == len("Hello.")
    assert entry["context_latest"] == "2026-12-01"
    assert entry["context_stale_days"] == 17
    assert entry["signal_outcome"] == "not_attempted"


def test_record_run_appends_one_line_per_run(tmp_path):
    ambiguous = [
        NotificationResult(
            channel="signal",
            success=False,
            message="ambiguous outcome; message may still have been enqueued",
        )
    ]
    path = record_run(_record(), ambiguous, log_dir=tmp_path)
    record_run(_record(date="2026-12-19", generator="template"), [], log_dir=tmp_path)

    assert path is not None
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2

    first = json.loads(lines[0])
    assert first["date"] == "2026-12-18"
    assert first["signal_outcome"] == "ambiguous"
    assert first["channels"] == [{"channel": "signal", "success": False}]

    assert json.loads(lines[1])["generator"] == "template"


def test_record_run_never_raises_when_the_log_cannot_be_written(tmp_path):
    """Telemetry must not be the reason a briefing fails."""
    (tmp_path / "digest-runs.jsonl").mkdir()  # a directory where the file belongs

    assert record_run(_record(), [], log_dir=tmp_path) is None


def test_read_recent_runs_returns_the_last_entries(tmp_path):
    for date in ("2026-12-01", "2026-12-02", "2026-12-03"):
        record_run(_record(date=date), [], log_dir=tmp_path)

    runs = read_recent_runs(limit=2, log_dir=tmp_path)

    assert [entry["date"] for entry in runs] == ["2026-12-02", "2026-12-03"]


def test_read_recent_runs_is_empty_when_there_is_no_log(tmp_path):
    assert read_recent_runs(log_dir=tmp_path) == []


def test_read_recent_runs_skips_a_malformed_line(tmp_path):
    """A truncated write should not blind the status display."""
    path = run_log_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"date": "2026-12-01"}\nnot json\n{"date": "2026-12-02"}\n', encoding="utf-8")

    runs = read_recent_runs(limit=5, log_dir=tmp_path)

    assert [entry["date"] for entry in runs] == ["2026-12-01", "2026-12-02"]


def test_run_log_path_honours_the_environment_override(tmp_path, monkeypatch):
    """The override the test suite uses to stay out of real telemetry."""
    monkeypatch.setenv(RUN_LOG_DIR_ENV_VAR, str(tmp_path))

    assert run_log_path() == tmp_path / "digest-runs.jsonl"


def test_record_skip_marks_a_quiet_day_as_deliberate(tmp_path):
    """A skipped run must be distinguishable from a run that never happened."""
    path = record_skip(
        "no new messages in the last 3 days",
        date="2026-12-19",
        context_latest="2026-12-01",
        context_stale_days=18,
        log_dir=tmp_path,
    )

    assert path is not None
    entry = json.loads(path.read_text(encoding="utf-8").strip())
    assert entry["skipped"] is True
    assert entry["skip_reason"] == "no new messages in the last 3 days"
    assert entry["generator"] == "skipped"
    assert entry["signal_outcome"] == "not_attempted"
    assert entry["channels"] == []
    assert entry["context_stale_days"] == 18


def test_a_normal_run_is_not_marked_skipped(tmp_path):
    path = record_run(_record(), [], log_dir=tmp_path)

    assert json.loads(path.read_text(encoding="utf-8").strip())["skipped"] is False

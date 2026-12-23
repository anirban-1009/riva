"""Tests for the digest pipeline health report."""

from datetime import datetime, timedelta
from unittest.mock import patch

from riva_agent.digest.doctor import Check, collect_checks, format_report, health_report
from riva_agent.digest.models import DigestContext
from riva_agent.settings import load_settings

DOCTOR = "riva_agent.digest.doctor"


def _settings(**overrides):
    config: dict = {"provider": "openai", "digest": {"context_staleness_days": 2}}
    config.update(overrides)
    return load_settings(config, environ={})


def _turn(days_old: int) -> dict:
    return {
        "role": "user",
        "content": "hello",
        "created_at": (datetime.now() - timedelta(days=days_old)).isoformat(),
    }


def test_collect_checks_covers_the_whole_pipeline():
    settings = _settings()
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(0)])
        ),
        patch(
            f"{DOCTOR}.get_launchd_schedule_status",
            return_value={"installed": True, "loaded": True, "schedule_time": "08:00"},
        ),
    ):
        checks = collect_checks(settings)

    assert [c.name for c in checks] == [
        "Inference (openai)",
        "Fallback (llama3:8b)",
        "Signal bridge",
        "Assistant gateway",
        "Context",
        "Scheduler",
    ]
    assert all(check.ok for check in checks)


def test_down_primary_is_a_required_failure():
    """Two weeks of briefings came from the fallback with nothing saying so."""
    with (
        patch(f"{DOCTOR}.provider_reachable", side_effect=[(False, "did not respond"), (True, "ok")]),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(0)])
        ),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": True, "loaded": True}),
    ):
        checks = collect_checks(_settings())

    by_name = {check.name: check for check in checks}
    assert by_name["Inference (openai)"].ok is False
    assert by_name["Inference (openai)"].required is True
    # The fallback carrying the load is worth reporting, but is not a failure.
    assert by_name["Fallback (llama3:8b)"].ok is True
    assert by_name["Fallback (llama3:8b)"].required is False


def test_stale_context_is_reported_with_its_age():
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(17)])
        ),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": True, "loaded": True}),
    ):
        checks = collect_checks(_settings())

    context = next(check for check in checks if check.name == "Context")
    assert context.ok is False
    assert "17 days ago" in context.detail


def test_no_stored_context_at_all_is_reported():
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18")),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": True, "loaded": True}),
    ):
        checks = collect_checks(_settings())

    context = next(check for check in checks if check.name == "Context")
    assert context.ok is False
    assert "no stored conversation context" in context.detail


def test_gateway_is_informational_not_a_failure():
    """A down gateway does not stop the digest; it starves it of new context."""
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(False, "not accepting connections")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(0)])
        ),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": True, "loaded": True}),
    ):
        checks = collect_checks(_settings())

    report = format_report(checks, [])
    assert "required check(s) failing" not in report
    assert "• Assistant gateway" in report


def test_scheduler_absent_is_a_failure():
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(0)])
        ),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": False}),
    ):
        checks = collect_checks(_settings())

    scheduler = next(check for check in checks if check.name == "Scheduler")
    assert scheduler.ok is False
    assert "not installed" in scheduler.detail


def test_report_counts_required_failures_and_shows_runs():
    checks = [
        Check(name="Inference (openai)", ok=False, detail="did not respond"),
        Check(name="Fallback (llama3:8b)", ok=False, detail="also down", required=False),
    ]
    runs = [
        {
            "date": "2026-12-18",
            "generator": "ollama",
            "model": "llama3:8b",
            "signal_outcome": "ambiguous",
            "latency_seconds": 12.5,
            "chars": 717,
            "context_stale_days": 17,
        }
    ]

    report = format_report(checks, runs)

    assert "✖ Inference (openai)" in report
    assert "• Fallback (llama3:8b)" in report
    assert "1 required check(s) failing." in report
    assert "2026-12-18" in report
    assert "signal=ambiguous" in report
    assert "12.5s" in report
    assert "(context 17d old)" in report


def test_report_renders_a_skipped_run():
    """A quiet day should read as a decision, not as a missing run."""
    checks = [Check(name="Inference (ollama)", ok=True, detail="ok")]
    runs = [{"date": "2026-12-19", "skipped": True, "skip_reason": "no new messages in the last 3 days"}]

    report = format_report(checks, runs)

    assert "skipped" in report
    assert "no new messages in the last 3 days" in report


def test_health_report_says_when_no_runs_are_recorded():
    with (
        patch(f"{DOCTOR}.provider_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.signal_bridge_reachable", return_value=(True, "ok")),
        patch(f"{DOCTOR}.gateway_reachable", return_value=(True, "ok")),
        patch(
            f"{DOCTOR}.collect_digest_context", return_value=DigestContext(date="2026-12-18", recent_turns=[_turn(0)])
        ),
        patch(f"{DOCTOR}.get_launchd_schedule_status", return_value={"installed": True, "loaded": True}),
        patch(f"{DOCTOR}.read_recent_runs", return_value=[]),
    ):
        report = health_report(_settings())

    assert "none recorded yet" in report

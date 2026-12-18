import argparse
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

from riva_agent.cli import (
    cmd_digest_generate,
    cmd_digest_list,
    cmd_digest_schedule_install,
    cmd_digest_schedule_status,
    cmd_digest_schedule_uninstall,
    cmd_digest_show,
    cmd_digest_test_notify,
)
from riva_agent.digest.models import DigestConfig, DigestContext, DigestRecord, NotificationResult


def _recent_context(date: str = "2026-11-01") -> DigestContext:
    """A context whose newest turn is from today, so the recency gate lets the run proceed."""
    return DigestContext(
        date=date,
        recent_turns=[{"role": "user", "content": "hello", "created_at": datetime.now().isoformat()}],
    )


def _stale_context(days_old: int = 17) -> DigestContext:
    """A context whose newest turn is well outside any recency window."""
    return DigestContext(
        date="2026-11-01",
        recent_turns=[
            {
                "role": "user",
                "content": "old news",
                "created_at": (datetime.now() - timedelta(days=days_old)).isoformat(),
            }
        ],
    )


def test_cmd_digest_generate_skips_when_nothing_recent(capsys):
    """A quiet machine sends nothing rather than a reworded repeat of last week."""
    args = argparse.Namespace(date="2026-11-01", dry_run=False, no_notify=False, channel=None)
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_stale_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
        patch("riva_agent.digest.dispatcher.dispatch_digest_notifications") as mock_disp,
        patch("riva_agent.digest.runlog.record_skip") as mock_skip,
        patch(
            "riva_agent.digest.models.DigestConfig.from_env_or_config",
            return_value=DigestConfig(max_context_age_days=3),
        ),
    ):
        assert cmd_digest_generate(args) == 0

    assert mock_gen.call_count == 0, "nothing should have been generated"
    assert mock_disp.call_count == 0, "nothing should have been sent"
    assert "skipped" in capsys.readouterr().out.lower()

    # The quiet day is recorded, so a gap in the log is not mistaken for a failure.
    assert mock_skip.call_count == 1
    assert "no new messages in the last 3 days" in mock_skip.call_args.args[0]


def test_cmd_digest_generate_force_overrides_the_recency_gate(capsys):
    args = argparse.Namespace(date="2026-11-01", dry_run=True, no_notify=True, channel=None, force=True)
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_stale_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
    ):
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Forced",
            filepath=None,
        )
        assert cmd_digest_generate(args) == 0

    assert mock_gen.call_count == 1
    assert "Forced" in capsys.readouterr().out


def test_cmd_digest_generate_recency_gate_can_be_disabled(capsys):
    """max_context_age_days: null restores an unconditional daily briefing."""
    args = argparse.Namespace(date="2026-11-01", dry_run=True, no_notify=True, channel=None)
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_stale_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
        patch(
            "riva_agent.digest.models.DigestConfig.from_env_or_config",
            return_value=DigestConfig(max_context_age_days=None),
        ),
    ):
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Body",
            filepath=None,
        )
        assert cmd_digest_generate(args) == 0

    assert mock_gen.call_count == 1


def test_cmd_digest_generate_dry_run(capsys):
    args = argparse.Namespace(
        date="2026-11-01",
        dry_run=True,
        no_notify=True,
        channel=None,
    )
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_recent_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
    ):
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Preview content",
            filepath=None,
        )
        code = cmd_digest_generate(args)
        assert code == 0
        captured = capsys.readouterr().out
        assert "Digest created" in captured
        assert "Preview content" in captured


def test_cmd_digest_generate_with_notifications(capsys):
    args = argparse.Namespace(
        date="2026-11-01",
        dry_run=False,
        no_notify=False,
        channel="signal",
    )
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_recent_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
        patch("riva_agent.digest.dispatcher.dispatch_digest_notifications") as mock_disp,
        # Patched so the test does not append to the real run log.
        patch("riva_agent.digest.runlog.record_run") as mock_runlog,
    ):
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Real content",
            filepath=Path("/tmp/d1.md"),
        )
        mock_disp.return_value = [NotificationResult(channel="signal", success=True, message="Delivered to Signal")]
        code = cmd_digest_generate(args)
        assert code == 0
        captured = capsys.readouterr().out
        assert "✔ Digest created" in captured
        assert "[SIGNAL] Delivered to Signal" in captured

        # The run is recorded with the results that were just produced.
        recorded_results = mock_runlog.call_args.args[1]
        assert [r.channel for r in recorded_results] == ["signal"]


def test_cmd_digest_generate_alerts_when_degraded(capsys, tmp_path):
    """A degraded run has to be visible, not silent for two weeks."""
    args = argparse.Namespace(
        date="2026-11-01",
        dry_run=False,
        no_notify=False,
        channel=None,
    )
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_recent_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
        patch("riva_agent.digest.dispatcher.dispatch_digest_notifications", return_value=[]),
        patch("riva_agent.digest.runlog.record_run") as mock_runlog,
        patch("riva_agent.digest.dispatcher.send_macos_notification") as mock_alert,
        # Pin the preference rather than read the machine's config.yml.
        patch(
            "riva_agent.digest.models.DigestConfig.from_env_or_config",
            return_value=DigestConfig(macos_fallback=True),
        ),
    ):
        mock_runlog.return_value = tmp_path / "digest-runs.jsonl"
        mock_alert.return_value = NotificationResult(channel="macos", success=True, message="banner shown")
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Real content",
            filepath=Path("/tmp/d1.md"),
            generator="ollama",
            fallback_reason="primary provider 'openai' unavailable",
        )

        assert cmd_digest_generate(args) == 0

    assert mock_alert.call_count == 1
    assert "degraded" in mock_alert.call_args.kwargs["title"].lower()
    assert "unavailable" in mock_alert.call_args.kwargs["message"]


def test_cmd_digest_generate_does_not_alert_when_healthy(capsys, tmp_path):
    args = argparse.Namespace(date="2026-11-01", dry_run=False, no_notify=False, channel=None)
    with (
        patch("riva_agent.digest.generator.collect_digest_context", return_value=_recent_context()),
        patch("riva_agent.digest.generator.generate_digest_async", new_callable=AsyncMock) as mock_gen,
        patch("riva_agent.digest.dispatcher.dispatch_digest_notifications", return_value=[]),
        patch("riva_agent.digest.runlog.record_run", return_value=tmp_path / "digest-runs.jsonl"),
        patch("riva_agent.digest.dispatcher.send_macos_notification") as mock_alert,
    ):
        mock_gen.return_value = DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing: 2026-11-01",
            content_markdown="# Real content",
            filepath=Path("/tmp/d1.md"),
            generator="openai",
            fallback_reason=None,
        )

        assert cmd_digest_generate(args) == 0

    assert mock_alert.call_count == 0


def test_cmd_digest_list(capsys):
    # Empty
    args = argparse.Namespace(limit=10)
    with patch("riva_agent.digest.generator.list_digests", return_value=[]):
        code = cmd_digest_list(args)
        assert code == 0
        assert "No archived digests found" in capsys.readouterr().out

    # Populated
    records = [
        DigestRecord(
            id="d1",
            date="2026-11-01",
            title="Daily Briefing",
            content_markdown="Content",
            filepath=Path("/tmp/2026-11-01-digest.md"),
        )
    ]
    with patch("riva_agent.digest.generator.list_digests", return_value=records):
        code = cmd_digest_list(args)
        assert code == 0
        captured = capsys.readouterr().out
        assert "2026-11-01" in captured
        assert "Daily Briefing" in captured


def test_cmd_digest_show(capsys):
    # Not found
    args = argparse.Namespace(identifier="missing")
    with patch("riva_agent.digest.generator.read_digest", return_value=None):
        code = cmd_digest_show(args)
        assert code == 1
        assert "not found" in capsys.readouterr().err

    # Found
    record = DigestRecord(
        id="d1",
        date="2026-11-01",
        title="Daily Briefing",
        content_markdown="# Full Markdown Here",
        filepath=Path("/tmp/d1.md"),
    )
    with patch("riva_agent.digest.generator.read_digest", return_value=record):
        code = cmd_digest_show(args)
        assert code == 0
        captured = capsys.readouterr().out
        assert "Daily Briefing" in captured
        assert "# Full Markdown Here" in captured


def test_cmd_digest_test_notify(capsys):
    # Signal success
    args = argparse.Namespace(
        channel="signal",
        recipient="+1234567890",
        dry_run=True,
    )
    code = cmd_digest_test_notify(args)
    assert code == 0
    assert "[SIGNAL]" in capsys.readouterr().out

    # Signal missing recipient
    args_no_rec = argparse.Namespace(
        channel="signal",
        recipient=None,
        dry_run=True,
    )
    with patch("riva_agent.config.DIGEST_SIGNAL_RECIPIENT", None):
        code = cmd_digest_test_notify(args_no_rec)
        assert code == 1
        assert "No recipient specified" in capsys.readouterr().err

    # macOS success
    args_mac = argparse.Namespace(
        channel="macos",
        recipient=None,
        dry_run=True,
    )
    code = cmd_digest_test_notify(args_mac)
    assert code == 0
    assert "[MACOS]" in capsys.readouterr().out

    # Unknown channel
    args_unk = argparse.Namespace(
        channel="invalid_channel",
        recipient=None,
        dry_run=True,
    )
    code = cmd_digest_test_notify(args_unk)
    assert code == 1
    assert "Unknown channel" in capsys.readouterr().err


def test_cmd_digest_schedule_cli(capsys):
    # Install
    args_install = argparse.Namespace(time="08:00", dry_run=True)
    with patch("riva_agent.digest.scheduler.install_launchd_schedule", return_value=(True, "Installed mock")):
        code = cmd_digest_schedule_install(args_install)
        assert code == 0
        assert "Installed mock" in capsys.readouterr().out

    # Status
    args_status = argparse.Namespace()
    mock_status = {
        "installed": True,
        "loaded": True,
        "schedule_time": "08:00",
        "plist_path": "/tmp/plist",
        "detail": "Loaded and running",
    }
    with patch("riva_agent.digest.scheduler.get_launchd_schedule_status", return_value=mock_status):
        code = cmd_digest_schedule_status(args_status)
        assert code == 0
        captured = capsys.readouterr().out
        assert "Installed:       Yes" in captured
        assert "08:00" in captured

    # Uninstall
    args_uninstall = argparse.Namespace(dry_run=True)
    with patch("riva_agent.digest.scheduler.uninstall_launchd_schedule", return_value=(True, "Uninstalled mock")):
        code = cmd_digest_schedule_uninstall(args_uninstall)
        assert code == 0
        assert "Uninstalled mock" in capsys.readouterr().out

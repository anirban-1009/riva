"""Append-only run records for the digest pipeline.

Every run appends one JSON line describing which tier wrote the briefing, how
long it took, how fresh its context was, and whether the message actually
reached anyone. This exists because the reliability audit had to reconstruct all
of that by hand from an unstructured log that carried no timestamps — the next
review should be a query, not an investigation.

Writes are best-effort: telemetry must never be the reason a briefing fails.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from riva_agent.config import DATA_DIR
from riva_agent.digest.models import DigestRecord, NotificationResult

logger = logging.getLogger(__name__)

RUN_LOG_NAME = "digest-runs.jsonl"

#: Overrides the run log directory. Set by the test suite so a test that forgets
#: to patch record_run() cannot append fabricated runs to a real user's log,
#: where `riva digest doctor` would then report them as history.
RUN_LOG_DIR_ENV_VAR = "RIVA_DIGEST_RUN_LOG_DIR"


def run_log_path(log_dir: Path | None = None) -> Path:
    """Where run records are appended.

    Resolved per call rather than at import, so the environment override above
    takes effect whenever it is set.
    """
    if log_dir is not None:
        return log_dir / RUN_LOG_NAME
    override = os.environ.get(RUN_LOG_DIR_ENV_VAR)
    if override:
        return Path(override).expanduser() / RUN_LOG_NAME
    return DATA_DIR / "logs" / RUN_LOG_NAME


def signal_outcome(results: Sequence[NotificationResult] | None) -> str:
    """Summarise the Signal result as delivered, failed, ambiguous, or not attempted.

    "Ambiguous" is the outcome worth counting: it means the bridge may already
    have enqueued the message, which is exactly the case the dispatcher refuses
    to retry.
    """
    for result in results or []:
        if result.channel != "signal":
            continue
        if result.success:
            return "delivered"
        text = f"{result.message} {result.error or ''}".lower()
        if "ambiguous" in text or "may still have been enqueued" in text:
            return "ambiguous"
        return "failed"
    return "not_attempted"


def build_run_entry(
    record: DigestRecord,
    results: Sequence[NotificationResult] | None = None,
) -> dict[str, Any]:
    """The record written for one run, as a plain mapping."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "date": record.date,
        "skipped": False,
        "generator": record.generator,
        "model": record.generator_model,
        "fallback_reason": record.fallback_reason,
        "chars": len(record.content_markdown),
        "latency_seconds": record.latency_seconds,
        "context_latest": record.context_latest,
        "context_stale_days": record.context_stale_days,
        "signal_outcome": signal_outcome(results),
        "channels": [{"channel": r.channel, "success": r.success} for r in results or []],
    }


def build_skip_entry(
    *,
    date: str,
    reason: str,
    context_latest: str | None = None,
    context_stale_days: int | None = None,
) -> dict[str, Any]:
    """The record for a run that produced nothing.

    Written so that a quiet day reads as a deliberate decision rather than as a
    missing run, which is otherwise indistinguishable from a failure.
    """
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "date": date,
        "skipped": True,
        "skip_reason": reason,
        "generator": "skipped",
        "model": None,
        "fallback_reason": None,
        "chars": 0,
        "latency_seconds": None,
        "context_latest": context_latest,
        "context_stale_days": context_stale_days,
        "signal_outcome": "not_attempted",
        "channels": [],
    }


def _append(entry: dict[str, Any], log_dir: Path | None) -> Path | None:
    """Append one entry, returning the path written to or None if that failed."""
    path = run_log_path(log_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError as exc:
        logger.warning("Could not append to the digest run log at %s: %s", path, exc)
        return None
    return path


def record_run(
    record: DigestRecord,
    results: Sequence[NotificationResult] | None = None,
    *,
    log_dir: Path | None = None,
) -> Path | None:
    """Append one JSON line for a finished run, returning the path written to.

    Returns None when the log could not be written; the failure is logged and
    otherwise ignored.
    """
    return _append(build_run_entry(record, results), log_dir)


def record_skip(
    reason: str,
    *,
    date: str,
    context_latest: str | None = None,
    context_stale_days: int | None = None,
    log_dir: Path | None = None,
) -> Path | None:
    """Append one JSON line for a run that was skipped."""
    return _append(
        build_skip_entry(
            date=date,
            reason=reason,
            context_latest=context_latest,
            context_stale_days=context_stale_days,
        ),
        log_dir,
    )


def read_recent_runs(limit: int = 5, *, log_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return the most recent run entries, oldest first. Never raises.

    An unreadable or partially written log yields what could be parsed rather
    than an error: this backs a status display, which should still work when the
    thing it describes is broken.
    """
    path = run_log_path(log_dir)
    if not path.is_file():
        return []

    entries: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        logger.warning("Could not read the digest run log at %s: %s", path, exc)
        return []

    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            logger.warning("Skipping a malformed line in %s", path)
    return entries

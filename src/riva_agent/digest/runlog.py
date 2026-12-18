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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from riva_agent.config import DATA_DIR
from riva_agent.digest.models import DigestRecord, NotificationResult

logger = logging.getLogger(__name__)

RUN_LOG_NAME = "digest-runs.jsonl"


def run_log_path(log_dir: Path | None = None) -> Path:
    """Where run records are appended."""
    return (log_dir or (DATA_DIR / "logs")) / RUN_LOG_NAME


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
    path = run_log_path(log_dir)
    entry = build_run_entry(record, results)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, sort_keys=True) + "\n")
    except OSError as exc:
        logger.warning("Could not append to the digest run log at %s: %s", path, exc)
        return None
    return path

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from riva_agent.settings import DigestSettings

# The digest settings section *is* the config contract for the generator,
# dispatcher, and CLI, so it is aliased rather than redeclared. This used to be
# a dataclass carrying its own copy of every field, which meant one setting had
# to be added in three places — the schema, the dataclass, and the dict returned
# by config.get_digest_config() — for it to actually take effect.
DigestConfig = DigestSettings


@dataclass
class NotificationResult:
    """Outcome of attempting to send a notification over a specific channel."""

    channel: str  # "signal" | "macos" | "none"
    success: bool
    message: str
    error: str | None = None
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass
class DigestContext:
    """Context gathered from local stores used to synthesize a digest."""

    date: str  # YYYY-MM-DD
    profile_facts: list[dict[str, Any]] = field(default_factory=list)
    profile_goals: list[dict[str, Any]] = field(default_factory=list)
    profile_constraints: list[dict[str, Any]] = field(default_factory=list)
    profile_preferences: list[dict[str, Any]] = field(default_factory=list)
    recent_turns: list[dict[str, Any]] = field(default_factory=list)
    pending_memories: list[dict[str, Any]] = field(default_factory=list)
    additional_notes: list[str] = field(default_factory=list)
    external_insights: list[str] = field(default_factory=list)
    job_insights: list[str] = field(default_factory=list)


@dataclass
class DigestRecord:
    """A generated digest record and its storage metadata."""

    id: str
    date: str  # YYYY-MM-DD
    title: str
    content_markdown: str
    filepath: Path | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    notifications: list[NotificationResult] = field(default_factory=list)

    # Which tier actually produced this briefing. Without this, a run that fell
    # back to a smaller local model was indistinguishable from a normal one.
    generator: str = "unknown"  # "openai" | "ollama" | "template" | "dry-run"
    generator_model: str | None = None
    fallback_reason: str | None = None

    # Freshness of the context the briefing was built from, so a stale briefing
    # is visible in the archive rather than only in a briefing nobody compared.
    context_latest: str | None = None  # date of the newest stored turn
    context_stale_days: int | None = None

    # Seconds from run start to the archive being written.
    latency_seconds: float | None = None

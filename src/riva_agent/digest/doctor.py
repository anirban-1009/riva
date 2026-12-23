"""One health report for the digest pipeline.

This exists because degradation went unnoticed for two weeks: the primary model
was absent, the gateway that feeds the pipeline was not running, and most Signal
sends failed — none of which anything said out loud. Every check here is one
that would have caught some part of that, in a single command, without reading a
log or opening SQLite.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from riva_agent.digest.generator import collect_digest_context, context_freshness
from riva_agent.digest.runlog import read_recent_runs
from riva_agent.digest.scheduler import get_launchd_schedule_status
from riva_agent.health import gateway_reachable, provider_reachable, signal_bridge_reachable
from riva_agent.settings import Settings, get_settings


@dataclass(frozen=True)
class Check:
    """One line of the report."""

    name: str
    ok: bool
    detail: str
    #: False for things that are informational rather than fatal: the report
    #: distinguishes "the fallback is carrying this" from "nothing can write a
    #: briefing at all".
    required: bool = True


def _inference_check(settings: Settings) -> Check:
    base_url = settings.openai.base_url if settings.provider == "openai" else settings.ollama.base_url
    ok, detail = provider_reachable(settings.provider, base_url)
    return Check(f"Inference ({settings.provider})", ok, detail)


def _fallback_check(settings: Settings) -> Check | None:
    """The tier that silently wrote every December briefing."""
    if settings.provider == "ollama":
        return None
    ok, detail = provider_reachable("ollama", settings.ollama.base_url)
    return Check(f"Fallback ({settings.ollama.model})", ok, detail, required=False)


def _bridge_check() -> Check:
    ok, detail = signal_bridge_reachable()
    return Check("Signal bridge", ok, detail)


def _gateway_check() -> Check:
    """Not a digest dependency, but the reason context goes stale when it is down."""
    ok, detail = gateway_reachable()
    return Check("Assistant gateway", ok, detail, required=False)


def _context_check(settings: Settings) -> Check:
    try:
        context = collect_digest_context()
    except Exception as exc:  # pragma: no cover - store failures are environmental
        return Check("Context", False, f"could not read the local stores: {exc}")

    latest, age = context_freshness(context)
    if latest is None or age is None:
        return Check("Context", False, "no stored conversation context at all")
    if age > settings.digest.context_staleness_days:
        return Check("Context", False, f"no new context since {latest} ({age} days ago)")
    return Check("Context", True, f"newest turn {latest} ({age}d ago)")


def _scheduler_check() -> Check:
    status = get_launchd_schedule_status()
    if not status.get("installed"):
        return Check("Scheduler", False, "launchd agent not installed")
    if not status.get("loaded"):
        return Check("Scheduler", False, "installed but not loaded in launchd")
    return Check("Scheduler", True, f"loaded, daily at {status.get('schedule_time') or 'unset'}")


def collect_checks(settings: Settings | None = None) -> list[Check]:
    """Run every check. Each is independent, so one failure does not hide the rest."""
    settings = settings or get_settings()

    checks = [_inference_check(settings)]
    fallback = _fallback_check(settings)
    if fallback is not None:
        checks.append(fallback)
    checks.extend([_bridge_check(), _gateway_check(), _context_check(settings), _scheduler_check()])
    return checks


def _format_run(entry: dict[str, Any]) -> str:
    if entry.get("skipped"):
        reason = entry.get("skip_reason") or "no reason recorded"
        return f"    {str(entry.get('date')):<10} skipped    {reason}"

    model = entry.get("model") or "-"
    latency = entry.get("latency_seconds")
    latency_text = f"{latency:.1f}s" if isinstance(latency, (int, float)) else "-"
    line = (
        f"    {str(entry.get('date')):<10} {str(entry.get('generator')):<9} {str(model):<18} "
        f"signal={str(entry.get('signal_outcome')):<13} {latency_text:>7}  {entry.get('chars')} chars"
    )
    stale = entry.get("context_stale_days")
    if isinstance(stale, int) and stale > 0:
        line += f"  (context {stale}d old)"
    return line


def format_report(checks: list[Check], runs: list[dict[str, Any]] | None = None) -> str:
    """Render the checks and the most recent runs as text."""
    lines = ["Riva digest pipeline health", ""]
    width = max(len(check.name) for check in checks)

    for check in checks:
        icon = "✔" if check.ok else ("✖" if check.required else "•")
        lines.append(f"  {icon} {check.name:<{width}}  {check.detail}")

    failures = [check for check in checks if not check.ok and check.required]
    if failures:
        lines.extend(["", f"  {len(failures)} required check(s) failing."])

    lines.extend(["", "  Recent runs"])
    if runs:
        lines.extend(_format_run(entry) for entry in runs)
    else:
        lines.append("    none recorded yet - the run log is written by each scheduled run")

    return "\n".join(lines)


def health_report(settings: Settings | None = None, *, run_limit: int = 5) -> str:
    """Collect and render, for the CLI to print."""
    checks = collect_checks(settings)
    return format_report(checks, read_recent_runs(limit=run_limit))

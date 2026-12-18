"""Cheap reachability probes for the backends the assistant depends on.

A probe exists to answer one question quickly — "is anything listening?" — so a
caller can skip a request that would otherwise sit in its timeout. Any HTTP
response counts as reachable, including 401 and 404, because it proves the
service is up; only a connection failure or a timeout means it is absent.
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)

# Deliberately short: the whole point is to cost less than the request it avoids.
PROBE_TIMEOUT_SECONDS = 2.0

# provider -> (default base url, path that answers when the service is up)
_PROBE_TARGETS: dict[str, tuple[str, str]] = {
    "ollama": ("http://localhost:11434", "/api/tags"),
    "openai": ("https://api.openai.com/v1", "/models"),
}


def provider_probe_url(provider: str, base_url: str | None) -> str | None:
    """Return a URL that answers if `provider` is up, or None if we cannot probe it."""
    target = _PROBE_TARGETS.get(provider.lower())
    if target is None:
        return None
    default_base, path = target
    return (base_url or default_base).rstrip("/") + path


def provider_reachable(
    provider: str,
    base_url: str | None,
    *,
    timeout: float = PROBE_TIMEOUT_SECONDS,
) -> tuple[bool, str]:
    """Probe `provider`, returning ``(reachable, detail)``.

    Unknown providers and unconfigured base URLs report reachable: refusing to
    try a backend we cannot probe would turn a missing probe into an outage.
    """
    url = provider_probe_url(provider, base_url)
    if url is None:
        return True, f"no probe defined for provider {provider!r}"

    try:
        httpx.get(url, timeout=timeout)
    except httpx.HTTPError as exc:
        return False, f"{url} did not respond ({type(exc).__name__})"
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Unexpected error probing %s: %s", url, exc)
        return True, f"probe of {url} errored inconclusively"

    return True, url

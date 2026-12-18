"""Cheap reachability probes for the backends the assistant depends on.

A probe exists to answer one question quickly — "is anything listening?" — so a
caller can skip a request that would otherwise sit in its timeout. Any HTTP
response counts as reachable, including 401 and 404, because it proves the
service is up; only a connection failure or a timeout means it is absent.
"""

from __future__ import annotations

import logging
import os
import socket
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)

# Deliberately short: the whole point is to cost less than the request it avoids.
PROBE_TIMEOUT_SECONDS = 2.0

# provider -> (default base url, path that answers when the service is up)
_PROBE_TARGETS: dict[str, tuple[str, str]] = {
    "ollama": ("http://localhost:11434", "/api/tags"),
    "openai": ("https://api.openai.com/v1", "/models"),
}

# The signal-cli REST bridge that OpenClaw delivers Signal messages through.
# Port 8080 is the default this setup runs; it can be changed in OpenClaw's own
# channel config.
SIGNAL_BRIDGE_HOST = "127.0.0.1"
SIGNAL_BRIDGE_PORT = 8080

GATEWAY_ENV_VAR = "RIVA_GATEWAY_URL"
DEFAULT_GATEWAY_URL = "http://localhost:8085"


def provider_probe_url(provider: str, base_url: str | None) -> str | None:
    """Return a URL that answers if `provider` is up, or None if we cannot probe it."""
    target = _PROBE_TARGETS.get(provider.lower())
    if target is None:
        return None
    default_base, path = target
    return (base_url or default_base).rstrip("/") + path


def http_probe(url: str, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Return ``(reachable, detail)`` for a URL. Any HTTP response counts as up."""
    try:
        httpx.get(url, timeout=timeout)
    except httpx.HTTPError as exc:
        return False, f"{url} did not respond ({type(exc).__name__})"
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Unexpected error probing %s: %s", url, exc)
        return True, f"probe of {url} errored inconclusively"

    return True, url


def port_open(host: str, port: int, *, timeout: float = PROBE_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Return ``(reachable, detail)`` for a TCP port.

    Used where "is the process listening" is the whole question and the endpoint
    behind the port may be slow, need credentials, or proxy somewhere else.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, f"{host}:{port} accepting connections"
    except OSError as exc:
        return False, f"{host}:{port} not accepting connections ({type(exc).__name__})"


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

    return http_probe(url, timeout=timeout)


def signal_bridge_reachable(*, timeout: float = PROBE_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Probe the local signal-cli bridge that OpenClaw delivers Signal through."""
    return port_open(SIGNAL_BRIDGE_HOST, SIGNAL_BRIDGE_PORT, timeout=timeout)


def gateway_url() -> str:
    """The riva gateway base URL, resolved the same way the CLI's client does."""
    return os.environ.get(GATEWAY_ENV_VAR, DEFAULT_GATEWAY_URL).rstrip("/")


def gateway_reachable(*, timeout: float = PROBE_TIMEOUT_SECONDS) -> tuple[bool, str]:
    """Probe the gateway that receives conversations.

    A port check rather than an HTTP one: an endpoint like /v1/models can proxy
    to the inference backend, so it may be slow or fail for reasons that say
    nothing about whether the gateway itself is up.
    """
    parts = urlsplit(gateway_url())
    return port_open(parts.hostname or "localhost", parts.port or 8085, timeout=timeout)

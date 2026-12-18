"""Tests for the backend reachability probes."""

from unittest.mock import patch

import httpx

from riva_agent.health import PROBE_TIMEOUT_SECONDS, provider_probe_url, provider_reachable


def test_probe_url_uses_the_configured_base():
    assert provider_probe_url("ollama", None) == "http://localhost:11434/api/tags"
    assert provider_probe_url("ollama", "http://host:11434/") == "http://host:11434/api/tags"
    assert provider_probe_url("openai", "http://localhost:8081/v1") == "http://localhost:8081/v1/models"
    assert provider_probe_url("openai", None) == "https://api.openai.com/v1/models"


def test_unknown_provider_has_no_probe_url():
    assert provider_probe_url("something-else", None) is None


def test_unknown_provider_is_assumed_reachable():
    """Refusing to try a backend we cannot probe would turn a missing probe into an outage."""
    reachable, detail = provider_reachable("something-else", None)

    assert reachable is True
    assert "no probe defined" in detail


def test_any_http_response_counts_as_reachable():
    """A 401 proves something is listening, which is all the probe claims."""
    with patch("riva_agent.health.httpx.get", return_value=httpx.Response(401)) as mock_get:
        reachable, detail = provider_reachable("openai", "http://host/v1")

    assert reachable is True
    assert detail == "http://host/v1/models"
    assert mock_get.call_args.args[0] == "http://host/v1/models"


def test_connection_error_is_unreachable():
    with patch("riva_agent.health.httpx.get", side_effect=httpx.ConnectError("refused")):
        reachable, detail = provider_reachable("openai", "http://localhost:8081/v1")

    assert reachable is False
    assert "did not respond" in detail
    assert "http://localhost:8081/v1/models" in detail


def test_timeout_is_unreachable():
    with patch("riva_agent.health.httpx.get", side_effect=httpx.ConnectTimeout("slow")):
        reachable, _ = provider_reachable("ollama", None)

    assert reachable is False


def test_probe_timeout_is_bounded():
    """The probe has to cost less than the request it avoids."""
    with patch("riva_agent.health.httpx.get") as mock_get:
        provider_reachable("ollama", None)

    assert mock_get.call_args.kwargs["timeout"] == PROBE_TIMEOUT_SECONDS
    assert PROBE_TIMEOUT_SECONDS <= 5.0

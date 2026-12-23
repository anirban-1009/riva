"""Tests for the settings loader and the flat `config` compatibility layer."""

from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from riva_agent.settings import (
    load_dotenv_into_environ,
    load_settings,
    read_config_file,
)


def test_config_constants_are_typed():
    """Verify the flat compatibility layer still resolves without crashing."""
    from riva_agent.config import PROVIDER, STREAMING_ENABLED, THINKING_ENABLED

    assert isinstance(PROVIDER, str)
    assert isinstance(THINKING_ENABLED, bool)
    assert isinstance(STREAMING_ENABLED, bool)


def test_read_config_file_missing(tmp_path: Path):
    """A missing config file resolves to an empty mapping, not an error."""
    assert read_config_file(tmp_path / "nope.yml") == {}


def test_read_config_file_parses_yaml(tmp_path: Path):
    config_file = tmp_path / "config.yml"
    config_file.write_text("provider: openai\nmodel: test-model\nthinking: false\n", encoding="utf-8")

    loaded = read_config_file(config_file)
    assert loaded["provider"] == "openai"
    assert loaded["model"] == "test-model"
    assert loaded["thinking"] is False


def test_load_settings_defaults():
    """With no config and no environment, every setting takes its declared default."""
    settings = load_settings({}, environ={})

    assert settings.provider == "ollama"
    assert settings.thinking is True
    assert settings.memory_router_laya is False
    assert settings.digest.enabled is True
    assert settings.digest.schedule_time == "08:00"
    assert settings.digest.signal_timeout == 30.0
    assert settings.digest.signal_max_retries == 3
    assert settings.digest.signal_retry_on_unknown is False
    assert settings.mcp.servers == {}


def test_load_settings_reads_values_from_config():
    settings = load_settings(
        {
            "provider": "openai",
            "model": "some-model",
            "data_dir": "/tmp/riva-data",
            "memory_router_laya": True,
            "digest": {
                "enabled": False,
                "schedule_time": "09:30",
                "output_dir": "/tmp/digests",
                "signal": {"recipient": "+1234567890", "send_full": False, "timeout": 12.5},
            },
            "mcp": {"timeout_seconds": 5.0, "servers": {"search": {"command": "uvx"}}},
        },
        environ={},
    )

    assert settings.provider == "openai"
    assert settings.model == "some-model"
    assert settings.data_dir == Path("/tmp/riva-data")
    assert settings.memory_router_laya is True
    assert settings.digest.enabled is False
    assert settings.digest.schedule_time == "09:30"
    assert settings.digest.output_dir == Path("/tmp/digests")
    assert settings.digest.signal_recipient == "+1234567890"
    assert settings.digest.signal_send_full is False
    assert settings.digest.signal_timeout == 12.5
    assert settings.mcp.timeout_seconds == 5.0
    assert settings.mcp.servers == {"search": {"command": "uvx"}}


def test_nested_signal_spelling_is_folded():
    """config.yml nests Signal settings under digest.signal; the model is flat."""
    settings = load_settings({"digest": {"signal": {"recipient": "+1234567890", "max_retries": 7}}}, environ={})

    assert settings.digest.signal_recipient == "+1234567890"
    assert settings.digest.signal_max_retries == 7


def test_flat_signal_spelling_is_also_accepted():
    settings = load_settings({"digest": {"signal_recipient": "+9999999999"}}, environ={})

    assert settings.digest.signal_recipient == "+9999999999"


def test_environment_overrides_config():
    settings = load_settings(
        {
            "provider": "ollama",
            "digest": {"signal": {"timeout": 10.0, "max_retries": 1}},
        },
        environ={
            "RIVA_PROVIDER": "openai",
            "RIVA_DIGEST_SIGNAL_TIMEOUT": "45",
            "RIVA_DIGEST_SIGNAL_MAX_RETRIES": "5",
        },
    )

    assert settings.provider == "openai"
    assert settings.digest.signal_timeout == 45.0
    assert settings.digest.signal_max_retries == 5


def test_environment_name_is_derived_from_the_field_path():
    """RIVA_DIGEST_SIGNAL_RETRY_ON_UNKNOWN needs no registration anywhere."""
    settings = load_settings({}, environ={"RIVA_DIGEST_SIGNAL_RETRY_ON_UNKNOWN": "true"})

    assert settings.digest.signal_retry_on_unknown is True


def test_legacy_env_alias_still_works():
    """MODEL predates RIVA_MODEL and is still honoured, with the prefixed name winning."""
    assert load_settings({}, environ={"MODEL": "legacy-model"}).model == "legacy-model"
    assert load_settings({}, environ={"MODEL": "legacy-model", "RIVA_MODEL": "new-model"}).model == "new-model"


def test_legacy_mcp_iterations_env_name():
    """RIVA_MCP_MAX_ITERATIONS predates the derived RIVA_MCP_MAX_TOOL_ITERATIONS."""
    assert load_settings({}, environ={"RIVA_MCP_MAX_ITERATIONS": "9"}).mcp.max_tool_iterations == 9
    assert (
        load_settings(
            {},
            environ={"RIVA_MCP_MAX_ITERATIONS": "9", "RIVA_MCP_MAX_TOOL_ITERATIONS": "2"},
        ).mcp.max_tool_iterations
        == 2
    )


def test_every_legacy_env_alias_reaches_its_field():
    """A name in the alias table must actually land on the field it names.

    Guards the case where an environment name is quietly dropped during a
    refactor: the alias stays in the table but no longer resolves.
    """
    from riva_agent.settings import LEGACY_ENV_ALIASES, Settings, _collect_env

    assert LEGACY_ENV_ALIASES, "the alias table should not be empty"

    for path, names in LEGACY_ENV_ALIASES.items():
        for name in names:
            node: dict = _collect_env(Settings, {name: "sentinel"})
            for part in path.split("."):
                assert part in node, f"{name} did not reach {path}"
                node = node[part]
            assert node == "sentinel", f"{name} did not reach {path}"


def test_empty_environment_variable_means_unset():
    settings = load_settings({"provider": "openai"}, environ={"RIVA_PROVIDER": ""})

    assert settings.provider == "openai"


def test_string_false_is_not_truthy():
    """The old bool("false") coercion silently enabled flags; this is the regression."""
    settings = load_settings({}, environ={"RIVA_MCP_AUTO_APPROVE_READONLY": "false"})

    assert settings.mcp.auto_approve_readonly is False


def test_derived_defaults_follow_data_dir():
    """digest.output_dir defaults under data_dir; embedding.base_url follows ollama."""
    settings = load_settings({"data_dir": "/tmp/custom", "ollama": {"base_url": "http://host:11434"}}, environ={})

    assert settings.digest.output_dir == Path("/tmp/custom/digests")
    assert settings.embedding.base_url == "http://host:11434"


def test_unknown_key_is_rejected():
    """A typo used to be ignored, leaving the setting at its default."""
    with pytest.raises(ValidationError) as excinfo:
        load_settings({"digset": {"enabled": False}}, environ={})

    assert "digset" in str(excinfo.value)


@pytest.mark.parametrize(
    ("config", "field"),
    [
        ({"provider": 123}, "provider"),
        ({"digest": {"schedule_time": "8am"}}, "schedule_time"),
        ({"digest": {"schedule_time": "25:00"}}, "schedule_time"),
        ({"digest": {"signal": {"timeout": 0}}}, "timeout"),
        ({"digest": {"signal": {"max_retries": 0}}}, "max_retries"),
        ({"digest": {"ready": True}}, "ready"),
        ({"mcp": {"timeout_seconds": -1}}, "timeout_seconds"),
    ],
)
def test_invalid_values_are_rejected_with_the_field_name(config, field):
    """A bad value fails at load with the offending field named, not later as a TypeError."""
    with pytest.raises(ValidationError) as excinfo:
        load_settings(config, environ={})

    assert field in str(excinfo.value)


def test_blank_recipient_is_treated_as_unset():
    assert load_settings({"digest": {"signal": {"recipient": "   "}}}, environ={}).digest.signal_recipient is None


def test_numeric_recipient_is_accepted():
    """An unquoted E.164 number in YAML parses as an int; that used to be a TypeError risk."""
    assert load_settings({"digest": {"signal": {"recipient": 918919557783}}}, environ={}).digest.signal_recipient == (
        "918919557783"
    )


def test_settings_are_cached(tmp_path: Path):
    from riva_agent.settings import get_settings, reset_settings_cache

    reset_settings_cache()
    assert get_settings() is get_settings()
    reset_settings_cache()


@pytest.mark.parametrize(
    "config",
    [
        {"memory_router_laya": True},
        {"memory_laya": True},
        {"memory": {"laya": True}},
    ],
)
def test_legacy_memory_router_key_shapes(config):
    """All three spellings have been accepted over time; each must still resolve."""
    assert load_settings(config, environ={}).memory_router_laya is True


def test_empty_sections_are_treated_as_absent():
    """`openai:` with no value parses as None; that is an absent section, not an error."""
    settings = load_settings(
        {"ollama": None, "openai": None, "mcp": {"servers": None, "server": None}},
        environ={},
    )

    assert settings.ollama.model == "llama3:8b"
    assert settings.openai.base_url is None
    assert settings.mcp.servers == {}
    assert settings.mcp.server.api_key is None


def test_shipped_config_example_loads():
    """The template users copy must be loadable: it ships optional sections empty.

    The previous implementation raised `TypeError: 'NoneType' object is not iterable`
    on `dict(_mcp_config.get("servers", {}))` for this file.
    """
    example = Path(__file__).resolve().parents[2] / "config.yml.example"
    assert example.is_file()

    settings = load_settings(read_config_file(example), environ={})
    assert settings.provider


def test_load_dotenv(tmp_path: Path):
    """Verify .env is parsed into os.environ without overriding existing variables."""
    import os

    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Comment line\n"
        "\n"
        "RIVA_MCP_API_KEY=my_secret_token\n"
        'OPENAI_API_KEY="sk-12345"\n'
        "EXISTING_KEY=new_val\n"
        "MALFORMED_LINE\n",
        encoding="utf-8",
    )

    with patch.dict(os.environ, {"EXISTING_KEY": "original_val"}, clear=True):
        load_dotenv_into_environ(env_file)
        assert os.environ["RIVA_MCP_API_KEY"] == "my_secret_token"
        assert os.environ["OPENAI_API_KEY"] == "sk-12345"
        assert os.environ["EXISTING_KEY"] == "original_val"  # Did not overwrite

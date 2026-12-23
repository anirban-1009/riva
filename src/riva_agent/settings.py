"""Typed application configuration.

One place declares every setting: its type, its default, and — by convention —
its environment variable name. ``load_settings()`` merges ``config.yml`` with the
process environment and validates the result, so a bad value fails immediately
with a message naming the setting, instead of surfacing later as a ``TypeError``
in the middle of a request.

The environment name for a field is derived from its path in this schema:
``digest.signal_timeout`` <-> ``RIVA_DIGEST_SIGNAL_TIMEOUT``. Adding a field
therefore adds its environment variable automatically; nothing else needs to
learn the name. The one exception is :data:`LEGACY_ENV_ALIASES`, which exists so
names that predate the schema keep working.

See ``docs/architecture/configuration-model.md`` for the full rationale.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any, Mapping

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = REPO_ROOT / "config.yml"
ENV_PATH = REPO_ROOT / ".env"

# Environment names that do not follow the ``RIVA_<PATH>`` convention. Each one
# is a name the code supported before this schema existed, kept so existing
# shells, launchd plists, and .env files keep working. Additions here should be
# rare and deletions belong in a breaking release.
LEGACY_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "provider": ("PROVIDER",),
    "model": ("MODEL",),
    "ollama.base_url": ("OLLAMA_BASE_URL",),
    "ollama.model": ("OLLAMA_MODEL",),
    "openai.base_url": ("OPENAI_BASE_URL",),
    "openai.api_key": ("OPENAI_API_KEY",),
    "memory_router_laya": ("RIVA_MEMORY_LAYA",),
    "embedding.top_k": ("RIVA_SEMANTIC_TOP_K",),
    "embedding.threshold": ("RIVA_SEMANTIC_DISTANCE_THRESHOLD",),
    "mcp.timeout_seconds": ("RIVA_MCP_TIMEOUT",),
    "mcp.max_tool_iterations": ("RIVA_MCP_MAX_ITERATIONS",),
    "mcp.server.api_key": ("RIVA_MCP_API_KEY", "RIVA_API_KEY"),
}


class _Section(BaseModel):
    """Base for every settings section.

    ``extra="forbid"`` turns a typo in config.yml into a startup error naming the
    offending key. Previously such a key was ignored, so the setting silently
    kept its default — the same silent-degradation shape this refactor exists to
    remove.
    """

    model_config = ConfigDict(populate_by_name=True, extra="forbid")


def _empty_when_none(value: Any) -> Any:
    """Treat a section written with no value as absent.

    ``openai:`` and ``mcp.servers:`` with nothing after them parse as None, which
    is how config.yml.example ships its optional sections. Rejecting that would
    make the shipped template unloadable; the old code raised TypeError on it.
    """
    return {} if value is None else value


EmptyWhenNone = BeforeValidator(_empty_when_none)


class OllamaSettings(_Section):
    base_url: str | None = None
    model: str = "llama3:8b"


class OpenAISettings(_Section):
    base_url: str | None = None
    api_key: str | None = None


class EmbeddingSettings(_Section):
    provider: str = "ollama"
    model: str = "nomic-embed-text"
    base_url: str | None = None
    dimension: int = Field(default=768, gt=0)
    # Semantic recall tuning. These live under `embedding` in config.yml, but
    # their environment names are the older RIVA_SEMANTIC_* spellings.
    top_k: int = Field(default=3, ge=1)
    threshold: float = Field(default=0.38, ge=0)


class DigestSettings(_Section):
    """The digest contract, shared by the generator, dispatcher, and CLI.

    Field names are flat (``signal_timeout``) even though config.yml nests Signal
    settings under ``digest.signal`` for readability; `load_settings` folds the
    nested spelling into these names.

    The bounds here are load-bearing: ``signal_timeout=0`` would make every send
    raise TimeoutExpired immediately, and ``max_retries=0`` would silently
    disable retries. Both used to be accepted.
    """

    enabled: bool = True
    output_dir: Path | None = None
    schedule_time: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    signal_enabled: bool = True
    signal_recipient: str | None = None
    signal_send_full: bool = True
    signal_timeout: float = Field(default=30.0, gt=0)
    signal_max_retries: int = Field(default=3, ge=1)
    signal_retry_delay: float = Field(default=3.0, ge=0)
    signal_retry_on_unknown: bool = False
    macos_fallback: bool = True
    # How old the newest stored conversation turn may be before a briefing says
    # so out loud, instead of presenting a frozen context as today's news.
    context_staleness_days: int = Field(default=2, ge=1)
    # The digest reports on recent activity, so with nothing recent to report it
    # only becomes a reworded repeat of the last briefing. When the newest turn
    # is older than this, no briefing is produced at all. Set to null to always
    # brief, however quiet it has been.
    max_context_age_days: int | None = Field(default=3, ge=1)

    @field_validator("signal_recipient", mode="before")
    @classmethod
    def _clean_recipient(cls, value: Any) -> Any:
        """Treat a blank recipient as unset, and accept an unquoted number."""
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None

    @classmethod
    def from_env_or_config(cls, config: dict | None = None) -> "DigestSettings":
        """Load just this section from config.yml and the environment.

        The name is the one callers already use (`DigestConfig.from_env_or_config`);
        it now returns this validated settings section rather than an
        independently-defined dataclass with a parallel set of field names.
        """
        return load_settings(config).digest


class McpServerSettings(_Section):
    api_key: str | None = None

    @field_validator("api_key", mode="before")
    @classmethod
    def _clean_api_key(cls, value: Any) -> Any:
        if value is None:
            return None
        cleaned = str(value).strip()
        return cleaned or None


class McpSettings(_Section):
    enabled: bool = True
    auto_approve_readonly: bool = True
    max_tool_iterations: int = Field(default=5, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0)
    server: Annotated[McpServerSettings, EmptyWhenNone] = Field(default_factory=McpServerSettings)
    # Server definitions are user-authored and open-ended, so this one stays a
    # free-form mapping rather than a closed schema.
    servers: Annotated[dict[str, Any], EmptyWhenNone] = Field(default_factory=dict)


class Settings(_Section):
    """The whole of config.yml plus the environment, validated."""

    provider: str = "ollama"
    model: str | None = None
    assistant_model: str | None = None
    thinking: bool = True
    streaming: bool = True
    data_dir: Path = Field(default_factory=lambda: Path.home() / ".riva")
    memory_router_laya: bool = False
    semantic_recall: bool = True

    ollama: Annotated[OllamaSettings, EmptyWhenNone] = Field(default_factory=OllamaSettings)
    openai: Annotated[OpenAISettings, EmptyWhenNone] = Field(default_factory=OpenAISettings)
    embedding: Annotated[EmbeddingSettings, EmptyWhenNone] = Field(default_factory=EmbeddingSettings)
    digest: Annotated[DigestSettings, EmptyWhenNone] = Field(default_factory=DigestSettings)
    mcp: Annotated[McpSettings, EmptyWhenNone] = Field(default_factory=McpSettings)

    @field_validator("provider", mode="before")
    @classmethod
    def _normalize_provider(cls, value: Any) -> Any:
        """Accept `provider: OPENAI` and reject a non-string before `.lower()` ever runs."""
        if not isinstance(value, str):
            raise ValueError("provider must be a string, e.g. 'ollama' or 'openai'")
        return value.strip().lower()

    @field_validator("data_dir", mode="before")
    @classmethod
    def _expand_data_dir(cls, value: Any) -> Any:
        return Path(value).expanduser() if value is not None else Path.home() / ".riva"

    @model_validator(mode="after")
    def _fill_derived_defaults(self) -> "Settings":
        """Fill the handful of defaults that are derived from another setting."""
        if self.embedding.base_url is None:
            self.embedding.base_url = self.ollama.base_url
        if self.digest.output_dir is None:
            self.digest.output_dir = self.data_dir / "digests"
        elif isinstance(self.digest.output_dir, Path):
            self.digest.output_dir = self.digest.output_dir.expanduser()
        return self


def _env_name(path: str) -> str:
    """``digest.signal_timeout`` -> ``RIVA_DIGEST_SIGNAL_TIMEOUT``."""
    return "RIVA_" + path.replace(".", "_").upper()


def _collect_env(model_cls: type[BaseModel], environ: Mapping[str, str], prefix: str = "") -> dict[str, Any]:
    """Build a nested mapping from the environment, guided by the schema.

    Walks the declared fields so the environment surface is derived from the
    schema rather than hand-maintained, then looks up the conventional name for
    the field's path and finally any legacy alias.
    """
    data: dict[str, Any] = {}
    for name, field in model_cls.model_fields.items():
        path = f"{prefix}{name}"
        for candidate in (_env_name(path), *LEGACY_ENV_ALIASES.get(path, ())):
            if candidate in environ:
                value = environ[candidate]
                # An empty variable means "unset", not "empty string": matching
                # the behaviour of the os.environ.get(...) calls this replaces.
                if value != "":
                    data[name] = value
                break
        else:
            sub = field.annotation
            if isinstance(sub, type) and issubclass(sub, BaseModel):
                nested = _collect_env(sub, environ, f"{path}.")
                if nested:
                    data[name] = nested
    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Return ``base`` with ``override`` applied, recursing into nested mappings."""
    result = dict(base)
    for key, value in override.items():
        existing = result.get(key)
        if isinstance(existing, dict) and isinstance(value, dict):
            result[key] = _deep_merge(existing, value)
        else:
            result[key] = value
    return result


def _fold_digest_signal(raw: dict[str, Any]) -> dict[str, Any]:
    """Fold config.yml's ``digest.signal.*`` spelling into the flat field names.

    config.yml groups Signal settings under ``digest: signal:`` because that
    reads well in a file; the model names them ``signal_*`` so their derived
    environment names match the documented RIVA_DIGEST_SIGNAL_* variables. Both
    spellings are accepted.
    """
    digest = raw.get("digest")
    if not isinstance(digest, dict):
        return raw
    signal = digest.get("signal")
    if not isinstance(signal, dict):
        return raw

    folded = {f"signal_{key}": value for key, value in signal.items()}
    folded.update({key: value for key, value in digest.items() if key != "signal"})
    return {**raw, "digest": folded}


def _fold_legacy_memory_keys(raw: dict[str, Any]) -> dict[str, Any]:
    """Fold the pre-``memory_router_laya`` key shapes into the canonical one.

    Three spellings have been accepted over time: ``memory_router_laya`` (current),
    ``memory_laya`` (flat), and a ``memory:`` section holding ``laya``. Each
    legacy spelling is removed as it is folded, because it is not part of the
    schema and would otherwise trip ``extra="forbid"``.
    """
    if "memory_router_laya" in raw:
        return raw

    if "memory_laya" in raw:
        folded = {key: value for key, value in raw.items() if key != "memory_laya"}
        folded["memory_router_laya"] = raw["memory_laya"]
        return folded

    nested = raw.get("memory")
    if isinstance(nested, dict) and "laya" in nested:
        folded = {key: value for key, value in raw.items() if key != "memory"}
        folded["memory_router_laya"] = nested["laya"]
        return folded

    return raw


def read_config_file(path: Path | None = None) -> dict[str, Any]:
    """Load config.yml, returning an empty mapping when it is absent."""
    config_path = path or CONFIG_PATH
    if not config_path.is_file():
        return {}
    return yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}


def load_dotenv_into_environ(path: Path | None = None) -> None:
    """Populate os.environ from .env without overriding real environment variables.

    This stays an explicit side effect because other modules read os.environ
    directly — common/llm/providers.py, common/llm/embeddings.py,
    common/memory/store.py, and common/profile/store.py all resolve their own
    settings that way.
    """
    load_dotenv(path or ENV_PATH, override=False)


def load_settings(
    config: dict | None = None,
    environ: Mapping[str, str] | None = None,
) -> Settings:
    """Resolve settings from config.yml, then the environment, then defaults.

    Precedence is one line of intent: the environment overrides the file, and the
    schema supplies the rest. Passing ``config`` replaces the file and passing
    ``environ`` replaces the environment, which is what tests use to stay
    deterministic.

    This function does not touch the environment itself — ``.env`` is loaded into
    os.environ once, by `riva_agent.config` at import, so that the values are
    visible both here and to the modules that read os.environ directly.
    """
    raw = read_config_file() if config is None else config
    raw = _fold_legacy_memory_keys(_fold_digest_signal(raw or {}))
    merged = _deep_merge(raw, _collect_env(Settings, environ if environ is not None else os.environ))
    return Settings.model_validate(merged)


_settings: Settings | None = None


def get_settings() -> Settings:
    """Return the process-wide settings, loading and validating on first use."""
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reset_settings_cache() -> None:
    """Drop the cached settings.

    Exists for tests and for a future `riva config reload`; production code
    should keep using the value resolved at startup.
    """
    global _settings
    _settings = None

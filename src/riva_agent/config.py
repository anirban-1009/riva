"""Resolved configuration for the rest of the application.

Every setting is declared, typed, and validated in `riva_agent.settings`. This
module exposes that result under the flat names the codebase already imports
(`config.DATA_DIR`, `config.MCP_TIMEOUT_SECONDS`, ...), so the migration is
invisible to callers.

New code should prefer `riva_agent.settings.get_settings()`, where the values are
grouped, typed, and documented. See
`docs/architecture/configuration-model.md`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import ValidationError

from riva_agent.settings import (
    DigestSettings,
    Settings,
    get_settings,
    load_dotenv_into_environ,
    load_settings,
)

# Populate os.environ from .env before anything reads it. This is an explicit
# side effect on purpose: modules outside this package resolve their own
# settings straight from the environment (common/llm/providers.py,
# common/llm/embeddings.py, common/memory/store.py, common/profile/store.py),
# so the values have to be in os.environ, not just in a Settings object.
load_dotenv_into_environ()

try:
    _settings: Settings = get_settings()
except ValidationError as exc:
    # Reported from the import site rather than as a raw traceback: a
    # misconfigured environment should stop the process with a readable reason,
    # not a stack trace through pydantic internals.
    raise SystemExit(f"Invalid configuration:\n\n{exc}\n") from None

# --- Model backends ---------------------------------------------------------
PROVIDER: str = _settings.provider
# When set, every /v1/chat/completions request uses this model regardless of
# what the client asks for.
MODEL: str | None = _settings.model
OLLAMA_BASE_URL: str | None = _settings.ollama.base_url
OLLAMA_MODEL: str = _settings.ollama.model
OPENAI_BASE_URL: str | None = _settings.openai.base_url
OPENAI_API_KEY: str | None = _settings.openai.api_key

# Default concrete model for Assistant Mode ("riva") requests: an explicit
# assistant_model wins, then the global model override, then the Ollama default.
ASSISTANT_MODEL: str = _settings.assistant_model or _settings.model or "llama3:8b"

# When False, "think" is disabled outright regardless of prompt content or model
# capability; True leaves the per-request heuristic in reasoning.py in charge.
THINKING_ENABLED: bool = _settings.thinking

# When False, every /v1/chat/completions request is forced non-streaming.
STREAMING_ENABLED: bool = _settings.streaming

# Directory holding the local SQLite stores (profile.db, memory.db).
DATA_DIR: Path = _settings.data_dir

# --- Memory router ----------------------------------------------------------
# True loads the in-process Laya MLX SLM (~800 MB RAM); False (default) uses the
# deterministic regex heuristics (< 0.2ms, 0 MB extra).
MEMORY_ROUTER_LAYA_ENABLED: bool = _settings.memory_router_laya
MEMORY_LAYA_ENABLED: bool = MEMORY_ROUTER_LAYA_ENABLED

# --- Embeddings and semantic recall (M4) ------------------------------------
EMBEDDING_PROVIDER: str = _settings.embedding.provider
EMBEDDING_MODEL: str = _settings.embedding.model
EMBEDDING_BASE_URL: str | None = _settings.embedding.base_url
EMBEDDING_DIMENSION: int = _settings.embedding.dimension
SEMANTIC_RECALL_ENABLED: bool = _settings.semantic_recall
SEMANTIC_TOP_K: int = _settings.embedding.top_k
SEMANTIC_DISTANCE_THRESHOLD: float = _settings.embedding.threshold

# --- Proactive local digests (M5) -------------------------------------------
DIGEST_ENABLED: bool = _settings.digest.enabled
DIGEST_OUTPUT_DIR: Path = _settings.digest.output_dir or (_settings.data_dir / "digests")
DIGEST_SCHEDULE_TIME: str = _settings.digest.schedule_time
DIGEST_SIGNAL_ENABLED: bool = _settings.digest.signal_enabled
DIGEST_SIGNAL_RECIPIENT: str | None = _settings.digest.signal_recipient
DIGEST_SIGNAL_SEND_FULL: bool = _settings.digest.signal_send_full
DIGEST_MACOS_FALLBACK: bool = _settings.digest.macos_fallback


def get_digest_config(cfg: dict | None = None) -> dict[str, Any]:
    """Resolve the digest section as a mapping.

    Retained for callers that index by key. Prefer `DigestSettings.from_env_or_config()`
    or `get_settings().digest`, which are typed and validated.
    """
    digest: DigestSettings = load_settings(cfg).digest if cfg is not None else _settings.digest
    return digest.model_dump()


# --- Model Context Protocol (M6) --------------------------------------------
MCP_ENABLED: bool = _settings.mcp.enabled
MCP_AUTO_APPROVE_READONLY: bool = _settings.mcp.auto_approve_readonly
MCP_MAX_TOOL_ITERATIONS: int = _settings.mcp.max_tool_iterations
MCP_TIMEOUT_SECONDS: float = _settings.mcp.timeout_seconds
MCP_SERVERS: dict[str, Any] = _settings.mcp.servers
MCP_API_KEY: str | None = _settings.mcp.server.api_key

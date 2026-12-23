# How Riva Resolves Configuration

> Mirrors the [wiki](https://github.com/anirban-1009/riva/wiki/Configuration-Model) — the wiki is the canonical source; update it first.

How a setting gets from `config.yml` or an environment variable into the code
that uses it — and why the answer used to take three files and a
grep to work out.

The change described here replaced ~28 hand-written `os.environ.get(...)`
expressions and their inline `int()`/`float()`/`bool()` coercions with one
declared schema. This document is the explanation: the pattern, the reasoning,
the traps that shaped it, and what to do when you add the next setting.

## The 30-second version

| Layer | Lives in | Notes |
|---|---|---|
| 1. `config.yml` | repo root (gitignored) | what you edit day to day; `config.yml.example` is the tracked template |
| 2. environment | `.env`, your shell, launchd | **overrides** the file whenever both set the same thing |
| 3. the schema | `src/riva_agent/settings.py` | types, defaults, and validation bounds for everything |

The schema is the tie-breaker and the contract. Nothing else decides what a
valid value looks like.

## The precedence ladder, worked

Take `digest.signal.timeout`, which has all three layers available:

```python
# src/riva_agent/settings.py
signal_timeout: float = Field(default=30.0, gt=0)
```

| Situation | Result | Why |
|---|---|---|
| nothing configured anywhere | `30.0` | the schema default |
| `config.yml` has `digest: signal: timeout: 12.0` | `12.0` | the file overrides the default |
| shell has `RIVA_DIGEST_SIGNAL_TIMEOUT=45` and the file says `12.0` | `45.0` | the environment overrides the file |
| `RIVA_DIGEST_SIGNAL_TIMEOUT=0` | **startup error** | the schema says `gt=0` |

You can watch the merge happen without starting anything:

```bash
RIVA_DIGEST_SIGNAL_TIMEOUT=45 python -c "
from riva_agent.settings import get_settings
print(get_settings().digest.signal_timeout)"
```

## Every setting is declared exactly once

The environment variable name is derived from the field's path in the schema:
`digest.signal_timeout` becomes `RIVA_DIGEST_SIGNAL_TIMEOUT`. There is no
registration step, and no second list to keep in sync:

```python
class DigestSettings(_Section):
    """The digest contract, shared by the generator, dispatcher, and CLI."""

    enabled: bool = True
    output_dir: Path | None = None  # RIVA_DIGEST_OUTPUT_DIR
    schedule_time: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    signal_enabled: bool = True  # RIVA_DIGEST_SIGNAL_ENABLED
    signal_recipient: str | None = None  # RIVA_DIGEST_SIGNAL_RECIPIENT
    signal_timeout: float = Field(default=30.0, gt=0)  # RIVA_DIGEST_SIGNAL_TIMEOUT
    signal_max_retries: int = Field(default=3, ge=1)  # RIVA_DIGEST_SIGNAL_MAX_RETRIES
```

Adding `signal_retry_on_unknown: bool = False` to that class *is* the whole
change: it gets `RIVA_DIGEST_SIGNAL_RETRY_ON_UNKNOWN`, a default, a type, and
validation for free.

Before, the same setting needed four coordinated edits — a module constant, an
`os.environ.get` with its own coercion, a key in the dict returned by
`get_digest_config()`, and a field on the `DigestConfig` dataclass. Miss one and
the setting silently did nothing.

## Where to read configuration from

| You are | Use | Why |
|---|---|---|
| new code | `from riva_agent.settings import get_settings` → `settings.digest.signal_timeout` | typed, grouped, one source |
| existing code | `config.DIGEST_SIGNAL_RECIPIENT` | unchanged flat names, resolved from the settings object |
| digest internals | `DigestConfig` (an alias for `DigestSettings`) | one definition, so the generator, dispatcher, and CLI cannot disagree |

`config.py` is now a compatibility layer: it loads settings once, converts a
validation failure into a readable `SystemExit`, and exposes the 33 flat names
the rest of the codebase imports. It holds no logic of its own.

## Why this does not use `pydantic-settings`

`pydantic-settings` looks like the obvious fit, and it was the first thing
tried. It was removed because two of its behaviours fight this codebase's
requirements, and both were confirmed by experiment rather than assumed:

**1. Its environment source ignores nested models.** Fields on a nested
`BaseModel` are not read from the environment at all unless you configure
`env_nested_delimiter`, which would rename every variable:
`RIVA_DIGEST_SIGNAL_TIMEOUT` would have to become
`RIVA_DIGEST__SIGNAL__TIMEOUT`. The existing names are load-bearing — they are
in the launchd plist, in `.env`, and in this documentation — so renaming them to
suit a library was not an option.

**2. A per-field `validation_alias` collides with the file sources.** Giving
`timeout` the alias `RIVA_DIGEST_SIGNAL_TIMEOUT` made the YAML source emit its
key as `RIVA_DIGEST_SIGNAL_TIMEOUT` instead of `timeout`. The result was that a
value from the *file* beat the environment for top-level fields while the
environment won for nested ones — a precedence rule nobody can hold in their
head, arrived at silently:

```
FlatEnvSource:          {'provider': 'env-provider', ...}
YamlConfigSettingsSource:{'RIVA_PROVIDER': 'yaml-provider', ...}
RESULT provider:        yaml-provider      # the file won a fight the env should have
RESULT nested recipient: env-recipient     # ...but not here
```

So the split is deliberate: **pydantic for the schema and validation, an
explicit loader for the merge.** `load_settings()` is about five lines of
readable intent, and you can point at the line that decides precedence. That is
worth more here than a framework's configuration surface.

## It fails loudly now, on purpose

The audit that prompted this change found the pipeline degrading silently for
two weeks. Configuration had the same disease: every malformed value was
swallowed and replaced with a default, which made a typo indistinguishable from
not setting the value at all.

| Situation | Before | After |
|---|---|---|
| `signal_timeout: 3O` (letter O) | silently `30.0` | `Invalid configuration: digest.signal_timeout … unable to parse string as a number` |
| `signal_timeout: 0` | accepted; every send raised `TimeoutExpired` immediately | rejected — must be greater than 0 |
| `signal_max_retries: 0` | accepted; retries silently disabled | rejected — must be ≥ 1 |
| `schedule_time: 8am` | accepted; failed later in the scheduler | rejected with the expected `HH:MM` pattern |
| `digset:` (typo) | ignored; the real setting kept its default | rejected, naming `digset` |
| `RIVA_MCP_MAX_TOOL_ITERATIONS=lots` | `ValueError` at import — **every** command died with a traceback | rejected with the field named, via `SystemExit` |
| `auto_approve_readonly: "false"` | `bool("false")` is `True` → read-only auto-approval silently **enabled** | rejected; a real `false` is required |
| `thinking: "false"` | truthy string → thinking stayed on | parsed as `False` |
| `provider: 123` | `AttributeError: 'int' object has no attribute 'lower'` | rejected: “provider must be a string” |
| `mcp.servers:` with no entries | `TypeError: 'NoneType' object is not iterable` | empty section, treated as absent |

The last one is why `config.yml.example` was unloadable: it ships optional
sections with no values, so copying the template produced a crash. There is now
a test that loads the shipped template, because it is the first thing a new
checkout tries.

## Adding a new setting

1. **Add the field** to the right section in `settings.py`, with a type, a
   default, and bounds if it has any (`gt=0`, `ge=1`, a `pattern`).
2. **Check its environment name.** It is derived: `RIVA_` + the field's path,
   uppercased, dots to underscores. If the name you want is different — usually
   because the setting predates this schema — add it to `LEGACY_ENV_ALIASES`
   with a comment saying what uses it. That table exists so old names keep
   working; it should not grow casually.
3. **Document it in `config.yml.example`**, which is the tracked template.
4. **Add a test** in `tests/riva_agent/test_config.py`, passing `config=` and
   `environ=` explicitly so it does not depend on the machine's environment.
5. If you are replacing a `config.<NAME>` module constant, keep the name. The
   flat names are what 13 modules import.

## What still works, deliberately

Compatibility was a hard requirement of this change, so the following are
preserved and covered by tests:

- **All 28 existing environment variable names.** The derived convention
  reproduces every `RIVA_*` name the code already used; the handful that do not
  follow it (`PROVIDER`, `MODEL`, `OPENAI_BASE_URL`, `OPENAI_API_KEY`,
  `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `RIVA_MEMORY_LAYA`,
  `RIVA_SEMANTIC_TOP_K`, `RIVA_SEMANTIC_DISTANCE_THRESHOLD`,
  `RIVA_MCP_TIMEOUT`, `RIVA_MCP_API_KEY`, `RIVA_API_KEY`) are in
  `LEGACY_ENV_ALIASES`. Where both spellings are set, the `RIVA_`-prefixed one
  wins, matching the previous `os.environ.get("RIVA_X") or os.environ.get("X")`.
- **All three `memory_router_laya` spellings** — `memory_router_laya`,
  `memory_laya`, and the older `memory: laya:` section.
- **Both digest spellings** — `digest.signal.timeout` (what `config.yml` uses
  because it reads well) and the flat `digest.signal_timeout`. One small
  function, `_fold_digest_signal`, bridges them, because the model's flat field
  names are what make the environment names come out right.
- **`.env` still lands in `os.environ`.** Four modules outside this package
  (`common/llm/providers.py`, `common/llm/embeddings.py`,
  `common/memory/store.py`, `common/profile/store.py`) read `os.environ`
  directly, so `config.py` populates it at import with `override=False` —
  meaning a real environment variable still beats `.env`, as before.
- **`DigestConfig`** remains importable and constructible by keyword.

One subtle shift: an environment variable set to the empty string now means
“unset” and falls through to the next layer. Previously an empty boolean
variable evaluated to `False`. Empty means unset is the less surprising
reading, and it is consistent across every type now.

## Testing configuration

Always pass both inputs explicitly; `load_settings` never touches `os.environ`
itself, so a test cannot be perturbed by the machine it runs on:

```python
from riva_agent.settings import load_settings


def test_timeout_can_be_overridden():
    settings = load_settings(
        {"digest": {"signal": {"timeout": 10.0}}},
        environ={"RIVA_DIGEST_SIGNAL_TIMEOUT": "45"},
    )
    assert settings.digest.signal_timeout == 45.0
```

`get_settings()` caches the resolved settings for the process;
`reset_settings_cache()` drops the cache for tests that need to re-resolve.

## Related

- [Digest Reliability Audit](../digest/digest-reliability-audit.md) — the
  silent-degradation findings that set the tone for this work.
- [Digest Reliability Remediation Plan](../digest/digest-reliability-remediation.md)
  — where the remaining pipeline work is tracked.

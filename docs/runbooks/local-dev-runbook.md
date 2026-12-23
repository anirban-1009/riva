# Local Dev Runbook: Starting, Checking, and Recovering the Stack

> Mirrors the [wiki](https://github.com/anirban-1009/riva/wiki/Local-Dev-Runbook) — the wiki is the canonical source; update it first.

Command reference for running `riva-agent` locally against the current
inference backend (`mlx_lm.server` + MLX, see `../inference/local-model-memory.md`
and `../inference/model-context-window.md` for how this setup was chosen). Kept
separate from the investigation docs since this one's meant to be looked up
quickly, not read start to end.

## Ports in play

| Port | What's on it | Managed by |
|---|---|---|
| `8085` | `riva-agent` gateway (`/v1/chat/completions`, etc.) | `uv run` — manual, not a service |
| `8081` | `mlx_lm.server` (current inference backend) | `nohup` — manual, not a service |
| `8086` | `riva mcp serve` (MCP SSE transport) | `uv run` — manual / background (`--transport sse`) |
| `11434` | Ollama (only relevant if `config.yml`'s `provider` is switched back to `ollama`) | `Ollama.app` — auto-starts, a real macOS service |

`mlx_lm.server` doesn't survive a reboot or crash on its own — if the
machine restarts, it needs to be started manually again before the gateway
can serve requests. Ollama does survive reboots (`Ollama.app` relaunches
it), so no action needed there unless it's been quit manually.

## Bringing the stack up

### Automated startup (Recommended)

Use the dev stack orchestration script, which handles environment validation, dependency installation, model setup, and service orchestration:

- **Platform validation**: Verifies macOS on Apple Silicon (`arm64`). If run on an Intel Mac or Linux, it alerts you to configure `provider: ollama` instead.
- **Automatic `mlx-lm` bootstrap**: If `mlx_lm.server` is not found in `PATH`, the script prompts to install it automatically via `uv tool install mlx-lm` (or `pip install --user mlx-lm`).
- **Interactive model selection**: Reads `model:` from `config.yml`. If unconfigured, interactively prompts to select from recommended pre-quantized MLX models (Gemma 4, Qwen 2.5, Llama 3.1) or specify a custom Hugging Face model, with the option to persist the choice to `config.yml`.
- **Hugging Face cache & download detection**: Detects whether the model is already downloaded in `~/.cache/huggingface/hub/`. If missing, it notifies you that weights are downloading and expands the startup timeout budget to 10 minutes (with process crash detection).
- **Provider-aware**: Automatically skips MLX startup if `provider: ollama` is active in `config.yml` and verifies Ollama on port 11434.

```bash
# Start the full stack (background)
./scripts/start_stack.sh start

# Start in Dev mode (foreground gateway with auto-reload on src/ & common/)
./scripts/start_stack.sh dev

# Other commands available
./scripts/start_stack.sh status   # Check ports 8081, 8085 and service health
./scripts/start_stack.sh logs     # Follow combined logs (~/.riva/logs/)
./scripts/start_stack.sh chat     # Start stack and launch OpenClaw TUI
./scripts/start_stack.sh stop     # Stop MLX and Gateway background processes
./scripts/start_stack.sh restart  # Restart the full stack
```

### Manual startup (Step-by-Step)

If you prefer starting services manually or need to isolate an issue, start in this order — the gateway doesn't hard-fail if the backend isn't up yet, but requests will error until it is.

**1. Start `mlx_lm.server`** (skip if already running — check first with the
port-check command below):

```bash
mlx_lm.server --model mlx-community/gemma-4-E4B-it-qat-4bit --port 8081
```

To run it in the background instead of tying up a terminal:

```bash
nohup mlx_lm.server --model mlx-community/gemma-4-E4B-it-qat-4bit --port 8081 \
  > /tmp/mlx_server.log 2>&1 &
disown
```

**2. Start the `riva-agent` gateway**. `config.yml`'s `openai.base_url`
already points at it (see below), so no env var override is needed:

```bash
uv run --package riva-agent uvicorn riva_agent.api.gateway:app --host 0.0.0.0 --port 8085
```

Or backgrounded:

```bash
nohup uv run --package riva-agent uvicorn riva_agent.api.gateway:app \
  --host 0.0.0.0 --port 8085 > /tmp/riva_dev.log 2>&1 &
disown
```

`config.yml`'s relevant section:

```yaml
provider: openai
model: mlx-community/gemma-4-E4B-it-qat-4bit

openai:
  base_url: http://localhost:8081/v1
```

(`OPENAI_BASE_URL` / `OPENAI_API_KEY` env vars still work as a fallback if
`openai.base_url` / `openai.api_key` aren't set in `config.yml` — see
`riva_agent/config.py`.)

## Health checks

```bash
# mlx_lm.server responding?
curl -s -o /dev/null -w "mlx_lm.server: %{http_code}\n" http://localhost:8081/v1/models

# gateway responding, and can it reach the backend?
curl -s -o /dev/null -w "gateway: %{http_code}\n" http://localhost:8085/v1/models

# end-to-end chat request
curl -s -X POST http://localhost:8085/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"whatever","messages":[{"role":"user","content":"reply with just the word OK"}]}'
```

A `200` from `/v1/models` on both ports means the chain is healthy. If the
gateway is up but the chat request errors, the backend (`mlx_lm.server`) is
the most likely place to look first — check its own health check above.

For everything the daily digest depends on, `riva digest doctor` covers all of
the above in one command, plus the Signal bridge, how fresh the stored
conversation context is, and whether the launchd agent is loaded. Start there
before reaching for the individual curls.

## Checking what's on a port

```bash
# see what's listening on (or connected to) a specific port
lsof -nP -iTCP:8085 -sTCP:LISTEN
lsof -nP -iTCP:8081 -sTCP:LISTEN
lsof -nP -iTCP:11434 -sTCP:LISTEN

# see ALL connections (not just listeners) to a port — useful for spotting
# a client mid-request, or confirming nothing unexpected is connected
lsof -nP -iTCP:8085
```

No output from the `-sTCP:LISTEN` form means nothing is bound to that port.

## Killing a stuck process on a port

```bash
# find the PID, then kill it directly
lsof -nP -iTCP:8085 -sTCP:LISTEN
kill <PID>

# one-liner: find and kill in one shot
lsof -nP -iTCP:8085 -sTCP:LISTEN | awk 'NR==2{print $2}' | xargs kill

# confirm the port is actually free afterward
lsof -nP -iTCP:8085 -sTCP:LISTEN || echo "port free"
```

If `kill` doesn't work (rare — usually only if the process is wedged),
escalate to `kill -9 <PID>`, but try a plain `kill` first so the process can
shut down cleanly (release the port, flush logs, etc.) rather than being cut
off mid-operation.

## Common recovery scenarios

**"Address already in use" when starting the gateway or `mlx_lm.server`:**
something's already bound to that port — almost always a previous instance
still running. Find and kill it (see above), confirm the port is free, then
retry the start command.

**`mlx_lm.server` command not found:**
If `./scripts/start_stack.sh` reports that `mlx_lm.server` is missing, the script will offer to install it automatically. You can also install it manually via `uv tool install mlx-lm` (or `pip install --user mlx-lm`). Ensure `~/.local/bin` is in your `$PATH`. Note that MLX is Apple Silicon only (`arm64` macOS); on Intel or Linux, use `provider: ollama`.

**First-run model download taking time:**
When loading a model for the first time, `mlx_lm.server` downloads weights from Hugging Face into `~/.cache/huggingface/hub/`. The script automatically allows up to 10 minutes for this initial download. You can observe the live download progress in a separate terminal with `./scripts/start_stack.sh logs` or `tail -f ~/.riva/logs/mlx_server.log`.

**`mlx_lm.server` command not found:**
If `./scripts/start_stack.sh` reports that `mlx_lm.server` is missing, the script will offer to install it automatically. You can also install it manually via `uv tool install mlx-lm` (or `pip install --user mlx-lm`). Ensure `~/.local/bin` is in your `$PATH`. Note that MLX is Apple Silicon only (`arm64` macOS); on Intel or Linux, use `provider: ollama`.

**First-run model download taking time:**
When loading a model for the first time, `mlx_lm.server` downloads weights from Hugging Face into `~/.cache/huggingface/hub/`. The script automatically allows up to 10 minutes for this initial download. You can observe the live download progress in a separate terminal with `./scripts/start_stack.sh logs` or `tail -f ~/.riva/logs/mlx_server.log`.

**Gateway requests hang or time out:** check whether `mlx_lm.server` is
still alive (`ps aux | grep mlx_lm.server`) — if the process died silently,
restart it (step 1 above), no need to restart the gateway.

**Switching back to Ollama** (e.g. to compare against `gemma4-q3-16k` or the
original `gemma4:12b-mlx` again): edit `config.yml` — the `openai:` section
is simply ignored when `provider` isn't `openai`, no need to remove it:

```yaml
provider: ollama
model: gemma4-q3-16k   # or gemma4:12b-mlx, or any other pulled Ollama tag
```

Then restart the gateway (Ollama's own default `http://localhost:11434`
applies automatically):

```bash
uv run --package riva-agent python -m riva_agent
```

## Riva CLI: Trust Surface & Storage Operations

The `riva` CLI (`riva_agent/cli.py`) serves as the core user trust surface and local hygiene tool. It allows direct inspection, correction, compaction, and disaster recovery of all local stores without writing custom scripts or raw SQL.

Commands default to operating on databases and logs located in `~/.riva/` (or the directory specified by `RIVA_DATA_DIR`).

### 1. Direct Assistant Querying (`riva ask`)

Stream an end-to-end conversation turn through the assistant pipeline with profile context injection and episodic turn persistence:

```bash
uv run riva ask "What are my main goals for this quarter?"
```

> For full examples of supported query categories, profile memory recall, and the architecture roadmap, see [[Assistant Capabilities]].

### 2. User Profile Management (`riva profile`)

Inspect, edit, update, or prune persistent profile entries stored in `profile.db`:

```bash
# Show formatted profile context injected into assistant prompts
uv run riva profile show

# Edit entire profile in your favorite editor ($EDITOR) as YAML
uv run riva profile edit

# List all profile entries
uv run riva profile list

# Filter entries by category (e.g., facts, constraints, goals, preferences)
uv run riva profile list --category facts
uv run riva profile list --category constraints

# Retrieve a single key
uv run riva profile get location

# Set or update a key
uv run riva profile set location "Munich" --category facts
uv run riva profile set diet "No peanuts" --category constraints

# Delete a key
uv run riva profile delete location
```

### 3. Episodic Memory & Human-in-the-Loop Review (`riva memory`)

Inspect recorded conversation history, review staged candidate facts extracted from past conversations, and permanently purge turns:

```bash
# List recent conversation turns across sessions
uv run riva memory list
uv run riva memory list --limit 20

# View staged candidate memories awaiting human review
uv run riva memory list --pending

# Accept a staged candidate memory into the durable user profile
uv run riva memory accept <id>

# Reject an unwanted candidate memory
uv run riva memory reject <id>

# Permanently delete a sensitive or erroneous conversation turn
uv run riva memory forget <id>
```

### 4. Storage Telemetry, Compaction & Hygiene (`riva storage`)

Keep database files compact, reclaim deleted SQLite pages, enforce log bounds, and snapshot databases.

#### Check Storage Telemetry (`status`)
Aggregates file size on disk, active WAL/SHM file overhead, table row counts, and total log footprint in `~/.riva/logs/`:

```bash
uv run riva storage status
```

#### Reclaim Disk Space (`vacuum`)
Executes `VACUUM` and `PRAGMA wal_checkpoint(TRUNCATE)` on both `memory.db` and `profile.db` to release free pages to the filesystem and truncate WAL logs to zero bytes:

```bash
uv run riva storage vacuum
```

#### Retention Pruning & Log Rotation (`prune`)
Prunes raw conversation turns older than the retention threshold (default: 30 days) and unreviewed candidate memories older than the review threshold (default: 7 days). It also checks `~/.riva/logs/` (`gateway.log`, `mlx_server.log`, `riva_gateway.log`), rotating any log over 50MB using a copytruncate strategy (retaining up to 3 rotations):

```bash
# Preview deleted rows and log rotation candidates without altering files (dry run)
uv run riva storage prune --dry-run

# Execute pruning with default thresholds (30 days turns, 7 days pending)
uv run riva storage prune

# Customize retention windows
uv run riva storage prune --turns-days 60 --pending-days 14
# or using the --turns-older-than alias:
uv run riva storage prune --turns-older-than 45
```

#### Online Point-in-Time Snapshots (`backup`)
Uses SQLite `VACUUM INTO` to create non-blocking, consistent point-in-time database snapshots in `~/.riva/backups/`:

```bash
uv run riva storage backup
# Outputs created backup paths:
#   ~/.riva/backups/memory_YYYYMMDD_HHMMSS.db
#   ~/.riva/backups/profile_YYYYMMDD_HHMMSS.db
```

#### Disaster Recovery / Restore Procedure
To restore state from a backup:
1. Stop running stack services (`./scripts/start_stack.sh stop`).
2. Copy the backup file over the active store:
   ```bash
   cp ~/.riva/backups/memory_20260927_204127.db ~/.riva/memory.db
   cp ~/.riva/backups/profile_20260927_204127.db ~/.riva/profile.db
   ```
3. Remove stale WAL/SHM files:
   ```bash
   rm -f ~/.riva/*.db-wal ~/.riva/*.db-shm
   ```
4. Restart the stack (`./scripts/start_stack.sh start`).

### 5. Chat Session Management & Signal Integration

Riva manages conversation context on a per-session basis. This allows conversation turns in `memory.db` to be scoped to discrete dialogues while persistent facts remain global in `profile.db`.

#### Triggering New Sessions from Signal
When interacting with Riva through Signal (routed via OpenClaw to Riva AI Gateway), users can start a new session at any time:
- **Instant Reset**: Send `/clear`, `/new_session`, `/start`, or `new session` in Signal. Riva Gateway immediately rotates the active session ID in `~/.riva/session.id` and replies with:
  > `✨ New chat session started. Previous conversation context has been cleared.`
  *(This bypasses LLM inference entirely).*
- **Reset with Query**: Send `/new <your prompt>` (e.g. `/new What are the key priorities this week?`). Riva resets the active session, clears previous turns from the request history, and answers the query in the fresh session.
- **Direct API Call**:
  ```bash
  curl -X POST http://localhost:8085/v1/session/new
  # Response: {"status":"ok","session_id":"<new-uuid>","message":"✨ New chat session started."}
  ```

#### CLI Session Management (`riva session`)
```bash
# Start a new session and save to ~/.riva/session.id
uv run riva session new

# Inspect the active session ID
uv run riva session id

# List recent sessions along with turn count and last turn timestamp
uv run riva session list
uv run riva session list --limit 15
```

### 6. Proactive Daily Digests & Scheduling (`riva digest`)

Riva can synthesize proactive daily digests and deliver them directly to your Signal app (via OpenClaw's CLI bridge) with fallback to native macOS notifications, archived in `~/.riva/digests/`.

#### Generate & Inspect Digests
```bash
# Preview digest without writing files or dispatching notifications
uv run riva digest generate --dry-run

# Generate today's briefing and dispatch via Signal (or macOS fallback)
uv run riva digest generate

# Force a briefing even when nothing recent is in context
uv run riva digest generate --force

# Enrich briefing with live external research & Notion notes via Lighthouse Genie
uv run riva digest generate --with-mcp

# Generate for a specific date without sending notifications
uv run riva digest generate --date 2026-11-01 --no-notify

# List previously archived digests
uv run riva digest list

# View a specific digest
uv run riva digest show 2026-11-01
```

A briefing is only produced when the newest stored conversation turn is no older
than `digest.max_context_age_days` (3 by default). Past that there is nothing new
to report, so the run is skipped and appended to the run log as a skip, rather
than sending a reworded repeat of the previous briefing. `--force` overrides it
for one run.

#### Test Notification Dispatch
```bash
# Test native macOS banner notification
uv run riva digest test-notify --channel macos

# Test Signal dispatch (requires OpenClaw and recipient number)
uv run riva digest test-notify --channel signal --recipient "+1234567890"
```

#### Manage Background `launchd` Scheduler
```bash
# Check if daily launchd schedule is installed and loaded
uv run riva digest schedule status

# Install launchd agent for daily execution (e.g. 08:00 AM)
uv run riva digest schedule install --time "08:00"

# Uninstall and disable launchd agent
uv run riva digest schedule uninstall
```

#### Digest pipeline health (`doctor`)

```bash
# One report: inference backend, its fallback, the Signal bridge, the gateway,
# context freshness, the scheduler, and the last few runs
uv run riva digest doctor

# ...or show more run history
uv run riva digest doctor --runs 20
```

Required checks are marked `✔`/`✖` and informational ones with `•`, so "the
fallback is carrying the pipeline" reads differently from "the pipeline cannot
run at all". The exit status is always 0 — it is a report, not a gate.

Two things it reports are worth watching for on a quiet machine: an absent
inference backend (briefings are then written by the Ollama fallback), and stale
context (nothing new has been stored, usually because the gateway is not
running). A briefing built on stale context says so in the message itself.

Every run also appends one JSON line to `~/.riva/logs/digest-runs.jsonl`
recording the tier that wrote the briefing, its latency, how fresh its context
was, and whether the message reached anyone:

```bash
tail -5 ~/.riva/logs/digest-runs.jsonl | python3 -m json.tool --json-lines
```

### 7. Model Context Protocol (MCP) Management & Server (`riva mcp`)

Manage external tool integrations and expose Riva's local memory to external AI clients (Claude Desktop, Cursor):

```bash
# Register an external MCP server
uv run riva mcp add search uvx duckduckgo-mcp-server

# List configured servers and inspect discovered tools
uv run riva mcp list
uv run riva mcp tools search

# Test connection and tool execution
uv run riva mcp test search
uv run riva mcp call search search '{"query": "Apple Silicon MLX", "max_results": 2}'

# Run Riva as an MCP Server (stdio transport for desktop clients)
uv run riva mcp serve

# Run Riva as an MCP SSE Server (HTTP streaming on port 8086)
uv run riva mcp serve --transport sse --port 8086
```

#### Authentication & Environment Secrets
Sensitive tokens and server authentication keys belong in `.env` (copy from `.env.example`):
- `RIVA_MCP_API_KEY`: Required token for incoming MCP connections when authentication is active.
  - SSE transport: Clients provide header `X-Riva-API-Key: <token>` or `Authorization: Bearer <token>`.
  - Stdio transport: Clients pass `RIVA_MCP_API_KEY` in environment.

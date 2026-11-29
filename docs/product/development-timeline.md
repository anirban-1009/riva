# Riva Agent: Development Timeline & Roadmap

> Mirrors the [wiki](https://github.com/anirban-1009/riva/wiki/Development-Timeline) — the wiki is the canonical source; update it first.

Based on the canonical specifications in the [Product Definition](https://github.com/anirban-1009/riva/wiki/Product-Definition) and [Architecture](../architecture/architecture.md), this document outlines a phased development timeline to deliver Riva as a private, persistent personal assistant.

---

## Roadmap Overview & Milestones

```mermaid
gantt
  title Riva Development Timeline
  dateFormat  YYYY-MM-DD
  axisFormat  %b %d

  M0 - Gateway Hardening & Guard              :done, m0, 2026-09-22, 4d
  M1 - Central Profile Store (SQLite)         :done, m1, after m0, 5d
  M2 - Episodic Memory & Router               :done, m2, after m1, 7d
  M3 - Trust Surface, Storage & CLI           :done, m3, after m2, 5d
  v1 Checkpoint & Privacy Check               :done, crit, v1_done, after m3, 2d
  M4 - Semantic Recall (sqlite-vec)           :done, m4, after v1_done, 7d
  M5 - Proactive Digests (Signal via OpenClaw):done, m5, after m4, 5d
  M6 - MCP Pure Infrastructure & CLI Suite    :done, m6_p1, after m5, 4d
  M6 - Provider Tool-Calling & Agent Loop     :done, m6_p2, after m6_p1, 5d
  M6 - Lighthouse Genie via MCP               :done, m6_p3, after m6_p2, 6d
  M7 - Memory Lifecycle & Trust Metrics      :m7, after m6_p3, 7d
```

---

## Milestone Breakdown & Target Timelines

### Phase 1: Foundation & Gateway Hardening (M0)
**Status**: **COMPLETED** (Verified via test suite & OpenClaw live testing)
**Estimated Duration**: ~3–4 Days
**Primary Focus**: Lock in streaming reliability, privacy constraints, and dual-mode routing.

- **Dual-Mode Gateway Routing (§5 of Product Definition)**:
  - `model: "riva"` activates Assistant mode (prompt assembly, memory injection).
  - Any concrete model (e.g. `gemma4:12b-mlx`, `llama3:8b`) remains **Pass-through mode** (byte-for-byte proxy, 0ms overhead, no memory reads/writes, ensuring OpenClaw stays unaffected).
- **Streaming Contract Tests**:
  - Verify initial SSE role chunk (`delta.role: "assistant"`).
  - Test keep-alive heartbeat polling via `asyncio.wait` during model prefill.
- **Privacy Hardening**:
  - Explicitly guard the `openai` provider in `config.yml` as evaluation/benchmarking-only with runtime warnings.
- **Exit Criteria**:
  - All existing coding tools (OpenClaw) continue to work with identical latency and zero prompt pollution.

---

### Phase 2: The User Profile System (M1)
**Status**: **COMPLETED** (Implemented in `common/profile/store.py` with 100% test coverage)
**Estimated Duration**: ~4–5 Days
**Primary Focus**: A persistent, structured model of the user that survives restarts.

- **Local Storage Engine**:
  - SQLite database at `~/.riva/profile.db` (zero network surface, inspectable via `sqlite3` CLI).
- **Schema & Data Models**:
  - Goals (career, fitness, learning, finance).
  - Constraints (dietary, time, hardware, financial).
  - Preferences (communication style, stack, conventions).
  - Explicit durable facts.
- **Profile Operations & Tooling**:
  - Programmatic read/write API under `common/profile/`.
  - Human-friendly export/import (YAML/Markdown) for direct manual editing.
  - Prompt context formatter (generates a concise system prompt injection).
- **Exit Criteria**:
  - Profile persists across restarts; manually editable in text; formats cleanly into LLM prompts within token budget.

---

### Phase 3: Episodic Memory & Syntactic Admission Router (M2)
**Status**: **COMPLETED** (Implemented in `common/memory/store.py` & `src/riva_agent/intelligence/memory_router.py`)
**Estimated Duration**: ~6–7 Days
**Primary Focus**: Conversation recording, recency retrieval, and deterministic fact admission.

- **Episodic Conversation Store & Retention Primitives**:
  - Chronological session and turn logging in SQLite (`~/.riva/memory.db`).
  - Recency-based windowing (retrieving the most recent $N$ conversational turns).
  - Storage retention primitives: programmatic API for turn pruning by age (`prune_turns(older_than_days)`) and automatic 7-day expiration of unreviewed pending memories per §6 (`expire_pending(max_age_days=7)`).
  - SQLite WAL mode configuration and connection hygiene (`PRAGMA journal_mode=WAL`, `PRAGMA synchronous=NORMAL`, `PRAGMA busy_timeout=5000`).
- **Syntactic Pre-Router (`common/memory/router.py`)**:
  - Based on the [NLP Memory Routing findings](https://github.com/anirban-1009/riva/wiki/NLP-Memory-Routing-Learnings-and-Pitfalls).
  - Lightweight spaCy dependency parsing (~1.6ms CPU latency).
  - Suppress memory writes on imperative commands ("Explain Docker").
  - Detect first-person declarations (`nsubj` / `poss` relations: "I use Postgres").
  - Conservative compound sentence splitting.
- **Admission Policy Implementation (§6)**:
  - **Explicit saves** ("Remember that I run every morning") $\rightarrow$ committed immediately with tag `explicit`.
  - **Passive candidates** $\rightarrow$ extracted post-turn, marked `pending` with source snippet for review.
- **Exit Criteria**:
  - Assistant mode captures conversation history; accurately isolates first-person durable facts without topic-based false positives.

---

### Phase 4: Trust Surface, Storage Management & CLI — v1 Ship (M3)
**Status**: **COMPLETED** (`riva` CLI shipped with `ask`, `profile`, `memory`, `storage`, and `session` management $\rightarrow$ **v1 Shipped**)
**Estimated Duration**: ~4–5 Days
**Primary Focus**: User-facing trust, storage lifecycle management, and the primary personal interface.

- **Terminal Interface (`riva ask`)**:
  - Command-line conversation using the assistant pipeline (`riva ask "<prompt>"`).
- **Memory Inspection & Correction Surface (§3.3)**:
  - `riva memory list`: Displays all committed facts with provenance and source conversation.
  - `riva memory list --pending`: Surfaces uncommitted passive proposals.
  - `riva memory accept <id>` / `riva memory reject <id>`: Quick approval loop.
  - `riva memory forget <id>`: Immediate, permanent removal of erroneous or stale facts.
- **Profile CLI**:
  - `riva profile show` and `riva profile edit` (opens `$EDITOR`).
  - `riva profile list`, `set`, and `delete` commands for quick inspection and adjustment.
- **Storage Management & Local Hygiene (`riva storage`)**:
  - **Disk & Table Telemetry (`riva storage status`)**:
    - Surface file sizes for `profile.db`, `memory.db`, active WAL/SHM files, row counts for turns, facts, pending queue, and total log footprint in `~/.riva/logs/`.
  - **Compaction & WAL Checkpointing (`riva storage vacuum`)**:
    - Execute `VACUUM` and `PRAGMA wal_checkpoint(TRUNCATE)` across databases to reclaim free pages and keep WAL files compact.
  - **Retention & Turn Pruning (`riva storage prune`)**:
    - Prune raw conversation turns older than retention window (default: 30 days, configurable via `--turns-older-than <days>`) while preserving durable profile facts.
    - Automatic purge of unreviewed pending memory candidates older than 7 days (fulfilling §6).
    - Support `--dry-run` to preview reclaimed storage before executing deletion.
  - **Online Snapshots & Backup (`riva storage backup`)**:
    - Non-blocking online snapshot using SQLite `VACUUM INTO` to `~/.riva/backups/riva-backup-<timestamp>.db` for reliable point-in-time recovery and device migration.
- **Log Management & Bounded Rotation**:
  - Size-capped log rotation (max 50MB per log, retain 3 rotations) for `~/.riva/logs/` (`gateway.log`, `mlx_server.log`) to prevent unbounded local disk consumption on developer machines.
- **v1 Acceptance Sign-Off**:
  - [x] Profile persists across restarts.
  - [x] Episodic conversations survive restarts.
  - [x] Recall works in fresh sessions without restating facts.
  - [x] Pass-through mode remains untouched.
  - [x] Memory is inspectable and correctable (`list` / `forget`).
  - [x] Storage lifecycle: Compaction (`vacuum`), turn pruning, and 7-day pending candidate expiry verified.
  - [x] Log bounds: Gateway and daemon log rotation prevents unbounded disk growth.
  - [x] Disaster recovery: Online snapshot backup and restore verified via CLI.
  - [x] Privacy audit: Zero outbound network traffic during assistant sessions.

---

### Phase 5: Semantic Recall (M4 — Post-v1)
**Status**: **COMPLETED** (Implemented in `common/llm/embeddings.py`, `common/memory/store.py`, & `src/riva_agent/api/gateway.py` with 100% benchmark SLA pass)
**Estimated Duration**: ~6–7 Days
**Primary Focus**: Finding relevant facts across weeks/months beyond simple recency.

- **Local Embeddings Only**:
  - Local embedding model (`nomic-embed-text` via Ollama or local MLX).
  - Zero cloud embedding APIs (preserving Principle 3.1).
- **Vector Storage & Space Budgeting**:
  - Integrate `sqlite-vec` extension into the existing SQLite store (no extra database processes).
  - Storage budgeting and compaction policies for dense vector embeddings and index structures (`riva storage status`, `riva storage vacuum`).
- **Hybrid Retrieval**:
  - Combine profile constraints + recent conversation turns + top-$k$ semantic facts.
  - Deduplication (recency window & content) and distance thresholding ($\le 0.38$).
- **Preemptive Memory Pollution Defense**:
  - Stripping synthetic transport metadata envelopes (`is_synthetic_context`).
  - Semantic signal gating for short/boilerplate turns (`should_index_turn`).
  - Reasoning scratchpad sanitization (`strip_thinking_tags`).
- **Operator Trust Surface & CLI Tooling**:
  - `riva memory search`, `riva memory forget-turn`, `riva memory reindex`, and vector telemetry in `riva storage status`.
- **M4 Acceptance Sign-Off**:
  - [x] Local embeddings only (`nomic-embed-text` via Ollama / local MLX, zero cloud APIs).
  - [x] Embedded vector store (`sqlite-vec` in SQLite, zero external daemons).
  - [x] Preemptive memory pollution defense (synthetic context stripping, conversational chatter filter).
  - [x] Non-blocking background ingestion (`schedule_turn_indexing` post-turn worker).
  - [x] Hybrid context assembly (`retrieve_hybrid_context` concurrent profile, recency, and semantic search).
  - [x] Context envelope formatting (`<relevant_past_context>` XML block).
  - [x] Operator trust CLI (`riva memory search`, `forget-turn`, `reindex`, `storage status`).
  - [x] Retrieval latency SLA: sub-40ms execution verified (< 20ms mean).
  - [x] Conceptual semantic recall: zero-token-overlap recall verified.
  - [x] Resource footprint: verified within 18GB Apple Silicon unified memory budget (< 2% footprint).

---

### Phase 6: Proactive Local Digests (M5)
**Status**: **COMPLETED** (Implemented in `src/riva_agent/digest/` and `src/riva_agent/cli.py` with 100% test pass)
**Estimated Duration**: ~4–5 Days
**Primary Focus**: Riva initiating value autonomously without waiting for a prompt.

- **Local Scheduler**:
  - macOS `launchd` service (`riva digest schedule install/status/uninstall`) triggering daily generation without third-party daemons.
- **Durable Local Output**:
  - Writes digest summaries directly to local Markdown files in `~/riva/digests/` as the durable, inspectable record.
- **E2EE Outbound Delivery via Signal**:
  - Delivers digests and notifications directly to the user's Signal app via OpenClaw's channel bridge (`openclaw message send --channel signal -t <dest> -m "<digest>"`).
  - Preserves E2EE and local-first privacy (zero external cloud push/APNS/Firebase dependencies).
  - Enables two-way interactive follow-up turns directly in the existing Signal conversation thread.
  - Native macOS banner notification (`osascript`) fallback when Signal is offline or unconfigured.
- **Operator Trust Surface & CLI Tooling**:
  - `riva digest generate [--date] [--no-notify] [--dry-run]`, `riva digest list`, `riva digest show`, and `riva digest test-notify`.

---

### Phase 7: Model Context Protocol (MCP) Integration & Lighthouse Genie (M6)
**Status**: **COMPLETED** (Phases 1–5 Completed & Verified)
**Estimated Duration**: ~7–10 Days
**Primary Focus**: Standardizing tool and capability interoperability with the Model Context Protocol (MCP) in place of bespoke plugin interfaces, and delivering Lighthouse Genie.

- **Phase 1: Pure MCP Infrastructure & CLI Management**: **COMPLETED**
  - Official `mcp` Python SDK integration (`common/src/common/mcp/`).
  - Stdio & SSE client management, tool namespacing (`<server>__<tool>`), error isolation, and health pings.
  - Programmatic config management in `riva_agent/mcp/config.py`.
  - Full CLI management suite: `riva mcp add`, `remove`, `list`, `test`, `tools`, `call`.
  - Self-contained test server fixtures with 100% test pass.
- **Phase 2: Provider Tool-Calling & Agentic ReAct Loop**: **COMPLETED**
  - Wire function/tool calling into `LLMProvider` (`OllamaProvider` and `OpenAICompatibleProvider`).
  - Implement bounded multi-turn agent execution loop (`max_tool_iterations: 5`) with read-only auto-approval and mutating confirmation gate.
  - Implement mandatory Source Citation Enforcement with inline markdown links and structured `### Sources` section.
- **Phase 3: Dual-Mode Gateway Integration & Streaming Safety**: **COMPLETED**
  - Assistant Mode (`model="riva"`) dispatches through `run_agent_loop` and `stream_agent_generator`.
  - SSE keep-alive tool execution comments (`: tool: executing ...`, `: keep-alive`) to prevent client timeouts.
  - Pass-through mode (`model != "riva"`) maintains 100% byte-for-byte proxies with 0ms MCP overhead.
  - Memory integrity defense: tagging raw tool payloads with `is_synthetic_context` to avoid `sqlite-vec` vector bloat.
- **Phase 4: Riva as an MCP Server (`riva mcp serve`)**: **COMPLETED**
  - Expose `profile.db` facts, `memory.db` episodic recall, and daily digests as standard MCP tools (`riva_get_profile`, `riva_set_profile_fact`, `riva_search_memory`, `riva_log_turn`, `riva_get_recent_turns`) and resources (`riva://profile`, `riva://memory/recent`, `riva://digests/latest`).
  - Built CLI command `riva mcp serve [--transport stdio|sse]` with stdio wire protection and API key authentication (`RIVA_MCP_API_KEY`).
  - Client connection guides for Claude Desktop, Cursor, and OpenClaw.
- **Phase 5: Lighthouse Genie & Proactive Digest Integration**: **COMPLETED**
  - Officially superseded `common/interfaces/plugin.py` with standard MCP orchestration (`common.interfaces.plugin.GenieCoordinator`).
  - Implemented `lighthouse-genie` (`LighthouseCoordinator`) orchestrating standard MCP tools (search, Notion, GitHub).
  - Enriched proactive morning digests in `generator.py` with live MCP intelligence and added `--with-mcp` CLI flag.

- **M6 Acceptance Sign-Off**:
  - [x] Stdio & SSE MCP clients with namespacing, error isolation, and health pings verified via self-contained test fixtures.
  - [x] Bounded ReAct loop with read-only auto-approval and mutating-tool confirmation gate.
  - [x] Mandatory source citation enforcement (inline markdown links + `### Sources` section).
  - [x] Assistant Mode dispatches through the agent loop with SSE keep-alive during tool execution.
  - [x] Pass-through mode remains byte-for-byte with zero MCP overhead (untouched proxy path).
  - [x] Raw tool payloads tagged `is_synthetic_context` — excluded from vector indexing.
  - [x] `riva mcp serve` exposes profile/memory/digest tools and resources over stdio & SSE with API-key auth.
  - [x] Lighthouse Genie orchestrated over standard MCP tools; plugin interface superseded by `GenieCoordinator`.
  - [x] MCP-enriched digests verified end-to-end (`--with-mcp`).

---

## Post-M6 Hardening (Ongoing — Week 8+)

Reliability work on the shipped M5 digest pipeline. Not a new milestone — this is the recurring work the [Product Definition §8](product-definition.md#8-success-metrics) "Reliability" metric demands ("zero mornings lost to Riva being broken"). Recorded here so hardening is visible in the roadmap rather than buried in commit history.

- **Multi-tier LLM fallback for digest generation**: primary provider → secondary provider → offline template fallback built directly from local SQLite context (`generate_offline_fallback_content`), so a digest is produced even when no LLM is reachable.
- **Signal delivery hardening**: bounded retries with exponential backoff for transient failures; ambiguous failures (deadline/timeout — the send may already be enqueued upstream) are *not* retried to avoid duplicate deliveries; automatic chunking of long digests (`SIGNAL_CHUNK_MAX_CHARS`); native `osascript` banner fallback.
- **Single-event-loop MCP lifecycle in `riva digest generate`**: `connect_all` / generate / `close_all` now share one asyncio loop — the stdio transport binds subprocess streams to the spawning loop, and a second `asyncio.run()` left sessions bound to a closed loop, hanging tool calls and teardown.
- **Job Hunt MCP insights in digests**: `enrich_context_with_mcp` now also pulls top job matches (`job-hunt-mindmap__get_top_jobs`) alongside Lighthouse Genie insights, rendered as a "Top Job Matches (MCP)" section.
- **Hybrid admission gate in the memory router** (Nov 24): Laya's ephemeral detection is now an absolute veto, while durable regex hits rescue Laya's calibration-softened rejections; Laya's own durable vote needs only a positive margin. Motivated by the calibration audit: the checkpoint's binary-bucket temperature (~1.9) compresses confident durable facts toward 0.5, and the old absolute threshold silently rejected preference phrasings. Goals and temporary plans (e.g. a short-term training program) are deliberately *not* durable — they belong to the recency window.

---

## Next Phase: M7 — Memory Lifecycle & Trust Metrics (Planned)

**Status**: **PLANNED**
**Estimated Duration**: ~7 Days
**Primary Focus**: Close the loop on memory quality. Two hard-earned findings from post-M6 operation shape this phase: candidates can be silently lost, and classification correctness depends on keeping three responsibilities apart.

**Governing principle — three separate responsibilities**:

> Extraction identifies potentially useful information. Classification determines whether it's durable. Lifecycle management ensures useful information isn't silently lost.

Concretely, the current pipeline conflates (1) and (2): the router decides *both* whether a turn is interesting *and* whether it is durable in a single pass, and (3) has no proactive surface at all. M7 separates them:

- **Stage 1 — Extraction (broad, cheap, recall-oriented)**: flag any first-person declarative turn as a candidate (`has_personal_subject` plus a declarative check — drop the question/command bypass when a personal subject is present). Extraction must be high-recall by design; missing a candidate here is unrecoverable.
- **Stage 2 — Classification (narrow, precise, precision-oriented)**: the existing hybrid arbiter (durable regex ∨ Laya-durable, ephemeral veto) runs *only* on extracted candidates, and its verdict selects a destination: `durable` → profile/pending queue, `ephemeral` → recency window only, `ambiguous` → pending queue with low priority. Nothing is discarded at this stage; classification routes, it does not delete.
- **Stage 3 — Lifecycle (the trust loop)**: no useful information silently lost:
  - Proactive surfacing of the pending queue — a "memories awaiting review" section in the daily digest (and optionally a Signal ping), so the 7-day expiry never eats an unreviewed candidate unseen. Discovered the hard way: the job-fact candidate staged on Sep 29 expired unreviewed because nothing ever announced the queue.
  - Expiry grace instead of hard deletion: expired candidates demote to a searchable "expired" state for one more cycle rather than vanishing.
  - Periodic staleness sweep: durable facts get a last-confirmed timestamp; the digest can ask the user to confirm or drop facts that haven't been referenced in N days.

- **Lightweight Metrics Monitoring**: a small, local-only measurement layer — no dashboards-as-a-service, just numbers in the digest and CLI, honoring §3.1:
  - **Capture rate**: candidates extracted per week; classification split (durable / ephemeral / ambiguous).
  - **Review throughput**: pending accepted vs. rejected vs. expired — the queue must not be a silent graveyard.
  - **Recall hits**: count of digest/ask responses that cited a stored memory (already partially measurable from hybrid retrieval), targeting Product Definition §8's "once a day Riva uses something it remembered."
  - **Router calibration drift**: rolling average of Laya's durable-vs-momentary margin on admitted vs. rejected candidates — the early-warning system for the next calibration surprise.
  - Surface via `riva metrics status` and a metrics block in the daily digest; storage in `~/.riva/metrics.db` (SQLite, consistent with the rest).

- **M7 Exit Criteria**:
  - [ ] Every first-person declarative turn is either classified or queued — no silent drops.
  - [ ] Pending queue has a proactive surface (digest section) before expiry can act on it.
  - [ ] Expired candidates are demoted, never destroyed, for at least one review cycle.
  - [ ] Metrics land in the digest and `riva metrics status` with zero outbound traffic.
  - [ ] The three responsibilities remain separable in code: extraction, classification, and lifecycle are independently testable stages.

## Summary Timeline Table

| Phase | Milestone | Core Deliverable | Target Working Window | Status |
|---|---|---|---|---|
| **Phase 1** | **M0** | Gateway Hardening, SSE Contracts, Pass-through / Assistant Routing | Week 1 (Days 1–4) | **COMPLETED** |
| **Phase 2** | **M1** | Persistent User Profile (SQLite + Prompt Injection) | Week 1–2 (Days 5–9) | **COMPLETED** |
| **Phase 3** | **M2** | Episodic Memory & spaCy Syntactic Router | Week 2–3 (Days 10–16) | **COMPLETED** |
| **Phase 4** | **M3** | Trust CLI (`riva ask`, `riva memory`), Storage Management (`riva storage`), Log Rotation $\rightarrow$ **v1 SHIPS** | Week 3–4 (Days 17–21) | **COMPLETED** |
| **Phase 5** | **M4** | Local Vector Search (`sqlite-vec` + local embeddings) | Week 4–5 (Days 22–28) | **COMPLETED** |
| **Phase 6** | **M5** | Proactive Local Digests (`launchd` + Signal via OpenClaw) | Week 5–6 (Days 29–33) | **COMPLETED** |
| **Phase 7** | **M6** | Model Context Protocol (MCP) Integration & Lighthouse Genie | Week 6–7 (Days 34–43) | **COMPLETED** |
| **Hardening** | — | Digest LLM fallback tiers, Signal delivery retry safety, single-loop MCP lifecycle, Job Hunt MCP insights | Week 8+ (ongoing) | **IN PROGRESS** |
| **Phase 8** | **M7** | Memory Lifecycle (extraction / classification / lifecycle split) & Light Trust Metrics | Week 8–9 (planned, ~7d) | **PLANNED** |

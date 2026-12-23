# Digest Reliability Audit: What the Logs Actually Show

> Mirrors the [wiki](https://github.com/anirban-1009/riva/wiki/Digest-Reliability-Audit) — the wiki is the canonical source; update it first.

A review of the scheduled digest pipeline as it has actually run in production
(46 scheduled runs, `2026-11-02` → `2026-12-18`), based on
`~/.riva/logs/digest.log`, the 47 archived briefings in `~/.riva/digests/`,
the launchd agent, and the local SQLite stores.

The headline: **generation is resilient but silently degraded, Signal delivery
has a real regression, and the briefings went stale for a reason that has
nothing to do with the model.** Companion document:
[Digest Reliability Remediation Plan](digest-reliability-remediation.md).

## Summary of measurements

| Metric | Value |
|---|---|
| Scheduled runs reviewed | 46 (`2026-11-02` → `2026-12-18`) |
| Briefings written | 27/28 in November, 18/18 in December |
| Missing days | `2026-11-09` only |
| Primary LLM provider failures | 35/46 (76%); **every run `2026-12-03` → `2026-12-17`** |
| Ollama fallback also failed | 3 runs |
| Deterministic template fallback used | 1 of 47 briefings (`2026-12-16`) |
| Signal delivered | 14/45 outcomes (31%) |
| Signal failed or ambiguous | 31/45 outcomes (69%) |
| Briefing length | Nov avg 1656 chars → Dec avg 855 chars (−48%) |
| Synthesis latency (median / max) | 15.5 min / 76.4 min |

## 1. Signal delivery regressed by the "don't retry duplicates" change

The delivery success rate splits cleanly at one code path:

| Period | Delivered | Failed | Success |
|---|---|---|---|
| Nov 2 → Nov 16 | 8 | 4 | **67%** |
| Nov 16 → Dec 18 | 6 | 27 | **18%** |

`dispatcher.py` treats any error text containing `deadline` or `timeout` as an
*ambiguous* outcome — the message may already be enqueued upstream — and
returns immediately, skipping the `max_retries=3` loop entirely
(`_is_ambiguous_delivery_error`, `src/riva_agent/digest/dispatcher.py:50`).

OpenClaw's dominant failure text is:

```
OutboundDeliveryError: Signal HTTP exceeded deadline after 10000ms
```

That string matches, so **the retry loop is dead code for the most common
failure mode**. After the change: 27 failures, 27 immediate aborts, zero retry
attempts. Before it: 12 logged retry attempts and nearly 4× the success rate.

The intent behind the change was sound — a genuine duplicate Signal message is
worse than a miss. The problem is that the code has no way to tell a real
failure from an unknown one, so it treats every slow send as unknowable.

### Where the 10 seconds comes from

It is not a Riva timeout, and it is not Signal's servers:

- `send_signal_message` passes `timeout=30.0` to `subprocess.run`.
- The `openclaw` CLI shells out to the local `signal-cli` REST bridge
  (observed: `signal-cli -a +91… daemon`, listening on `127.0.0.1:8080`).
- The `@openclaw/signal` plugin applies its own request deadline to that local
  bridge: `const DEFAULT_TIMEOUT_MS = 1e4;` — exactly the 10000ms in the error.

So the binding constraint is a **plugin-internal 10s default**, and the local
bridge is healthy and running. Sends are landing right at that boundary: some
finish inside 10s and some don't. `openclaw message send --help` exposes no
timeout or idempotency flag, so raising it is not currently a CLI argument.

### Nothing tells you it failed

`macos_fallback: false` in `config.yml`, so when Signal fails there is **no
notification at all** on ~69% of days. Combined with §2, the pipeline can be
degraded in two independent ways with no outward signal.

## 2. The primary model has been down, and the fallback is invisible

The configured primary is `mlx_lm.server` on `localhost:8081`
(`mlx-community/gemma-4-E4B-it-qat-4bit`). It failed on 35 of 46 runs, and on
every run from `2026-12-03` to `2026-12-17`. Current state: port 8081
unreachable, `mlx_server.pid` (71395) stale, no launchd agent for it, and
`mlx_server.log`'s last entry is `2026-12-03 08:43`.

The runbook already predicted this — `docs/runbooks/local-dev-runbook.md:16`
lists 8081 as "`nohup` — manual, not a service", and line 20 warns it "doesn't
survive a reboot or crash on its own".

What actually wrote December was the **Ollama fallback (`llama3:8b`)**. The
three-tier chain (primary → Ollama → deterministic template) works exactly as
designed, and the only hard fallback to the template in 47 days was
`2026-12-16`. Two consequences:

- **Quality silently changed.** December briefings are 48% shorter and read as
  flat prose instead of November's sectioned briefings, because a much smaller
  model is writing them.
- **The outage stayed invisible.** The fallback is recorded at
  `logger.info`/`logger.warning`, which nothing watches. `docs/product`-level
  intent was clearly for a useful local briefing; the pipeline delivered one,
  but from a different model than configured, for two weeks, with no alert.

## 3. Frozen context

This is the dominant cause of the repetitive December briefings, and it is not
a model issue. The `2026-12-16` template fallback leaked the underlying state:

| Store | State |
|---|---|
| `memory.db` turns | 63 total; newest `2026-12-01 10:21:24` — **no new turns in 17 days** |
| `profile.db` | 1 fact (`location: Hyderabad`), **0 goals, 0 constraints, 0 preferences**; last write `2026-09-27` |
| `pending_memories` | 0 |

`collect_digest_context` assembles the prompt from the 15 most recent turns, so
every digest since December 2 has been generated from a **byte-identical
context window**. That is why `2026-12-05`, `12-14`, `12-15`, and `12-17` all
re-raise the same three items — the "use cases documents", the "myuri issue",
and the "second-round interview."

Two things looked at the time like independent failures feeding this:

1. **Turn ingestion stopped on December 1.** Nothing has been written to
   `memory.db` since.
2. **The profile store never accumulated durable facts.** One fact, zero goals,
   so the "Active Priorities" section has had nothing to draw on since
   September — the November briefings that referenced a profession were
   generalizing from still-fresh conversation turns, which have since aged out
   of the 15-turn window.

An empty context window is indistinguishable from "a quiet period" to the
generator, so nothing surfaced the problem. A staleness guard would have.

### Resolution: neither was a failure

The question this section could not answer from logs alone was whether the
assistant had been used and failed to record it, or simply had not been used.
It was the latter, and the code was fine:

- **The gateway was not running.** Nothing listening on `8085`,
  `riva_gateway.pid` stale, and its log's last entry is `2026-12-01 15:51`. The
  gateway is manual (`uv run`) — the same fragility as the inference backend, and
  a conversation cannot be recorded if the process that receives it is not up.
- **Usage has always been bursty.** 24 turns in late September, a 55-day gap,
  then 27 turns between `2026-11-23` and `2026-12-01`, and nothing since.

So both "failures" above are consequences of low usage rather than faults:
turn ingestion is untested rather than broken, and one fact with zero goals is
what a week of light use yields, not what a broken extractor yields.

That is the more useful finding, because it is the part the pipeline could not
tell us: **"quiet" and "broken" were indistinguishable in the output.** That is
now addressed in code — a briefing built on a context older than
`digest.context_staleness_days` says `No new context since <date>`. With this
usage pattern that line is expected most days, which is the honest answer and
the cue to either use the assistant or change what feeds the digest.

## 4. Latency

`created_at` is stamped *before* the LLM call (`generator.py:284`), so
file-mtime − `created_at` is real synthesis time: **median 15.5 min, max 76
min** (`2026-12-02`). Runs begin ~08:14 IST against an 08:00 schedule, so
briefings land roughly 08:30–09:30.

A 4.7 GB `llama3:8b` on this hardware explains the bulk of the median. The
12s-to-76min spread suggests the provider call has no explicit timeout or
retry budget, so a slow path consumes a long window before the fallback fires.

## 5. Operational hazards

- **The scheduled job runs the working tree.** The plist invokes
  `uv run --directory /Users/anirban/Personal/riva riva digest generate`, which
  rebuilds and executes whatever is checked out — uncommitted edits go live at
  8am. It also explains why log behavior changed around Nov 16 for code that
  was committed Nov 29, and why every run pays a rebuild (the log shows the
  `uv-build>=0.11.8,<0.12.0` vs `0.12.0` warning).
- **No timestamps, buffered stdout, no rotation.** Log lines carry no time,
  stdout is block-buffered while stderr is not, and the file has no rotation.
  `2026-11-01`'s stdout lines are missing from the log entirely while its
  stderr line survived.
- **MCP enrichment never runs on the scheduled path.** `cli.py:565` gates
  enrichment behind `--with-mcp`, which the plist does not pass, despite
  `mcp.enabled: true`. The `mcp_*.log` files are stale since Nov 29/30, so the
  "external insights" section has been empty by omission rather than by choice.

## Method and caveats

Numbers above are robust; individual line-to-day attribution is not. Because
stdout is block-buffered (no `flush=True`, no `PYTHONUNBUFFERED`) while stderr
is unbuffered, lines from a single run can interleave out of order, and one
date can appear to carry both a "✔ Delivered" and an ambiguous error. Treat the
per-period aggregates as reliable and any single dated line as approximate.

Two claims were verified directly against the code and the installed packages
rather than inferred from logs: the retry-bypass in
`_is_ambiguous_delivery_error`, and `DEFAULT_TIMEOUT_MS = 1e4` in
`@openclaw/signal`.

Not covered: anything configured only in `.env` (reading it was blocked as
credential exploration), and the exact JSON result shape of
`openclaw message send --json` (probing it was blocked as a real-world
transaction, even under `--dry-run`).

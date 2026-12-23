# Digest Reliability Remediation Plan

> Mirrors the [wiki](https://github.com/anirban-1009/riva/wiki/Digest-Reliability-Remediation) — the wiki is the canonical source; update it first.

Plan of record for fixing the issues found in the
[Digest Reliability Audit](digest-reliability-audit.md). Branch:
`fix/digest-reliability`.

The guiding principle: **the pipeline must never be silently degraded.** Every
run should know which model wrote the briefing, whether the briefing reached a
human, and whether the context it was built from is still fresh — and say so
out loud when any of those is not true.

## Status

Landed on `fix/digest-reliability`:

| Task | State | Notes |
|---|---|---|
| T1.1 classify outcomes from `--json` | done | |
| T1.2 configurable delivery policy | done | |
| T1.3 opt-in retry for unknown outcomes | done | default unchanged: still fails fast |
| T2.2 pre-flight the primary | done | skipped when unreachable, so its timeout budget is never spent |
| T2.3 provenance in the archive | done | `generator`, `generator_model`, `fallback_reason`, context freshness in the frontmatter |
| T2.4 alert on degraded mode | done | one macOS banner naming the tier, gated on `macos_fallback` |
| T3.3 staleness guard | done | the briefing states "no new context since `<date>`"; threshold configurable |
| T4.1 enable the macOS fallback | done | in the local `config.yml` (gitignored), not a code change |
| T5.1 faithful log ordering | done | line-buffered stdout in `main()`, rather than a plist env var |
| T5.3 structured run record | done | one JSON line per run in `~/.riva/logs/digest-runs.jsonl` |
| T5.4 `riva digest doctor` | done | one report: backends, Signal bridge, gateway, context freshness, scheduler, recent runs |
| T1.5 monitor the Signal bridge | done | folded into the doctor report rather than living as a separate check |
| T3.1 / T3.2 context ingestion | resolved | not a fault — the gateway was not running and there has been no conversation since `2026-12-01`. See the audit's Resolution note |
| D4 quiet-day behaviour | done | decided to skip rather than shorten: no briefing when the newest turn is older than `digest.max_context_age_days` (3). The skip is recorded, and `--force` overrides a single run |
| T1.4, T2.1, T4.2, T5.2, D1–D3 | not started | see below |

Unchanged default behavior: an ambiguous deadline or timeout still fails fast
after one attempt. `signal_retry_on_unknown: true` is what changes that, and
with T4.1 in place the fallback channel catches the case where it does not help.

Because T2.3 and T5.3 landed, the success criteria above are now measurable from
the run log rather than reconstructed by hand:

```bash
# the last five runs: tier, latency, context freshness, delivery outcome
tail -5 ~/.riva/logs/digest-runs.jsonl | python3 -m json.tool --json-lines
```

Immediate effect on the day it landed — the live dry run reported
`No new context since 2026-12-01 (17 days ago)`, which is exactly the frozen
context the audit had to find by hand.

Still outstanding: T1.4 (raise the OpenClaw 10s deadline or file it upstream),
T2.1 (supervise `mlx_lm.server` under launchd — an operational change to this
machine), T4.2 (fallback message contents), T5.2 (log rotation), and the
decisions D1–D3.

With T3.1/T3.2 resolved as genuinely low usage rather than a fault, the ordering
changes. The digest is the only component that runs daily, which makes **T1.4
the highest-value remaining item**: the briefing fails to reach a phone on
roughly four days in five, and a desktop banner is no help when nobody is at the
desk. T2.1 comes next, because every December briefing was written by a fallback
model.

D4 is settled — skip the run rather than shorten it — which means the pipeline is
now quiet by design on a quiet machine. That makes T1.4 matter more, not less: on
the days Riva *is* used there is something worth delivering, and delivery is the
part currently failing.

`riva digest doctor` (T5.4) now reports the two conditions that took a manual
investigation to find the first time — an absent inference backend, and context
that has gone stale because nothing is feeding it — so the next review starts
there rather than in the logs.

## Success criteria

Measured over 7 consecutive scheduled runs after Phase 2 ships:

| Criterion | Now | Target |
|---|---|---|
| Signal delivery success | 18% | ≥ 90% |
| Undetected fallback tiers | every run | 0 — tier recorded per briefing |
| Digests built on context older than 48h | 17 days running | 0 without an explicit staleness note |
| Median synthesis latency | 15.5 min | ≤ 5 min |
| Failed delivery still notifies the user same morning | never | always |
| Dead primary model detected | after 2 weeks | within one run |

## Workstream 1 — Delivery reliability (highest impact)

**T1.1 Stop guessing ambiguity from error text.** Classify from structured
output instead. Call `openclaw message send --json` and parse the result into
one of three explicit outcomes: `delivered`, `definitively_failed`, `unknown`.
Keep the current text heuristic only as a fallback when JSON parsing fails, and
log the raw JSON at WARNING whenever the outcome is not `delivered`.

- *Files*: `src/riva_agent/digest/dispatcher.py`
- *Verify*: unit tests covering each outcome class, including malformed JSON.

**T1.2 Make the delivery policy explicit and configurable.** Add
`signal_timeout`, `signal_max_retries`, `signal_retry_delay`, and
`signal_retry_on_unknown` to `DigestConfig`, `get_digest_config`, `config.yml`,
and `config.yml.example`. Today these are hardcoded defaults passed at the call
site, which is why tuning them requires a code change.

- *Files*: `digest/models.py`, `riva_agent/config.py`, `config.yml.example`
- *Verify*: config round-trip test alongside the existing
  `tests/riva_agent/digest/test_config_models.py`.

**T1.3 Retry on `unknown` only behind a dedupe guard.** The original
no-retry decision was correct about duplicates. Restore the retries for
transient failures, and for `unknown` outcomes retry only when the payload
makes a duplicate recognizable — e.g. prefix the body with the digest id so a
double delivery is obvious and attributable. Default `signal_retry_on_unknown`
to `false` until the fallback channel (WS-4) guarantees the user is notified
either way.

- *Files*: `dispatcher.py`
- *Verify*: the two existing fail-fast tests
  (`test_send_signal_message_no_retry_on_ambiguous_deadline_error`,
  `test_send_signal_message_no_retry_on_subprocess_timeout`) stay valid, since
  fail-fast remains the default. Add coverage for the opt-in retry path, the
  JSON classification, and the timeout-vs-`timeoutMs` distinction.

**T1.4 Attack the 10s deadline at its source.** The deadline is
`DEFAULT_TIMEOUT_MS = 1e4` inside `@openclaw/signal`, applied to the local
`signal-cli` REST bridge, and it is not exposed as a `message send` flag.

- *Investigate*: whether the channel config accepts a `timeoutMs` override
  (the plugin's `timeoutMs` is a defaulted parameter, so a config path may
  exist).
- *If configurable*: set 30s and confirm the `exceeded deadline` error
  disappears from the log.
- *If not*: raise it upstream (clawhub `@openclaw/signal`) and, in the
  meantime, keep the fallback channel as the guarantee.

**T1.5 Confirm the bridge stays healthy.** `signal-cli daemon` (port 8080) is
currently alive and the failure is marginal timing, not a dead bridge — but
nothing monitors it. Fold a bridge reachability check into T5.4.

## Workstream 2 — Provider supervision and degraded-mode visibility

**T2.1 Make the primary model a real service.** `mlx_lm.server` on 8081 is
still `nohup`-started, which `docs/runbooks/local-dev-runbook.md` already
documents as a known fragility. Add a launchd agent with `KeepAlive` so it
survives reboot and crash, and update the runbook's port table from "manual,
not a service" to its new management mode.

- *Files*: new plist (see `digest/scheduler.py` for the existing plist
  generation pattern), `docs/runbooks/local-dev-runbook.md`

**T2.2 Pre-flight the primary instead of discovering it by timeout.** Probe
the configured primary before generating. On failure, log at **WARNING**
naming the tier being used and the fallback reason, and skip the primary's
timeout budget entirely rather than waiting on it — this is where most of the
15.5-minute median latency is spent.

**T2.3 Record provenance in every briefing.** Extend the digest frontmatter
with `generator` (`mlx`|`ollama`|`template`), `model`, and `fallback_reason`,
so any archived briefing is self-describing and future analysis needs no log
archaeology. `DigestRecord` gains the corresponding fields.

- *Files*: `digest/generator.py`, `digest/models.py`

**T2.4 Alert once per day on degraded mode.** If the primary was unavailable
or the template fallback fired, send a macOS notification naming the tier. The
two-week silent outage is the failure this prevents.

## Workstream 3 — Context ingestion (largest quality impact)

The briefings cannot improve while the input is frozen. Both sub-problems are
investigations before they are fixes.

**T3.1 Find why turn ingestion stopped on `2026-12-01`.** Nothing has been
written to `memory.db` since. Determine whether this is the M7 memory-lifecycle
change (`42bc056`) routing writes elsewhere, a broken ingestion path, or simply
no conversations since.

**T3.2 Find why the profile store holds 0 goals and 1 fact.** `profile.db` has
not been written since `2026-09-27`, so the "Active Priorities" section has had
nothing to draw on for three months. Check whether admission/routing changes
stopped goal extraction.

**T3.3 Add a staleness guard.** When the newest turn is older than a
threshold, or the context has neither goals nor facts, say so in the briefing
("no new context since `<date>`") instead of presenting a frozen window as
today's news. This is what would have caught the problem on day two.

- *Files*: `digest/generator.py`, `digest/models.py`

**T3.4 Make context freshness independent of the chat session.** Confirm the
digest does not rely on a live session to have written recent turns.

## Workstream 4 — No silent notification failure

**T4.1 Enable `macos_fallback`.** One-line config change, immediate mitigation:
today ~69% of days reach no human and no device. This is the safety net that
makes T1.3's non-retry default acceptable.

**T4.2 Make the fallback actionable.** Ensure the fallback notification names
the failure reason and the archived briefing path, so it is obvious what
happened and where the content is.

**T4.3 Consider a second delivery channel.** Decision, not a task yet: whether
Signal + macOS is enough redundancy, or a third channel (email, Telegram) is
warranted for a daily briefing.

## Workstream 5 — Observability

**T5.1 Make the log faithful.** Set `PYTHONUNBUFFERED=1` in the plist (or
`flush=True` on the CLI's progress prints) so stdout and stderr interleave in
true order. Today one run's stdout was lost entirely and dated line-to-event
attribution is unreliable.

**T5.2 Give log lines timestamps and rotate the file.** Route logging through a
`RotatingFileHandler` writing to `~/.riva/logs/digest.log`, keeping the launchd
capture as a backstop. Right now a line cannot be placed in time.

**T5.3 Emit a structured run record.** Append one JSONL line per run to
`~/.riva/logs/digest-runs.jsonl`:
`{date, tier, model, fallback_reason, latency_seconds, signal_outcome, chars}`.
This is the artifact this audit had to reconstruct by hand from unstructured
text; it makes the next review a query instead of an investigation.

**T5.4 Ship `riva digest doctor`.** One command reporting pipeline health:
primary model reachable, `signal-cli` bridge reachable, context staleness,
last N delivery outcomes, and launchd agent status. Extend the existing
`digest schedule-status` rather than adding a parallel command if that fits.

## Workstream 6 — Open decisions

| # | Decision | Why it matters |
|---|---|---|
| D1 | Pass `--with-mcp` on the scheduled path, or drop external insights from daily digests? | The flag is never set, so the "external insights" section has been empty by omission despite `mcp.enabled: true`. |
| D2 | Default for `signal_retry_on_unknown`? | Trades duplicate risk against delivery rate. Recommend `false` + WS-4 fallback. |
| D3 | Should the daily digest keep depending on a manually-started local model? | The primary has been down two weeks with no consequence other than quality. A supervised local model or an always-on provider changes the failure mode. |
| D4 | ~~When there is nothing new, should the briefing send a short "nothing new since `<date>`" line instead of a rehashed full briefing?~~ **Decided: skip the run entirely.** | The observed output was the same three items for a week, which reads as noise. A quiet day now sends nothing and records a skip, so the gap is legible as a decision. |

## Sequencing

| Phase | Scope | Rationale |
|---|---|---|
| 0 | This plan + branch | Done |
| 1 | T4.1, T1.1, T1.2, T1.3 | Small, self-contained, and together they move the 18% delivery rate the most |
| 2 | T2.2, T2.3, T5.1, T5.3 | Makes every subsequent run self-reporting, so the rest is measurable |
| 3 | T2.1, T2.4, T5.2, T5.4 | Hardening and visibility |
| 4 | T3.1 – T3.4 | Investigation-heavy; the largest quality win but the least understood today |
| 5 | T1.4, T4.3, D1 – D3 | Depends on external factors and decisions |

## Notes for the implementer

- `uv run --directory … riva digest generate` executes the **working tree**, so
  an uncommitted edit is live at 08:00. Test changes with
  `riva digest generate --dry-run` before leaving them on disk overnight.
- The digest has no test coverage for provider-tier selection or for a
  provider being down; `tests/riva_agent/digest/test_generator.py` covers
  generation and fallback text, which is a reasonable place to extend.
- Keep `docs/` and `wiki/` in lockstep: run `./scripts/sync_docs.sh status`
  (and `docs-to-wiki` if the wiki should carry these docs).

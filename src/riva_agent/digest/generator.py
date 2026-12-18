import asyncio
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from common import get_episodic_store, get_profile_store
from common.llm.providers import LLMProvider, create_provider
from common.mcp.manager import MCPClientManager
from common.memory.store import EpisodicStore
from common.profile.store import ProfileStore
from riva_agent import config
from riva_agent.digest.models import DigestConfig, DigestContext, DigestRecord
from riva_agent.health import provider_reachable

logger = logging.getLogger(__name__)


_EMOJI_RE = re.compile(
    "["
    "\U0001f1e0-\U0001f1ff"  # flags
    "\U0001f300-\U0001f5ff"  # symbols & pictographs
    "\U0001f600-\U0001f64f"  # emoticons
    "\U0001f680-\U0001f6ff"  # transport & map
    "\U0001f700-\U0001f77f"  # alchemical
    "\U0001f780-\U0001f7ff"  # geometric extended
    "\U0001f800-\U0001f8ff"  # supplemental arrows-c
    "\U0001f900-\U0001f9ff"  # supplemental symbols & pictographs
    "\U0001fa00-\U0001faff"  # symbols & pictographs extended-a
    "\u2300-\u23ff"  # misc technical (clocks, etc.)
    "\u2600-\u26ff"  # misc symbols
    "\u2700-\u27bf"  # dingbats
    "\ufe0f"  # variation selector-16
    "\u200d"  # zero-width joiner
    "\u20e3"  # combining enclosing keycap
    "]+",
    flags=re.UNICODE,
)


def strip_thinking_tags(text: str) -> str:
    """Remove <think>...</think> reasoning blocks from text to keep final output clean."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def strip_emojis(text: str) -> str:
    """Remove emoji characters and tidy any resulting extra spacing."""
    cleaned = _EMOJI_RE.sub("", text)
    cleaned = re.sub(r"^(#+) +", r"\1 ", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"^([ \t]*[-*] ) +", r"\1", cleaned, flags=re.MULTILINE)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    lines = [line.lstrip(" \t") if not re.match(r"^[ \t]+[-*]\s", line) else line for line in cleaned.splitlines()]
    return "\n".join(line.rstrip() for line in lines).strip()


def _combine_reasons(*reasons: str | None) -> str | None:
    """Join fallback reasons so the whole path from primary to template is visible."""
    kept = [reason for reason in reasons if reason]
    return "; ".join(kept) if kept else None


def context_freshness(context: DigestContext) -> tuple[str | None, int | None]:
    """Return the newest stored turn's date and its age in days, if any.

    A briefing is only as current as the context behind it. The audit found 17
    consecutive briefings generated from the same frozen context window, with
    nothing in the output to say so.
    """
    latest: datetime | None = None
    for turn in context.recent_turns:
        raw = turn.get("created_at")
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(str(raw))
        except (TypeError, ValueError):
            continue
        if latest is None or parsed > latest:
            latest = parsed

    if latest is None:
        return None, None
    return latest.date().isoformat(), (datetime.now().date() - latest.date()).days


def staleness_note(latest: str | None, stale_days: int | None, threshold: int) -> str | None:
    """Describe missing or stale context, or None when the context is current."""
    if stale_days is None:
        return "No stored conversation context was available for this briefing."
    if stale_days > threshold:
        return (
            f"No new context since {latest} ({stale_days} days ago), so this briefing reflects what was already known."
        )
    return None


def digest_skip_reason(context: DigestContext, max_age_days: int | None) -> str | None:
    """Why no briefing should be produced at all, or None to go ahead.

    The digest reports on recent activity. With nothing recent to report it
    degenerates into a reworded repeat of the previous briefing — the audit found
    the same three items for a week — so a quiet machine sends nothing rather
    than something stale. Passing None disables the gate.
    """
    if max_age_days is None:
        return None

    latest, age = context_freshness(context)
    if age is None:
        return "no stored conversation context yet"
    if age > max_age_days:
        unit = "day" if max_age_days == 1 else "days"
        return f"no new messages in the last {max_age_days} {unit} (newest is {latest}, {age} days old)"
    return None


def collect_digest_context(
    profile_store: ProfileStore | None = None,
    episodic_store: EpisodicStore | None = None,
    date_str: str | None = None,
) -> DigestContext:
    """Gather profile facts, active goals, constraints, recent conversation turns,

    and pending memories from local SQLite stores.
    """
    if profile_store is None:
        profile_store = get_profile_store(config.DATA_DIR / "profile.db")
    if episodic_store is None:
        episodic_store = get_episodic_store(config.DATA_DIR / "memory.db")

    current_date = date_str or datetime.now().strftime("%Y-%m-%d")

    facts = [{"key": e.key, "value": e.value} for e in profile_store.list_all(category="facts")]
    goals = [{"key": e.key, "value": e.value} for e in profile_store.list_all(category="goals")]
    constraints = [{"key": e.key, "value": e.value} for e in profile_store.list_all(category="constraints")]
    preferences = [{"key": e.key, "value": e.value} for e in profile_store.list_all(category="preferences")]

    raw_turns = episodic_store.list_turns(limit=15)
    recent_turns = [
        {
            "id": t.id,
            "session_id": t.session_id,
            "role": t.role,
            "content": t.content,
            "created_at": t.created_at,
        }
        for t in reversed(raw_turns)  # Chronological order
    ]

    pending_raw = episodic_store.list_pending(status="pending")
    pending_memories = [
        {
            "id": p.id,
            "fact": p.fact,
            "source": p.source_snippet,
            "created_at": p.created_at,
        }
        for p in pending_raw
    ]

    return DigestContext(
        date=current_date,
        profile_facts=facts,
        profile_goals=goals,
        profile_constraints=constraints,
        profile_preferences=preferences,
        recent_turns=recent_turns,
        pending_memories=pending_memories,
    )


def build_digest_prompt(context: DigestContext) -> list[dict[str, str]]:
    """Assemble system and user messages instructing the LLM to write a natural daily check-in."""
    system_instruction = (
        "You are Riva, a thoughtful personal assistant writing a short, normal daily message "
        "to send to the user over chat.\n\n"
        "Focus on two things:\n"
        "1. What's up ahead: priorities, goals, and things coming up based on their recent chats.\n"
        "2. What to watch out for: constraints, potential blockers, reminders, or anything worth keeping in mind.\n\n"
        "Style rules:\n"
        "- Write like a helpful, grounded person sending a brief message — plain paragraphs or short bullets.\n"
        "- Never use emojis.\n"
        "- Never use technical jargon, system terms (like MCP, SQLite, fallback, memory candidates, or IDs), "
        "CLI commands, or stiff report headings.\n"
        "- If there are unconfirmed personal notes to double-check, ask casually in plain English "
        "if you should remember them.\n"
        "- If outside updates or links are provided, weave only the genuinely useful ones in naturally.\n"
        "- Keep it concise, warm, and specific to what the user actually has going on."
    )

    context_lines = [f"Date: {context.date}"]

    if context.profile_goals:
        context_lines.append("\n[Goals]")
        for g in context.profile_goals:
            context_lines.append(f"- {g['key']}: {g['value']}")

    if context.profile_constraints:
        context_lines.append("\n[Things to keep in mind]")
        for c in context.profile_constraints:
            context_lines.append(f"- {c['key']}: {c['value']}")

    if context.profile_facts:
        context_lines.append("\n[Background context]")
        for f in context.profile_facts:
            context_lines.append(f"- {f['key']}: {f['value']}")

    if context.recent_turns:
        context_lines.append("\n[Recent chats]")
        for t in context.recent_turns[-10:]:
            context_lines.append(f"{t['role']}: {t['content'][:250]}")

    if context.pending_memories:
        context_lines.append("\n[Notes to double-check with the user]")
        for p in context.pending_memories:
            context_lines.append(f"- {p['fact']}")

    if context.external_insights:
        context_lines.append("\n[Outside updates]")
        for item in context.external_insights:
            context_lines.append(f"- {item}")

    user_prompt = (
        "Here is what you know so far:\n"
        + "\n".join(context_lines)
        + f"\n\nWrite a short, normal message for {context.date} about what's up ahead and what to watch out for."
    )

    return [
        {"role": "system", "content": system_instruction},
        {"role": "user", "content": user_prompt},
    ]


async def enrich_context_with_mcp(
    context: DigestContext,
    mcp_manager: MCPClientManager | None = None,
) -> None:
    """Query LighthouseCoordinator using configured MCP servers to append external tech & knowledge insights."""
    if not mcp_manager:
        return
    try:
        from lighthouse_genie.coordinator import LighthouseCoordinator

        coordinator = LighthouseCoordinator(mcp_manager=mcp_manager)
        briefing = await coordinator.gather_briefing_context()

        for trend in briefing.trends:
            trend_str = f"Trend: {trend.title}"
            if trend.url:
                trend_str += f" ({trend.url})"
            if trend.snippet:
                trend_str += f" - {trend.snippet[:200]}"
            context.external_insights.append(trend_str)

        for item in briefing.notion_items:
            notion_str = f"Notion: {item.title}"
            if item.url:
                notion_str += f" ({item.url})"
            context.external_insights.append(notion_str)
        logger.info(
            "Enriched digest with %d MCP insight(s) (%d trend(s), %d Notion item(s)).",
            len(context.external_insights),
            len(briefing.trends),
            len(briefing.notion_items),
        )
    except Exception as exc:
        logger.warning("Failed to enrich digest with MCP insights: %s", exc)


def generate_offline_fallback_content(context: DigestContext, title: str) -> str:
    """Generate a plain, readable check-in from saved local context when the LLM is unreachable."""
    lines = [
        title,
        "",
        "Quick note — I couldn't reach the assistant right now, so here is a simple rundown from your saved notes.",
        "",
        "What's up ahead:",
    ]
    if context.profile_goals:
        for g in context.profile_goals:
            lines.append(f"- {g['key']}: {g['value']}")
    else:
        lines.append("- Nothing specific on your goal list yet.")

    if context.profile_facts:
        lines.extend(["", "Keep in mind from your notes:"])
        for f in context.profile_facts:
            lines.append(f"- {f['key']}: {f['value']}")

    if context.recent_turns:
        recent_snippets = [t["content"] for t in context.recent_turns if t.get("role") == "user"][-3:]
        if recent_snippets:
            lines.extend(["", "From your recent chats:"])
            for snippet in recent_snippets:
                snip = snippet.strip().replace("\n", " ")
                if len(snip) > 80:
                    snip = snip[:77] + "..."
                lines.append(f'- "{snip}"')

    watch_items: list[str] = []
    for c in context.profile_constraints:
        watch_items.append(f"{c['key']}: {c['value']}")
    for p in context.pending_memories:
        watch_items.append(f"Double-check whether to remember: {p['fact']}")

    lines.extend(["", "What to watch out for:"])
    if watch_items:
        for item in watch_items:
            lines.append(f"- {item}")
    else:
        lines.append("- Nothing urgent flagged right now.")

    if context.external_insights:
        lines.extend(["", "Worth a look:"])
        for insight in context.external_insights:
            lines.append(f"- {insight}")

    return "\n".join(lines)


async def generate_digest_async(
    context: DigestContext | None = None,
    provider: LLMProvider | None = None,
    config_obj: DigestConfig | None = None,
    dry_run: bool = False,
    profile_store: ProfileStore | None = None,
    episodic_store: EpisodicStore | None = None,
    mcp_manager: MCPClientManager | None = None,
) -> DigestRecord:
    """Asynchronously synthesize a digest and archive it to local Markdown storage."""
    cfg = config_obj or DigestConfig.from_env_or_config()
    ctx = context or collect_digest_context(
        profile_store=profile_store,
        episodic_store=episodic_store,
    )

    if mcp_manager is not None:
        await enrich_context_with_mcp(ctx, mcp_manager)

    digest_id = f"{ctx.date}-{uuid.uuid4().hex[:8]}"
    title = f"Daily Briefing: {ctx.date}"
    now_utc = datetime.now(timezone.utc)

    # Which tier produced the content, and why it was not the primary one.
    generator = "unknown"
    generator_model: str | None = None
    fallback_reason: str | None = None

    if dry_run:
        generator = "dry-run"
        insights_section = ""
        if ctx.external_insights:
            insights_section = f"\n\n### External Insights (MCP) ({len(ctx.external_insights)})\n" + "\n".join(
                f"- {item}" for item in ctx.external_insights
            )
        content_markdown = (
            f"# {title}\n\n"
            f"*(Dry-run preview generated at {now_utc.isoformat()})*\n\n"
            f"### Goals ({len(ctx.profile_goals)})\n"
            + "\n".join(f"- **{g['key']}**: {g['value']}" for g in ctx.profile_goals)
            + f"\n\n### Pending Memories ({len(ctx.pending_memories)})\n"
            + "\n".join(f"- [ID {p['id']}] {p['fact']}" for p in ctx.pending_memories)
            + insights_section
            + "\n\n### Status\nDry-run preview ready (no files were written or notifications sent)."
        )
    else:
        messages = build_digest_prompt(ctx)
        content_markdown = None
        primary_label, primary_model = config.PROVIDER, config.ASSISTANT_MODEL

        # 1. Primary provider, but only if something is actually listening. The
        #    probe costs a couple of seconds when the backend is up and saves its
        #    entire request timeout when it is not, which is where most of the
        #    measured 15-minute median run time went.
        if provider is not None:
            # A caller-supplied provider (tests, embedding-style callers) is trusted as-is.
            active_provider: LLMProvider | None = provider
        else:
            backend_url = config.OPENAI_BASE_URL if config.PROVIDER == "openai" else config.OLLAMA_BASE_URL
            reachable, detail = provider_reachable(config.PROVIDER, backend_url)
            if reachable:
                active_provider = create_provider(
                    config.PROVIDER,
                    model=config.ASSISTANT_MODEL,
                    base_url=backend_url,
                    api_key=config.OPENAI_API_KEY,
                )
            else:
                active_provider = None
                fallback_reason = f"primary provider {config.PROVIDER!r} unavailable: {detail}"
                logger.warning("Skipping the primary LLM provider: %s", fallback_reason)

        if active_provider is not None:
            try:
                raw_output = await active_provider.chat_async(
                    messages,
                    temperature=0.7,
                    max_tokens=1500,
                )
                content_markdown = strip_emojis(strip_thinking_tags(raw_output))
                if not content_markdown:
                    raise ValueError("Primary LLM provider returned empty content")
                generator, generator_model = primary_label, primary_model
            except Exception as primary_err:
                fallback_reason = f"primary provider failed: {primary_err}"
                logger.warning("Primary LLM provider failed: %s", primary_err)

        # 2. Ollama fallback (skipped when Ollama is already the primary, or when
        #    the caller forced a provider). The guard is truthiness, not `is None`:
        #    a provider that answers with only a thinking block leaves an empty
        #    string behind before raising.
        if not content_markdown and config.PROVIDER != "ollama" and provider is None:
            try:
                logger.info("Attempting fallback to local Ollama daemon...")
                ollama_prov = create_provider(
                    "ollama",
                    model=config.OLLAMA_MODEL,
                    base_url=config.OLLAMA_BASE_URL,
                )
                raw_output = await ollama_prov.chat_async(
                    messages,
                    temperature=0.7,
                    max_tokens=1500,
                )
                content_markdown = strip_emojis(strip_thinking_tags(raw_output))
                if not content_markdown:
                    raise ValueError("Ollama fallback returned empty content")
                generator, generator_model = "ollama", config.OLLAMA_MODEL
                logger.info("Successfully synthesized digest via Ollama fallback.")
            except Exception as ollama_err:
                logger.warning("Ollama fallback also failed: %s", ollama_err)
                fallback_reason = _combine_reasons(fallback_reason, f"ollama fallback failed: {ollama_err}")

        # 3. Deterministic offline template fallback
        if not content_markdown:
            logger.info("Generating deterministic offline digest briefing.")
            content_markdown = generate_offline_fallback_content(ctx, title)
            generator, generator_model = "template", None

        if fallback_reason:
            # One line per run that names the tier, so a degraded week is visible
            # in the log without reconstructing it from timings.
            logger.warning("Digest written by the %r tier: %s", generator, fallback_reason)

    # 4. Freshness. A briefing built from a frozen context has to say so; the
    #    alternative is what the audit found, 17 briefings presenting the same
    #    stale context as today's news.
    context_latest, context_stale_days = context_freshness(ctx)
    stale_note = staleness_note(context_latest, context_stale_days, cfg.context_staleness_days)
    if stale_note:
        content_markdown = f"{content_markdown.rstrip()}\n\n*{stale_note}*"

    latency_seconds = (datetime.now(timezone.utc) - now_utc).total_seconds()

    # Prepare file write with YAML frontmatter. Provenance goes in the archive
    # too, so a briefing stays self-describing long after the log has rotated.
    frontmatter: dict[str, Any] = {
        "id": digest_id,
        "date": ctx.date,
        "created_at": now_utc.isoformat(),
        "title": title,
        "generator": generator,
    }
    if generator_model:
        frontmatter["generator_model"] = generator_model
    if fallback_reason:
        frontmatter["fallback_reason"] = fallback_reason
    if context_latest:
        frontmatter["context_latest"] = context_latest
        frontmatter["context_stale_days"] = context_stale_days

    frontmatter_str = yaml.dump(frontmatter, sort_keys=False).strip()
    full_file_text = f"---\n{frontmatter_str}\n---\n\n{content_markdown}\n"

    output_dir = cfg.output_dir or config.DIGEST_OUTPUT_DIR
    output_path = output_dir / f"{ctx.date}-digest.md"

    if not dry_run:
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path.write_text(full_file_text, encoding="utf-8")

    return DigestRecord(
        id=digest_id,
        date=ctx.date,
        title=title,
        content_markdown=content_markdown,
        filepath=output_path if not dry_run else None,
        created_at=now_utc,
        generator=generator,
        generator_model=generator_model,
        fallback_reason=fallback_reason,
        context_latest=context_latest,
        context_stale_days=context_stale_days,
        latency_seconds=latency_seconds,
    )


def generate_digest(
    context: DigestContext | None = None,
    provider: LLMProvider | None = None,
    config_obj: DigestConfig | None = None,
    dry_run: bool = False,
    profile_store: ProfileStore | None = None,
    episodic_store: EpisodicStore | None = None,
    mcp_manager: MCPClientManager | None = None,
) -> DigestRecord:
    """Synchronous wrapper for generate_digest_async."""
    coro = generate_digest_async(
        context=context,
        provider=provider,
        config_obj=config_obj,
        dry_run=dry_run,
        profile_store=profile_store,
        episodic_store=episodic_store,
        mcp_manager=mcp_manager,
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    # If an event loop is already running in the current thread (e.g. notebook or async runtime),
    # run the coroutine in a dedicated worker thread using standard library concurrent.futures
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def list_digests(output_dir: Path | None = None, limit: int = 10) -> list[DigestRecord]:
    """List archived digest markdown files in descending chronological order."""
    dir_path = output_dir or DigestConfig.from_env_or_config().output_dir
    if not dir_path.exists():
        return []

    files = sorted(dir_path.glob("*-digest*.md"), reverse=True)
    records: list[DigestRecord] = []

    for file in files[:limit]:
        try:
            content = file.read_text(encoding="utf-8")
            record = _parse_digest_file(file, content)
            if record:
                records.append(record)
        except Exception as e:
            logger.warning("Failed to parse digest file %s: %s", file, e)
            continue

    return records


def read_digest(filepath_or_id: str | Path, output_dir: Path | None = None) -> DigestRecord | None:
    """Read a specific digest by file path, filename, or date/id."""
    dir_path = output_dir or DigestConfig.from_env_or_config().output_dir
    target_path = Path(filepath_or_id)

    if not target_path.is_file():
        # Try finding in output_dir
        candidate = dir_path / filepath_or_id
        if candidate.is_file():
            target_path = candidate
        else:
            # Try matching *-digest.md with date/id prefix
            matches = sorted((p for p in dir_path.glob(f"*{filepath_or_id}*.md") if p.is_file()), reverse=True)
            if matches:
                target_path = matches[0]
            else:
                return None

    try:
        content = target_path.read_text(encoding="utf-8")
        return _parse_digest_file(target_path, content)
    except Exception as e:
        logger.error("Error reading digest file %s: %s", target_path, e)
        return None


def _parse_digest_file(path: Path, content: str) -> DigestRecord | None:
    """Parse a markdown file containing YAML frontmatter into a DigestRecord."""
    frontmatter_match = re.match(r"^---\n(.*?)\n---\n\n?(.*)$", content, re.DOTALL)
    if not frontmatter_match:
        # Fallback without frontmatter
        date_match = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
        date_str = date_match.group(1) if date_match else "unknown"
        return DigestRecord(
            id=path.stem,
            date=date_str,
            title=f"Digest: {path.stem}",
            content_markdown=content.strip(),
            filepath=path,
        )

    fm_raw, body = frontmatter_match.groups()
    try:
        meta = yaml.safe_load(fm_raw) or {}
    except Exception:
        meta = {}

    created_at = datetime.now(timezone.utc)
    if "created_at" in meta:
        try:
            created_at = datetime.fromisoformat(meta["created_at"])
        except Exception:
            pass

    return DigestRecord(
        id=str(meta.get("id", path.stem)),
        date=str(meta.get("date", path.stem.split("-digest")[0])),
        title=str(meta.get("title", f"Digest: {path.stem}")),
        content_markdown=body.strip(),
        filepath=path,
        created_at=created_at,
        generator=str(meta.get("generator", "unknown")),
        generator_model=meta.get("generator_model"),
        fallback_reason=meta.get("fallback_reason"),
        context_latest=meta.get("context_latest"),
        context_stale_days=meta.get("context_stale_days"),
    )

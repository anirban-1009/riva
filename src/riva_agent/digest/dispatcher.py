import json
import logging
import os
import shutil
import subprocess
import time

from riva_agent.digest.models import DigestConfig, DigestRecord, NotificationResult

logger = logging.getLogger(__name__)

# Typical comfortable limit for a single Signal text bubble
SIGNAL_CHUNK_MAX_CHARS = 3800

# Delivery outcomes. "unknown" is the important one: the bridge may have
# accepted the message even though the invocation did not report success, so
# retrying it risks delivering a duplicate.
OUTCOME_DELIVERED = "delivered"
OUTCOME_FAILED = "failed"
OUTCOME_UNKNOWN = "unknown"

_AMBIGUOUS_MARKERS = ("exceeded deadline", "deadline", "timed out", "timeout")

_DELIVERED_STATUS_VALUES = ("sent", "delivered", "ok", "success", "queued", "accepted")
_FAILED_STATUS_VALUES = ("failed", "error", "undelivered", "rejected", "invalid")


def _split_text_chunks(text: str, max_chars: int = SIGNAL_CHUNK_MAX_CHARS) -> list[str]:
    """Split long text into multiple chunks while preserving paragraph boundaries when possible."""
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    current_chunk: list[str] = []
    current_len = 0

    paragraphs = text.split("\n\n")
    for para in paragraphs:
        para_len = len(para) + 2
        if current_len + para_len > max_chars and current_chunk:
            chunks.append("\n\n".join(current_chunk))
            current_chunk = [para]
            current_len = para_len
        else:
            current_chunk.append(para)
            current_len += para_len

    if current_chunk:
        chunks.append("\n\n".join(current_chunk))

    # Fallback if a single paragraph exceeded max_chars
    final_chunks: list[str] = []
    for chunk in chunks:
        if len(chunk) <= max_chars:
            final_chunks.append(chunk)
        else:
            for i in range(0, len(chunk), max_chars):
                final_chunks.append(chunk[i : i + max_chars])

    return final_chunks


def _is_ambiguous_delivery_error(err_detail: str) -> bool:
    """Return True if an OpenClaw error indicates the message may already be enqueued upstream."""
    lowered = err_detail.lower()
    return any(marker in lowered for marker in _AMBIGUOUS_MARKERS)


def _extract_json_result(stdout: str) -> dict | None:
    """Extract the result object emitted by `openclaw message send --json`.

    OpenClaw may print progress lines around the result, so fall back to
    scanning lines from the end and taking the last decodable object. Returns
    None when the output carries no JSON at all (older builds, or plain text),
    in which case callers fall back to exit code and error text.
    """
    text = (stdout or "").strip()
    if not text:
        return None

    for candidate in [text, *reversed(text.splitlines())]:
        candidate = candidate.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _json_outcome(result: dict) -> str | None:
    """Map a parsed `--json` result to an outcome, or None if it is inconclusive."""
    for key in ("delivered", "sent", "success", "ok"):
        value = result.get(key)
        if isinstance(value, bool):
            return OUTCOME_DELIVERED if value else OUTCOME_FAILED

    for key in ("status", "state", "outcome", "result"):
        value = result.get(key)
        if not isinstance(value, str):
            continue
        lowered = value.strip().lower()
        if lowered in _DELIVERED_STATUS_VALUES:
            return OUTCOME_DELIVERED
        if lowered in _FAILED_STATUS_VALUES:
            return OUTCOME_FAILED
    return None


def _error_detail(returncode: int, result: dict | None, stdout: str, stderr: str) -> str:
    """Pick the most informative error text for a non-successful invocation.

    Deliberately avoids dumping a whole JSON blob into the ambiguity check: a
    field such as `timeoutMs` would otherwise read as a timeout marker.
    """
    if stderr and stderr.strip():
        return stderr.strip()
    if result is not None:
        for key in ("error", "message", "reason", "detail"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return f"exit code {returncode}"
    return (stdout or "").strip() or f"exit code {returncode}"


def _classify_outcome(returncode: int, stdout: str, stderr: str) -> tuple[str, str, dict | None]:
    """Classify a finished `openclaw` invocation into a delivery outcome.

    A zero exit code is authoritative — OpenClaw reports success only after the
    bridge accepted the message. A non-zero exit is classified from the JSON
    result when it is conclusive, and otherwise from the error text. Ambiguity
    is checked before a definitive failure so that an unknown outcome is never
    mistaken for a safe-to-retry one.
    """
    result = _extract_json_result(stdout)
    detail = _error_detail(returncode, result, stdout, stderr)

    if returncode == 0:
        return OUTCOME_DELIVERED, detail, result

    if _is_ambiguous_delivery_error(detail):
        return OUTCOME_UNKNOWN, detail, result

    if result is not None:
        outcome = _json_outcome(result)
        if outcome is not None:
            return outcome, detail, result
        logger.warning("Unrecognized openclaw --json result: %s", result)

    return OUTCOME_FAILED, detail, result


def send_signal_message(
    recipient: str,
    message: str,
    *,
    dry_run: bool = False,
    timeout: float = 30.0,
    max_retries: int = 3,
    retry_delay: float | None = None,
    retry_on_unknown: bool = False,
) -> NotificationResult:
    """Send an E2EE message over Signal using OpenClaw's CLI bridge with automatic retries.

    Definitive failures are retried up to `max_retries`. Outcomes that are
    genuinely unknowable — a deadline or timeout, where the bridge may already
    have enqueued the message — are not retried by default, because a duplicate
    Signal message is worse than a miss. Set `retry_on_unknown` to trade that
    duplicate risk for a higher delivery rate.
    """
    if not recipient or not recipient.strip():
        return NotificationResult(
            channel="signal",
            success=False,
            message="No Signal recipient specified.",
            error="Recipient is empty or unconfigured",
        )

    clean_recipient = recipient.strip()
    chunks = _split_text_chunks(message)

    if dry_run:
        return NotificationResult(
            channel="signal",
            success=True,
            message=(
                f"[dry-run] Would send {len(chunks)} chunk(s) "
                f"({len(message)} chars) to Signal recipient {clean_recipient}"
            ),
        )

    openclaw_bin = shutil.which("openclaw")
    if not openclaw_bin:
        err_msg = "openclaw CLI executable not found in PATH."
        logger.error(err_msg)
        return NotificationResult(
            channel="signal",
            success=False,
            message=err_msg,
            error="openclaw_not_found",
        )

    # Tests never sleep; the delay is a production-only concern.
    if "PYTEST_CURRENT_TEST" in os.environ:
        delay = 0.0
    else:
        delay = 3.0 if retry_delay is None else retry_delay
    attempts = max(1, max_retries)
    sent_count = 0
    for idx, chunk in enumerate(chunks, 1):
        prefix = f"({idx}/{len(chunks)})\n\n" if len(chunks) > 1 else ""
        payload = f"{prefix}{chunk}"

        cmd = [
            openclaw_bin,
            "message",
            "send",
            "--channel",
            "signal",
            "--target",
            clean_recipient,
            "--message",
            payload,
            # Structured result, so the outcome is read rather than guessed
            # from an error string.
            "--json",
        ]

        chunk_sent = False
        last_error = ""
        err_detail = ""
        raw_result: dict | None = None
        outcome = OUTCOME_FAILED

        for attempt in range(1, attempts + 1):
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                # OpenClaw ran but did not answer in time, so the bridge may
                # still have enqueued the message: unknown, not failed.
                outcome = OUTCOME_UNKNOWN
                err_detail = (
                    f"Timed out after {timeout}s while sending Signal message to {clean_recipient} "
                    "(message may still have been enqueued)"
                )
                raw_result = None
            except Exception as e:
                last_error = f"Unexpected error executing openclaw: {e}"
                logger.warning(
                    "Signal delivery attempt %d/%d encountered unexpected error: %s",
                    attempt,
                    max_retries,
                    last_error,
                )
                if attempt < attempts and delay > 0:
                    time.sleep(delay)
                continue
            else:
                outcome, err_detail, raw_result = _classify_outcome(proc.returncode, proc.stdout, proc.stderr)

            if outcome == OUTCOME_DELIVERED:
                chunk_sent = True
                sent_count += 1
                break

            if outcome == OUTCOME_UNKNOWN:
                if retry_on_unknown and attempt < attempts:
                    logger.warning(
                        "Signal delivery attempt %d/%d returned an ambiguous outcome; retrying "
                        "because retry_on_unknown is enabled: %s",
                        attempt,
                        max_retries,
                        err_detail,
                    )
                    if delay > 0:
                        time.sleep(delay)
                    continue
                logger.error(
                    "Signal delivery returned ambiguous deadline/timeout error (not retrying to avoid duplicates): %s",
                    err_detail,
                )
                return NotificationResult(
                    channel="signal",
                    success=False,
                    message=(
                        f"Failed sending chunk {idx}/{len(chunks)} "
                        f"(ambiguous outcome; message may still have been enqueued): {err_detail}"
                    ),
                    error=err_detail,
                )

            # OUTCOME_FAILED: a definitive failure, so retrying cannot duplicate.
            last_error = err_detail
            logger.warning(
                "Signal delivery attempt %d/%d failed via OpenClaw: %s",
                attempt,
                max_retries,
                err_detail,
            )
            if raw_result is not None:
                logger.warning("openclaw --json result for the failed attempt: %s", raw_result)
            if attempt < attempts and delay > 0:
                time.sleep(delay)

        if not chunk_sent:
            logger.error(
                "Signal delivery permanently failed for chunk %d/%d: %s",
                idx,
                len(chunks),
                last_error,
            )
            return NotificationResult(
                channel="signal",
                success=False,
                message=f"Failed sending chunk {idx}/{len(chunks)} after {attempts} attempt(s): {last_error}",
                error=last_error,
            )

    return NotificationResult(
        channel="signal",
        success=True,
        message=f"Delivered {sent_count} chunk(s) ({len(message)} chars) to {clean_recipient}",
    )


def send_macos_notification(
    title: str,
    message: str,
    *,
    subtitle: str | None = None,
    dry_run: bool = False,
    timeout: float = 10.0,
) -> NotificationResult:
    """Display a native macOS banner notification via osascript AppleScript."""
    if dry_run:
        return NotificationResult(
            channel="macos",
            success=True,
            message=f"[dry-run] Would display macOS banner: '{title}' - '{message}'",
        )

    # Sanitize strings for AppleScript double-quoted string
    def _escape(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    clean_title = _escape(title)
    clean_msg = _escape(message[:250])  # macOS notifications truncate after ~250 chars

    script = f'display notification "{clean_msg}" with title "{clean_title}"'
    if subtitle:
        script += f' subtitle "{_escape(subtitle[:100])}"'

    cmd = ["osascript", "-e", script]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            err = proc.stderr.strip() or "osascript exited non-zero"
            return NotificationResult(channel="macos", success=False, message=err, error=err)
        return NotificationResult(
            channel="macos",
            success=True,
            message=f"Displayed macOS notification: '{clean_title}'",
        )
    except Exception as e:
        logger.error("Failed to trigger macOS notification: %s", e)
        return NotificationResult(channel="macos", success=False, message=str(e), error=str(e))


def _format_signal_payload(record: DigestRecord, cfg: DigestConfig) -> str:
    """Format the Signal notification body based on whether full digest content is enabled."""
    if cfg.signal_send_full:
        return record.content_markdown
    location = f"Saved to {record.filepath}" if record.filepath else "Kept in memory only"
    return f"{record.title}\n\n{location}"


def _send_signal_with_config(
    record: DigestRecord,
    cfg: DigestConfig,
    *,
    dry_run: bool,
) -> NotificationResult:
    """Send a digest over Signal using the delivery policy from configuration."""
    return send_signal_message(
        recipient=cfg.signal_recipient or "",
        message=_format_signal_payload(record, cfg),
        dry_run=dry_run,
        timeout=cfg.signal_timeout,
        max_retries=cfg.signal_max_retries,
        retry_delay=cfg.signal_retry_delay,
        retry_on_unknown=cfg.signal_retry_on_unknown,
    )


def dispatch_digest_notifications(
    record: DigestRecord,
    config_obj: DigestConfig | None = None,
    *,
    dry_run: bool = False,
    force_channel: str | None = None,
) -> list[NotificationResult]:
    """Dispatch notifications across configured channels (Signal primary with macOS fallback)."""
    cfg = config_obj or DigestConfig.from_env_or_config()
    results: list[NotificationResult] = []

    # If force_channel is specified (e.g. CLI testing)
    if force_channel == "macos":
        res = send_macos_notification(
            title=record.title,
            message=f"Saved to {record.filepath}" if record.filepath else "Your briefing is ready",
            subtitle=record.date,
            dry_run=dry_run,
        )
        results.append(res)
        record.notifications.extend(results)
        return results

    if force_channel == "signal":
        res = _send_signal_with_config(record, cfg, dry_run=dry_run)
        results.append(res)
        record.notifications.extend(results)
        return results

    # Normal routing
    signal_succeeded = False

    if cfg.signal_enabled:
        if cfg.signal_recipient:
            sig_res = _send_signal_with_config(record, cfg, dry_run=dry_run)
            results.append(sig_res)
            signal_succeeded = sig_res.success
        else:
            results.append(
                NotificationResult(
                    channel="signal",
                    success=False,
                    message=(
                        "Signal enabled but no recipient configured "
                        "(set digest.signal.recipient in config.yml or RIVA_DIGEST_SIGNAL_RECIPIENT)"
                    ),
                    error="missing_recipient",
                )
            )

    # Fallback to macOS notification if Signal was not successful or unconfigured, and fallback is enabled
    if cfg.macos_fallback:
        if not signal_succeeded:
            macos_msg = (
                f"Saved to {record.filepath}" if record.filepath else "Briefing is ready (Signal delivery failed)"
            )
            mac_res = send_macos_notification(
                title=record.title,
                message=macos_msg,
                subtitle="Riva Daily Digest",
                dry_run=dry_run,
            )
            results.append(mac_res)

    record.notifications.extend(results)
    return results

"""Privacy guard decisions for the Claude Code hooks.

The detection itself is in ``guardians_of_the_token.privacy``; this module
decides what each hook does with the findings:

  - UserPromptSubmit: block a prompt that contains secrets (``prompt_action``).
    Hooks cannot rewrite the prompt, so blocking is the only protection.
  - PreToolUse Read: ask, block, or point the Read at a redacted copy
    (``read_action``).
  - Bash output: redact inside cap_output before it reaches context
    (``bash_action``).

Events record kinds and counts only, never the matched text.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Optional

from guardians_of_the_token import privacy
from guardians_of_the_token.config import matches_any_path

REDACTED_DIR = Path("~/.guardians/redacted")


def _action(settings: dict[str, Any], key: str, default: str) -> str:
    if not settings.get("enabled", True):
        return "off"
    return str(settings.get(key) or default)


def _unblock_prefix(config: dict[str, Any]) -> str:
    return str((config.get("prompt_guard") or {}).get("unblock_prefix") or "GOT_UNBLOCK")


def evaluate_prompt(prompt: str, config: dict[str, Any]) -> dict[str, Any]:
    """Decision for a prompt: ``action`` is "allowed" or "blocked"."""
    settings = privacy.settings(config)
    action = _action(settings, "prompt_action", "block")
    if action == "off":
        return {"action": "allowed", "reason": "disabled"}
    prefix = _unblock_prefix(config)
    if prompt.lstrip().startswith(prefix):
        return {"action": "allowed", "reason": "unblock-prefix"}
    findings = privacy.scan(prompt, config)
    if not findings:
        return {"action": "allowed", "reason": "clean"}
    decision = {
        "action": "blocked" if action == "block" else "allowed",
        "reason": "privacy" if action == "block" else "privacy-logged",
        "counts": privacy.counts(findings),
        "summary": privacy.summarize(findings, prompt),
        "unblock_prefix": prefix,
    }
    return decision


def prompt_block_reason(decision: dict[str, Any]) -> str:
    return (
        "🛡️ Guardians blocked this prompt before it left your machine.\n\n"
        f"It looks like it contains private data: {decision['summary']}.\n"
        "The check ran locally; nothing was sent.\n\n"
        "What you can do:\n"
        "- Remove the value (or use an env var / file path instead) and send it again.\n"
        f"- Send it as is → start the prompt with {decision['unblock_prefix']}"
    )


def evaluate_read(file_path: str, config: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Findings for a file the agent wants to Read, or None when there is nothing to do."""
    settings = privacy.settings(config)
    action = _action(settings, "read_action", "redact")
    if action == "off":
        return None
    if matches_any_path(file_path, settings.get("ignore_paths") or [], config.get("project_root")):
        return None
    max_bytes = int(settings.get("max_scan_bytes") or 2_000_000)
    text = privacy.read_text_for_scan(file_path, max_bytes)
    if text is None:
        return None
    findings = privacy.scan(text, config)
    if not findings:
        return None
    return {
        "action": action,
        "text": text,
        "findings": findings,
        "counts": privacy.counts(findings),
        "summary": privacy.summarize(findings, text),
    }


def read_ask_reason(file_path: str, decision: dict[str, Any]) -> tuple[str, str]:
    reason = (
        f"🛡️ Guardians: {os.path.basename(file_path)} looks like it contains private data "
        f"({decision['summary']}). Reading it sends the values to the model."
    )
    context = (
        "Guardians of the Token found possible secrets or personal data in this file "
        f"({decision['summary']}). If the user declines, work without the values: "
        "read other files, or ask the user for what you need."
    )
    return reason, context


def write_redacted_copy(file_path: str, decision: dict[str, Any]) -> Optional[str]:
    """Write a redacted copy (mode 0600) and return its path, or None on error."""
    redacted, _ = privacy.redact(decision["text"], decision["findings"])
    digest = hashlib.sha256(os.path.abspath(file_path).encode("utf-8")).hexdigest()[:16]
    target = REDACTED_DIR.expanduser() / f"{digest}-{os.path.basename(file_path)}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(redacted)
    except OSError:
        return None
    return str(target)


def redact_output(data: bytes, config: dict[str, Any]) -> tuple[bytes, dict[str, int]]:
    """Redact command output for cap_output. Returns the original bytes when clean."""
    settings = privacy.settings(config)
    if _action(settings, "bash_action", "redact") == "off" or not data:
        return data, {}
    text = data.decode("utf-8", "replace")
    findings = privacy.scan(text, config)
    if not findings:
        return data, {}
    if _action(settings, "bash_action", "redact") != "redact":
        return data, privacy.counts(findings)
    redacted, _ = privacy.redact(text, findings)
    return redacted.encode("utf-8"), privacy.counts(findings)

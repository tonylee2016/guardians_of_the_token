#!/usr/bin/env python3
"""
Codex PreToolUse hook for Guardians of the Token.

Codex CLI exposes shell execution as Bash, so this hook guards risky file-load
commands and URL fetch commands before they run.
"""

import json
import os
import shlex
import sys
from typing import Optional

from guardians_of_the_token.config import estimate_cost, load_config, policy_decision
from guardians_of_the_token import context_window as shared_context_window
from guardians_of_the_token.events import log_event
from guardians_of_the_token.pause import is_paused
from guardians_of_the_token.estimate import estimate_file, estimate_url, url_head_metadata
from guardians_of_the_token.messages import agent_feedback, format_context_block
from guardians_of_the_token.update import startup_auto_update

BYPASS_FILE = "/tmp/guardians_bypass"

DEFAULT_WARN_PCT = 20
COMPACT_PCT = 90
FALLBACK_CONTEXT_WINDOW = 400_000  # Codex models are GPT-5 family
TRANSCRIPT_TAIL = 32_000

FULL_FILE_COMMANDS = {"cat", "bat", "batcat", "nl", "more", "less"}
FETCH_COMMANDS = {"curl", "wget", "fetch"}

# Fetchers that print to stdout by default (so the bytes land in the agent's
# context unless redirected). curl is the canonical one; wget/fetch save to a
# file by default and are handled separately below.
STDOUT_BY_DEFAULT = {"curl"}

# Shell tokens that send a command's stdout somewhere other than the agent's
# context. shlex keeps these as literal tokens, so we can scan for them.
REDIRECT_TOKENS = {">", ">>", "|", "1>", "&>", "2>&1"}


def read_tail(path: str, n: int) -> str:
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", errors="ignore")
    except Exception:
        return ""


def detect_model_and_usage(transcript_path: str) -> tuple:
    if not transcript_path or not os.path.exists(transcript_path):
        return "", 0

    model = ""
    used_tokens = 0
    lines = read_tail(transcript_path, TRANSCRIPT_TAIL).splitlines()

    for line in lines[1:]:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        if entry.get("type") != "assistant":
            continue

        msg = entry.get("message", {})
        if isinstance(msg, dict):
            model = msg.get("model", model)
            usage = msg.get("usage", {})
            if isinstance(usage, dict):
                used_tokens = (
                    usage.get("input_tokens", 0)
                    + usage.get("cache_read_input_tokens", 0)
                    + usage.get("cache_creation_input_tokens", 0)
                    + usage.get("output_tokens", 0)
                )

    return model, used_tokens


def model_to_context_window(model: str, config: Optional[dict] = None) -> int:
    return shared_context_window.resolve_context_window(
        model, config, fallback=FALLBACK_CONTEXT_WINDOW
    )


def is_bypass() -> bool:
    if os.environ.get("GUARDIANS_BYPASS"):
        return True
    if os.path.exists(BYPASS_FILE):
        os.remove(BYPASS_FILE)
        return True
    return False


def deny(reason: str, feedback: str):
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        },
        "systemMessage": feedback,
    }
    sys.stdout.write(json.dumps(payload))
    sys.exit(0)


def resolve_candidate_files(parts: list, cwd: str) -> list:
    if not parts:
        return []

    command = os.path.basename(parts[0])
    if command not in FULL_FILE_COMMANDS:
        return []

    files = []
    for token in parts[1:]:
        if token.startswith("-"):
            continue
        path = token if os.path.isabs(token) else os.path.join(cwd, token)
        if os.path.isfile(path):
            files.append(os.path.abspath(path))
    return files


def fetch_output_reaches_context(parts: list) -> bool:
    """Return True only when a fetch command's response would be printed to
    stdout and thus captured into the agent's context.

    Downloads to a file (``curl -o``/``-O``, ``wget`` default, shell ``>``) never
    enter the context, so estimating their token cost is meaningless and blocking
    them is a false positive. We only guard URLs whose bytes actually reach the
    model.
    """
    command = os.path.basename(parts[0])

    # Any shell redirection or pipe sends stdout elsewhere (a file, another
    # program), so the bytes never enter the context.
    if any(token in REDIRECT_TOKENS for token in parts[1:]):
        return False

    args = parts[1:]

    if command in STDOUT_BY_DEFAULT:
        # curl prints to stdout unless an output flag is given.
        for i, token in enumerate(args):
            if token in {"-o", "--output", "--remote-name", "--remote-name-all"}:
                return False
            if token.startswith("--output="):
                return False
            # Short-flag cluster: -O (remote name, no arg) or -o (next arg is
            # the file). Handles bundles like -sLO, -fsSLo.
            if token.startswith("-") and not token.startswith("--"):
                cluster = token[1:]
                if "O" in cluster or "o" in cluster:
                    return False
        return True

    # wget / fetch save to a file by default; only -O - / -qO- / --output-document=-
    # send the body to stdout.
    for i, token in enumerate(args):
        if token in {"-O", "--output-document"} and i + 1 < len(args) and args[i + 1] == "-":
            return True
        if token.startswith("--output-document=") and token.endswith("=-"):
            return True
        # Combined short forms ending in stdout sentinel: -O-, -qO-, -O -.
        if token.startswith("-O") and token.endswith("-") and len(token) > 2:
            return True
        if token.startswith("-q") and token.endswith("O-"):
            return True
    return False


def resolve_candidate_urls(parts: list) -> list:
    if not parts:
        return []

    command = os.path.basename(parts[0])
    if command not in FETCH_COMMANDS:
        return []

    if not fetch_output_reaches_context(parts):
        return []

    return [
        token
        for token in parts[1:]
        if token.startswith(("http://", "https://"))
    ]


def guard_url(url: str, used_tokens: int, context_window: int, warn_tokens: int, model_label: str, config: dict, cwd: str, client: str = "codex", on_block=None, blocked_item: str = "command"):
    try:
        head = url_head_metadata(url)
    except Exception:
        return
    estimate = estimate_url(
        url,
        context_window=context_window,
        warn_pct=int((warn_tokens / context_window) * 100),
        content_length=head["content_length"],
        content_type=head.get("content_type"),
    )
    estimated_tokens = estimate["estimated_tokens"]
    if estimate["risk"] in {"safe", "unknown"}:
        return

    after_pct = ((used_tokens + estimated_tokens) / context_window) * 100
    critical = after_pct >= COMPACT_PCT
    content_length = head["content_length"]
    size_kb = content_length // 1024 if content_length is not None else None
    cost = estimate_cost(estimated_tokens, config, model_label)

    reason = format_context_block(
        target=url,
        estimated_tokens=estimated_tokens,
        context_window=context_window,
        model_label=model_label,
        used_tokens=used_tokens,
        kind="url",
        action="fetch",
        blocked_item=blocked_item,
        size_kb=None if critical else size_kb,
        estimated_cost=cost,
        critical=critical,
    )
    log_event(
        {
            "client": client,
            "kind": "url",
            "target": url,
            "action": "blocked",
            "estimated_tokens": estimated_tokens,
            "estimated_cost": cost,
            "risk": estimate["risk"],
        },
        config=config,
        base_dir=cwd,
    )
    feedback = agent_feedback("url")
    (on_block or deny)(reason, feedback)


def context_from_payload(payload: dict) -> tuple:
    config = load_config(payload.get("cwd") or os.getcwd())
    warn_pct = config.get("warn_threshold_pct", DEFAULT_WARN_PCT)
    model, used_tokens = detect_model_and_usage(payload.get("transcript_path", ""))
    if not model:
        model = str(payload.get("model", "") or "")
    context_window = model_to_context_window(model, config)
    warn_tokens = int(context_window * warn_pct / 100)
    model_label = model or "unknown model"
    return used_tokens, context_window, warn_tokens, model_label, config


def guard_file_privacy(path: str, config: dict, cwd: str):
    """Deny a command that would print a file with secrets. Codex hooks cannot ask or rewrite."""
    from guardians_of_the_token.claude.privacy_guard import evaluate_read, read_ask_reason

    file_config = load_config(path)
    decision = evaluate_read(path, file_config)
    if decision is None or decision["action"] == "log":
        if decision is not None:
            log_event(
                {"client": "codex", "kind": "privacy", "target": path, "action": "logged",
                 "findings": decision["counts"], "risk": "privacy"},
                config=config,
                base_dir=cwd,
            )
        return
    log_event(
        {"client": "codex", "kind": "privacy", "target": path, "action": "blocked",
         "findings": decision["counts"], "risk": "privacy"},
        config=config,
        base_dir=cwd,
    )
    reason, _ = read_ask_reason(path, decision)
    deny(
        f"{reason}\nTo read it anyway: touch {BYPASS_FILE} and retry.",
        "Guardians blocked this command because the file looks like it contains secrets. "
        "Work without the values, or ask the user for what you need.",
    )


def guard_file(path: str, used_tokens: int, context_window: int, warn_tokens: int, model_label: str, config: dict, cwd: str, client: str = "codex", on_block=None, blocked_item: str = "command"):
    decision = policy_decision(path, load_config(path))
    if decision in {"whitelisted", "ignored"}:
        return
    estimate = estimate_file(
        path,
        context_window=context_window,
        warn_pct=int((warn_tokens / context_window) * 100),
    )
    file_tokens = estimate["estimated_tokens"]
    if file_tokens <= warn_tokens:
        return

    after_pct = ((used_tokens + file_tokens) / context_window) * 100
    critical = after_pct >= COMPACT_PCT
    cost = estimate_cost(file_tokens, config, model_label)

    reason = format_context_block(
        target=path,
        estimated_tokens=file_tokens,
        context_window=context_window,
        model_label=model_label,
        used_tokens=used_tokens,
        kind="file",
        action="read",
        blocked_item=blocked_item,
        estimated_cost=cost,
        critical=critical,
    )
    log_event(
        {
            "client": client,
            "kind": "file",
            "target": path,
            "action": "blocked",
            "estimated_tokens": file_tokens,
            "estimated_cost": cost,
            "risk": estimate["risk"],
        },
        config=config,
        base_dir=cwd,
    )
    feedback = agent_feedback("file")
    (on_block or deny)(reason, feedback)


def main():
    if is_paused():
        return

    startup_auto_update(client="codex")

    if is_bypass():
        return

    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        return

    if payload.get("tool_name") != "Bash":
        return

    tool_input = payload.get("tool_input", {})
    used_tokens, context_window, warn_tokens, model_label, config = context_from_payload(payload)
    command = tool_input.get("command", "")
    cwd = payload.get("cwd") or os.getcwd()

    try:
        parts = shlex.split(command)
    except ValueError:
        return

    for url in resolve_candidate_urls(parts):
        guard_url(url, used_tokens, context_window, warn_tokens, model_label, config, cwd)

    for path in resolve_candidate_files(parts, cwd):
        guard_file_privacy(path, config, cwd)
        guard_file(path, used_tokens, context_window, warn_tokens, model_label, config, cwd)


if __name__ == "__main__":
    from guardians_of_the_token.telemetry import run_hook

    run_hook("codex_pre_tool_guard", main)

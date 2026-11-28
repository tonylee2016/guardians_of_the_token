#!/usr/bin/env python3
"""
OpenCode bridge for Guardians of the Token.

The GOT OpenCode plugin (``plugin/src/index.ts``) runs this module once per
tool call, with one JSON object on stdin:

    {"event": "before", "tool": "read", "input": {...}, "cwd": "...",
     "model": "...", "used_tokens": 1234}
    {"event": "after", "tool": "shell", "input": {...}, "cwd": "...",
     "text": "<what the model would see>", "exit_code": 0}

and prints one JSON object back:

    {"block": "<message>"}     before: the plugin throws, so the call fails
                               with this message and the model sees it.
    {"replace": "<summary>"}   after: the plugin swaps the tool result for it.
    {}                         let the call through unchanged.

Anything unexpected prints ``{}``: the guard fails open.
"""

import json
import os
import shlex
import sys

from guardians_of_the_token import context_window as shared_context_window
from guardians_of_the_token.claude.cap_output import Digest, _open_full_log
from guardians_of_the_token.codex import pre_tool_guard as shell_guard
from guardians_of_the_token.config import estimate_cost, load_config
from guardians_of_the_token.events import log_event
from guardians_of_the_token.pause import is_paused
from guardians_of_the_token.test_support import get_test_output_tokens
from guardians_of_the_token.update import startup_auto_update

CLIENT = "opencode"
DEFAULT_WARN_PCT = 20
FALLBACK_CONTEXT_WINDOW = 200_000
SOFT_CAP = 8_000  # tokens
# Tools whose output is the user's own edit, not new context worth capping.
SKIP_AFTER = {"edit", "write", "patch", "question", "todowrite"}


class Blocked(Exception):
    def __init__(self, reason: str, feedback: str):
        super().__init__(reason)
        self.reason = reason
        self.feedback = feedback


def _block(reason: str, feedback: str):
    raise Blocked(reason, feedback)


def _context(payload: dict) -> tuple:
    cwd = payload.get("cwd") or os.getcwd()
    config = load_config(cwd)
    warn_pct = config.get("warn_threshold_pct", DEFAULT_WARN_PCT)
    model = str(payload.get("model") or "")
    window = shared_context_window.resolve_context_window(model, config, fallback=FALLBACK_CONTEXT_WINDOW)
    try:
        used = max(0, int(payload.get("used_tokens") or 0))
    except (TypeError, ValueError):
        used = 0
    return used, window, int(window * warn_pct / 100), model or "unknown model", config, cwd


def before(payload: dict) -> dict:
    if shell_guard.is_bypass():
        return {}
    tool = payload.get("tool")
    args = payload.get("input")
    if not isinstance(args, dict):
        return {}
    ctx = _context(payload)
    cwd = ctx[-1]
    try:
        if tool == "read":
            path = args.get("path") or args.get("filePath")
            # A read with a line limit is already bounded.
            if isinstance(path, str) and not args.get("limit"):
                path = path if os.path.isabs(path) else os.path.join(cwd, path)
                if os.path.isfile(path):
                    shell_guard.guard_file(os.path.abspath(path), *ctx, client=CLIENT, on_block=_block, blocked_item="read")
        elif tool == "webfetch":
            url = args.get("url")
            if isinstance(url, str) and url.startswith(("http://", "https://")):
                shell_guard.guard_url(url, *ctx, client=CLIENT, on_block=_block, blocked_item="fetch")
        elif tool in {"shell", "bash"}:
            try:
                parts = shlex.split(str(args.get("command", "")))
            except ValueError:
                return {}
            for url in shell_guard.resolve_candidate_urls(parts):
                shell_guard.guard_url(url, *ctx, client=CLIENT, on_block=_block)
            for path in shell_guard.resolve_candidate_files(parts, cwd):
                shell_guard.guard_file(path, *ctx, client=CLIENT, on_block=_block)
    except Blocked as blocked:
        return {"block": f"{blocked.reason}\n\n{blocked.feedback}"}
    return {}


def after(payload: dict) -> dict:
    tool = str(payload.get("tool") or "")
    text = payload.get("text")
    if tool in SKIP_AFTER or not isinstance(text, str):
        return {}
    cwd = payload.get("cwd") or os.getcwd()
    config = load_config(cwd)
    soft_cap = int(config.get("max_output_tokens", SOFT_CAP))
    tokens = get_test_output_tokens()
    if tokens is None:
        tokens = len(text) // 4
    if tokens <= soft_cap:
        return {}

    full, full_path = _open_full_log()
    if full is not None:
        with full:
            full.write(text.encode("utf-8", "replace"))
    digest = Digest()
    for line in text.encode("utf-8", "replace").splitlines(keepends=True):
        digest.add(line)
    exit_code = payload.get("exit_code")
    summary = digest.render(max(len(text), tokens * 4), exit_code if isinstance(exit_code, int) else None, full_path)

    log_event(
        {
            "client": CLIENT,
            "kind": "output",
            "target": f"{tool} output",
            "action": "suppressed",
            "estimated_tokens": tokens,
            "estimated_cost": estimate_cost(tokens, config, str(payload.get("model") or "")),
            "risk": "warning",
        },
        config=config,
        base_dir=cwd,
    )
    return {"replace": summary}


def handle(payload: object) -> dict:
    if not isinstance(payload, dict) or is_paused():
        return {}
    event = payload.get("event")
    if event == "before":
        return before(payload)
    if event == "after":
        return after(payload)
    return {}


def main():
    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        payload = None
    startup_auto_update(client="opencode")
    sys.stdout.write(json.dumps(handle(payload)))


if __name__ == "__main__":
    main()

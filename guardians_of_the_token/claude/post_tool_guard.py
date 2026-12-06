#!/usr/bin/env python3
"""
PostToolUse hook — Guardians of the Token.
Reads tool result from stdin, warns if output exceeds the soft cap.
Exit 0: pass through. Exit 2: block and show warning to Claude.

Read: never flagged here. If PreToolUse asked about this call (same
tool_use_id), the user chose Yes, so it logs a "loaded" event.
"""

from __future__ import annotations

import json
import sys

from guardians_of_the_token.config import estimate_cost, load_config
from guardians_of_the_token.events import events_path, event_base_dir, log_event
from guardians_of_the_token.messages import format_output_block
from guardians_of_the_token.pause import is_paused
from guardians_of_the_token.test_support import get_test_output_tokens

SOFT_CAP = 8_000  # tokens
SKIP_TOOLS = {"guardiansOfTheToken"}  # avoid double-guarding


def count_tokens(text: str) -> int:
    return int(len(text) / 4)


def extract_text(response: object) -> str:
    if isinstance(response, str):
        return response
    if isinstance(response, dict):
        # Claude Code wraps output in {"output": "..."}
        if "output" in response:
            return str(response["output"])
        return json.dumps(response)
    if isinstance(response, list):
        return " ".join(
            item.get("text", "") if isinstance(item, dict) else str(item)
            for item in response
        )
    return str(response)


ASK_LOOKBACK_BYTES = 64_000  # an ask is logged moments before its PostToolUse


def find_ask(tool_use_id: str, base_dir) -> dict | None:
    """The "asked" event PreToolUse logged for this call, if any."""
    if not tool_use_id:
        return None
    try:
        path = events_path(base_dir)
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - ASK_LOOKBACK_BYTES))
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return None
    for line in reversed(tail.splitlines()):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("action") == "asked" and event.get("tool_use_id") == tool_use_id:
            return event
    return None


def record_loaded(payload: dict) -> None:
    config = load_config(payload.get("cwd"))
    base_dir = event_base_dir(config, payload.get("cwd"))
    ask = find_ask(str(payload.get("tool_use_id") or ""), base_dir)
    if ask is None:
        return
    log_event(
        {
            key: ask.get(key)
            for key in ("client", "kind", "target", "estimated_tokens", "estimated_cost", "tool_use_id")
        }
        | {"action": "loaded"},
        config=config,
        base_dir=base_dir,
    )


def main():
    if is_paused():
        sys.exit(0)

    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        sys.exit(0)

    tool_name = payload.get("tool_name", "")
    if tool_name in SKIP_TOOLS:
        sys.exit(0)

    if tool_name == "Read":
        try:
            record_loaded(payload)
        except Exception:
            pass
        sys.exit(0)

    response = payload.get("tool_response", {})
    text = extract_text(response)

    tokens = get_test_output_tokens()
    if tokens is None:
        tokens = count_tokens(text)

    config = load_config(payload.get("cwd"))
    soft_cap = int(config.get("max_output_tokens", SOFT_CAP))
    if tokens > soft_cap:
        cost = estimate_cost(tokens, config, str(payload.get("model", "") or ""))
        print(
            format_output_block(
                tool_name=tool_name,
                tokens=tokens,
                soft_cap=soft_cap,
                estimated_cost=cost,
                verb="flagged",
                relay=True,
            ),
            # PostToolUse exit 2: Claude Code shows stderr to Claude; stdout is ignored.
            file=sys.stderr,
        )
        log_event(
            {
                "client": "claude",
                "kind": "output",
                "target": f"{tool_name} output",
                "action": "suppressed",
                "estimated_tokens": tokens,
                "estimated_cost": cost,
                "risk": "warning",
            },
            config=config,
            base_dir=payload.get("cwd"),
        )
        sys.exit(2)

    sys.exit(0)


if __name__ == "__main__":
    from guardians_of_the_token.telemetry import run_hook

    run_hook("claude_post_tool_guard", main)

#!/usr/bin/env python3
"""
Reads stdin, passes through up to CHAR_CAP bytes, appends a truncation
notice if cut. Drains all stdin so the upstream process never deadlocks.

When output is cut, the tokens it kept out of the context window are logged to
.got/events.jsonl (action "compacted") so `guardians report` can count them.

Fail-safe: logging can never stop the kept output from reaching Claude.
"""
from __future__ import annotations

import io
import os
import sys

CHAR_CAP = 32_000  # ~8K tokens
TOKEN_CAP = 8_000
CHARS_PER_TOKEN = 4


def log_compaction(total: int, kept: int, cwd: str) -> None:
    """Record the tokens a cap kept out of context. Never raises."""
    try:
        from guardians_of_the_token.config import estimate_cost, load_config
        from guardians_of_the_token.events import find_project_dir, log_event

        base_dir = find_project_dir(cwd) or cwd
        config = load_config(str(base_dir))
        saved = (total - kept) // CHARS_PER_TOKEN
        log_event(
            {
                "client": "claude",
                "kind": "bash",
                "target": "Bash output",
                "action": "compacted",
                "estimated_tokens": saved,
                "estimated_cost": estimate_cost(saved, config, ""),
                "raw_tokens": total // CHARS_PER_TOKEN,
                "kept_tokens": kept // CHARS_PER_TOKEN,
                "risk": "warning",
            },
            config=config,
            base_dir=base_dir,
        )
    except Exception:
        return


def main() -> None:
    buf = io.BytesIO()
    total = 0
    while True:
        chunk = sys.stdin.buffer.read(4096)
        if not chunk:
            break
        if total < CHAR_CAP:
            buf.write(chunk[: CHAR_CAP - total])
        total += len(chunk)

    kept = buf.getvalue()
    sys.stdout.buffer.write(kept)
    if total > CHAR_CAP:
        estimated = total // CHARS_PER_TOKEN
        sys.stdout.write(
            f"\n\n[Guardians of the Token: output capped at {TOKEN_CAP:,} tokens "
            f"({estimated:,} estimated total). Say 'give me full output' to bypass the guard.]"
        )
        sys.stdout.flush()
        log_compaction(total, len(kept), os.getcwd())


if __name__ == "__main__":
    main()

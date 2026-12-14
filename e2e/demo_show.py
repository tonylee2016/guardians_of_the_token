"""Small helpers for e2e/demo.sh.

  demo_show.py hook-command EVENT [MODULE]   print the GOT hook command installed for EVENT
  demo_show.py rewritten                     read a PreToolUse reply on stdin, print updatedInput.command
  demo_show.py show OUT ERR EXIT             print a hook's reply the way Claude Code would surface it
  demo_show.py transcript PATH PROJECT       write a long-session transcript (75% of a 200k window)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

GREEN, YELLOW, RED, DIM, RESET = "\033[32m", "\033[33m", "\033[31m", "\033[2m", "\033[0m"


def hook_command(event: str, module: str = "guardians_of_the_token") -> str:
    hooks = json.loads(Path(os.path.expanduser("~/.claude/settings.json")).read_text())["hooks"][event]
    return next(h["command"] for e in hooks for h in e["hooks"] if module in h["command"])


def show(out_path: str, err_path: str, code: str) -> None:
    out = Path(out_path).read_text().strip()
    err = Path(err_path).read_text().strip()
    if not out and not err and code == "0":
        print(f"{GREEN}→ allowed (no output){RESET}")
        return
    if err:
        print(f"{RED}→ exit {code}: blocked, Claude is told:{RESET}\n{err}")
        return
    reply = json.loads(out)
    specific = reply.get("hookSpecificOutput", {})
    if reply.get("decision") == "block":
        print(f"{RED}→ blocked:{RESET}\n{reply['reason']}")
    elif specific.get("permissionDecision") == "ask":
        print(f"{YELLOW}→ Claude Code asks the user:{RESET}\n{specific['permissionDecisionReason']}")
    elif "updatedInput" in specific:
        print(f"{YELLOW}→ tool call rewritten:{RESET} {json.dumps(specific['updatedInput'])}")
    elif "additionalContext" in specific:
        print(f"{YELLOW}→ added to Claude's context:{RESET}\n{specific['additionalContext'][:400]}")
    else:
        print(json.dumps(reply, indent=1, ensure_ascii=False))


def transcript(path: str, project: str) -> None:
    lines = [
        {"type": "user", "sessionId": "demo", "cwd": project, "message": {"role": "user", "content":
            "Refactor the Postgres connection pool in the billing service so retries back off exponentially."}},
        {"type": "assistant", "message": {"role": "assistant", "model": "claude-sonnet-4-5", "content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"{project}/billing/pool.py"}},
            {"type": "tool_use", "name": "Bash", "input": {"command": "pytest tests/test_pool.py"}}],
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 150_000}}},
        {"type": "system", "subtype": "away_summary",
         "content": "Session recap: refactoring the Postgres connection pool retry backoff in the billing service."},
    ]
    Path(path).write_text("\n".join(json.dumps(line) for line in lines) + "\n")


def main() -> None:
    cmd, *args = sys.argv[1:]
    if cmd == "hook-command":
        print(hook_command(*args))
    elif cmd == "rewritten":
        print(json.load(sys.stdin)["hookSpecificOutput"]["updatedInput"]["command"])
    elif cmd == "show":
        show(*args)
    elif cmd == "transcript":
        transcript(*args)
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()

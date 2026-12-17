"""Firewall gate for Claude Code's PreToolUse hook.

Checks what a tool call will connect to or touch against the firewall rules
(``guardians_of_the_token/firewall.py``):
  deny rule      -> permissionDecision "deny" naming the rule (works in bypass mode)
  allow rule     -> fall through to the other guards
  no rule, passthrough -> no decision: the coding app's own permissions decide; logged
  no rule, ask   -> the Guardians app prompts; without the app, Claude Code's
                    own prompt (or a deny when permissions are bypassed)
  no rule, block -> deny
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional

from guardians_of_the_token import firewall
from guardians_of_the_token.events import log_event
from guardians_of_the_token.firewall import Request, Rule
from guardians_of_the_token.firewall_targets import tool_requests

NO_PROMPT_MODES = {"bypassPermissions"}
SKIP_MARKERS = ("guardians_of_the_token.claude.cap_output", "cap_output.py")
DEFAULT_TIMEOUT_S = 30
# Commands that would change the firewall from inside the agent. The user runs
# these in their own terminal or uses the app.
SELF_CHANGE_RE = re.compile(
    r"(?:guardians\s+firewall|guardians_of_the_token\.firewall_cli)\s+"
    r"(?:allow|deny|rm|enable|disable|sync|decide|web|files|on|off|mode\s+(?:passthrough|pass|learn|ask|block))\b"
)


def settings(config: dict) -> dict:
    raw = config.get("firewall")
    return raw if isinstance(raw, dict) else {}


def project_root(cwd: str, config: dict) -> str:
    if config.get("project_root"):
        return str(Path(config["project_root"]).resolve())
    try:
        start = Path(cwd).resolve()
    except OSError:
        return cwd
    for directory in (start, *start.parents):
        if (directory / ".git").exists():
            return str(directory)
    return str(start)


def describe(req: Request) -> str:
    if req.kind == "net":
        return f"connect to {req.target}"
    verb = "write" if req.access == "write" else "read"
    return f"{verb} {req.target}"


def rule_label(rule: Rule) -> str:
    access = "" if rule.kind == "net" or rule.access == "any" else f" {rule.access}"
    return f"{rule.target} ({rule.action}{access})"


def emit(decision: str, reason: str, context: str = "") -> None:
    output: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }
    if context:
        output["additionalContext"] = context
    sys.stdout.write(json.dumps({"hookSpecificOutput": output}))
    sys.exit(0)


def record(reqs: list[Request], action: str, tool: str, cwd: str, config: dict, rule: Optional[Rule] = None) -> None:
    for req in reqs:
        entry = {
            "agent": req.agent,
            "tool": tool,
            "kind": req.kind,
            "target": req.target,
            "access": req.access,
            "project": req.project,
            "action": action,
            "rule": rule.id if rule else None,
        }
        firewall.log_activity(entry)
        log_event({"client": "claude", "kind": "firewall", **{k: entry[k] for k in ("tool", "target", "access", "action")}},
                  config=config, base_dir=cwd)


def save_answer(reqs: list[Request], action: str, duration: str) -> None:
    """Turn an app answer into rules: per project or for every project."""
    if duration == "once":
        return
    for req in reqs:
        target = req.target
        access = "connect" if req.kind == "net" else req.access
        scope = req.project if duration == "project" else "global"
        firewall.add_rule(Rule(req.kind, target, action, access, scope=scope, agent="any", source="prompt"))
    from guardians_of_the_token.firewall_sync import maybe_sync

    maybe_sync()


def excerpt(tool_name: str, tool_input: dict) -> str:
    if tool_name == "Bash":
        text = str(tool_input.get("command") or "")
    else:
        text = str(tool_input.get("url") or tool_input.get("file_path") or tool_input.get("path") or "")
    return text if len(text) <= 400 else text[:400] + "…"


def check(payload: dict, config: dict) -> None:
    """Exit with a decision when the firewall acts; return to let other guards run."""
    fw = settings(config)
    if not fw.get("enabled", True):
        return
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "") if tool_name == "Bash" else ""
    if command and SELF_CHANGE_RE.search(command):
        firewall.log_activity({"tool": tool_name, "kind": "self", "target": command[:200], "action": "denied"})
        emit(
            "deny",
            "Blocked by the Guardians firewall: agents can't change the firewall's rules. "
            "Ask the user to run the command in their own terminal or use the Guardians app.",
        )
    if command and any(m in command for m in SKIP_MARKERS):
        return
    if tool_name == "WebSearch":
        if "net" in set(fw.get("kinds") or firewall.KINDS) and firewall.switch_until("web") is not None:
            firewall.log_activity({"tool": tool_name, "kind": "net", "target": "web search", "action": "denied"})
            emit("deny", f"Internet access is blocked in the Guardians firewall ({firewall.switch_label('web')}). "
                         "Ask the user to allow it again in the Guardians app.")
        return
    kinds = set(fw.get("kinds") or firewall.KINDS)
    cwd = str(payload.get("cwd") or os.getcwd())
    project = project_root(cwd, config)
    reqs = [r for r in tool_requests(tool_name, tool_input, cwd, project) if r.kind in kinds]
    if not reqs:
        return

    switched = [r for r in reqs if firewall.switch_blocks(r)]
    if switched:
        record(switched, "denied", tool_name, cwd, config)
        parts = []
        if any(r.kind == "net" for r in switched):
            parts.append(f"internet access is blocked ({firewall.switch_label('web')})")
        if any(r.kind == "file" for r in switched):
            parts.append(f"files outside the project are blocked ({firewall.switch_label('files')})")
        what = ", ".join(describe(r) for r in switched)
        emit("deny", f"Blocked by the Guardians firewall: {' and '.join(parts)}: {what}. "
                     "Ask the user to switch it back in the Guardians app.")

    rules = firewall.load_rules()
    denied: list[tuple[Request, Rule]] = []
    unknown: list[Request] = []
    for req in reqs:
        decision = firewall.decide(req, rules)
        if decision.rule is not None and decision.rule.source != "seed":
            firewall.record_hit(decision.rule)
        if decision.action == "deny":
            denied.append((req, decision.rule))
        elif decision.action == "unknown":
            unknown.append(req)

    if denied:
        for req, rule in denied:
            record([req], "denied", tool_name, cwd, config, rule)
        lines = "; ".join(f"{describe(req)} — rule {rule_label(rule)}" for req, rule in denied)
        emit(
            "deny",
            f"Blocked by the Guardians firewall: {lines}. "
            "The user can change this in the Guardians app or with `guardians firewall`.",
        )

    if not unknown:
        return

    mode = firewall.get_mode()
    if mode == "passthrough":
        record(unknown, "passed", tool_name, cwd, config)
        return
    what = ", ".join(describe(r) for r in unknown)
    if mode == "block":
        record(unknown, "denied", tool_name, cwd, config)
        emit(
            "deny",
            f"Blocked by the Guardians firewall (block mode, no rule): {what}. "
            "Ask the user to allow it with `guardians firewall allow <target>` or in the Guardians app.",
        )

    # ask mode
    if firewall.app_running():
        prompt_id = firewall.write_pending(
            {
                "agent": "Claude Code",
                "tool": tool_name,
                "project": project,
                "command": excerpt(tool_name, tool_input),
                "session": payload.get("session_id"),
                "targets": [{"kind": r.kind, "target": r.target, "access": r.access} for r in unknown],
            }
        )
        timeout = float(fw.get("prompt_timeout_s") or DEFAULT_TIMEOUT_S)
        answer = firewall.wait_for_decision(prompt_id, timeout)
        if answer:
            action = answer.get("action")
            duration = str(answer.get("duration") or "once")
            if action in ("allow", "deny"):
                save_answer(unknown, action, duration)
                record(unknown, "allowed" if action == "allow" else "denied", tool_name, cwd, config)
                if action == "allow":
                    return
                emit("deny", f"The user blocked this in the Guardians firewall: {what}.")

    record(unknown, "prompted", tool_name, cwd, config)
    reason = f"Guardians firewall: no rule for {what}. Allow this call?"
    if str(payload.get("permission_mode") or "") in NO_PROMPT_MODES:
        emit(
            "deny",
            f"Blocked by the Guardians firewall: no rule for {what}, and permissions are bypassed so "
            "nobody can be asked. Ask the user to allow it in the Guardians app or with "
            "`guardians firewall allow <target>`.",
        )
    emit(
        "ask",
        reason,
        "Tip: `guardians firewall allow <target>` or the Guardians app saves the answer as a rule.",
    )

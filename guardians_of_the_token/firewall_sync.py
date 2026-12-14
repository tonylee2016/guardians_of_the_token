"""Mirror firewall rules into Claude Code's sandbox settings.

The hook gate only sees commands it can parse. Claude Code's sandbox (Seatbelt
on macOS) enforces network and file limits on every process a Bash call starts,
so syncing the rules there covers scripts the hook can't read.

Global rules go to ~/.claude/settings.json; project rules to
<project>/.claude/settings.local.json. GOT remembers which entries it added
(firewall/sync.json) and only ever removes those, so the user's own entries
are left alone. It never turns the sandbox on: that stays the user's choice.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from guardians_of_the_token import firewall
from guardians_of_the_token.firewall import PROJECT, Rule

KEYS = (
    ("network", "allowedDomains"),
    ("network", "deniedDomains"),
    ("filesystem", "denyRead"),
    ("filesystem", "allowWrite"),
)
# Seatbelt can't carve out ~/.ssh/*.pub, and denying ~/.ssh in the sandbox
# breaks git over SSH. The hook gate still guards it.
SANDBOX_SKIP = {"~/.ssh/**"}


def state_path() -> Path:
    return firewall.home() / "sync.json"


def user_settings_path() -> Path:
    return Path.home() / ".claude" / "settings.json"


def settings_path_for(scope: str) -> Path:
    if scope in ("", "global"):
        return user_settings_path()
    return Path(scope) / ".claude" / "settings.local.json"


def _sandbox_host(target: str) -> Optional[str]:
    body = target[2:] if target.startswith("*.") else target
    if not body or ":" in body or any(ch in body for ch in "*?[]"):
        return None
    return target.lower()


def _sandbox_path(target: str) -> Optional[str]:
    if target.startswith(PROJECT) or target in SANDBOX_SKIP:
        return None
    path = target[:-3] if target.endswith("/**") else target
    if not path or any(ch in path for ch in "*?[]"):
        return None
    return path


def entry_for(rule: Rule) -> Optional[tuple[str, str, str]]:
    """(section, key, value) for one rule, or None when the sandbox can't express it."""
    if not rule.enabled or rule.agent not in ("any", "claude"):
        return None
    if rule.kind == "net":
        host = _sandbox_host(rule.target)
        if host is None:
            return None
        return ("network", "allowedDomains" if rule.action == "allow" else "deniedDomains", host)
    path = _sandbox_path(rule.target)
    if path is None:
        return None
    if rule.action == "deny" and rule.access in ("any", "read"):
        return ("filesystem", "denyRead", path)
    if rule.action == "allow" and rule.access in ("any", "write") and rule.source != "seed":
        return ("filesystem", "allowWrite", path)
    return None


def desired(rules: list[Rule]) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    """Entries per settings file, plus the rules that stay hook-only."""
    by_file: dict[str, dict[str, list[str]]] = {}
    hook_only: list[str] = []
    for rule in rules:
        entry = entry_for(rule)
        if entry is None:
            if rule.enabled:
                hook_only.append(rule.id)
            continue
        section, key, value = entry
        bucket = by_file.setdefault(str(settings_path_for(rule.scope)), {})
        values = bucket.setdefault(f"{section}.{key}", [])
        if value not in values:
            values.append(value)
    return by_file, hook_only


def _load(path: Path) -> Optional[dict[str, Any]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None  # never overwrite a file we can't parse
    return data if isinstance(data, dict) else None


def _apply(settings: dict[str, Any], owned: dict[str, list[str]], want: dict[str, list[str]]) -> dict[str, list[str]]:
    """Swap GOT's old entries for the wanted ones. Returns the entries GOT now owns."""
    sandbox = settings.setdefault("sandbox", {})
    new_owned: dict[str, list[str]] = {}
    for section, key in KEYS:
        name = f"{section}.{key}"
        block = sandbox.setdefault(section, {})
        current = [v for v in block.get(key, []) if v not in owned.get(name, [])]
        added = [v for v in want.get(name, []) if v not in current]
        current += added
        if current:
            block[key] = current
        else:
            block.pop(key, None)
        if not block:
            sandbox.pop(section, None)
        if added:
            new_owned[name] = added
    if not sandbox:
        settings.pop("sandbox", None)
    return new_owned


def sync(enabled: bool = True) -> dict[str, Any]:
    """Write the rules into the sandbox settings, or (enabled=False) take GOT's entries back out."""
    state_file = state_path()
    try:
        state = json.loads(state_file.read_text()) if state_file.exists() else {}
    except (OSError, json.JSONDecodeError):
        state = {}
    want, hook_only = desired(firewall.load_rules()) if enabled else ({}, [])
    report: dict[str, Any] = {"files": {}, "hook_only": hook_only, "errors": []}
    new_state: dict[str, Any] = {}
    for path_str in sorted(set(state) | set(want)):
        path = Path(path_str)
        settings = _load(path)
        if settings is None:
            report["errors"].append(f"{path}: not valid JSON, left unchanged")
            if path_str in state:
                new_state[path_str] = state[path_str]
            continue
        before = json.dumps(settings, sort_keys=True)
        owned = _apply(settings, state.get(path_str, {}), want.get(path_str, {}))
        if json.dumps(settings, sort_keys=True) != before:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".got-tmp")
            tmp.write_text(json.dumps(settings, indent=2) + "\n")
            os.replace(tmp, path)
        if owned:
            new_state[path_str] = owned
        report["files"][path_str] = {k: len(v) for k, v in want.get(path_str, {}).items()}
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(new_state, indent=2) + "\n")
    return report


def enabled_in(config: dict[str, Any]) -> bool:
    fw = config.get("firewall")
    return bool(isinstance(fw, dict) and fw.get("sync_sandbox"))


def maybe_sync(config: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """Sync after a rule change, when the user turned sandbox sync on."""
    if config is None:
        from guardians_of_the_token.config import load_config

        config = load_config(Path.home())
    if not enabled_in(config):
        return None
    try:
        return sync(True)
    except OSError:
        return None

"""`guardians firewall`: list and edit the agent firewall's rules.

The macOS app calls this too (python -m guardians_of_the_token.firewall_cli),
so every command that the app reads has a --json form.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

from guardians_of_the_token import firewall, firewall_sync
from guardians_of_the_token.firewall import Rule

USER_CONFIG = Path("~/.guardians.json")


def guess_kind(target: str) -> str:
    return "file" if target.startswith(("/", "~", ".", firewall.PROJECT)) else "net"


def _project(value: Optional[str]) -> str:
    if value is None:
        return "global"
    return str(Path(value or os.getcwd()).expanduser().resolve())


def _config() -> dict[str, Any]:
    from guardians_of_the_token.config import load_config

    return load_config(Path.home())


def set_user_setting(key: str, value: Any) -> None:
    """Write one firewall setting to ~/.guardians.json."""
    path = USER_CONFIG.expanduser()
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        raise SystemExit(f"{path} is not valid JSON; fix it first.")
    fw = data.get("firewall") if isinstance(data.get("firewall"), dict) else {}
    fw[key] = value
    data["firewall"] = fw
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def set_sync_enabled(enabled: bool) -> None:
    path = USER_CONFIG.expanduser()
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, json.JSONDecodeError):
        raise SystemExit(f"{path} is not valid JSON; fix it first.")
    fw = data.get("firewall") if isinstance(data.get("firewall"), dict) else {}
    fw["sync_sandbox"] = enabled
    data["firewall"] = fw
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def status_data() -> dict[str, Any]:
    rules = firewall.load_rules()
    config = _config()
    fw = config.get("firewall") or {}
    return {
        "enabled": bool(fw.get("enabled", True)),
        "mode": firewall.get_mode(),
        "sync_sandbox": firewall_sync.enabled_in(config),
        "app_running": firewall.app_running(),
        "rules": len(rules),
        "allow": sum(1 for r in rules if r.action == "allow"),
        "deny": sum(1 for r in rules if r.action == "deny"),
        "pending": len(firewall.list_pending()),
        "web_off": firewall.switch_label("web"),
        "files_locked": firewall.switch_label("files"),
        "recent": firewall.read_activity(50),
    }


def _print_rules(rules: list[Rule]) -> None:
    if not rules:
        print("No rules.")
        return
    for r in sorted(rules, key=lambda r: (r.kind, r.action, r.target)):
        scope = "" if r.scope == "global" else f"  [{r.scope}]"
        flag = "" if r.enabled else "  (off)"
        access = "" if r.kind == "net" else f" {r.access}"
        print(f"{r.id}  {r.kind:4} {r.action:5}{access:7} {r.target}{scope}{flag}  hits={r.hits}")


def _after_change() -> None:
    report = firewall_sync.maybe_sync(_config())
    if report and report["errors"]:
        for error in report["errors"]:
            print(f"sandbox sync: {error}", file=sys.stderr)


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="guardians firewall",
        description="Control what coding agents may connect to and which files they may touch.",
    )
    sub = parser.add_subparsers(dest="action")
    p = sub.add_parser("status", help="Mode, rule counts, and recent activity.")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("list", help="List rules.")
    p.add_argument("--json", action="store_true")
    for name in ("allow", "deny"):
        p = sub.add_parser(name, help=f"{name.title()} a host (net) or a path glob (file).")
        p.add_argument("target", help="Host like api.example.com or *.example.com, or a path like ~/secrets/**")
        p.add_argument("--kind", choices=firewall.KINDS, default=None)
        p.add_argument("--access", choices=("read", "write", "any"), default="any", help="File rules only.")
        p.add_argument("--project", nargs="?", const="", default=None,
                       help="Only for this project (default: the current folder).")
        p.add_argument("--json", action="store_true")
    p = sub.add_parser("rm", help="Remove a rule by id.")
    p.add_argument("id")
    for name in ("enable", "disable"):
        p = sub.add_parser(name, help=f"{name.title()} a rule by id.")
        p.add_argument("id")
    p = sub.add_parser("mode", help="Show or set what happens with no rule: passthrough, ask, or block.")
    p.add_argument("mode", nargs="?", choices=firewall.MODES + tuple(firewall.MODE_ALIASES))
    p = sub.add_parser("sync", help="Mirror the rules into Claude Code's sandbox settings.")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--on", action="store_true", help="Keep syncing after every rule change.")
    group.add_argument("--off", action="store_true", help="Stop syncing and remove GOT's entries.")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("activity", help="Recent firewall decisions.")
    p.add_argument("-n", type=int, default=30)
    p.add_argument("--json", action="store_true")
    sub.add_parser("on", help="Turn the firewall on.")
    sub.add_parser("off", help="Turn the firewall off (no rules, switches or prompts).")
    p = sub.add_parser("web", help="Turn the agent's web access off (optionally for a while) or back on.")
    p.add_argument("state", choices=("off", "on"))
    p.add_argument("duration", nargs="?", help="e.g. 15m, 1h (default: until turned back on)")
    p = sub.add_parser("files", help="Lock the agent to the project's files (optionally for a while), or unlock.")
    p.add_argument("state", choices=("lock", "unlock"))
    p.add_argument("duration", nargs="?", help="e.g. 15m, 1h (default: until unlocked)")
    sub.add_parser("pending", help="Prompts waiting for an answer (JSON).")
    p = sub.add_parser("decide", help="Answer a pending prompt.")
    p.add_argument("id")
    p.add_argument("decision", choices=("allow", "deny"))
    p.add_argument("duration", choices=("once", "project", "always"), nargs="?", default="once")
    args = parser.parse_args(argv)

    if args.action == "status":
        data = status_data()
        if args.json:
            print(json.dumps(data))
        else:
            print(f"Firewall: {'on' if data['enabled'] else 'off'} · mode {data['mode']} · "
                  f"{data['allow']} allow / {data['deny']} deny rules · "
                  f"sandbox sync {'on' if data['sync_sandbox'] else 'off'} · "
                  f"app {'running' if data['app_running'] else 'not running'}")
    elif args.action == "list":
        rules = firewall.load_rules()
        if args.json:
            print(json.dumps([r.to_dict() for r in rules]))
        else:
            _print_rules(rules)
    elif args.action in ("allow", "deny"):
        kind = args.kind or guess_kind(args.target)
        access = "connect" if kind == "net" else args.access
        try:
            rule = firewall.add_rule(Rule(kind, args.target, args.action, access, scope=_project(args.project)))
        except ValueError as exc:
            raise SystemExit(str(exc))
        _after_change()
        print(json.dumps(rule.to_dict()) if args.json else f"Added {rule.id}: {kind} {args.action} {args.target}")
    elif args.action == "rm":
        if not firewall.remove_rule(args.id):
            raise SystemExit(f"No rule {args.id}")
        _after_change()
        print(f"Removed {args.id}")
    elif args.action in ("enable", "disable"):
        if firewall.update_rule(args.id, enabled=args.action == "enable") is None:
            raise SystemExit(f"No rule {args.id}")
        _after_change()
        print(f"{args.action.title()}d {args.id}")
    elif args.action == "mode":
        if args.mode:
            firewall.set_mode(args.mode)
        print(firewall.get_mode())
    elif args.action == "sync":
        if args.on:
            set_sync_enabled(True)
        if args.off:
            set_sync_enabled(False)
        report = firewall_sync.sync(enabled=not args.off)
        if args.json:
            print(json.dumps(report))
        else:
            for path, counts in report["files"].items():
                detail = ", ".join(f"{k} {v}" for k, v in counts.items()) or "GOT entries removed"
                print(f"{path}: {detail}")
            if report["hook_only"]:
                print(f"{len(report['hook_only'])} rule(s) can't be expressed in the sandbox; the hook still enforces them.")
            for error in report["errors"]:
                print(error, file=sys.stderr)
            if not args.off:
                print("Sandbox changes apply to new Claude Code sessions with the sandbox on (/sandbox).")
    elif args.action == "activity":
        rows = firewall.read_activity(args.n)
        if args.json:
            print(json.dumps(rows))
        else:
            for row in rows:
                print(f"{row.get('time', '')}  {row.get('action', ''):8} {row.get('tool', ''):6} "
                      f"{row.get('access', ''):7} {row.get('target', '')}")
    elif args.action in ("on", "off"):
        set_user_setting("enabled", args.action == "on")
        print(f"Firewall {args.action}.")
    elif args.action in ("web", "files"):
        name = args.action
        turn_on = args.state in ("off", "lock")  # "web off" turns the kill switch on
        if turn_on:
            seconds = None
            if args.duration:
                from guardians_of_the_token.pause import parse_duration

                try:
                    seconds = parse_duration(args.duration)
                except ValueError as exc:
                    raise SystemExit(str(exc))
            firewall.set_switch(name, seconds)
            label = firewall.switch_label(name)
            print(f"Internet blocked ({label})." if name == "web" else f"Files outside the project blocked ({label}).")
        else:
            firewall.clear_switch(name)
            print("Internet allowed." if name == "web" else "Files outside the project allowed.")
    elif args.action == "pending":
        print(json.dumps(firewall.list_pending()))
    elif args.action == "decide":
        firewall.write_decision(args.id, args.decision, args.duration)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

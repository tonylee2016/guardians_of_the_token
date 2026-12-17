"""Build and support the Guardians macOS menu-bar app.

The app is shipped as Swift source and compiled on the user's own Mac with
``swiftc``, then ad-hoc signed. An app built locally carries no quarantine flag,
so Gatekeeper opens it without a paid Developer ID.

The Swift side stays thin: it asks this module for a JSON status and calls the
existing pause/resume/dashboard commands, so no GOT logic lives in Swift.
"""

from __future__ import annotations

import argparse
import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any, Optional

APP_NAME = "Guardians"
BUNDLE_ID = "io.github.tonylee2016.guardians-menubar"
SWIFT_SOURCE = Path(__file__).parent / "macos" / "GuardiansMenuBar.swift"


def available() -> bool:
    """True on macOS with a Swift compiler on PATH."""
    return sys.platform == "darwin" and shutil.which("swiftc") is not None


def app_path() -> Path:
    return Path.home() / "Applications" / f"{APP_NAME}.app"


def launch_agent_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{BUNDLE_ID}.plist"


def package_version() -> str:
    try:
        from importlib.metadata import version

        return version("guardians-of-the-token")
    except Exception:
        return "unknown"


def privacy_summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """What the privacy guard did, from the event log. Counts kinds only, never values.

    Blocked and redacted values never reached the model, so they count as kept private.
    Asked reads are flagged: the log does not record whether the user said Yes.
    """
    kept: Counter = Counter()
    flagged: Counter = Counter()
    for event in events:
        if event.get("kind") != "privacy" or not isinstance(event.get("findings"), dict):
            continue
        bucket = {"blocked": kept, "redacted": kept, "asked": flagged}.get(event.get("action"))
        if bucket is None:
            continue
        for kind, count in event["findings"].items():
            bucket[str(kind)] += int(count or 0)
    return {
        "kept_private": sum(kept.values()),
        "flagged": sum(flagged.values()),
        "top_kinds": [{"kind": k, "count": n} for k, n in (kept + flagged).most_common(3)],
    }


def app_status(project: Optional[str | Path] = None) -> dict[str, Any]:
    """Everything the menu shows, in one call."""
    from guardians_of_the_token.events import read_events
    from guardians_of_the_token.pause import format_duration, pause_remaining
    from guardians_of_the_token.report import project_logs, summarize

    project_dir = Path(project).expanduser().resolve() if project else None
    remaining = pause_remaining()
    logs = project_logs()
    if project_dir and project_dir not in logs:
        logs[project_dir] = read_events(project_dir)
    data = summarize([logs[project_dir]] if project_dir else list(logs.values()))
    return {
        "version": package_version(),
        "paused": remaining is not None,
        "pause_remaining": format_duration(remaining) if remaining is not None else None,
        "project": str(project_dir) if project_dir else None,
        "projects": [
            {"path": str(path), "tokens_saved": summarize([events])["tokens_saved"]}
            for path, events in logs.items()
        ],
        "tokens_saved": data["tokens_saved"],
        "cost_saved": data["cost_saved"],
        "saved_operations": data["blocked_operations"],
        "privacy": privacy_summary(data["events"]),
    }


def info_plist(python: str) -> dict[str, Any]:
    return {
        "CFBundleName": APP_NAME,
        "CFBundleDisplayName": "Guardians of the Token",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleExecutable": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": package_version(),
        "CFBundleVersion": package_version(),
        "LSMinimumSystemVersion": "13.0",
        "LSUIElement": True,  # menu-bar only: no Dock icon
        # The exact Python GOT was installed into, so pipx/venv installs work.
        "GOTPython": python,
        # Where this package was imported from, so the app runs the same copy.
        "GOTPythonPath": str(Path(__file__).resolve().parent.parent),
    }


def build_app(dest: Optional[Path] = None, python: Optional[str] = None) -> Path:
    """Compile the Swift source into an ad-hoc signed .app bundle at ``dest``."""
    dest = dest or app_path()
    python = python or sys.executable
    swiftc = shutil.which("swiftc")
    if sys.platform != "darwin" or swiftc is None:
        raise RuntimeError(
            "Building the menu-bar app needs macOS and the Xcode Command Line Tools "
            "(run: xcode-select --install)."
        )

    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / f"{APP_NAME}.app"
        macos_dir = staged / "Contents" / "MacOS"
        macos_dir.mkdir(parents=True)
        subprocess.run(
            [swiftc, "-O", "-parse-as-library", "-o", str(macos_dir / APP_NAME), str(SWIFT_SOURCE)],
            check=True,
        )
        with (staged / "Contents" / "Info.plist").open("wb") as f:
            plistlib.dump(info_plist(python), f)
        # Ad-hoc signature: free, and required for arm64 executables to run.
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(staged)], check=True)

        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(staged, dest, symlinks=True)
    return dest


def launch_agent_plist(app: Path) -> dict[str, Any]:
    return {
        "Label": BUNDLE_ID,
        "ProgramArguments": [str(app / "Contents" / "MacOS" / APP_NAME)],
        "RunAtLoad": True,
        "KeepAlive": False,
        "ProcessType": "Interactive",
    }


def _launchctl(*args: str) -> None:
    subprocess.run(["launchctl", *args], check=False, capture_output=True)


def install(start_at_login: bool = True) -> Path:
    """Build the app, register it to start at login, and launch it now."""
    _launchctl("unload", str(launch_agent_path()))
    subprocess.run(["pkill", "-x", APP_NAME], check=False, capture_output=True)
    app = build_app()
    if start_at_login:
        agent = launch_agent_path()
        agent.parent.mkdir(parents=True, exist_ok=True)
        with agent.open("wb") as f:
            plistlib.dump(launch_agent_plist(app), f)
        _launchctl("load", str(agent))
    else:
        subprocess.run(["open", str(app)], check=False)
    return app


def uninstall() -> bool:
    """Stop the app and remove it and its login item. True if anything was removed."""
    removed = False
    agent = launch_agent_path()
    if agent.exists():
        _launchctl("unload", str(agent))
        agent.unlink()
        removed = True
    subprocess.run(["pkill", "-x", APP_NAME], check=False, capture_output=True)
    app = app_path()
    if app.exists():
        shutil.rmtree(app)
        removed = True
    return removed


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        prog="guardians menubar",
        description="Build, install, or query the Guardians macOS menu-bar app.",
    )
    sub = parser.add_subparsers(dest="action")
    status_p = sub.add_parser("status", help="Print the menu's status as JSON.")
    status_p.add_argument("--project", default=None, help="Project folder for savings (default: all projects).")
    install_p = sub.add_parser("install", help="Build the app into ~/Applications and start it.")
    install_p.add_argument("--no-login", action="store_true", help="Do not start it at login.")
    sub.add_parser("uninstall", help="Stop and remove the app.")
    args = parser.parse_args(argv)

    if args.action == "status":
        print(json.dumps(app_status(args.project)))
    elif args.action == "install":
        try:
            app = install(start_at_login=not args.no_login)
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            raise SystemExit(f"Could not build the menu-bar app: {exc}")
        print(f"Guardians menu-bar app installed at {app}")
    elif args.action == "uninstall":
        print("Guardians menu-bar app removed." if uninstall() else "Guardians menu-bar app was not installed.")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

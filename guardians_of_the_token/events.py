from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def got_dir(base_dir: Optional[str | Path] = None) -> Path:
    override = os.environ.get("GUARDIANS_INBOX")
    if override:
        return Path(override).expanduser().resolve()
    anchor = Path(base_dir).expanduser().resolve() if base_dir else Path.cwd().resolve()
    return anchor / ".got"


def events_path(base_dir: Optional[str | Path] = None) -> Path:
    return got_dir(base_dir) / "events.jsonl"


def event_base_dir(config: Optional[dict[str, Any]] = None, fallback: Optional[str | Path] = None) -> Path:
    if config and config.get("project_root"):
        return Path(str(config["project_root"]))
    if fallback:
        path = Path(fallback).expanduser().resolve()
        return path.parent if path.is_file() else path
    return Path.cwd().resolve()


def find_project_dir(start: str | Path) -> Optional[Path]:
    """Nearest folder at or above ``start`` that already has a .got/events.jsonl."""
    start = Path(start).expanduser().resolve()
    for directory in (start, *start.parents):
        if (directory / ".got" / "events.jsonl").exists():
            return directory
    return None


def log_event(event: dict[str, Any], *, config: Optional[dict[str, Any]] = None, base_dir: Optional[str | Path] = None) -> None:
    try:
        target_dir = event_base_dir(config, base_dir)
        path = events_path(target_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "time": datetime.now(timezone.utc).isoformat(),
            **event,
        }
        with path.open("a") as f:
            f.write(json.dumps(payload, sort_keys=True) + "\n")
        if not os.environ.get("GUARDIANS_INBOX"):
            remember_project(path.parent.parent)
    except Exception:
        return


def read_events(base_dir: Optional[str | Path] = None) -> list[dict[str, Any]]:
    path = events_path(base_dir)
    if not path.exists():
        return []
    events = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events


def remember_project(directory: Path) -> None:
    """Keep a local pointer per log, including projects outside the home directory."""
    import hashlib

    key = hashlib.sha256(os.fsencode(directory)).hexdigest()
    pointer = Path.home() / ".got" / "projects" / key
    if not pointer.exists():
        pointer.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pointer.write_text(str(directory))


def project_dirs() -> list[Path]:
    """Find active logs, including projects used before the index was introduced."""
    import re

    home = Path.home()
    if os.environ.get("GUARDIANS_INBOX"):
        return [home]  # All project paths point at the same inbox.
    candidates = {home}
    for pointer in (home / ".got" / "projects").glob("*"):
        try:
            candidates.add(Path(pointer.read_text()))
        except (OSError, UnicodeError):
            continue
    try:
        projects = json.loads((home / ".claude.json").read_text())["projects"]
        candidates.update(Path(p) for p in projects if isinstance(p, str))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    try:
        config = (Path(os.environ.get("CODEX_HOME") or home / ".codex") / "config.toml").read_text()
        candidates.update(Path(p) for p in re.findall(r"""(?m)^\s*\[projects\.["'](.+?)["']\]""", config))
    except (OSError, UnicodeError):
        pass
    found = set()
    for path in candidates:
        try:
            if path.is_absolute() and events_path(path).is_file():
                found.add(path.resolve())
        except (OSError, RuntimeError, ValueError):
            continue
    return sorted(found, key=lambda p: (p.name.casefold(), str(p)))

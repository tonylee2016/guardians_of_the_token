"""Agent firewall: rules for what a coding agent may connect to and touch.

LuLu-style allow/deny rules, applied at the agent layer. Each rule names a
network host or a file path and says allow or deny. The hook gate
(``claude/firewall_guard.py``) checks every tool call's targets here; the
macOS app and ``guardians firewall`` edit the rules.

State lives in ``~/.got/firewall/`` (``GUARDIANS_FIREWALL_HOME`` overrides):
  rules.json      {"mode": ..., "rules": [...]}
  activity.jsonl  recent decisions, newest last
  pending/        prompts waiting for the app
  decisions/      the app's answers
  app_alive       touched by the app while it runs

Modes:
  passthrough  no decision: the coding app's own permissions decide; GOT logs it
               (block rules and kill switches still apply)
  ask    unknown targets prompt (in the app, else Claude Code's own prompt)
  block  unknown targets are denied
"""

from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    import fcntl
except ImportError:  # Windows: no locking, last writer wins
    fcntl = None

MODES = ("passthrough", "ask", "block")
DEFAULT_MODE = "passthrough"
# Older names still accepted when reading or setting the mode.
MODE_ALIASES = {"learn": "passthrough", "pass": "passthrough", "pass-through": "passthrough"}
KINDS = ("net", "file")
ACCESS = ("connect", "read", "write", "any")
PROJECT = "{project}"
ACTIVITY_MAX_BYTES = 1_000_000
APP_ALIVE_SECONDS = 15


def home() -> Path:
    override = os.environ.get("GUARDIANS_FIREWALL_HOME")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".got" / "firewall"


def rules_path() -> Path:
    return home() / "rules.json"


def activity_path() -> Path:
    return home() / "activity.jsonl"


def pending_dir() -> Path:
    return home() / "pending"


def decisions_dir() -> Path:
    return home() / "decisions"


def alive_path() -> Path:
    return home() / "app_alive"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Rule:
    kind: str
    target: str
    action: str
    access: str = "any"
    scope: str = "global"
    agent: str = "any"
    enabled: bool = True
    source: str = "user"
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created: str = field(default_factory=now_iso)
    hits: int = 0
    last_hit: Optional[str] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Rule":
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        return cls(**known)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Request:
    kind: str           # net | file
    target: str         # host, or absolute path
    access: str         # connect | read | write
    project: str = ""   # project root (or cwd)
    agent: str = "claude"


@dataclass
class Decision:
    action: str                 # allow | deny | unknown
    rule: Optional[Rule] = None


# ── Seeds ────────────────────────────────────────────────────────────────────

SEED_ALLOW_HOSTS = [
    "github.com", "*.github.com", "*.githubusercontent.com",
    "gitlab.com", "bitbucket.org",
    "pypi.org", "files.pythonhosted.org",
    "registry.npmjs.org", "registry.yarnpkg.com",
    "crates.io", "*.crates.io", "proxy.golang.org", "sum.golang.org",
    "api.anthropic.com", "docs.anthropic.com", "docs.claude.com", "code.claude.com",
    "docs.python.org", "developer.mozilla.org", "stackoverflow.com",
    "localhost", "127.0.0.1", "::1",
]

SEED_ALLOW_PATHS = [
    (f"{PROJECT}/**", "any"),
    ("/tmp/**", "any"),
    ("/private/tmp/**", "any"),
    ("/private/var/folders/**", "any"),
    ("/var/folders/**", "any"),
    ("~/.claude/**", "any"),
    ("/usr/**", "read"),
    ("/opt/homebrew/**", "read"),
    ("/Library/Developer/**", "read"),
    ("/Applications/Xcode.app/**", "read"),
    ("~/.cache/**", "read"),
    ("~/Library/Caches/**", "read"),
    ("**/site-packages/**", "read"),
    ("**/node_modules/**", "read"),
    ("~/.ssh/*.pub", "read"),
]

SEED_DENY_PATHS = [
    # GOT's own controls: an agent must not rewrite its rules or config.
    "~/.got/firewall/**",
    "~/.guardians.json",
    "~/.ssh/**",
    "~/.aws/**",
    "~/.gnupg/**",
    "~/.config/gcloud/**",
    "~/.azure/**",
    "~/.kube/config",
    "~/.docker/config.json",
    "~/.netrc",
    "~/.pypirc",
    "~/.npmrc",
    "~/Library/Keychains/**",
    "~/Library/Cookies/**",
    "~/Library/Mail/**",
    "~/Library/Messages/**",
    "~/Library/Application Support/Google/Chrome/**",
    "~/Library/Application Support/Firefox/**",
    "~/Library/Application Support/BraveSoftware/**",
    "~/Library/Safari/**",
]


def seed_rules() -> list[Rule]:
    rules = [Rule("net", host, "allow", "connect", source="seed") for host in SEED_ALLOW_HOSTS]
    rules += [Rule("file", path, "allow", access, source="seed") for path, access in SEED_ALLOW_PATHS]
    rules += [Rule("file", path, "deny", "any", source="seed") for path in SEED_DENY_PATHS]
    return rules


# ── Store ────────────────────────────────────────────────────────────────────


@contextlib.contextmanager
def _locked() -> Iterator[None]:
    path = home() / ".lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _read_state() -> dict[str, Any]:
    path = rules_path()
    if not path.exists():
        return {"mode": DEFAULT_MODE, "rules": [r.to_dict() for r in seed_rules()]}
    try:
        data = json.loads(path.read_text())
    except Exception:
        # A corrupt file must not silently drop deny rules: fall back to seeds.
        return {"mode": DEFAULT_MODE, "rules": [r.to_dict() for r in seed_rules()]}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("mode", DEFAULT_MODE)
    data.setdefault("rules", [])
    return data


def _write_state(state: dict[str, Any]) -> None:
    path = rules_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n")
    os.replace(tmp, path)


def load_rules() -> list[Rule]:
    rules = []
    for item in _read_state().get("rules", []):
        try:
            rules.append(Rule.from_dict(item))
        except TypeError:
            continue
    return rules


def get_mode() -> str:
    mode = str(_read_state().get("mode") or DEFAULT_MODE)
    mode = MODE_ALIASES.get(mode, mode)
    return mode if mode in MODES else DEFAULT_MODE


def set_mode(mode: str) -> None:
    mode = MODE_ALIASES.get(mode, mode)
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    with _locked():
        state = _read_state()
        state["mode"] = mode
        _write_state(state)


# ── Kill switches ────────────────────────────────────────────────────────────
#
# "web": no network at all for the agent (WebFetch, WebSearch, curl, git push...),
#        except loopback so local dev servers keep working.
# "files": no files outside the project (temp folders and ~/.claude still work).
# Stored as {"web": <unix time or 0 for "until turned back on">}.

SWITCHES = ("web", "files")
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
LOCKED_FILE_ALLOW = ["/tmp/**", "/private/tmp/**", "/private/var/folders/**", "/var/folders/**", "~/.claude/**"]


def set_switch(name: str, seconds: Optional[int]) -> None:
    """Turn a kill switch on for ``seconds`` (None = until turned back off)."""
    if name not in SWITCHES:
        raise ValueError(f"switch must be one of {', '.join(SWITCHES)}")
    with _locked():
        state = _read_state()
        switches = state.setdefault("switches", {})
        switches[name] = 0 if seconds is None else time.time() + seconds
        _write_state(state)


def clear_switch(name: str) -> None:
    with _locked():
        state = _read_state()
        state.setdefault("switches", {}).pop(name, None)
        _write_state(state)


def switch_until(name: str) -> Optional[float]:
    """None when off; 0 when on until turned back off; else the unix time it ends."""
    value = (_read_state().get("switches") or {}).get(name)
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if value and value <= time.time():
        return None
    return value


def switch_label(name: str) -> Optional[str]:
    until = switch_until(name)
    if until is None:
        return None
    if until == 0:
        return "until you allow it"
    minutes = max(1, round((until - time.time()) / 60))
    return f"{minutes} min left" if minutes < 120 else f"{minutes // 60} h left"


def switch_blocks(request: Request) -> bool:
    """True when a kill switch denies this request."""
    if request.kind == "net":
        return switch_until("web") is not None and normalize_host(request.target) not in LOOPBACK
    if switch_until("files") is None:
        return False
    if request.project and (request.target == request.project or request.target.startswith(request.project.rstrip("/") + "/")):
        return False
    return not any(path_matches(p, request.target) for p in LOCKED_FILE_ALLOW)


def add_rule(rule: Rule) -> Rule:
    """Add a rule, replacing any rule with the same kind/target/access/scope/agent."""
    validate(rule)
    with _locked():
        state = _read_state()
        key = _rule_key(rule)
        kept = [r for r in state["rules"] if _rule_key(Rule.from_dict(r)) != key]
        kept.append(rule.to_dict())
        state["rules"] = kept
        _write_state(state)
    return rule


def update_rule(rule_id: str, **changes: Any) -> Optional[Rule]:
    with _locked():
        state = _read_state()
        for item in state["rules"]:
            if item.get("id") == rule_id:
                item.update(changes)
                validate(Rule.from_dict(item))
                _write_state(state)
                return Rule.from_dict(item)
    return None


def remove_rule(rule_id: str) -> bool:
    with _locked():
        state = _read_state()
        kept = [r for r in state["rules"] if r.get("id") != rule_id]
        if len(kept) == len(state["rules"]):
            return False
        state["rules"] = kept
        _write_state(state)
    return True


def record_hit(rule: Rule) -> None:
    try:
        with _locked():
            state = _read_state()
            for item in state["rules"]:
                if item.get("id") == rule.id:
                    item["hits"] = int(item.get("hits") or 0) + 1
                    item["last_hit"] = now_iso()
                    _write_state(state)
                    return
    except OSError:
        return


def validate(rule: Rule) -> None:
    if rule.kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if rule.action not in ("allow", "deny"):
        raise ValueError("action must be allow or deny")
    if rule.access not in ACCESS:
        raise ValueError(f"access must be one of {', '.join(ACCESS)}")
    if not rule.target.strip():
        raise ValueError("target is empty")


def _rule_key(rule: Rule) -> tuple:
    return (rule.kind, rule.target, rule.access, rule.scope, rule.agent)


# ── Matching ─────────────────────────────────────────────────────────────────


def normalize_host(host: str) -> str:
    host = host.strip().lower().rstrip(".")
    if host.startswith("[") and "]" in host:
        return host[1 : host.index("]")]
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return host


def host_matches(pattern: str, host: str) -> bool:
    pattern = normalize_host(pattern)
    host = normalize_host(host)
    if pattern == "*":
        return True
    if pattern.startswith("*."):
        return host.endswith(pattern[1:])
    return fnmatch.fnmatchcase(host, pattern)


def expand_pattern(pattern: str, project: str) -> str:
    if pattern.startswith(PROJECT):
        if not project:
            return ""
        pattern = project.rstrip("/") + pattern[len(PROJECT):]
    if pattern.startswith("~"):
        pattern = os.path.expanduser(pattern)
    return pattern


def path_matches(pattern: str, path: str, project: str = "") -> bool:
    pattern = expand_pattern(pattern, project)
    if not pattern:
        return False
    if pattern.endswith("/**"):
        base = pattern[:-3]
        if not any(ch in base for ch in "*?["):
            return path == base or path.startswith(base + "/")
    return fnmatch.fnmatchcase(path, pattern)


def specificity(rule: Rule, project: str = "") -> int:
    """More literal characters = more specific. Wildcards don't count.

    Paths are compared expanded, so a deny on ~/.ssh/** still beats a project
    rule when the project is the home folder itself.
    """
    target = rule.target if rule.kind == "net" else expand_pattern(rule.target, project)
    return sum(1 for ch in target if ch not in "*?[]")


def _in_scope(rule: Rule, project: str) -> bool:
    if rule.scope in ("", "global"):
        return True
    if not project:
        return False
    scope = rule.scope.rstrip("/")
    return project == scope or project.startswith(scope + "/")


def _access_matches(rule: Rule, access: str) -> bool:
    if rule.kind == "net":
        return True
    return rule.access in ("any", access)


def matches(rule: Rule, request: Request) -> bool:
    if not rule.enabled or rule.kind != request.kind:
        return False
    if rule.agent not in ("any", request.agent):
        return False
    if not _in_scope(rule, request.project) or not _access_matches(rule, request.access):
        return False
    if request.kind == "net":
        return host_matches(rule.target, request.target)
    return path_matches(rule.target, request.target, request.project)


def decide(request: Request, rules: Optional[list[Rule]] = None) -> Decision:
    """Most specific matching rule wins; project scope beats global; deny beats allow."""
    rules = load_rules() if rules is None else rules
    candidates = [r for r in rules if matches(r, request)]
    if not candidates:
        return Decision("unknown")
    best = max(
        candidates,
        key=lambda r: (specificity(r, request.project), r.scope not in ("", "global"), r.action == "deny"),
    )
    return Decision(best.action, best)


# ── Activity log ─────────────────────────────────────────────────────────────


def log_activity(entry: dict[str, Any]) -> None:
    try:
        path = activity_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > ACTIVITY_MAX_BYTES:
            lines = path.read_text(errors="ignore").splitlines()
            path.write_text("\n".join(lines[len(lines) // 2 :]) + "\n")
        with path.open("a") as f:
            f.write(json.dumps({"time": now_iso(), **entry}, sort_keys=True) + "\n")
    except OSError:
        return


def read_activity(limit: int = 50) -> list[dict[str, Any]]:
    path = activity_path()
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(errors="ignore").splitlines()[-limit:]:
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


# ── App prompts ──────────────────────────────────────────────────────────────


def app_running(max_age: float = APP_ALIVE_SECONDS) -> bool:
    try:
        return time.time() - alive_path().stat().st_mtime < max_age
    except OSError:
        return False


def write_pending(request: dict[str, Any]) -> str:
    prompt_id = uuid.uuid4().hex[:12]
    pending_dir().mkdir(parents=True, exist_ok=True)
    path = pending_dir() / f"{prompt_id}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"id": prompt_id, "time": now_iso(), **request}))
    os.replace(tmp, path)
    return prompt_id


def list_pending() -> list[dict[str, Any]]:
    folder = pending_dir()
    if not folder.exists():
        return []
    items = []
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            items.append(json.loads(path.read_text()))
        except (OSError, json.JSONDecodeError):
            continue
    return items


def write_decision(prompt_id: str, action: str, duration: str) -> None:
    if action not in ("allow", "deny"):
        raise ValueError("action must be allow or deny")
    if duration not in ("once", "project", "always"):
        raise ValueError("duration must be once, project, or always")
    decisions_dir().mkdir(parents=True, exist_ok=True)
    path = decisions_dir() / f"{prompt_id}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"action": action, "duration": duration}))
    os.replace(tmp, path)


def wait_for_decision(prompt_id: str, timeout: float, poll: float = 0.1) -> Optional[dict[str, Any]]:
    """The app's answer, or None after ``timeout``. Cleans up both files."""
    decision_file = decisions_dir() / f"{prompt_id}.json"
    deadline = time.monotonic() + max(0.0, timeout)
    try:
        while True:
            if decision_file.exists():
                try:
                    return json.loads(decision_file.read_text())
                except (OSError, json.JSONDecodeError):
                    pass
            if time.monotonic() >= deadline:
                return None
            time.sleep(poll)
    finally:
        for path in (decision_file, pending_dir() / f"{prompt_id}.json"):
            with contextlib.suppress(OSError):
                path.unlink()

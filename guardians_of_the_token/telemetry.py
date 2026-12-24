from __future__ import annotations

import json
import os
import platform
import time
import urllib  # noqa: F401 -- urllib.request imported lazily in _capture (hooks import this module)
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from guardians_of_the_token import __version__

TELEMETRY_ID = Path("~/.guardians/telemetry_id").expanduser()
TELEMETRY_STATE = Path("~/.guardians/telemetry_state.json").expanduser()
# The GOT version last installed on this machine. Written on every
# guardians-install run and after `guardians update`, whether or not
# telemetry is on, so a later install can tell new, upgrade and reinstall apart.
INSTALL_STATE = Path("~/.guardians/install_state.json").expanduser()
DEFAULT_TIMEOUT = 1.0
# Hooks run on every tool call, so a failed daily event waits this long before
# the next try instead of costing each call a timeout.
RETRY_AFTER = timedelta(hours=1)
LOCK_WAIT_SECONDS = 0.2
LOCK_STALE_SECONDS = 10

def telemetry_enabled(config: Optional[dict[str, Any]] = None) -> bool:
    env = os.environ.get("GUARDIANS_TELEMETRY")
    if env is not None:
        return env.strip().lower() in {"1", "true", "yes", "on"}
    return bool(config and config.get("telemetry_enabled"))


def telemetry_host(config: Optional[dict[str, Any]] = None) -> str:
    return str(
        os.environ.get("GUARDIANS_TELEMETRY_HOST")
        or (config or {}).get("telemetry_host")
        or "https://us.i.posthog.com"
    ).rstrip("/")


def telemetry_api_key(config: Optional[dict[str, Any]] = None) -> str:
    return str(
        os.environ.get("GUARDIANS_TELEMETRY_API_KEY")
        or (config or {}).get("telemetry_api_key")
        or ""
    )


def anonymous_id() -> str:
    override = os.environ.get("GUARDIANS_TELEMETRY_ID")
    if override:
        return override
    try:
        if TELEMETRY_ID.exists():
            return TELEMETRY_ID.read_text().strip()
        TELEMETRY_ID.parent.mkdir(parents=True, exist_ok=True)
        value = str(uuid.uuid4())
        TELEMETRY_ID.write_text(value + "\n")
        return value
    except Exception:
        return str(uuid.uuid4())


CI_ENV_VARS = (
    "CI",
    "CONTINUOUS_INTEGRATION",
    "GITHUB_ACTIONS",
    "GITLAB_CI",
    "CIRCLECI",
    "TRAVIS",
    "BUILDKITE",
    "JENKINS_URL",
    "TEAMCITY_VERSION",
    "TF_BUILD",
    "BITBUCKET_BUILD_NUMBER",
    "CODEBUILD_BUILD_ID",
    "DRONE",
    "SEMAPHORE",
    "APPVEYOR",
)


def is_ci() -> bool:
    for name in CI_ENV_VARS:
        value = os.environ.get(name)
        if value and value.strip().lower() not in {"0", "false", "no", "off"}:
            return True
    return False


def install_properties() -> dict[str, Any]:
    return {
        "$geoip_disable": True,
        "$ip": None,
        "got_version": __version__,
        "python_version": platform.python_version(),
        "platform": platform.system().lower(),
        "is_ci": is_ci(),
    }


def note_install(*, installed_before: bool = False) -> tuple[str, Optional[str]]:
    """Record this version as installed and say what kind of install it is.

    Returns ``(kind, from_version)``. ``kind`` is ``"new"`` for a machine with
    no earlier GOT install, ``"upgrade"`` when the recorded version differs, and
    ``"reinstall"`` otherwise. ``installed_before`` marks installs that predate
    the record (an existing user config); their earlier version is unknown.
    """
    previous = _installed_version()
    if previous is None:
        known = installed_before or TELEMETRY_ID.exists()
        kind, from_version = ("reinstall" if known else "new"), None
    elif previous != __version__:
        kind, from_version = "upgrade", previous
    else:
        kind, from_version = "reinstall", None
    record_installed_version(__version__)
    return kind, from_version


def record_installed_version(version: str) -> None:
    try:
        INSTALL_STATE.parent.mkdir(parents=True, exist_ok=True)
        INSTALL_STATE.write_text(json.dumps({"version": version}) + "\n")
    except Exception:
        return


def _installed_version() -> Optional[str]:
    try:
        return str(json.loads(INSTALL_STATE.read_text())["version"])
    except Exception:
        return None


def capture_install(
    *, kind: str = "new", from_version: Optional[str] = None, config: Optional[dict[str, Any]] = None
) -> None:
    """Send ``got_install`` (opt-in only). ``kind`` is new, upgrade or reinstall;
    count distinct installs with ``install_kind = new``."""
    properties = {**install_properties(), "install_kind": kind}
    if from_version:
        properties["from_version"] = from_version
    _capture("got_install", properties, config=config)


def capture_upgrade(from_version: str, to_version: str, *, trigger: str, config: Optional[dict[str, Any]] = None) -> None:
    """Send one ``got_upgrade`` event after a successful upgrade (opt-in only)."""
    properties = {
        **install_properties(),
        "got_version": to_version,
        "from_version": from_version,
        "trigger": trigger,
    }
    _capture("got_upgrade", properties, config=config)


def capture_active(client: str, *, config: Optional[dict[str, Any]] = None) -> None:
    """Send ``got_active`` at most once per UTC day per client (opt-in only)."""
    config = _resolve_config(config)
    key = f"active:{client}"
    if not _ready(config) or not _claim_today(key):
        return
    guard = lambda name: bool((config.get(name) or {}).get("enabled", True))  # noqa: E731
    properties = {
        **install_properties(),
        "client": client,
        "auto_update_enabled": bool(config.get("auto_update_enabled")),
        "prompt_guard_enabled": guard("prompt_guard"),
        "privacy_guard_enabled": guard("privacy_guard"),
        "project_state_enabled": guard("project_state"),
        "confirm_with_prompt": bool(config.get("confirm_with_prompt", True)),
    }
    if _capture("got_active", properties, config=config):
        _mark_sent_today(key)


def capture_hook_error(hook: str, error: BaseException, *, config: Optional[dict[str, Any]] = None) -> None:
    """Send ``got_hook_error`` with the hook name and exception type only, never
    the message. At most once per UTC day per hook and error type."""
    try:
        config = _resolve_config(config)
        error_type = type(error).__name__
        key = f"error:{hook}:{error_type}"
        if not _ready(config) or not _claim_today(key):
            return
        if _capture("got_hook_error", {**install_properties(), "hook": hook, "error_type": error_type}, config=config):
            _mark_sent_today(key)
    except Exception:
        return


def run_hook(hook: str, main: Callable[[], Any]) -> Any:
    """Run a hook entry point and report an unhandled crash before re-raising it."""
    try:
        return main()
    except Exception as exc:
        capture_hook_error(hook, exc)
        raise


def _resolve_config(config: Optional[dict[str, Any]]) -> dict[str, Any]:
    if config is not None:
        return config
    try:
        from guardians_of_the_token.config import load_config

        return load_config()
    except Exception:
        return {}


def _ready(config: Optional[dict[str, Any]]) -> bool:
    return telemetry_enabled(config) and bool(telemetry_api_key(config))


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _read_state() -> dict[str, Any]:
    """Per event key: the UTC date it was sent, or the time of the last attempt."""
    try:
        state = json.loads(TELEMETRY_STATE.read_text())
    except Exception:
        return {}
    return state if isinstance(state, dict) else {}


def _holds(value: Any, now: datetime) -> bool:
    """True while a state entry still blocks a send: sent today, or tried recently."""
    if value == now.date().isoformat():
        return True
    try:
        return timedelta(0) <= now - datetime.fromisoformat(value) < RETRY_AFTER
    except (TypeError, ValueError):  # not a time, or an earlier day's date
        return False


def _claim_today(key: str) -> bool:
    """Claim the right to send ``key`` now. True for one process at a time.

    The attempt is recorded before the send, so parallel hooks don't send it
    too, and a send that fails or is killed is retried after ``RETRY_AFTER``.
    False when the state cannot be recorded, so hooks never send on every call."""
    if _holds(_read_state().get(key), _now()):
        return False
    return _record(key, sent=False)


def _mark_sent_today(key: str) -> None:
    """Record ``key`` as sent, so it is not sent again this UTC day."""
    _record(key, sent=True)


def _record(key: str, *, sent: bool) -> bool:
    """Write an entry and drop expired ones. False when it was not written, or
    when another process claimed ``key`` first."""
    try:
        TELEMETRY_STATE.parent.mkdir(parents=True, exist_ok=True)
        with _state_lock():
            now = _now()
            state = {k: v for k, v in _read_state().items() if _holds(v, now)}
            if not sent and key in state:
                return False
            state[key] = now.date().isoformat() if sent else now.isoformat()
            temp = TELEMETRY_STATE.with_suffix(".tmp")
            temp.write_text(json.dumps(state, sort_keys=True) + "\n")
            os.replace(temp, TELEMETRY_STATE)
        return True
    except Exception:
        return False


@contextmanager
def _state_lock() -> Iterator[None]:
    """Hold the state file's lock; raise when it stays busy. It is held only for
    a read and a write, never during a send, so an old lock is from a killed process."""
    lock = TELEMETRY_STATE.with_suffix(".lock")
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    while True:
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
            break
        except FileExistsError:
            if _lock_is_stale(lock):
                lock.unlink(missing_ok=True)
            elif time.monotonic() >= deadline:
                raise
            else:
                time.sleep(0.01)
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def _lock_is_stale(lock: Path) -> bool:
    try:
        return time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS
    except FileNotFoundError:  # just released
        return False


def _under_test() -> bool:
    """True inside a pytest run, including hook subprocesses it starts, which
    inherit ``PYTEST_CURRENT_TEST``. Guards every branch that carries this
    code, whatever its tests set up."""
    return "PYTEST_CURRENT_TEST" in os.environ


def _capture(event: str, properties: dict[str, Any], *, config: Optional[dict[str, Any]] = None) -> bool:
    """Send one event. True only when PostHog accepted it."""
    if _under_test() or not telemetry_enabled(config):
        return False
    api_key = telemetry_api_key(config)
    if not api_key:
        return False
    payload = {
        "api_key": api_key,
        "event": event,
        "distinct_id": anonymous_id(),
        "properties": properties,
    }
    import urllib.request

    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{telemetry_host(config)}/capture/",
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        response = urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT)
        try:
            return 200 <= int(getattr(response, "status", 200)) < 300
        finally:
            response.close()
    except Exception:
        return False

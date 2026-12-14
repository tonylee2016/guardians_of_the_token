"""Helpers shared by the end-to-end tests (see conftest.py for the fixtures)."""

from __future__ import annotations

import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

REPO = Path(__file__).resolve().parent.parent
SECRET = "ghp_" + "a1B2c3D4e5" * 3 + "f6G7h8I9j0"  # GitHub token shape; not a real token
# A hook the user already had. The installer must keep it.
USER_HOOK = {"matcher": "Write", "hooks": [{"type": "command", "command": "echo user-hook"}]}


def _bin_dir(venv: Path) -> Path:
    return venv / ("Scripts" if os.name == "nt" else "bin")


@dataclass
class Got:
    """An installed GOT plus a throwaway HOME to run it in."""

    bin_dir: Path
    home: Path
    output_dir: Path

    @property
    def python(self) -> str:
        return str(self.bin_dir / ("python.exe" if os.name == "nt" else "python"))

    def env(self, **extra: str) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GUARDIANS_", "CLAUDE", "CODEX", "PYTHON", "VIRTUAL_ENV"))
            and key not in ("XDG_CONFIG_HOME", "APPDATA")
        }
        env.update(
            HOME=str(self.home),
            USERPROFILE=str(self.home),
            # A minimal PATH: the venv first (so plugin hooks' bare python3 finds
            # GOT), then system tools. Keeps a developer's `claude` CLI out, so
            # the installer never touches their real Claude Code plugins.
            PATH=os.pathsep.join([str(self.bin_dir), "/usr/bin", "/bin"]),
            # Port 9 refuses connections: telemetry can never leave the machine.
            GUARDIANS_TELEMETRY_HOST="http://127.0.0.1:9",
            GUARDIANS_OUTPUT_DIR=str(self.output_dir),
            PYTHONUTF8="1",
        )
        env.update(extra)
        return env

    def run(self, args, *, cwd: Optional[Path] = None, stdin: str = "", env: Optional[dict] = None,
            timeout: float = 180, shell: bool = False, label: str = "") -> subprocess.CompletedProcess:
        result = subprocess.run(
            args,
            input=stdin,
            text=True,
            capture_output=True,
            cwd=str(cwd or self.home),
            env=env or self.env(),
            timeout=timeout,
            shell=shell,
            check=False,
        )
        RECORDER.record(self, label=label, command=args if isinstance(args, str) else shlex.join(map(str, args)),
                        stdin=stdin, result=result)
        return result

    def cli(self, script: str, *args: str, cwd: Optional[Path] = None, stdin: str = "",
            env: Optional[dict] = None) -> subprocess.CompletedProcess:
        return self.run([str(self.bin_dir / script), *args], cwd=cwd, stdin=stdin, env=env)

    def module(self, module: str, *args: str, cwd: Optional[Path] = None, stdin: str = "") -> subprocess.CompletedProcess:
        return self.run([self.python, "-m", module, *args], cwd=cwd, stdin=stdin)

    def runtime_available(self) -> bool:
        return self.run([self.python, "-c", "import onnxruntime"]).returncode == 0


class Recorder:
    """Keeps what each test sent to GOT and what came back, for the run report.

    Paths are shortened so the report reads the same on every machine:
    the venv becomes ``<venv>``, the throwaway HOME ``~`` and pytest's
    temporary folders ``<tmp>``.
    """

    MAX_IN = 600
    MAX_OUT = 1500

    def __init__(self) -> None:
        self.steps: list[dict] = []

    def reset(self) -> list[dict]:
        steps, self.steps = self.steps, []
        return steps

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        text = text.rstrip()
        return text if len(text) <= limit else text[:limit] + f"\n… ({len(text) - limit:,} more characters)"

    def _short(self, got: "Got", text: str) -> str:
        venv = str(got.bin_dir.parent)
        for real, short in ((venv, "<venv>"), (str(got.home), "~"), (str(got.output_dir), "<output>")):
            text = text.replace(real, short)
        text = re.sub(r"/(?:private/)?(?:var/folders|tmp)/[^\s\"']*?/pytest-\d+/[^/\s\"']+", "<tmp>", text)
        return re.sub(r"/(?:private/)?tmp/pytest-of-[^/]+/pytest-\d+/[^/\s\"']+", "<tmp>", text)

    def record(self, got: "Got", *, label: str, command: str, stdin: str, result) -> None:
        def pretty(text: str) -> str:
            # Hook replies are JSON with \\u escapes; show them as the user would see them.
            try:
                return json.dumps(json.loads(text), ensure_ascii=False, indent=1)
            except ValueError:
                return text

        step = {
            "label": label,
            "command": self._short(got, command),
            "stdin": self._clip(self._short(got, pretty(stdin)), self.MAX_IN) if stdin else "",
            "exit": result.returncode,
            "stdout": self._clip(self._short(got, pretty(result.stdout)), self.MAX_OUT),
            "stderr": self._clip(self._short(got, result.stderr), self.MAX_OUT),
        }
        self.add(step)

    def add(self, step: dict) -> None:
        self.steps.append(step)
        allure_step(step)


def allure_step(step: dict) -> None:
    """Mirror a recorded step into the Allure report, when allure-pytest is installed."""
    try:
        import allure
    except ImportError:
        return
    with allure.step(f"{step['label'] or 'run'}: exit {step['exit']}"):
        allure.attach(step["command"], name="command", attachment_type=allure.attachment_type.TEXT)
        if step["stdin"]:
            allure.attach(step["stdin"], name="sent on stdin", attachment_type=allure.attachment_type.TEXT)
        reply = "\n".join(x for x in (step["stdout"], step["stderr"] and "[stderr]\n" + step["stderr"]) if x)
        allure.attach(reply or "(nothing: allowed silently)", name="GOT replied",
                      attachment_type=allure.attachment_type.TEXT)


RECORDER = Recorder()


def _hook_commands(hooks_file: Path, event: str, tool_name: Optional[str]) -> list[str]:
    hooks = json.loads(hooks_file.read_text())["hooks"]
    commands = []
    for entry in hooks.get(event, []):
        matcher = entry.get("matcher")
        if matcher and tool_name is not None and not re.search(matcher, tool_name):
            continue
        commands.extend(h["command"] for h in entry["hooks"] if h.get("type") == "command")
    return commands


@dataclass
class HookResult:
    returncode: int
    stdout: str
    stderr: str

    def json(self) -> dict:
        return json.loads(self.stdout)


def run_hooks(got: Got, hooks_file: Path, event: str, payload: dict, *, env: Optional[dict] = None) -> HookResult:
    """Run every hook the client would run for this event, as the client runs it.

    Commands go through the shell (that is how Claude Code and Codex run them)
    with the payload as JSON on stdin and the project as the working directory.
    Exactly one GOT command must match; its result is returned.
    """
    commands = _hook_commands(hooks_file, event, payload.get("tool_name"))
    assert commands, f"no {event} hook for {payload.get('tool_name')} in {hooks_file}"
    got_commands = [c for c in commands if "guardians_of_the_token" in c]
    assert len(got_commands) == 1, got_commands
    result = got.run(
        got_commands[0],
        cwd=Path(payload.get("cwd") or got.home),
        stdin=json.dumps(payload),
        env=env,
        shell=True,
        label=f"{hooks_file.parent.name}/{hooks_file.name} → {event}"
              + (f" ({payload['tool_name']})" if payload.get("tool_name") else ""),
    )
    return HookResult(result.returncode, result.stdout, result.stderr)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# HTTPServer's getfqdn() can take ~35s before listen() on macOS runners.
# https://github.com/actions/runner-images/issues/14409
_SERVER_TIMEOUT = 60 if sys.platform == "darwin" else 30


def wait_for_port(port: int, timeout: float = _SERVER_TIMEOUT) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"nothing listening on 127.0.0.1:{port}")


def read_events(project: Path) -> list[dict]:
    path = project / ".got" / "events.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_transcript(path: Path, *, cwd: Path, live_tokens: int = 150_000) -> Path:
    """A Claude Code transcript of a long session about a Postgres connection pool."""
    topic = (
        "Refactor the Postgres connection pool in the billing service so retries "
        "back off exponentially and the tests in tests/test_pool.py pass."
    )
    lines = [
        {"type": "user", "sessionId": "e2e-session", "cwd": str(cwd),
         "message": {"role": "user", "content": topic}},
        {"type": "assistant", "message": {
            "role": "assistant", "model": "claude-sonnet-4-5",
            "content": [
                {"type": "tool_use", "name": "Edit", "input": {"file_path": str(cwd / "billing" / "pool.py")}},
                {"type": "tool_use", "name": "Bash", "input": {"command": "pytest   tests/test_pool.py"}},
            ],
            "usage": {"input_tokens": 100, "cache_read_input_tokens": live_tokens},
        }},
        {"type": "assistant", "message": {"role": "assistant", "content": [{
            "type": "text",
            "text": "I changed the database connection pool retry logic to use exponential "
                    "backoff with jitter and updated the pool tests accordingly.",
        }]}},
        {"type": "system", "subtype": "away_summary",
         "content": "Session recap: refactoring the Postgres connection pool retry backoff in the billing service."},
    ]
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path

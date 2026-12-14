"""The real Claude Code CLI with GOT installed, talking to a scripted fake model.

``claude -p`` runs headless against e2e/fake_anthropic.py (via ANTHROPIC_BASE_URL),
so no API key or tokens are needed. The fake model asks for real tool calls,
Claude Code fires GOT's hooks exactly as it does for users, and the fake logs
every request: the tests check what the model actually received.

Needs the CLI: set GOT_E2E_CLAUDE to its path (CI installs @anthropic-ai/claude-code
from npm). Skips otherwise.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from e2e_support import RECORDER, SECRET, Got, free_port, read_events, wait_for_port

HERE = Path(__file__).resolve().parent


@pytest.fixture(scope="session")
def claude_bin() -> str:
    path = os.environ.get("GOT_E2E_CLAUDE")
    if not path or not Path(path).exists():
        pytest.skip("set GOT_E2E_CLAUDE to a Claude Code CLI (npm i @anthropic-ai/claude-code)")
    return path


@pytest.fixture
def fake_model(got: Got, tmp_path: Path):
    port = free_port()
    log = tmp_path / "model_requests.jsonl"
    log.touch()
    proc = subprocess.Popen([sys.executable, str(HERE / "fake_anthropic.py"), "--port", str(port), "--log", str(log)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_for_port(port)
        yield f"http://127.0.0.1:{port}", log
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@dataclass
class Run:
    returncode: int
    events: list[dict]
    model_log: Path
    stderr: str
    hooks: list[str] = field(default_factory=list)
    denied: list[str] = field(default_factory=list)
    model_saw: list[str] = field(default_factory=list)

    @property
    def sent_to_model(self) -> str:
        """Everything Claude Code sent to the model during this run."""
        return self.model_log.read_text()


@pytest.fixture
def claude(got: Got, installed, claude_bin: str, fake_model, project: Path):
    base_url, log = fake_model
    (project / "big.log").write_text("GET /health 200 OK\n" * 90_000)
    (project / ".env").write_text(f"DEBUG=true\nGITHUB_TOKEN={SECRET}\n")

    def run(prompt: str, *args: str) -> Run:
        start = log.stat().st_size
        env = got.env(
            ANTHROPIC_API_KEY="sk-ant-e2e-fake-key",
            ANTHROPIC_BASE_URL=base_url,
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
        )
        argv = [claude_bin, "-p", prompt, "--output-format", "stream-json", "--verbose",
                "--include-hook-events", *args]
        result = subprocess.run(argv, cwd=project, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=180)
        events = [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
        this_run = project.parent / f"model_requests_{start}.jsonl"
        with log.open() as f:
            f.seek(start)
            this_run.write_text(f.read())
        out = Run(result.returncode, events, this_run, result.stderr)
        for e in events:
            if e.get("subtype") == "hook_response":
                first = (e.get("stdout") or e.get("stderr") or "").strip().replace("\\n", " ")
                out.hooks.append(f"{e['hook_name']}: exit {e.get('exit_code')} {first[:160]}")
            elif e.get("subtype") == "permission_denied":
                out.denied.append(f"{e.get('tool_name')}: {e.get('decision_reason')}")
            elif e.get("type") == "assistant":
                for block in e["message"]["content"]:
                    if block["type"] == "text":
                        out.model_saw.append(block["text"].removeprefix("TOOL RESULT SEEN BY MODEL:\n"))
                    elif block["type"] == "tool_use":
                        out.hooks.append(f"model asked for {block['name']} {json.dumps(block['input'])}")
        RECORDER.add({
            "label": "Claude Code (claude -p) → fake model",
            "command": RECORDER._short(got, " ".join(["claude", "-p", json.dumps(prompt), *args])),
            "stdin": "",
            "exit": result.returncode,
            "stdout": RECORDER._clip(RECORDER._short(got, "\n".join(
                ["Hooks and tool calls, in order:", *(f"  {h}" for h in out.hooks)]
                + (["Permission denied:", *(f"  {d}" for d in out.denied)] if out.denied else [])
                + ["What the model received last:", *(m[:700] for m in out.model_saw[-1:])]
            )), RECORDER.MAX_OUT),
            "stderr": RECORDER._clip(RECORDER._short(got, result.stderr), 500),
        })
        assert result.returncode == 0, result.stderr
        return out

    return run


def test_large_read_is_held_and_model_never_gets_the_file(claude, project: Path):
    run = claude("[[got-e2e:read_big]] what is in big.log?")
    assert any(h.startswith("PreToolUse:Read: exit 0") and '"ask"' in h for h in run.hooks), run.hooks
    assert "Guardians of the Token asked the user to approve this read" in run.model_saw[-1]
    assert "Do not load it in full" in run.model_saw[-1]
    assert "GET /health 200 OK\nGET /health" not in run.sent_to_model
    assert [e["action"] for e in read_events(project) if e["kind"] == "file"] == ["asked"]


def test_bash_secret_is_redacted_before_the_model_sees_it(claude):
    run = claude("[[got-e2e:bash_secret]] show me the env file", "--allowedTools", "Bash")
    assert run.model_saw[-1].strip() == "DEBUG=true\nGITHUB_TOKEN=[GOT_REDACTED:github_token#1]"
    assert SECRET not in run.sent_to_model


def test_flood_of_bash_output_reaches_model_as_summary(claude):
    run = claude("[[got-e2e:bash_flood]] run the noisy job", "--allowedTools", "Bash")
    seen = run.model_saw[-1]
    assert seen.startswith("[Guardians of the Token: output capped at 8,000 tokens")
    assert "FAILED tests/test_pool.py::test_retry" in seen.split("Last lines:")[0]
    assert run.model_log.stat().st_size < 400_000  # 200,000 raw lines would be well over 1 MB


def test_read_of_secret_file_gives_model_the_redacted_copy(claude, got: Got):
    run = claude("[[got-e2e:read_secret]] read .env", "--add-dir", str(got.home / ".guardians"))
    assert "GITHUB_TOKEN=[GOT_REDACTED:github_token#1]" in run.model_saw[-1]
    assert SECRET not in run.sent_to_model


def test_secret_never_leaks_with_default_permissions(claude):
    run = claude("[[got-e2e:read_secret]] read .env")
    assert SECRET not in run.sent_to_model


@pytest.mark.xfail(strict=True, reason=(
    "Known issue: GOT redirects the Read to ~/.guardians/redacted/, outside the project, "
    "so Claude Code asks for (or, headless, denies) access to that folder."))
def test_read_of_secret_file_needs_no_extra_permission(claude):
    run = claude("[[got-e2e:read_secret]] read .env")
    assert not run.denied, run.denied


@pytest.mark.xfail(strict=True, reason=(
    "Known issue: GOT's Bash wrapper ({ (...) 2>&1; printf ... \"$?\"; } | cap_output) trips Claude "
    "Code's 'expansion obfuscation' check, so allow rules such as Bash(cat:*) stop matching."))
def test_user_bash_allow_rules_still_apply(claude):
    run = claude("[[got-e2e:bash_secret]] show me the env file", "--allowedTools", "Bash(cat:*)")
    assert not run.denied, run.denied


def test_prompt_guard_and_resume_in_a_long_session(claude, project: Path):
    claude("[[got-e2e:big_session]] Refactor the Postgres connection pool in the billing "
           "service so retries back off exponentially")

    off_topic = "What is a good recipe for banana bread with walnuts and chocolate chips?"
    blocked = claude(off_topic, "--continue")
    assert off_topic not in blocked.sent_to_model  # held before Claude Code called the model
    assert read_events(project)[-1]["action"] == "blocked"

    allowed = claude("Also cap the connection pool retry backoff at thirty seconds", "--continue")
    assert "cap the connection pool retry backoff" in allowed.sent_to_model
    assert read_events(project)[-1]["reason"] == "high-similarity"

    # Under that pressure GOT saved a snapshot; a brand-new session is offered it.
    assert (project / ".got" / "project_state.md").is_file()
    fresh = claude("hello, what were we working on?")
    assert "saved a project_state snapshot from a previous large session" in fresh.sent_to_model

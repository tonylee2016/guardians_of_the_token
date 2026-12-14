"""Claude Code: every guard, run through the hook commands guardians-install wrote."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from e2e_support import SECRET, Got, read_events, run_hooks, write_transcript


def _big_file(project: Path) -> Path:
    target = project / "big.log"
    target.write_text("line of a very long log file\n" * 60_000)  # ~1.7 MB
    return target


def _env_file(project: Path) -> Path:
    target = project / ".env"
    target.write_text(f"DEBUG=true\nGITHUB_TOKEN={SECRET}\n")
    return target


# --- context guard: Read ----------------------------------------------------


def test_large_read_asks_then_logs_load(got: Got, claude_settings: Path, project: Path):
    target = _big_file(project)
    pre = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "tool_use_id": "toolu_read_1", "cwd": str(project), "transcript_path": "",
        "permission_mode": "default",
    })
    assert pre.returncode == 0, pre.stderr
    out = pre.json()["hookSpecificOutput"]
    assert out["permissionDecision"] == "ask"
    assert out["permissionDecisionReason"].startswith("🛡️ Guardians of the Token: large file (~")
    assert str(target) in out["additionalContext"]

    # The user said yes: PostToolUse records the read as loaded.
    post = run_hooks(got, claude_settings, "PostToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "tool_use_id": "toolu_read_1", "cwd": str(project), "tool_response": {"content": "..."},
    })
    assert post.returncode == 0, post.stderr
    actions = [(e["kind"], e["action"]) for e in read_events(project)]
    assert actions == [("file", "asked"), ("file", "loaded")]


def test_large_read_blocks_when_permissions_bypassed(got: Got, claude_settings: Path, project: Path):
    target = _big_file(project)
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "bypassPermissions",
    })
    assert result.returncode == 2
    assert result.stderr.startswith("🛡️ Guardians of the Token blocked this request.")
    assert "1. Inspect the beginning" in result.stderr


def test_small_read_passes_silently(got: Got, claude_settings: Path, project: Path):
    target = project / "small.py"
    target.write_text("print('hi')\n")
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")


# --- context guard: WebFetch ------------------------------------------------


def test_large_webfetch_asks(got: Got, claude_settings: Path, project: Path, fixture_server: str):
    url = f"{fixture_server}/compact"  # HEAD reports 800,000 bytes
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "WebFetch", "tool_input": {"url": url, "prompt": "summarize"},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert result.returncode == 0, result.stderr
    out = result.json()["hookSpecificOutput"]
    assert out["permissionDecision"] == "ask"
    assert out["permissionDecisionReason"].startswith("🛡️ Guardians of the Token: large page (~")
    assert url in out["additionalContext"]


def test_small_webfetch_passes(got: Got, claude_settings: Path, project: Path, fixture_server: str):
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "WebFetch", "tool_input": {"url": f"{fixture_server}/small", "prompt": "summarize"},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert (result.returncode, result.stdout) == (0, "")


def test_large_webfetch_result_is_flagged(got: Got, claude_settings: Path, project: Path):
    result = run_hooks(got, claude_settings, "PostToolUse", {
        "tool_name": "WebFetch", "tool_input": {"url": "https://example.com/huge"},
        "cwd": str(project), "tool_response": {"result": "lorem ipsum dolor " * 20_000},
    })
    assert result.returncode == 2
    assert result.stderr.startswith("🛡️ Guardians of the Token flagged large WebFetch output.")


# --- Bash: output capping and redaction --------------------------------------


def _run_guarded_bash(got: Got, claude_settings: Path, project: Path, command: str) -> subprocess.CompletedProcess:
    """PreToolUse rewrites the command; run the rewritten command like Claude Code's Bash tool."""
    pre = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(project), "transcript_path": "",
    })
    assert pre.returncode == 0, pre.stderr
    rewritten = pre.json()["hookSpecificOutput"]["updatedInput"]["command"]
    assert "guardians_of_the_token.claude.cap_output" in rewritten
    return got.run(["bash", "-c", rewritten], cwd=project)


def test_bash_output_is_capped_with_failures_first(got: Got, claude_settings: Path, project: Path):
    result = _run_guarded_bash(got, claude_settings, project, "seq 1 200000; echo 'FAILED tests/test_pool.py::test_retry'")
    assert result.returncode == 0
    first = result.stdout.splitlines()[0]
    assert first.startswith("[Guardians of the Token: output capped at 8,000 tokens")
    assert "FAILED tests/test_pool.py::test_retry" in result.stdout.split("Last lines:")[0]
    assert len(result.stdout) < 40_000
    # The full output is saved where Claude can grep it.
    log_path = first.split("Full output: ")[1].split(" (grep")[0]
    assert "200000\n" in Path(log_path).read_text()


def test_bash_keeps_exit_code_and_redacts_secrets(got: Got, claude_settings: Path, project: Path):
    _env_file(project)
    result = _run_guarded_bash(got, claude_settings, project, "cat .env; exit 3")
    assert result.returncode == 3
    assert SECRET not in result.stdout
    assert "[GOT_REDACTED:github_token#1]" in result.stdout
    assert "DEBUG=true" in result.stdout


# --- privacy guard: files and prompts ---------------------------------------


def test_read_of_secret_file_is_redirected_to_redacted_copy(got: Got, claude_settings: Path, project: Path):
    target = _env_file(project)
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert result.returncode == 0, result.stderr
    copy = Path(result.json()["hookSpecificOutput"]["updatedInput"]["file_path"])
    assert copy != target
    text = copy.read_text()
    assert SECRET not in text and "GOT_REDACTED" in text and "DEBUG=true" in text
    assert SECRET in target.read_text()  # the original is untouched


def test_prompt_with_secret_is_blocked_locally(got: Got, claude_settings: Path, project: Path):
    result = run_hooks(got, claude_settings, "UserPromptSubmit", {
        "prompt": f"deploy with token {SECRET} please", "cwd": str(project), "transcript_path": "",
    })
    assert result.returncode == 0
    decision = result.json()
    assert decision["decision"] == "block"
    assert "github_token" in decision["reason"]
    assert SECRET not in json.dumps(read_events(project))


# --- prompt guard (real embedding model) ------------------------------------


def _prompt(got: Got, claude_settings: Path, project: Path, transcript: Path, prompt: str):
    return run_hooks(got, claude_settings, "UserPromptSubmit", {
        "prompt": prompt, "cwd": str(project), "transcript_path": str(transcript), "session_id": "e2e-session",
    })


@pytest.fixture
def busy_session(project: Path, tmp_path: Path) -> Path:
    return write_transcript(tmp_path / "transcript.jsonl", cwd=project)  # 75% of a 200k window


def test_off_topic_prompt_in_large_session_is_blocked(got: Got, claude_settings, project, busy_session, needs_model):
    result = _prompt(got, claude_settings, project, busy_session,
                     "What is a good recipe for banana bread with walnuts and chocolate chips?")
    decision = result.json()
    assert decision["decision"] == "block"
    assert decision["reason"].startswith("🛡️ Guardians blocked this prompt before Claude processed it.")
    assert "GOT_UNBLOCK" in decision["reason"]


def test_on_topic_prompt_is_allowed(got: Got, claude_settings, project, busy_session, needs_model):
    result = _prompt(got, claude_settings, project, busy_session,
                     "Also cap the connection pool retry backoff at thirty seconds in the billing service")
    assert (result.returncode, result.stdout) == (0, "")
    assert read_events(project)[-1]["reason"] == "high-similarity"


@pytest.mark.parametrize("prompt", [
    "GOT_UNBLOCK What is a good recipe for banana bread with walnuts?",
    "/got-unblock What is a good recipe for banana bread with walnuts?",
    "/guardians-of-the-token:got-resume",
])
def test_unblock_and_control_prompts_pass(got: Got, claude_settings, project, busy_session, prompt):
    result = _prompt(got, claude_settings, project, busy_session, prompt)
    assert (result.returncode, result.stdout) == (0, "")


def test_off_topic_prompt_in_small_session_is_allowed(got: Got, claude_settings, project, tmp_path):
    transcript = write_transcript(tmp_path / "small.jsonl", cwd=project, live_tokens=10_000)
    result = _prompt(got, claude_settings, project, transcript,
                     "What is a good recipe for banana bread with walnuts and chocolate chips?")
    assert (result.returncode, result.stdout) == (0, "")
    assert read_events(project)[-1]["reason"] == "low-pressure"


# --- cold-start resume -------------------------------------------------------


def test_precompact_snapshot_then_resume_offer(got: Got, claude_settings: Path, project: Path, busy_session: Path):
    pre = run_hooks(got, claude_settings, "PreCompact", {
        "transcript_path": str(busy_session), "cwd": str(project), "trigger": "auto", "session_id": "e2e-session",
    })
    assert pre.returncode == 0, pre.stderr
    snapshot = (project / ".got" / "project_state.md").read_text()
    assert "Session recap: refactoring the Postgres connection pool" in snapshot
    assert "Git branch: e2e-branch" in snapshot
    assert "billing/pool.py" in snapshot
    assert "pytest tests/test_pool.py" in snapshot

    # Next session, cold start: Claude is told a snapshot exists and to ask first.
    start = run_hooks(got, claude_settings, "SessionStart", {"source": "startup", "cwd": str(project)})
    assert start.returncode == 0, start.stderr
    context = start.json()["hookSpecificOutput"]["additionalContext"]
    assert "project_state snapshot" in context
    assert "NOT asked to resume" in context

    # Resuming an existing session: nothing to offer.
    resumed = run_hooks(got, claude_settings, "SessionStart", {"source": "resume", "cwd": str(project)})
    assert (resumed.returncode, resumed.stdout) == (0, "")


def test_session_start_without_snapshot_is_quiet(got: Got, claude_settings: Path, project: Path):
    result = run_hooks(got, claude_settings, "SessionStart", {"source": "startup", "cwd": str(project)})
    assert (result.returncode, result.stdout) == (0, "")


# --- pause -------------------------------------------------------------------


def test_pause_silences_every_guard_until_resume(got: Got, claude_settings: Path, project: Path):
    target = _big_file(project)
    payload = {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    }
    paused = got.cli("guardians", "pause", "1h")
    try:
        assert paused.returncode == 0 and "paused for 1h" in paused.stdout
        silent = run_hooks(got, claude_settings, "PreToolUse", payload)
        assert (silent.returncode, silent.stdout) == (0, "")
        prompt = run_hooks(got, claude_settings, "UserPromptSubmit",
                           {"prompt": f"token {SECRET}", "cwd": str(project)})
        assert prompt.stdout == ""
    finally:
        resumed = got.cli("guardians-resume")
    assert resumed.returncode == 0 and "resumed" in resumed.stdout
    guarded = run_hooks(got, claude_settings, "PreToolUse", payload)
    assert guarded.json()["hookSpecificOutput"]["permissionDecision"] == "ask"


# --- status line -------------------------------------------------------------


def test_status_line_command_reports_savings(got: Got, claude_settings: Path, project: Path):
    target = _big_file(project)
    run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "bypassPermissions",
    })
    command = json.loads(claude_settings.read_text())["statusLine"]["command"]
    result = got.run(command, cwd=project, stdin=json.dumps({"cwd": str(project)}), shell=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("🛡️ 1×")

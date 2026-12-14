"""Codex CLI: the Bash guards, run through the hook commands in ~/.codex/hooks.json."""

from __future__ import annotations

from pathlib import Path

import pytest

from e2e_support import SECRET, Got, run_hooks


def _pre(got: Got, codex_hooks: Path, project: Path, command: str):
    return run_hooks(got, codex_hooks, "PreToolUse", {
        "tool_name": "Bash", "tool_input": {"command": command},
        "cwd": str(project), "model": "gpt-5.5", "transcript_path": "",
    })


def _denied(result) -> str:
    assert result.returncode == 0, result.stderr
    out = result.json()["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


def test_cat_of_large_file_is_denied_with_options(got: Got, codex_hooks: Path, project: Path):
    (project / "big.log").write_text("line of a very long log file\n" * 60_000)
    reason = _denied(_pre(got, codex_hooks, project, "cat big.log"))
    assert reason.startswith("🛡️ Guardians of the Token blocked this command.")
    assert "400,000-token window on gpt-5.5" in reason
    assert "1. Inspect the beginning" in reason


def test_curl_of_large_url_is_denied(got: Got, codex_hooks: Path, project: Path, fixture_server: str):
    reason = _denied(_pre(got, codex_hooks, project, f"curl {fixture_server}/compact"))
    assert f"Target: {fixture_server}/compact" in reason
    assert "1. Inspect metadata" in reason


@pytest.mark.parametrize("command", [
    "curl -o out.bin {url}/compact",
    "wget {url}/compact",
    "curl {url}/small",
    "ls -la",
])
def test_safe_commands_pass(got: Got, codex_hooks: Path, project: Path, fixture_server: str, command: str):
    result = _pre(got, codex_hooks, project, command.format(url=fixture_server))
    assert (result.returncode, result.stdout) == (0, "")


def test_cat_of_secret_file_is_denied(got: Got, codex_hooks: Path, project: Path):
    (project / ".env").write_text(f"GITHUB_TOKEN={SECRET}\n")
    reason = _denied(_pre(got, codex_hooks, project, "cat .env"))
    assert "github_token" in reason
    assert SECRET not in reason


def test_large_output_is_suppressed(got: Got, codex_hooks: Path, project: Path):
    result = run_hooks(got, codex_hooks, "PostToolUse", {
        "tool_name": "Bash", "tool_input": {"command": "seq 1 200000"}, "cwd": str(project),
        "tool_response": {"output": "\n".join(str(i) for i in range(200_000))},
    })
    assert result.returncode == 0, result.stderr
    decision = result.json()
    assert decision["decision"] == "block"
    assert decision["reason"].startswith("🛡️ Guardians of the Token suppressed large Bash output.")


def test_small_output_passes(got: Got, codex_hooks: Path, project: Path):
    result = run_hooks(got, codex_hooks, "PostToolUse", {
        "tool_name": "Bash", "tool_input": {"command": "echo hi"}, "cwd": str(project),
        "tool_response": {"output": "hi"},
    })
    assert (result.returncode, result.stdout) == (0, "")

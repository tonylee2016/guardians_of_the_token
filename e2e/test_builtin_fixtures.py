"""The package's own test fixtures, driven through the installed hooks.

guardians-install writes /tmp/guardians_test_{small,large,compact} and the hooks
size them (and https://guardians-test/... URLs) from guardians_of_the_token.test_support,
so anyone can try the guards by hand. These tests make sure that kit keeps working.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from e2e_support import Got, run_hooks

FIXTURES = ["/tmp/guardians_test_small", "/tmp/guardians_test_large", "/tmp/guardians_test_compact"]


def test_install_writes_the_fixture_files(installed):
    for path in FIXTURES:
        assert "Guardians of the Token test fixture" in Path(path).read_text()


@pytest.mark.parametrize("path, decision", [
    ("/tmp/guardians_test_small", None),
    ("/tmp/guardians_test_compact", "ask"),
])
def test_claude_read_of_fixture(got: Got, claude_settings: Path, project: Path, path: str, decision):
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": path},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert result.returncode == 0, result.stderr
    if decision is None:
        assert result.stdout == ""
    else:
        assert result.json()["hookSpecificOutput"]["permissionDecision"] == decision


def test_claude_webfetch_of_fixture_url_needs_no_network(got: Got, claude_settings: Path, project: Path):
    result = run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "WebFetch", "tool_input": {"url": "https://guardians-test/compact", "prompt": "read"},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    })
    assert result.json()["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_codex_cat_of_fixture_is_denied(got: Got, codex_hooks: Path, project: Path):
    result = run_hooks(got, codex_hooks, "PreToolUse", {
        "tool_name": "Bash", "tool_input": {"command": "cat /tmp/guardians_test_compact"},
        "cwd": str(project), "model": "gpt-5.5", "transcript_path": "",
    })
    assert result.json()["hookSpecificOutput"]["permissionDecision"] == "deny"

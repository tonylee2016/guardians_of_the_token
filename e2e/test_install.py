"""Installing: the wheel's contents, guardians-install, and the per-workspace installers."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from e2e_support import USER_HOOK, Got

CLAUDE_EVENTS = {
    "SessionStart": "guardians_of_the_token.claude.session_start",
    "PreToolUse": "guardians_of_the_token.claude.pre_tool_guard",
    "PostToolUse": "guardians_of_the_token.claude.post_tool_guard",
    "UserPromptSubmit": "guardians_of_the_token.claude.prompt_guard",
    "PreCompact": "guardians_of_the_token.claude.pre_compact",
}
CODEX_EVENTS = {
    "PreToolUse": "guardians_of_the_token.codex.pre_tool_guard",
    "PostToolUse": "guardians_of_the_token.codex.post_tool_guard",
}
CONSOLE_SCRIPTS = [
    "guardians", "guardians-install", "guardians-claude-install", "guardians-codex-install",
    "guardians-project-init", "guardians-test-server", "guardians-report", "guardians-dashboard",
    "guardians-download-models", "guardians-pause", "guardians-resume",
]


def _got_commands(hooks: dict, event: str) -> list[str]:
    return [
        h["command"]
        for entry in hooks.get(event, [])
        for h in entry["hooks"]
        if "guardians_of_the_token" in h["command"]
    ]


def test_runs_the_installed_package_not_the_checkout(got: Got):
    result = got.run([got.python, "-c", "import guardians_of_the_token as g; print(g.__file__)"])
    assert result.returncode == 0, result.stderr
    assert "site-packages" in result.stdout, result.stdout


def test_wheel_ships_package_data(got: Got):
    script = (
        "import guardians_of_the_token as g, pathlib, json;"
        "root = pathlib.Path(g.__file__).parent;"
        "print(json.dumps({"
        "'dashboard': (root / 'dashboard.html').is_file(),"
        "'menubar': (root / 'macos' / 'GuardiansMenuBar.swift').is_file(),"
        "'skills': sorted(p.parent.name for p in (root / 'claude' / 'skills').glob('*/SKILL.md'))}))"
    )
    result = got.run([got.python, "-c", script])
    data = json.loads(result.stdout)
    assert data["dashboard"] and data["menubar"]
    assert data["skills"] == ["got-feedback", "got-pause", "got-resume", "got-unblock"]


@pytest.mark.parametrize("script", CONSOLE_SCRIPTS)
def test_console_script_help(got: Got, script: str):
    result = got.cli(script, "--help")
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()


def test_install_sets_up_every_detected_client(got: Got, installed):
    out = installed.stdout
    for line in ("OK Codex CLI hooks", "OK Codex app MCP", "OK Claude Code hooks"):
        assert line in out
    if sys.platform != "win32":
        assert "OK Claude Desktop MCP" in out


def test_claude_settings_have_every_hook_and_keep_user_settings(got: Got, installed):
    settings = json.loads((got.home / ".claude" / "settings.json").read_text())
    assert settings["theme"] == "dark"
    assert USER_HOOK in settings["hooks"]["PreToolUse"]
    for event, module in CLAUDE_EVENTS.items():
        commands = _got_commands(settings["hooks"], event)
        assert len(commands) == 1, (event, commands)
        # Hooks run with the installing interpreter, not whatever python3 is on PATH.
        assert commands[0].startswith(got.python) and commands[0].endswith(f"-m {module}")
    assert "guardians_of_the_token.status" in settings["statusLine"]["command"]


def test_claude_skills_are_copied(got: Got, installed):
    skills = got.home / ".claude" / "skills"
    for name in ("got-feedback", "got-pause", "got-resume", "got-unblock"):
        assert "Guardians" in (skills / name / "SKILL.md").read_text()


def test_codex_hooks_and_config(got: Got, installed):
    hooks = json.loads((got.home / ".codex" / "hooks.json").read_text())["hooks"]
    for event, module in CODEX_EVENTS.items():
        assert [c.endswith(f"-m {module}") for c in _got_commands(hooks, event)] == [True]
    config = (got.home / ".codex" / "config.toml").read_text()
    assert "[features]" in config and "hooks = true" in config
    assert "[mcp_servers.guardians]" in config
    assert "guardians_of_the_token.mcp_server" in config


@pytest.mark.skipif(sys.platform == "win32", reason="desktop config lives under APPDATA")
def test_claude_desktop_mcp_config(got: Got, installed):
    base = got.home / ("Library/Application Support" if sys.platform == "darwin" else ".config")
    config = json.loads((base / "Claude" / "claude_desktop_config.json").read_text())
    server = config["mcpServers"]["guardians"]
    assert server["args"] == ["-m", "guardians_of_the_token.mcp_server"]


def test_user_config_written_with_telemetry_off(got: Got, installed):
    config = json.loads((got.home / ".guardians.json").read_text())
    assert config["telemetry_enabled"] is False


def test_reinstall_does_not_duplicate_hooks(got: Got, installed):
    settings_path = got.home / ".claude" / "settings.json"
    codex_path = got.home / ".codex" / "hooks.json"
    user_config = (got.home / ".guardians.json").read_text()

    for _ in range(2):
        result = got.cli("guardians-install", "--yes")
        assert result.returncode == 0, result.stderr
    # Restore the e2e-only "no auto-update" settings the reinstall reset.
    (got.home / ".guardians.json").write_text(user_config)

    settings = json.loads(settings_path.read_text())
    assert USER_HOOK in settings["hooks"]["PreToolUse"]
    for event in CLAUDE_EVENTS:
        assert len(_got_commands(settings["hooks"], event)) == 1, event
    codex = json.loads(codex_path.read_text())["hooks"]
    for event in CODEX_EVENTS:
        assert len(_got_commands(codex, event)) == 1, event


def test_doctor_reports_installs(got: Got, installed, project: Path):
    result = got.cli("guardians", "doctor", cwd=project)
    assert result.returncode == 0, result.stderr
    assert "Codex hooks: OK" in result.stdout
    assert "Codex MCP: OK" in result.stdout
    assert "Claude Code hooks: OK" in result.stdout


def test_workspace_installers(got: Got, tmp_path: Path):
    workspace = tmp_path / "ws"
    workspace.mkdir()

    claude = got.cli("guardians-claude-install", str(workspace))
    assert claude.returncode == 0, claude.stderr
    hooks = json.loads((workspace / ".claude" / "settings.json").read_text())["hooks"]
    assert set(CLAUDE_EVENTS) <= set(hooks)

    codex = got.cli("guardians-codex-install", str(workspace))
    assert codex.returncode == 0, codex.stderr
    assert "hooks = true" in (workspace / ".codex" / "config.toml").read_text()
    assert set(CODEX_EVENTS) <= set(json.loads((workspace / ".codex" / "hooks.json").read_text())["hooks"])

    # A second run refuses to overwrite without --force.
    again = got.cli("guardians-claude-install", str(workspace))
    assert again.returncode != 0
    assert "--force" in again.stderr

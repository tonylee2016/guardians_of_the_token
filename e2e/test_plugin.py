"""Claude Code plugin: hooks/hooks.json run through scripts/run.py from the plugin root."""

from __future__ import annotations

import json
from pathlib import Path

from e2e_support import REPO, Got, run_hooks

PLUGIN_HOOKS = REPO / "hooks" / "hooks.json"


def _plugin_env(got: Got) -> dict:
    # Claude Code expands ${CLAUDE_PLUGIN_ROOT}; the shell does the same from the env.
    return got.env(CLAUDE_PLUGIN_ROOT=str(REPO))


def test_plugin_manifest_matches_package_version(got: Got):
    manifest = json.loads((REPO / ".claude-plugin" / "plugin.json").read_text())
    version = got.run([got.python, "-c", "import guardians_of_the_token as g; print(g.__version__)"])
    assert manifest["version"] == version.stdout.strip()
    for skill in ("got-feedback", "got-pause", "got-resume", "got-unblock"):
        assert (REPO / "skills" / skill / "SKILL.md").is_file()


def test_bootstrap_is_silent_when_package_is_installed(got: Got, project: Path):
    hooks = json.loads(PLUGIN_HOOKS.read_text())["hooks"]["SessionStart"][0]["hooks"]
    bootstrap = next(h["command"] for h in hooks if "bootstrap.py" in h["command"])
    result = got.run(bootstrap, cwd=project, stdin=json.dumps({"source": "startup"}), env=_plugin_env(got), shell=True)
    assert (result.returncode, result.stdout) == (0, ""), result.stderr


def test_plugin_read_hook_asks(got: Got, project: Path):
    target = project / "big.log"
    target.write_text("line of a very long log file\n" * 60_000)
    result = run_hooks(got, PLUGIN_HOOKS, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "default",
    }, env=_plugin_env(got))
    assert result.returncode == 0, result.stderr
    assert result.json()["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_plugin_hooks_fail_open_without_the_package(got: Got, project: Path, tmp_path: Path):
    """First session, before bootstrap has installed anything: hooks must not error or block."""
    system_python = "/usr/bin/python3"
    if not Path(system_python).exists():
        return
    bare = tmp_path / "bin"
    bare.mkdir()
    (bare / "python3").symlink_to(system_python)
    env = _plugin_env(got)
    env["PATH"] = f"{bare}:/usr/bin:/bin"
    env["GUARDIANS_PLUGIN_VENV"] = str(tmp_path / "no-venv")
    probe = got.run([str(bare / "python3"), "-c", "import guardians_of_the_token"], env=env)
    if probe.returncode == 0:
        return  # the system Python has GOT installed; nothing to check
    result = run_hooks(got, PLUGIN_HOOKS, "UserPromptSubmit", {"prompt": "hello there friend", "cwd": str(project)}, env=env)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", "")

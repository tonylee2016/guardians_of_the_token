"""OpenCode support: the Python guard bridge and the installer."""

import io
import json
import sys
from pathlib import Path

import pytest

from guardians_of_the_token import cli, pause
from guardians_of_the_token.codex import pre_tool_guard as shell_guard
from guardians_of_the_token.opencode import guard

REAL_OPENCODE_CLI = cli.opencode_cli  # captured before conftest stubs it


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(shell_guard, "BYPASS_FILE", str(tmp_path / "guardians_bypass"))
    monkeypatch.setattr(guard, "startup_auto_update", lambda **_: None)
    monkeypatch.setattr(cli, "ensure_test_files", lambda: None)
    monkeypatch.setenv("GUARDIANS_OUTPUT_DIR", str(tmp_path / "out"))
    for name in ("GUARDIANS_BYPASS", "GUARDIANS_TEST_SIZE", "GUARDIANS_TEST_TOKENS"):
        monkeypatch.delenv(name, raising=False)


def run(monkeypatch, stdin):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin if isinstance(stdin, str) else json.dumps(stdin)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    guard.main()
    return json.loads(out.getvalue())


def before(tool, args, cwd, **extra):
    return {"event": "before", "tool": tool, "input": args, "cwd": str(cwd), **extra}


# --- before ------------------------------------------------------------------


def test_large_read_is_blocked_and_logged(monkeypatch, tmp_path):
    (tmp_path / "big.log").write_text("x")
    monkeypatch.setenv("GUARDIANS_TEST_SIZE", "5000000")
    verdict = run(monkeypatch, before("read", {"path": "big.log"}, tmp_path, model="gpt-5", used_tokens="12"))
    assert "blocked this read" in verdict["block"]
    assert "big.log" in verdict["block"]
    events = (tmp_path / ".got" / "events.jsonl").read_text()
    assert '"client": "opencode"' in events


def test_bounded_small_missing_and_bad_reads_pass(monkeypatch, tmp_path):
    (tmp_path / "big.log").write_text("x")
    (tmp_path / "small.txt").write_text("hi")
    monkeypatch.setenv("GUARDIANS_TEST_SIZE", "5000000")
    assert run(monkeypatch, before("read", {"path": "big.log", "limit": 100}, tmp_path)) == {}
    assert run(monkeypatch, before("read", {"path": "missing.txt"}, tmp_path)) == {}
    assert run(monkeypatch, before("read", {"path": 3}, tmp_path)) == {}
    assert run(monkeypatch, before("read", "not a dict", tmp_path)) == {}
    monkeypatch.delenv("GUARDIANS_TEST_SIZE")
    assert run(monkeypatch, before("read", {"filePath": str(tmp_path / "small.txt")}, tmp_path, used_tokens="x")) == {}


def test_large_webfetch_is_blocked(monkeypatch, tmp_path):
    monkeypatch.setattr(
        shell_guard, "url_head_metadata", lambda url: {"content_length": 50_000_000, "content_type": "text/html"}
    )
    verdict = run(monkeypatch, before("webfetch", {"url": "https://example.com/huge"}, tmp_path))
    assert "blocked this fetch" in verdict["block"]
    assert run(monkeypatch, before("webfetch", {"url": "ftp://x"}, tmp_path)) == {}


def test_shell_dump_and_fetch_are_blocked(monkeypatch, tmp_path):
    (tmp_path / "big.log").write_text("x")
    monkeypatch.setenv("GUARDIANS_TEST_SIZE", "5000000")
    assert "blocked this command" in run(monkeypatch, before("shell", {"command": "cat big.log"}, tmp_path))["block"]
    monkeypatch.setattr(shell_guard, "url_head_metadata", lambda url: {"content_length": 50_000_000})
    verdict = run(monkeypatch, before("bash", {"command": "curl https://example.com/huge"}, tmp_path))
    assert "blocked this command" in verdict["block"]
    assert run(monkeypatch, before("shell", {"command": "echo 'unbalanced"}, tmp_path)) == {}
    assert run(monkeypatch, before("shell", {"command": "ls"}, tmp_path)) == {}
    assert run(monkeypatch, before("grep", {"pattern": "x"}, tmp_path)) == {}


def test_bypass_pause_and_bad_payloads_pass(monkeypatch, tmp_path):
    (tmp_path / "big.log").write_text("x")
    monkeypatch.setenv("GUARDIANS_TEST_SIZE", "5000000")
    payload = before("read", {"path": "big.log"}, tmp_path)
    monkeypatch.setenv("GUARDIANS_BYPASS", "1")
    assert run(monkeypatch, payload) == {}
    monkeypatch.delenv("GUARDIANS_BYPASS")
    pause.set_pause(60)
    assert run(monkeypatch, payload) == {}
    pause.clear_pause()
    assert run(monkeypatch, "not json") == {}
    assert run(monkeypatch, {"event": "other"}) == {}


# --- after -------------------------------------------------------------------


def test_large_output_is_replaced_with_a_summary(monkeypatch, tmp_path):
    text = "".join(f"line {i}\n" for i in range(9000)) + "ERROR: boom\n"
    payload = {"event": "after", "tool": "shell", "text": text, "cwd": str(tmp_path), "exit_code": 2}
    verdict = run(monkeypatch, payload)
    summary = verdict["replace"]
    assert "Guardians of the Token: output capped" in summary
    assert "Exit code: 2" in summary
    assert "ERROR: boom" in summary
    saved = summary.split("Full output: ")[1].split(" (grep")[0]
    assert Path(saved).read_text() == text
    assert '"kind": "output"' in (tmp_path / ".got" / "events.jsonl").read_text()


def test_small_skipped_and_unsaved_outputs(monkeypatch, tmp_path):
    small = {"event": "after", "tool": "shell", "text": "ok", "cwd": str(tmp_path)}
    assert run(monkeypatch, small) == {}
    assert run(monkeypatch, {**small, "tool": "edit"}) == {}
    assert run(monkeypatch, {**small, "text": None}) == {}
    monkeypatch.setenv("GUARDIANS_TEST_TOKENS", "99999")
    monkeypatch.setattr(guard, "_open_full_log", lambda: (None, None))
    verdict = run(monkeypatch, {**small, "tool": "webfetch", "exit_code": "nope"})
    assert "Full output was not saved" in verdict["replace"]
    assert "Exit code" not in verdict["replace"]


# --- installer ---------------------------------------------------------------


def test_strip_jsonc():
    text = '{\n // note\n "a": "x // not a comment, \\"q\\"", /* block */\n "b": [1, 2,],\n}'
    assert json.loads(cli.strip_jsonc(text)) == {"a": 'x // not a comment, "q"', "b": [1, 2]}
    assert cli.strip_jsonc("[1 /* never closed") == "[1 "
    assert json.loads(cli.strip_jsonc("[1, // c\n]")) == [1]
    assert cli.strip_jsonc("[1,") == "[1,"
    assert cli.strip_jsonc("1 // trailing") == "1 "


def test_opencode_config_path_prefers_existing_jsonc(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert cli.opencode_config_path() == tmp_path / "opencode" / "opencode.json"
    (tmp_path / "opencode").mkdir()
    (tmp_path / "opencode" / "opencode.jsonc").write_text("{}")
    assert cli.opencode_config_path() == tmp_path / "opencode" / "opencode.jsonc"


def test_install_opencode_fresh_config():
    path = cli.install_opencode()
    assert path == Path.home() / ".config" / "opencode" / "opencode.json"
    config = json.loads(path.read_text())
    assert config["plugins"] == [{"package": str(cli.OPENCODE_PLUGIN_DIR), "options": {"python": sys.executable}}]
    assert config["mcp"]["servers"]["guardians"] == {
        "type": "local",
        "command": [sys.executable, "-m", cli.MCP_MODULE],
    }
    assert (cli.OPENCODE_PLUGIN_DIR / "package.json").exists()
    assert (cli.OPENCODE_PLUGIN_DIR / "src" / "index.ts").exists()


def test_opencode_plugin_version_matches_package():
    from guardians_of_the_token import __version__

    manifest = json.loads((cli.OPENCODE_PLUGIN_DIR / "package.json").read_text())
    assert manifest["version"] == __version__

def test_install_opencode_merges_jsonc_and_replaces_old_entry():
    config_dir = Path.home() / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    path = config_dir / "opencode.jsonc"
    original = (
        '{\n  // mine\n  "plugins": ["other-plugin", {"package": "/old/site-packages/guardians_of_the_token/opencode/plugin/"},],\n'
        '  "mcp": {"servers": {"mine": {"type": "remote", "url": "https://x"}}}\n}\n'
    )
    path.write_text(original)
    assert cli.install_opencode() == path
    config = json.loads(path.read_text())
    assert config["plugins"][0] == "other-plugin"
    assert len(config["plugins"]) == 2
    assert config["plugins"][1]["package"] == str(cli.OPENCODE_PLUGIN_DIR)
    assert set(config["mcp"]["servers"]) == {"mine", "guardians"}
    assert (config_dir / "opencode.jsonc.bak").read_text() == original

    # A second run changes nothing and keeps no stale backup content.
    before_text = path.read_text()
    cli.install_opencode()
    assert path.read_text() == before_text


def test_install_opencode_resets_malformed_mcp_sections():
    config_dir = Path.home() / ".config" / "opencode"
    config_dir.mkdir(parents=True)
    (config_dir / "opencode.json").write_text(json.dumps({"mcp": {"servers": []}}))
    cli.install_opencode()
    (config_dir / "opencode.json").write_text(json.dumps({"mcp": "bad"}))
    config = json.loads(cli.install_opencode().read_text())
    assert list(config["mcp"]["servers"]) == ["guardians"]


def test_install_opencode_cmd_and_main(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["guardians", "opencode-install"])
    cli.main()
    out = capsys.readouterr().out
    assert "Installed Guardians of the Token for OpenCode" in out


def test_detect_and_install_auto_opencode(monkeypatch, capsys):
    assert "opencode_plugin" not in cli.detect_available_integrations()
    monkeypatch.setattr(cli, "opencode_cli", lambda: "/usr/local/bin/opencode")
    assert "opencode_plugin" in cli.detect_available_integrations()
    monkeypatch.setattr(sys, "argv", ["guardians-install", "--yes"])
    monkeypatch.setattr(cli, "detect_available_integrations", lambda: ["opencode_plugin"])
    cli.install_auto()
    assert "OK OpenCode plugin" in capsys.readouterr().out
    assert cli.opencode_config_path().exists()


def test_doctor_reports_opencode(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(sys, "argv", ["guardians doctor", str(tmp_path)])
    cli.doctor()
    assert "OpenCode plugin: missing" in capsys.readouterr().out
    cli.install_opencode()
    cli.doctor()
    assert "OpenCode plugin: OK" in capsys.readouterr().out
    cli.opencode_config_path().write_text("[]")
    cli.doctor()
    assert "OpenCode plugin: missing" in capsys.readouterr().out


def test_real_opencode_cli_uses_path_lookup(monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}")
    assert REAL_OPENCODE_CLI() == "/bin/opencode"

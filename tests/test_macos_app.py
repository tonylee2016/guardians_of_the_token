import json
import plistlib
import subprocess
import sys

import pytest

from guardians_of_the_token import cli, macos_app, pause

_real_available = macos_app.available  # captured before conftest stubs it


@pytest.fixture
def calls(monkeypatch):
    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(macos_app.subprocess, "run", fake_run)
    return seen


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(macos_app.sys, "platform", "darwin")
    monkeypatch.setattr(macos_app.shutil, "which", lambda name: "/usr/bin/swiftc")


def test_available(monkeypatch):
    monkeypatch.setattr(macos_app.sys, "platform", "darwin")
    monkeypatch.setattr(macos_app.shutil, "which", lambda name: "/usr/bin/swiftc")
    assert _real_available() is True
    monkeypatch.setattr(macos_app.shutil, "which", lambda name: None)
    assert _real_available() is False
    monkeypatch.setattr(macos_app.sys, "platform", "linux")
    assert _real_available() is False


def test_package_version_falls_back(monkeypatch):
    import importlib.metadata

    def boom(name):
        raise importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(importlib.metadata, "version", boom)
    assert macos_app.package_version() == "unknown"


def test_app_status_defaults_to_all_projects_and_reports_pause(tmp_path):
    status = macos_app.app_status()
    assert status["project"] is None and status["projects"] == []
    assert status["paused"] is False and status["pause_remaining"] is None

    pause.set_pause(3600)
    (tmp_path / ".got").mkdir()
    (tmp_path / ".got" / "events.jsonl").write_text(
        json.dumps({"action": "blocked", "estimated_tokens": 500, "estimated_cost": 0.01}) + "\n"
    )
    status = macos_app.app_status(tmp_path)
    assert status["paused"] is True and status["pause_remaining"]
    assert status["tokens_saved"] == 500 and status["saved_operations"] == 1


def test_info_plist_records_python_and_package_path():
    plist = macos_app.info_plist("/opt/py")
    assert plist["GOTPython"] == "/opt/py"
    assert plist["LSUIElement"] is True
    assert (macos_app.Path(plist["GOTPythonPath"]) / "guardians_of_the_token").is_dir()


def test_build_app_needs_swiftc(monkeypatch):
    monkeypatch.setattr(macos_app.shutil, "which", lambda name: None)
    with pytest.raises(RuntimeError, match="Command Line Tools"):
        macos_app.build_app()


def test_build_app_compiles_signs_and_replaces(mac, calls, tmp_path):
    dest = tmp_path / "Apps" / "Guardians.app"
    dest.mkdir(parents=True)
    (dest / "old").write_text("stale")
    assert macos_app.build_app(dest, python="/opt/py") == dest
    assert calls[0][0] == "/usr/bin/swiftc" and str(macos_app.SWIFT_SOURCE) in calls[0]
    assert calls[1][:4] == ["codesign", "--force", "--deep", "--sign"]
    assert not (dest / "old").exists()
    plist = plistlib.loads((dest / "Contents" / "Info.plist").read_bytes())
    assert plist["GOTPython"] == "/opt/py"


def test_build_app_defaults(mac, calls):
    assert macos_app.build_app() == macos_app.app_path()
    assert (macos_app.app_path() / "Contents" / "Info.plist").exists()


def test_install_with_login_item(mac, calls):
    app = macos_app.install()
    agent = plistlib.loads(macos_app.launch_agent_path().read_bytes())
    assert agent["ProgramArguments"] == [str(app / "Contents" / "MacOS" / "Guardians")]
    assert ["launchctl", "load", str(macos_app.launch_agent_path())] in calls


def test_install_without_login_item_opens_app(mac, calls):
    app = macos_app.install(start_at_login=False)
    assert ["open", str(app)] in calls
    assert not macos_app.launch_agent_path().exists()


def test_uninstall(mac, calls):
    assert macos_app.uninstall() is False
    macos_app.install()
    assert macos_app.uninstall() is True
    assert not macos_app.app_path().exists()
    assert not macos_app.launch_agent_path().exists()


def test_main_status(capsys):
    macos_app.main(["status"])
    assert json.loads(capsys.readouterr().out)["paused"] is False


def test_main_install_and_uninstall(monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(macos_app, "install", lambda start_at_login: seen.append(start_at_login) or macos_app.app_path())
    macos_app.main(["install", "--no-login"])
    assert seen == [False]
    assert "installed at" in capsys.readouterr().out

    monkeypatch.setattr(macos_app, "uninstall", lambda: True)
    macos_app.main(["uninstall"])
    assert "removed" in capsys.readouterr().out
    monkeypatch.setattr(macos_app, "uninstall", lambda: False)
    macos_app.main(["uninstall"])
    assert "was not installed" in capsys.readouterr().out


def test_main_install_failure(monkeypatch):
    def fail(start_at_login):
        raise RuntimeError("no swiftc")

    monkeypatch.setattr(macos_app, "install", fail)
    with pytest.raises(SystemExit, match="no swiftc"):
        macos_app.main(["install"])


def test_main_without_action_prints_help(capsys):
    macos_app.main([])
    assert "menubar" in capsys.readouterr().out


# ---------- CLI wiring ----------


def test_detect_offers_menubar_when_available(monkeypatch):
    monkeypatch.setattr(macos_app, "available", lambda: True)
    assert "macos_menubar" in cli.detect_available_integrations()


def _install_auto(monkeypatch, selected, *flags):
    monkeypatch.setattr(cli, "detect_available_integrations", lambda: ["macos_menubar"])
    monkeypatch.setattr(cli, "select_clients_interactive", lambda integrations: selected)
    monkeypatch.setattr(cli, "configure_user_telemetry", lambda enabled: None)
    monkeypatch.setattr(cli, "configure_user_auto_update", lambda enabled: None)
    monkeypatch.setattr(sys, "argv", ["guardians-install", *flags])
    cli.install_auto()


def test_install_auto_builds_menubar(monkeypatch, capsys):
    monkeypatch.setattr(macos_app, "install", lambda: macos_app.app_path())
    _install_auto(monkeypatch, ["macos_menubar"])
    assert "OK macOS menu-bar app" in capsys.readouterr().out


def test_install_auto_reports_menubar_failure(monkeypatch, capsys):
    def fail():
        raise subprocess.CalledProcessError(1, ["swiftc"])

    monkeypatch.setattr(macos_app, "install", fail)
    _install_auto(monkeypatch, ["macos_menubar"])
    assert "Skipped the menu-bar app" in capsys.readouterr().out


def test_install_auto_yes_skips_menubar(monkeypatch, capsys):
    monkeypatch.setattr(macos_app, "install", lambda: pytest.fail("--yes must not build the app"))
    _install_auto(monkeypatch, [], "--yes")
    assert "menu-bar" not in capsys.readouterr().out


def test_main_dispatches_menubar(monkeypatch):
    seen = []
    monkeypatch.setattr(macos_app, "main", lambda argv: seen.append(argv))
    monkeypatch.setattr(sys, "argv", ["guardians", "menubar", "status", "--project", "x"])
    cli.main()
    assert seen == [["status", "--project", "x"]]


def test_privacy_summary_counts_kept_and_flagged_values():
    events = [
        {"kind": "privacy", "action": "blocked", "findings": {"aws_access_key": 2}},
        {"kind": "privacy", "action": "redacted", "findings": {"email": 3, "aws_access_key": 1}},
        {"kind": "privacy", "action": "asked", "findings": {"email": 1}},
        {"kind": "privacy", "action": "logged", "findings": {"ssn": 9}},  # seen, not stopped
        {"kind": "privacy", "action": "blocked"},  # no findings recorded
        {"kind": "file_read", "action": "blocked", "estimated_tokens": 10},
    ]
    summary = macos_app.privacy_summary(events)
    assert summary["kept_private"] == 6
    assert summary["flagged"] == 1
    assert summary["top_kinds"] == [
        {"kind": "email", "count": 4},
        {"kind": "aws_access_key", "count": 3},
    ]
    assert macos_app.privacy_summary([]) == {"kept_private": 0, "flagged": 0, "top_kinds": []}


def test_app_status_includes_privacy(tmp_path):
    (tmp_path / ".got").mkdir()
    (tmp_path / ".got" / "events.jsonl").write_text(
        json.dumps({"kind": "privacy", "action": "redacted", "findings": {"jwt": 2}}) + "\n"
    )
    assert macos_app.app_status(tmp_path)["privacy"]["kept_private"] == 2


def test_all_projects_status_and_selection(tmp_path, monkeypatch):
    from guardians_of_the_token import events

    home = macos_app.Path.home()
    monkeypatch.setenv("CODEX_HOME", str(home))
    a, b, c = (tmp_path / name for name in ("a", "b", "c"))
    events.log_event({"action": "asked", "tool_use_id": "same", "estimated_tokens": 15}, base_dir=a)
    events.log_event({"kind": "privacy", "action": "redacted", "findings": {"key": 1}}, base_dir=a)
    for path, event in [(b, {"action": "loaded", "tool_use_id": "same"}),
                        (c, {"action": "blocked", "estimated_tokens": 20, "estimated_cost": 0.1})]:
        (path / ".got").mkdir(parents=True)
        events.events_path(path).write_text(json.dumps(event))
    (home / ".claude.json").write_text(json.dumps({"projects": {str(a): {}, str(b): {}}}))
    (home / "config.toml").write_text(f'[projects."{c}"]\n')
    status = macos_app.app_status()
    assert [p["tokens_saved"] for p in status["projects"]] == [15, 0, 20]
    assert status["tokens_saved"] == 35 and status["saved_operations"] == 2
    assert status["cost_saved"] == 0.1 and status["privacy"]["kept_private"] == 1
    assert macos_app.app_status(c)["tokens_saved"] == 20
    assert macos_app.app_status(c)["privacy"]["kept_private"] == 0


def test_project_index_ignores_unreadable_logs_and_stale_paths(tmp_path):
    from guardians_of_the_token import events

    events.log_event({}, base_dir=tmp_path)
    index = macos_app.Path.home() / ".got" / "projects"
    (index / "broken").write_bytes(b"\xff")
    (index / "invalid").write_text("/bad\x00path")
    (index / "gone").write_text(str(tmp_path / "gone"))
    events.events_path(tmp_path).write_bytes(b"\xff")
    assert macos_app.app_status()["projects"] == []


def test_shared_inbox_counted_once(monkeypatch, tmp_path):
    from guardians_of_the_token import events

    monkeypatch.setenv("GUARDIANS_INBOX", str(tmp_path))
    for name in ("a", "b"):
        events.log_event({"action": "blocked", "estimated_tokens": 10}, base_dir=tmp_path / name)
    assert macos_app.app_status()["tokens_saved"] == 20

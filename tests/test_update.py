import json
import io
from datetime import datetime, timedelta, timezone

from guardians_of_the_token import update


def test_update_available_skips_major_by_default():
    assert update.update_available("1.1.1", "1.1.2") is True
    assert update.update_available("1.1.1", "2.0.0") is False
    assert update.update_available("1.1.1", "2.0.0", include_major=True) is True


def test_check_due_respects_interval():
    config = {
        "auto_update_interval_hours": 24,
        "last_update_check": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    }

    assert update.check_due(config) is False


def test_set_auto_update_writes_user_config(tmp_path, monkeypatch):
    config_path = tmp_path / ".guardians.json"
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)

    update.set_auto_update(True)

    config = json.loads(config_path.read_text())
    assert config["update_check_enabled"] is True
    assert config["auto_update_enabled"] is True


def test_maybe_auto_update_notifies_without_install(tmp_path, monkeypatch):
    config_path = tmp_path / ".guardians.json"
    config_path.write_text(json.dumps({"update_check_enabled": True, "auto_update_enabled": False}))
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.1.1")
    monkeypatch.setattr(update, "latest_pypi_version", lambda: "1.1.2")

    result = update.maybe_auto_update(force=True)

    assert result.status == "available"
    assert "1.1.1 -> 1.1.2" in result.message


def test_maybe_auto_update_does_not_check_when_auto_update_disabled(tmp_path, monkeypatch):
    config_path = tmp_path / ".guardians.json"
    config_path.write_text(json.dumps({"update_check_enabled": True, "auto_update_enabled": False}))
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.1.1")

    def fail_latest():
        raise AssertionError("should not check PyPI")

    monkeypatch.setattr(update, "latest_pypi_version", fail_latest)

    result = update.maybe_auto_update()

    assert result.status == "disabled"


def test_maybe_auto_update_runs_pip_when_enabled(tmp_path, monkeypatch):
    config_path = tmp_path / ".guardians.json"
    config_path.write_text(json.dumps({"update_check_enabled": True, "auto_update_enabled": True}))
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.1.1")
    monkeypatch.setattr(update, "latest_pypi_version", lambda: "1.1.2")

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    called = []
    monkeypatch.setattr(update, "run_pip_upgrade", lambda: called.append(True) or Result())

    result = update.maybe_auto_update(force=True)

    assert result.status == "updated"
    assert called == [True]
    # Recorded, so a later guardians-install run isn't counted as this upgrade again.
    from guardians_of_the_token import telemetry

    assert json.loads(telemetry.INSTALL_STATE.read_text()) == {"version": "1.1.2"}


def test_startup_auto_update_fails_open(monkeypatch):
    monkeypatch.setattr(update, "maybe_auto_update", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(update, "current_version", lambda: "1.1.1")

    result = update.startup_auto_update()

    assert result.status == "error"
    assert "boom" in result.message


def test_claude_session_start_triggers_startup_update(monkeypatch, capsys):
    from guardians_of_the_token.claude import session_start

    called = []

    monkeypatch.setattr(
        session_start,
        "startup_auto_update",
        lambda **_: called.append(True) or update.UpdateResult("updated", "1.1.0", "1.1.1", "updated"),
    )

    session_start.main()

    assert called == [True]
    assert "updated" in capsys.readouterr().out


def test_codex_pre_hook_triggers_startup_update(monkeypatch):
    from guardians_of_the_token.codex import pre_tool_guard

    called = []
    monkeypatch.setattr(pre_tool_guard, "startup_auto_update", lambda **_: called.append(True))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_name": "Other"})))

    pre_tool_guard.main()

    assert called == [True]


def test_codex_post_hook_triggers_startup_update(monkeypatch):
    from guardians_of_the_token.codex import post_tool_guard

    called = []
    monkeypatch.setattr(post_tool_guard, "startup_auto_update", lambda **_: called.append(True))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"tool_name": "Other"})))

    post_tool_guard.main()

    assert called == [True]


def test_mcp_server_triggers_startup_update(monkeypatch, capsys):
    from guardians_of_the_token import mcp_server

    called = []
    payload = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    monkeypatch.setattr(mcp_server, "startup_auto_update", lambda **_: called.append(True))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload) + "\n"))

    mcp_server.main()

    assert called == [True]
    assert '"serverInfo"' in capsys.readouterr().out


def test_successful_upgrade_reports_upgrade_event(tmp_path, monkeypatch):
    from guardians_of_the_token import telemetry

    config_path = tmp_path / ".guardians.json"
    config_path.write_text(json.dumps({"update_check_enabled": True, "auto_update_enabled": True}))
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.5.0")
    monkeypatch.setattr(update, "latest_pypi_version", lambda: "1.5.1")
    monkeypatch.setattr(update, "check_due", lambda config: True)

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(update, "run_pip_upgrade", lambda: Result())
    reported = []
    monkeypatch.setattr(
        telemetry, "capture_upgrade", lambda old, new, *, trigger, config: reported.append((old, new, trigger))
    )

    assert update.maybe_auto_update().status == "updated"
    assert update.maybe_auto_update(force=True).status == "updated"
    assert reported == [("1.5.0", "1.5.1", "auto"), ("1.5.0", "1.5.1", "manual")]


def test_failed_upgrade_reports_nothing(tmp_path, monkeypatch):
    from guardians_of_the_token import telemetry

    config_path = tmp_path / ".guardians.json"
    config_path.write_text(json.dumps({"auto_update_enabled": True}))
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.5.0")
    monkeypatch.setattr(update, "latest_pypi_version", lambda: "1.5.1")

    class Result:
        returncode = 1
        stdout = ""
        stderr = "ERROR: boom"

    monkeypatch.setattr(update, "run_pip_upgrade", lambda: Result())
    reported = []
    monkeypatch.setattr(telemetry, "capture_upgrade", lambda *a, **k: reported.append(a))

    assert update.maybe_auto_update(force=True).status == "error"
    assert reported == []


def test_startup_auto_update_reports_active_client(monkeypatch):
    from guardians_of_the_token import telemetry

    monkeypatch.setattr(update, "maybe_auto_update", lambda: update.UpdateResult("current", "1.5.1"))
    seen = []
    monkeypatch.setattr(telemetry, "capture_active", lambda client, *, config: seen.append(client))

    update.startup_auto_update(client="codex")
    update.startup_auto_update()

    assert seen == ["codex"]


def test_report_helpers_swallow_telemetry_errors(monkeypatch):
    from guardians_of_the_token import telemetry

    def boom(*args, **kwargs):
        raise RuntimeError("telemetry down")

    monkeypatch.setattr(telemetry, "capture_upgrade", boom)
    monkeypatch.setattr(telemetry, "capture_active", boom)

    update._report_upgrade("1.5.0", "1.5.1", trigger="auto", config={})
    update._report_active("codex")


def test_auto_update_is_on_without_a_user_setting(tmp_path, monkeypatch):
    config_path = tmp_path / ".guardians.json"
    monkeypatch.setattr(update, "user_config_path", lambda: config_path)
    monkeypatch.setattr(update, "current_version", lambda: "1.1.1")
    monkeypatch.setattr(update, "latest_pypi_version", lambda: "1.1.2")

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    monkeypatch.setattr(update, "run_pip_upgrade", lambda: Result())
    monkeypatch.setattr(update, "_report_upgrade", lambda *a, **k: None)

    assert update.maybe_auto_update().status == "updated"


def _detected(monkeypatch, recorded, running):
    from guardians_of_the_token import telemetry

    if recorded is not None:
        telemetry.record_installed_version(recorded)
    monkeypatch.setattr(update, "current_version", lambda: running)
    reported = []
    monkeypatch.setattr(update, "_report_upgrade", lambda old, new, *, trigger, config: reported.append((old, new, trigger)))
    update._report_detected_upgrade()
    return reported, telemetry._installed_version()


def test_detected_upgrade_reports_once_when_a_newer_version_first_runs(monkeypatch):
    reported, recorded = _detected(monkeypatch, "1.6.0", "1.6.2")
    assert reported == [("1.6.0", "1.6.2", "detected")]
    assert recorded == "1.6.2"
    update._report_detected_upgrade()
    assert reported == [("1.6.0", "1.6.2", "detected")]


def test_detected_upgrade_without_a_record_only_records(monkeypatch):
    assert _detected(monkeypatch, None, "1.6.2") == ([], "1.6.2")


def test_detected_upgrade_ignores_an_old_process_after_its_own_upgrade(monkeypatch):
    assert _detected(monkeypatch, "1.6.3", "1.6.2") == ([], "1.6.3")


def test_detected_upgrade_is_fail_open(monkeypatch):
    def boom():
        raise OSError("disk")

    monkeypatch.setattr(update, "current_version", boom)
    update._report_detected_upgrade()


def test_startup_checks_for_a_detected_upgrade(monkeypatch):
    calls = []
    monkeypatch.setattr(update, "_report_detected_upgrade", lambda: calls.append(True))
    monkeypatch.setattr(update, "maybe_auto_update", lambda: update.UpdateResult("current", "1.0.0"))
    update.startup_auto_update()
    assert calls == [True]

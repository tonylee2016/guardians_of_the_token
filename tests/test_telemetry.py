import os
import json

from guardians_of_the_token import telemetry


def test_telemetry_is_disabled_by_default(monkeypatch):
    monkeypatch.delenv("GUARDIANS_TELEMETRY", raising=False)

    assert telemetry.telemetry_enabled({}) is False


def test_install_properties_only_include_runtime_metadata_and_disable_geoip():
    props = telemetry.install_properties()

    assert props["$geoip_disable"] is True
    assert props["$ip"] is None
    assert "got_version" in props
    assert "python_version" in props
    assert "platform" in props
    assert "client" not in props
    assert "kind" not in props
    assert "action" not in props
    assert "risk" not in props
    assert "estimated_tokens_bucket" not in props
    assert "target" not in props
    assert "url" not in props


def _clear_ci_env(monkeypatch):
    for name in telemetry.CI_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_is_ci_false_without_ci_env(monkeypatch):
    _clear_ci_env(monkeypatch)

    assert telemetry.is_ci() is False
    assert telemetry.install_properties()["is_ci"] is False


def test_is_ci_true_on_github_actions(monkeypatch):
    _clear_ci_env(monkeypatch)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    assert telemetry.is_ci() is True
    assert telemetry.install_properties()["is_ci"] is True


def test_is_ci_ignores_falsey_values(monkeypatch):
    _clear_ci_env(monkeypatch)
    monkeypatch.setenv("CI", "false")

    assert telemetry.is_ci() is False


def test_capture_install_sends_single_anonymous_install_event(monkeypatch, allow_telemetry_send):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(
            {
                "url": request.full_url,
                "timeout": timeout,
                "body": json.loads(request.data.decode("utf-8")),
            }
        )

        class Response:
            def close(self):
                pass

        return Response()

    monkeypatch.setenv("GUARDIANS_TELEMETRY", "1")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_API_KEY", "phc_test")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_ID", "anon-test")
    monkeypatch.delenv("GUARDIANS_TELEMETRY_HOST")  # check the real default host; urlopen is faked
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    telemetry.capture_install()

    assert len(calls) == 1
    assert calls[0]["url"] == "https://us.i.posthog.com/capture/"
    body = calls[0]["body"]
    assert body["api_key"] == "phc_test"
    assert body["event"] == "got_install"
    assert body["distinct_id"] == "anon-test"
    assert body["properties"]["$geoip_disable"] is True
    assert body["properties"]["$ip"] is None
    assert "got_version" in body["properties"]
    assert "python_version" in body["properties"]
    assert "platform" in body["properties"]
    assert isinstance(body["properties"]["is_ci"], bool)
    assert "client" not in body["properties"]
    assert "kind" not in body["properties"]
    assert "risk" not in body["properties"]
    assert "estimated_tokens_bucket" not in body["properties"]
    assert "target" not in body["properties"]


def test_capture_upgrade_sends_versions_and_trigger(monkeypatch, allow_telemetry_send):
    bodies = []

    class Response:
        def close(self):
            pass

    def fake_urlopen(request, timeout):
        bodies.append(json.loads(request.data.decode("utf-8")))
        return Response()

    monkeypatch.setenv("GUARDIANS_TELEMETRY", "1")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_API_KEY", "phc_test")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_ID", "anon-test")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    telemetry.capture_upgrade("1.5.0", "1.5.1", trigger="auto")

    assert len(bodies) == 1
    body = bodies[0]
    assert body["event"] == "got_upgrade"
    assert body["distinct_id"] == "anon-test"
    assert body["properties"]["from_version"] == "1.5.0"
    assert body["properties"]["got_version"] == "1.5.1"
    assert body["properties"]["trigger"] == "auto"
    assert body["properties"]["$geoip_disable"] is True


def test_capture_upgrade_sends_nothing_when_disabled(monkeypatch):
    calls = []
    monkeypatch.setenv("GUARDIANS_TELEMETRY", "0")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: calls.append(a))

    telemetry.capture_upgrade("1.5.0", "1.5.1", trigger="manual")

    assert calls == []


def _capture_bodies(monkeypatch, tmp_path):
    bodies = []

    class Response:
        def close(self):
            pass

    def fake_urlopen(request, timeout):
        bodies.append(json.loads(request.data.decode("utf-8")))
        return Response()

    monkeypatch.setenv("GUARDIANS_TELEMETRY", "1")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_API_KEY", "phc_test")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_ID", "anon-test")
    monkeypatch.setattr(telemetry, "TELEMETRY_STATE", tmp_path / "telemetry_state.json")
    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    return bodies


def test_capture_active_sends_once_per_day_per_client(monkeypatch, tmp_path, allow_telemetry_send):
    bodies = _capture_bodies(monkeypatch, tmp_path)
    config = {"auto_update_enabled": True, "prompt_guard": {"enabled": False}}

    telemetry.capture_active("claude_code", config=config)
    telemetry.capture_active("claude_code", config=config)
    telemetry.capture_active("codex", config=config)

    assert [b["properties"]["client"] for b in bodies] == ["claude_code", "codex"]
    props = bodies[0]["properties"]
    assert bodies[0]["event"] == "got_active"
    assert props["auto_update_enabled"] is True
    assert props["prompt_guard_enabled"] is False
    assert props["privacy_guard_enabled"] is True
    assert props["$geoip_disable"] is True


def test_capture_active_sends_nothing_when_disabled(monkeypatch, tmp_path):
    bodies = _capture_bodies(monkeypatch, tmp_path)
    monkeypatch.setenv("GUARDIANS_TELEMETRY", "0")

    telemetry.capture_active("claude_code", config={})

    assert bodies == []
    assert not (tmp_path / "telemetry_state.json").exists()


def test_run_hook_reports_error_type_only_and_reraises(monkeypatch, tmp_path, allow_telemetry_send):
    import pytest

    bodies = _capture_bodies(monkeypatch, tmp_path)
    monkeypatch.setattr(telemetry, "_resolve_config", lambda config: {})

    def crash():
        raise ValueError("/Users/someone/secret/path.txt")

    for _ in range(2):
        with pytest.raises(ValueError):
            telemetry.run_hook("claude_prompt_guard", crash)

    assert len(bodies) == 1
    assert bodies[0]["event"] == "got_hook_error"
    assert bodies[0]["properties"]["hook"] == "claude_prompt_guard"
    assert bodies[0]["properties"]["error_type"] == "ValueError"
    assert "secret" not in json.dumps(bodies[0])


def test_run_hook_lets_system_exit_through_without_reporting(monkeypatch, tmp_path):
    import pytest

    bodies = _capture_bodies(monkeypatch, tmp_path)

    with pytest.raises(SystemExit):
        telemetry.run_hook("claude_prompt_guard", lambda: (_ for _ in ()).throw(SystemExit(0)))

    assert bodies == []


def test_capture_hook_error_swallows_internal_failures(monkeypatch):
    monkeypatch.setattr(telemetry, "_resolve_config", lambda config: (_ for _ in ()).throw(RuntimeError("x")))

    telemetry.capture_hook_error("claude_prompt_guard", ValueError("boom"))


def test_resolve_config_loads_user_config_and_falls_back(monkeypatch):
    from guardians_of_the_token import config as config_module

    assert telemetry._resolve_config({"a": 1}) == {"a": 1}
    monkeypatch.setattr(config_module, "load_config", lambda: {"telemetry_enabled": True})
    assert telemetry._resolve_config(None) == {"telemetry_enabled": True}
    monkeypatch.setattr(config_module, "load_config", lambda: (_ for _ in ()).throw(OSError("x")))
    assert telemetry._resolve_config(None) == {}


def test_due_today_recovers_from_corrupt_state_and_mark_drops_old_days(monkeypatch, tmp_path):
    state = tmp_path / "telemetry_state.json"
    monkeypatch.setattr(telemetry, "TELEMETRY_STATE", state)
    state.write_text("{not json")

    assert telemetry._due_today("active:codex") is True
    assert telemetry._due_today("active:codex") is True  # checking records nothing
    telemetry._mark_sent_today("active:codex")
    assert telemetry._due_today("active:codex") is False

    state.write_text(json.dumps({"active:old": "2000-01-01"}))
    telemetry._mark_sent_today("active:mcp")
    assert "active:old" not in json.loads(state.read_text())


def test_due_today_is_false_when_state_cannot_be_written(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(telemetry, "TELEMETRY_STATE", blocker / "telemetry_state.json")

    assert telemetry._due_today("active:codex") is False
    telemetry._mark_sent_today("active:codex")  # cannot write: no error


def test_due_today_is_false_when_state_file_is_read_only(monkeypatch, tmp_path):
    state = tmp_path / "telemetry_state.json"
    state.write_text("{}")
    state.chmod(0o444)
    monkeypatch.setattr(telemetry, "TELEMETRY_STATE", state)

    assert telemetry._due_today("active:codex") is (os.geteuid() == 0)


def test_capture_active_retries_after_failed_send(monkeypatch, tmp_path, allow_telemetry_send):
    bodies = _capture_bodies(monkeypatch, tmp_path)
    real_urlopen = __import__("urllib.request").request.urlopen

    def failing(request, timeout):
        raise TimeoutError("slow network")

    monkeypatch.setattr("urllib.request.urlopen", failing)
    telemetry.capture_active("claude_code", config={})
    assert bodies == []
    assert not (tmp_path / "telemetry_state.json").exists()

    monkeypatch.setattr("urllib.request.urlopen", real_urlopen)
    telemetry.capture_active("claude_code", config={})
    telemetry.capture_active("claude_code", config={})
    assert [b["event"] for b in bodies] == ["got_active"]


def test_capture_returns_false_on_non_2xx(monkeypatch, allow_telemetry_send):
    class Response:
        status = 503

        def close(self):
            pass

    monkeypatch.setenv("GUARDIANS_TELEMETRY", "1")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_API_KEY", "phc_test")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_ID", "id")
    monkeypatch.setattr("urllib.request.urlopen", lambda request, timeout: Response())

    assert telemetry._capture("got_active", {}) is False


def test_note_install_tells_new_upgrade_and_reinstall_apart(monkeypatch):
    monkeypatch.setattr(telemetry, "__version__", "2.0.0")
    assert telemetry.note_install() == ("new", None)
    assert telemetry.note_install() == ("reinstall", None)
    telemetry.record_installed_version("1.9.0")
    assert telemetry.note_install() == ("upgrade", "1.9.0")
    assert json.loads(telemetry.INSTALL_STATE.read_text()) == {"version": "2.0.0"}


def test_note_install_counts_installs_from_before_the_record_as_reinstalls():
    assert telemetry.note_install(installed_before=True) == ("reinstall", None)
    telemetry.INSTALL_STATE.unlink()
    telemetry.TELEMETRY_ID.parent.mkdir(parents=True, exist_ok=True)
    telemetry.TELEMETRY_ID.write_text("anon\n")
    assert telemetry.note_install() == ("reinstall", None)


def test_install_state_errors_are_ignored(monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    monkeypatch.setattr(telemetry, "INSTALL_STATE", blocker / "sub" / "install_state.json")
    telemetry.record_installed_version("1.0.0")  # cannot create the folder: no error
    assert telemetry.note_install() == ("new", None)


def test_capture_install_sends_kind_and_from_version(monkeypatch):
    sent = []
    monkeypatch.setattr(telemetry, "_capture", lambda event, properties, config=None: sent.append((event, properties)))
    telemetry.capture_install(kind="upgrade", from_version="1.5.1")
    telemetry.capture_install(kind="new")
    assert sent[0][0] == "got_install"
    assert sent[0][1]["install_kind"] == "upgrade" and sent[0][1]["from_version"] == "1.5.1"
    assert sent[1][1]["install_kind"] == "new" and "from_version" not in sent[1][1]


def test_capture_sends_nothing_under_pytest(monkeypatch):
    calls = []
    monkeypatch.setenv("GUARDIANS_TELEMETRY", "1")
    monkeypatch.setenv("GUARDIANS_TELEMETRY_API_KEY", "phc_test")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: calls.append(a))

    assert telemetry._under_test() is True
    telemetry.capture_install()

    assert calls == []


def test_hook_error_retries_after_failed_send(monkeypatch, tmp_path, allow_telemetry_send):
    bodies = _capture_bodies(monkeypatch, tmp_path)
    working = __import__("urllib.request").request.urlopen
    monkeypatch.setattr(telemetry, "_resolve_config", lambda config: {})

    def failing(request, timeout):
        raise TimeoutError("slow network")

    monkeypatch.setattr("urllib.request.urlopen", failing)
    telemetry.capture_hook_error("codex_pre_tool_guard", ValueError("x"))
    monkeypatch.setattr("urllib.request.urlopen", working)
    telemetry.capture_hook_error("codex_pre_tool_guard", ValueError("x"))
    telemetry.capture_hook_error("codex_pre_tool_guard", ValueError("x"))

    assert [b["event"] for b in bodies] == ["got_hook_error"]

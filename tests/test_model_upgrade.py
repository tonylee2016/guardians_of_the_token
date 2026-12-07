import json
from datetime import datetime, timedelta, timezone

import pytest

from guardians_of_the_token import cli, model_upgrade
from guardians_of_the_token.claude import session_start
from guardians_of_the_token.model_upgrade import startup_notice as real_startup_notice
from guardians_of_the_token.update import user_config_path

NEW = "granite-embedding-30m-english"
OLD = "all-MiniLM-L6-v2"


def write_config(data):
    user_config_path().write_text(json.dumps(data))


def read_config():
    return json.loads(user_config_path().read_text())


@pytest.fixture
def granite(monkeypatch):
    """Control whether granite is on disk; downloads just flip it to present."""
    state = {"present": False, "downloads": []}
    monkeypatch.setattr(model_upgrade, "is_available", lambda name: state["present"] and name == NEW)

    def download(name):
        state["downloads"].append(name)
        state["present"] = True

    monkeypatch.setattr(model_upgrade, "ensure_model", download)
    monkeypatch.setattr(model_upgrade.switch, "__defaults__", (download,))
    return state


@pytest.mark.parametrize(
    "config, present, expected",
    [
        ({}, False, True),                                             # upgraded install, granite missing
        ({}, True, False),                                             # fresh install on granite
        ({"prompt_guard": {"embedding_model": OLD}}, True, True),      # pinned MiniLM, never asked
        ({"prompt_guard": {"embedding_model": OLD, "embedding_model_decided": NEW}}, False, False),
        ({"prompt_guard": {"embedding_model": "custom-model"}}, False, False),
        ({"prompt_guard": "broken"}, False, True),
    ],
)
def test_needs_decision(granite, config, present, expected):
    granite["present"] = present
    assert model_upgrade.needs_decision(config) is expected


def test_needs_decision_reads_user_config(granite):
    write_config({"prompt_guard": {"embedding_model_decided": NEW}})
    assert model_upgrade.needs_decision() is False


def test_switch_rewrites_config_and_drops_minilm_threshold(granite):
    write_config({"prompt_guard": {"embedding_model": OLD, "very_low_similarity": 0.12,
                                   "embedding_model_notice_at": "x"}, "other": 1})
    changes = model_upgrade.switch()
    section = read_config()["prompt_guard"]
    assert granite["downloads"] == [NEW]
    assert section == {"embedding_model": NEW, "embedding_model_decided": NEW}
    assert read_config()["other"] == 1
    assert any("removed very_low_similarity 0.12" in c for c in changes)


@pytest.mark.parametrize("threshold, kept", [(0.7, True), ("junk", False), (None, False)])
def test_switch_threshold_handling(granite, threshold, kept):
    write_config({"prompt_guard": {"very_low_similarity": threshold}} if threshold is not None else {"prompt_guard": []})
    model_upgrade.switch()
    assert ("very_low_similarity" in read_config()["prompt_guard"]) is kept


def test_keep_legacy_pins_minilm(granite):
    model_upgrade.keep_legacy()
    assert read_config()["prompt_guard"] == {"embedding_model": OLD, "embedding_model_decided": NEW}
    assert model_upgrade.needs_decision() is False


def test_offer_does_nothing_when_decided(granite):
    granite["present"] = True
    assert model_upgrade.offer(interactive=True, ask=pytest.fail) is None


def test_offer_non_interactive_prints_hint(granite):
    lines = []
    assert model_upgrade.offer(interactive=False, out=lines.append) == "hint"
    assert "--switch-model" in lines[0]


def test_offer_detects_tty(granite, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert model_upgrade.offer(out=lambda _l: None) == "hint"


@pytest.mark.parametrize("answer, result", [("", "switched"), ("Y", "switched"), ("n", "kept")])
def test_offer_applies_answer(granite, answer, result):
    lines = []
    assert model_upgrade.offer(interactive=True, ask=lambda _q: answer, out=lines.append) == result
    expected = NEW if result == "switched" else OLD
    assert read_config()["prompt_guard"]["embedding_model"] == expected


def test_offer_eof_keeps_minilm(granite):
    def eof(_q):
        raise EOFError

    assert model_upgrade.offer(interactive=True, ask=eof, out=lambda _l: None) == "kept"


def test_offer_download_failure_leaves_config(granite, monkeypatch):
    def offline(_name):
        raise OSError("offline")

    monkeypatch.setattr(model_upgrade.switch, "__defaults__", (offline,))
    lines = []
    assert model_upgrade.offer(interactive=True, ask=lambda _q: "y", out=lines.append) == "failed"
    assert "offline" in lines[-1]
    assert not user_config_path().exists()


def test_startup_notice_once_a_day(granite):
    now = datetime(2026, 12, 6, tzinfo=timezone.utc)
    assert "--switch-model" in real_startup_notice(now)
    assert real_startup_notice(now + timedelta(hours=1)) == ""
    assert "--switch-model" in real_startup_notice(now + timedelta(hours=25))


def test_startup_notice_silent_when_decided_or_broken(granite, monkeypatch):
    granite["present"] = True
    assert real_startup_notice() == ""
    granite["present"] = False
    write_config({"prompt_guard": {"embedding_model_notice_at": "not a date"}})
    assert real_startup_notice() != ""
    monkeypatch.setattr(model_upgrade, "_read_user_config", lambda: 1 / 0)
    assert real_startup_notice() == ""


def test_main_yes_and_ask(granite, monkeypatch, capsys):
    model_upgrade.main(["--yes"])
    assert f"OK prompt guard now uses {NEW}" in capsys.readouterr().out
    called = []
    monkeypatch.setattr(model_upgrade, "offer", lambda: called.append(1))
    model_upgrade.main([])
    assert called == [1]


# ---------- wiring ----------


def test_update_switch_model_flag(granite, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["guardians-update", "--switch-model"])
    cli.update_cmd()
    assert read_config()["prompt_guard"]["embedding_model"] == NEW


def test_offer_after_update_runs_new_code_in_child(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.subprocess, "run", lambda cmd, check: calls.append(cmd))
    cli._offer_model_upgrade(just_updated=True, interactive=None)
    assert calls and calls[0][1:] == ["-m", "guardians_of_the_token.model_upgrade"]


def test_offer_without_update_runs_in_process(monkeypatch):
    seen = []
    monkeypatch.setattr(model_upgrade, "offer", lambda interactive: seen.append(interactive))
    cli._offer_model_upgrade(just_updated=True, interactive=False)
    assert seen == [False]


def test_offer_errors_do_not_fail_update(monkeypatch, capsys):
    def boom(interactive):
        raise RuntimeError("bad")

    monkeypatch.setattr(model_upgrade, "offer", boom)
    cli._offer_model_upgrade(just_updated=False, interactive=None)
    assert "Could not check the prompt-guard model: bad" in capsys.readouterr().out


def test_session_start_includes_model_notice(monkeypatch):
    monkeypatch.setattr(model_upgrade, "startup_notice", lambda: "switch note")
    assert session_start._model_notice() == "switch note"

    def boom():
        raise RuntimeError

    monkeypatch.setattr(model_upgrade, "startup_notice", boom)
    assert session_start._model_notice() == ""

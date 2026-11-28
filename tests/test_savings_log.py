"""Fail-open guards, the savings log (Bash shrinks, prompt answers) and the report built on it."""

import io
import json
import sys

import pytest

from guardians_of_the_token import events
from guardians_of_the_token.claude import cap_output, post_tool_guard
from guardians_of_the_token.claude import pre_tool_guard as claude_guard
from guardians_of_the_token.report import format_report, report_data


@pytest.fixture(autouse=True)
def _no_bypass(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_guard, "BYPASS_FILE", str(tmp_path / "guardians_bypass"))
    monkeypatch.delenv("GUARDIANS_BYPASS", raising=False)
    monkeypatch.delenv("GUARDIANS_TEST_SIZE", raising=False)
    monkeypatch.delenv("GUARDIANS_INBOX", raising=False)


def run_main(module, monkeypatch, stdin):
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin if isinstance(stdin, str) else json.dumps(stdin)))
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = 0
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code or 0
    return code, out.getvalue(), err.getvalue()


def read_log(base):
    return events.read_events(base)


# ---------- pre_tool_guard fails open ----------


def test_pre_tool_guard_internal_error_allows_quietly(monkeypatch, tmp_path):
    def boom(cwd):
        raise RuntimeError("bug in GOT")

    monkeypatch.setattr(claude_guard, "load_config", boom)
    payload = {"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": str(tmp_path)}
    assert run_main(claude_guard, monkeypatch, payload) == (0, "", "")


def test_pre_tool_guard_ask_records_tool_use_id(monkeypatch, tmp_path):
    big = tmp_path / "big.log"
    big.write_text("x")
    monkeypatch.setenv("GUARDIANS_TEST_SIZE", "5000000")
    payload = {
        "tool_name": "Read",
        "tool_input": {"file_path": str(big)},
        "cwd": str(tmp_path),
        "tool_use_id": "toolu_1",
    }
    code, out, _ = run_main(claude_guard, monkeypatch, payload)
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"
    [asked] = read_log(tmp_path)
    assert asked["action"] == "asked"
    assert asked["tool_use_id"] == "toolu_1"


# ---------- post_tool_guard records a Yes ----------


def _log(base, *items):
    got = base / ".got"
    got.mkdir(exist_ok=True)
    with (got / "events.jsonl").open("a") as f:
        for item in items:
            f.write((item if isinstance(item, str) else json.dumps(item)) + "\n")


ASK = {
    "client": "claude",
    "kind": "file",
    "target": "/big.log",
    "action": "asked",
    "estimated_tokens": 300_000,
    "estimated_cost": 0.9,
    "tool_use_id": "toolu_1",
}


def _read_result(tmp_path, tool_use_id="toolu_1"):
    return {
        "tool_name": "Read",
        "tool_use_id": tool_use_id,
        "tool_response": "x" * 400_000,
        "cwd": str(tmp_path),
    }


def test_post_tool_read_after_ask_logs_loaded(monkeypatch, tmp_path):
    _log(tmp_path, ASK, "not json")
    assert run_main(post_tool_guard, monkeypatch, _read_result(tmp_path))[0] == 0
    loaded = read_log(tmp_path)[-1]
    assert loaded["action"] == "loaded"
    assert loaded["tool_use_id"] == "toolu_1"
    assert loaded["estimated_tokens"] == 300_000


def test_post_tool_read_without_ask_logs_nothing_and_is_never_flagged(monkeypatch, tmp_path):
    _log(tmp_path, ASK)
    code, _, err = run_main(post_tool_guard, monkeypatch, _read_result(tmp_path, "toolu_other"))
    assert (code, err) == (0, "")
    assert len(read_log(tmp_path)) == 1


def test_post_tool_read_without_id_or_log(monkeypatch, tmp_path):
    assert run_main(post_tool_guard, monkeypatch, _read_result(tmp_path, ""))[0] == 0
    assert run_main(post_tool_guard, monkeypatch, _read_result(tmp_path))[0] == 0
    assert read_log(tmp_path) == []


def test_post_tool_read_error_fails_open(monkeypatch, tmp_path):
    def boom(payload):
        raise RuntimeError("bug in GOT")

    monkeypatch.setattr(post_tool_guard, "record_loaded", boom)
    assert run_main(post_tool_guard, monkeypatch, _read_result(tmp_path)) == (0, "", "")


# ---------- cap_output ----------


class _Std:
    def __init__(self, data=b""):
        self.buffer = io.BytesIO(data)


def _run_cap(monkeypatch, cwd, data, tmp_path):
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("GUARDIANS_OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(sys, "stdin", _Std(data + cap_output.EXIT_MARK + b"3\n"))
    out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as exc:
        cap_output.main()
    assert exc.value.code == 3  # the command's own exit code survives
    out.flush()
    return out.buffer.getvalue()


def test_cap_output_small_output_logs_nothing(monkeypatch, tmp_path):
    assert _run_cap(monkeypatch, tmp_path, b"hello\n", tmp_path) == b"hello\n"
    assert read_log(tmp_path) == []


def test_cap_output_logs_compaction_in_nearest_project(monkeypatch, tmp_path):
    _log(tmp_path, {"action": "noop"})
    sub = tmp_path / "pkg"
    sub.mkdir()
    out = _run_cap(monkeypatch, sub, b"line\n" * 80_000, tmp_path)
    compacted = read_log(tmp_path)[-1]
    assert compacted["action"] == "compacted"
    assert compacted["kind"] == "bash"
    assert compacted["raw_tokens"] == 100_000
    assert compacted["kept_tokens"] == len(out) // 4
    assert compacted["estimated_tokens"] == (400_000 - len(out)) // 4


def test_cap_output_logging_failure_keeps_output(monkeypatch, tmp_path):
    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr("guardians_of_the_token.config.load_config", boom)
    out = _run_cap(monkeypatch, tmp_path, b"y\n" * 50_000, tmp_path)
    assert b"Guardians of the Token" in out
    assert read_log(tmp_path) == []


@pytest.mark.parametrize("broken", ["add", "render"])
def test_cap_output_broken_summary_falls_back_to_raw(monkeypatch, tmp_path, broken):
    def boom(*args, **kwargs):
        raise RuntimeError("summary bug")

    monkeypatch.setattr(cap_output.Digest, broken, boom)
    out = _run_cap(monkeypatch, tmp_path, b"z\n" * 50_000, tmp_path)
    assert out.startswith(b"z\n" * 1_000)
    assert b"output cut at 16,000 chars. Full output: " in out


def test_cap_output_fallback_without_full_log():
    out = cap_output._fallback(b"abc", None)
    assert out.startswith(b"abc")
    assert b"Full output" not in out


# ---------- events / report ----------


def test_find_project_dir(tmp_path):
    assert events.find_project_dir(tmp_path) is None
    _log(tmp_path, {"action": "noop"})
    assert events.find_project_dir(tmp_path / "a" / "b") == tmp_path


def test_report_counts_shrinks_and_declined_prompts(tmp_path):
    _log(
        tmp_path,
        ASK,
        {**ASK, "tool_use_id": "toolu_2", "estimated_tokens": 50_000, "estimated_cost": 0.15},
        {**ASK, "tool_use_id": None},  # asked before ids were tracked: not counted either way
        {**ASK, "action": "loaded"},
        {"action": "compacted", "kind": "bash", "client": "claude", "estimated_tokens": 92_000},
        {"action": "blocked", "kind": "url", "client": "claude", "estimated_tokens": 1_000},
    )
    data = report_data(tmp_path)
    assert data["prompts"] == {"asked": 3, "loaded": 1, "declined": 1}
    assert data["bash_compacted"] == 92_000
    assert data["blocked_operations"] == 3
    assert data["tokens_saved"] == 50_000 + 92_000 + 1_000
    text = format_report(data)
    assert "Prompts: 3 asked · 1 loaded · 1 declined" in text
    assert "Bash output kept out of context: ~92,000 tokens" in text


def test_format_report_handles_old_data_shape():
    text = format_report(
        {"blocked_operations": 0, "tokens_saved": 0, "cost_saved": 0, "by_client": {}, "top_targets": []}
    )
    assert "Prompts: 0 asked · 0 loaded · 0 declined" in text

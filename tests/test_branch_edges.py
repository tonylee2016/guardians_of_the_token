"""Edge-case branches the main suites skip: empty inputs, early loop exits, and
fallbacks. Also guards hook start-up time by checking that the hot hooks do not
import heavy modules at load time."""

import io
import json
import subprocess
import sys

import pytest

from guardians_of_the_token import cli, config, estimate, mcp_server, state, transcript
from guardians_of_the_token.claude import cap_output
from guardians_of_the_token.claude import pre_tool_guard as claude_pre
from guardians_of_the_token.codex import pre_tool_guard as codex_pre


# --- start-up cost ----------------------------------------------------------

HEAVY = ("numpy", "onnxruntime", "tokenizers", "urllib.request", "http.client")


@pytest.mark.parametrize(
    "module",
    [
        "guardians_of_the_token.claude.pre_tool_guard",
        "guardians_of_the_token.claude.prompt_guard",
        "guardians_of_the_token.claude.post_tool_guard",
        "guardians_of_the_token.claude.cap_output",
        "guardians_of_the_token.claude.session_start",
        "guardians_of_the_token.codex.pre_tool_guard",
    ],
)
def test_hooks_do_not_import_heavy_modules_at_load(module):
    code = f"import sys, {module}; print([m for m in {HEAVY!r} if m in sys.modules])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]", f"{module} loads {out.strip()} at import; import it lazily"


# --- helpers ----------------------------------------------------------------


def _transcript(tmp_path, *entries):
    path = tmp_path / "t.jsonl"
    # The guards skip the first line (it may be a partial line from a tail read).
    path.write_text("partial\n" + "".join(json.dumps(e) + "\n" for e in entries))
    return str(path)


def _cap_main(monkeypatch, data: bytes):
    out = io.BytesIO()
    monkeypatch.setattr(cap_output.sys, "stdin", type("S", (), {"buffer": io.BytesIO(data)})())
    monkeypatch.setattr(cap_output.sys, "stdout", type("S", (), {"buffer": out})())
    with pytest.raises(SystemExit) as exc:
        cap_output.main()
    return exc.value.code, out.getvalue()


# --- cap_output ---------------------------------------------------------------


def test_digest_render_short_output_omits_first_lines():
    d = cap_output.Digest()
    for line in (b"a\n", b"b\n"):
        d.add(line)
    rendered = d.render(4, 0, None)
    assert "First lines:" not in rendered
    assert "Last 20 lines:" not in rendered


def test_exit_marker_on_same_line_as_output(monkeypatch, tmp_path):
    monkeypatch.setenv("GUARDIANS_OUTPUT_DIR", str(tmp_path))
    code, out = _cap_main(monkeypatch, b"done" + cap_output.EXIT_MARK + b"3\n")
    assert code == 3
    assert out == b"done"


def test_small_output_without_full_log(monkeypatch):
    monkeypatch.setattr(cap_output, "_open_full_log", lambda: (None, None))
    code, out = _cap_main(monkeypatch, b"hi\n")
    assert (code, out) == (0, b"hi\n")


# --- transcript usage parsing -------------------------------------------------


def test_claude_guard_ignores_assistant_turn_without_usage(tmp_path):
    path = _transcript(
        tmp_path,
        {"type": "assistant", "message": {"model": "m1", "usage": {"input_tokens": 7}}},
        {"type": "assistant", "message": {"model": "m2", "usage": {}}},
    )
    assert claude_pre.detect_model_and_usage(path) == ("m2", 7)


def test_codex_guard_ignores_non_dict_usage(tmp_path):
    path = _transcript(
        tmp_path,
        {"type": "assistant", "message": {"model": "m1", "usage": {"output_tokens": 5}}},
        {"type": "assistant", "message": {"model": "m2", "usage": "n/a"}},
    )
    assert codex_pre.detect_model_and_usage(path) == ("m2", 5)


def test_codex_context_prefers_transcript_model(tmp_path):
    path = _transcript(tmp_path, {"type": "assistant", "message": {"model": "gpt-5", "usage": {}}})
    ctx = codex_pre.context_from_payload({"cwd": str(tmp_path), "transcript_path": path, "model": "other"})
    assert ctx[3] == "gpt-5"  # (used_tokens, window, warn_tokens, model_label, config)


def test_live_context_tokens_keeps_last_nonzero_turn():
    text = "\n".join(
        json.dumps(e)
        for e in (
            {"type": "assistant", "message": {"usage": {"input_tokens": 40}}},
            {"type": "assistant", "message": {"usage": {"input_tokens": 0}}},
        )
    )
    assert transcript._live_context_tokens(text) == 40


# --- state --------------------------------------------------------------------


def test_build_state_skips_incomplete_entries(tmp_path):
    long_text = "x" * 400
    path = _transcript(
        tmp_path,
        {"type": "system", "content": "ignored"},
        {"type": "user", "message": {"role": "user", "content": "   "}},
        {"type": "user", "message": {"role": "user", "content": "real prompt"}},
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": long_text},
                    {"type": "tool_use", "name": "Edit", "input": "not-a-dict"},
                    {"type": "tool_use", "name": "Edit", "input": {}},
                    {"type": "tool_use", "name": "Bash", "input": {}},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "r.py"}},
                    {"type": "tool_use", "name": "Write", "input": {"file_path": "a.py"}},
                    {"type": "tool_use", "name": "Write", "input": {"file_path": "a.py"}},
                ]
            },
        },
    )
    st = state.build_state(
        path, trigger="manual", base_dir=tmp_path, live_tokens=None, context_pct=None, settings={}
    )
    data = st.__dict__
    assert data["files"] == ["a.py"]
    assert data["commands"] == []


def test_dedupe_recent_first_drops_blanks_and_duplicates():
    assert state._dedupe_recent_first(["a", "", "b", "a"], 5) == ["a", "b"]


# --- config / estimate --------------------------------------------------------


def test_matches_any_path_tries_every_pattern():
    assert config.matches_any_path("src/app.py", ["*.txt", "*.py"])
    assert not config.matches_any_path("src/app.py", ["*.txt", "*.md"])


def test_estimate_file_gray_zone_without_sample(tmp_path, monkeypatch):
    f = tmp_path / "notes.txt"
    f.write_text("a" * 1000)
    monkeypatch.setattr(estimate, "_sample_ratio", lambda path, ratio, n: (ratio, False))
    stage1 = estimate._base_ratio_for_extension(str(f)) * 1000
    result = estimate.estimate_file(str(f), context_window=int(stage1 * 4), warn_pct=25)
    assert result["method"] == "size+extension"
    assert result["confidence"] == "medium"


def test_url_ratio_falls_back_to_extension_for_unknown_content_type():
    ratio, source = estimate._base_ratio_for_url("https://x.test/data.json", "application/x-custom")
    assert source == "url-extension"
    assert ratio == estimate._base_ratio_for_extension(".json")


# --- mcp_server ---------------------------------------------------------------


def test_file_head_and_chunk_on_short_file(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    f = tmp_path / "short.txt"
    f.write_text("one\ntwo\n")
    assert mcp_server.got_file_head({"path": str(f), "lines": 50}) == "1\tone\n2\ttwo"
    summary = mcp_server.got_file_chunk_summary({"path": str(f), "start_line": 2, "line_count": 50})
    assert "two" in summary and "one" not in summary


def test_mcp_main_sends_nothing_for_notifications(monkeypatch, capsys):
    monkeypatch.setattr(mcp_server, "startup_auto_update", lambda **_: None)
    note = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
    monkeypatch.setattr(mcp_server.sys, "stdin", io.StringIO(note + "\n"))
    mcp_server.main()
    assert capsys.readouterr().out == ""


# --- cli ----------------------------------------------------------------------


def test_workspace_parser_without_global_flag():
    parser = cli.workspace_parser("x")
    with pytest.raises(SystemExit):
        parser.parse_args(["--global"])


@pytest.mark.parametrize("header", ["[features]  # codex flags", "  [features]"])
def test_enable_hooks_under_commented_or_indented_features_header(header):
    result = cli.enable_codex_hooks_config(f'{header}\nother = true\n')
    lines = result.splitlines()
    assert lines[lines.index(header) + 1] == "hooks = true"
    assert result.count("[features]") == 1


def test_enable_hooks_ignores_features_mentioned_in_a_comment():
    result = cli.enable_codex_hooks_config("# see [features] docs\n")
    assert "[features]\nhooks = true" in result


def test_detect_available_clients_with_empty_home(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.Path, "home", classmethod(lambda cls: tmp_path))
    assert cli.detect_available_clients() == []


def test_render_tty_selector_without_message(capsys):
    cli.render_tty_selector(["claude_code_plugin"], [], 0)
    out = capsys.readouterr().out
    assert out.rstrip().endswith(cli.color(cli.client_descriptions()["claude_code_plugin"], "dim"))


def test_preflight_safe_file_prints_one_line(monkeypatch, capsys, tmp_path):
    small = tmp_path / "small.txt"
    small.write_text("hello")
    monkeypatch.setattr(sys, "argv", ["preflight", str(small)])
    cli.preflight()
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and out[0].startswith("safe: ~")


def test_doctor_without_update_message(monkeypatch, capsys, tmp_path):
    from guardians_of_the_token import update

    monkeypatch.setattr(update, "maybe_auto_update", lambda **_: update.UpdateResult("current", "1.0", None, ""))
    monkeypatch.setattr(sys, "argv", ["doctor", str(tmp_path)])
    cli.doctor()
    assert "Updates:" not in capsys.readouterr().out

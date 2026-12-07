"""The privacy guard inside the Claude/Codex hooks, cap_output, and the CLI."""

import io
import json
import sys

import pytest

from guardians_of_the_token import cli, ner
from guardians_of_the_token.claude import cap_output, privacy_guard, prompt_guard
from guardians_of_the_token.claude import pre_tool_guard as claude_guard
from guardians_of_the_token.codex import pre_tool_guard as codex_guard

AWS = "AKIA" + "Z7QW3RTYUIOP4XYZ"
GH = "ghp" + "_aB3dE5fG7hI9jK1lM3nO5pQ7rS9tU1vW3xY5"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_guard, "BYPASS_FILE", str(tmp_path / "bypass"))
    monkeypatch.setattr(codex_guard, "BYPASS_FILE", str(tmp_path / "bypass"))
    monkeypatch.setattr(codex_guard, "startup_auto_update", lambda **_: None)
    monkeypatch.delenv("GUARDIANS_BYPASS", raising=False)
    monkeypatch.delenv("GUARDIANS_TEST_SIZE", raising=False)
    monkeypatch.setenv("GUARDIANS_CONFIG", str(tmp_path / "no-config.json"))


def set_privacy(tmp_path, monkeypatch, **settings):
    path = tmp_path / "got-config.json"
    path.write_text(json.dumps({"privacy_guard": settings}))
    monkeypatch.setenv("GUARDIANS_CONFIG", str(path))


def config(**settings):
    return {"privacy_guard": {"enabled": True, **settings}}


def events(tmp_path):
    path = tmp_path / ".got" / "events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def run_main(module, monkeypatch, payload):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    code = 0
    try:
        module.main()
    except SystemExit as exc:
        code = exc.code or 0
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def secret_file(tmp_path):
    path = tmp_path / ".env"
    path.write_text(f"AWS_ACCESS_KEY_ID={AWS}\nOTHER=1\n")
    return path


# ----- privacy_guard decisions -----


def test_evaluate_prompt():
    prompt = f"use key {AWS} please"
    assert privacy_guard.evaluate_prompt(prompt, config(enabled=False))["reason"] == "disabled"
    assert privacy_guard.evaluate_prompt(prompt, config(prompt_action="off"))["reason"] == "disabled"
    assert privacy_guard.evaluate_prompt("GOT_UNBLOCK " + prompt, config())["reason"] == "unblock-prefix"
    custom = {**config(), "prompt_guard": {"unblock_prefix": "SEND"}}
    assert privacy_guard.evaluate_prompt("SEND " + prompt, custom)["reason"] == "unblock-prefix"
    assert privacy_guard.evaluate_prompt("hello", config())["reason"] == "clean"
    blocked = privacy_guard.evaluate_prompt(prompt, config())
    assert blocked["action"] == "blocked" and blocked["counts"] == {"aws_access_key": 1}
    reason = privacy_guard.prompt_block_reason(blocked)
    assert "aws_access_key (line 1)" in reason and AWS not in reason and "GOT_UNBLOCK" in reason
    logged = privacy_guard.evaluate_prompt(prompt, config(prompt_action="log"))
    assert (logged["action"], logged["reason"]) == ("allowed", "privacy-logged")


def test_evaluate_read(tmp_path, secret_file):
    assert privacy_guard.evaluate_read(str(secret_file), config(read_action="off")) is None
    assert privacy_guard.evaluate_read(str(secret_file), config(ignore_paths=["*.env", ".env"])) is None
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00" + AWS.encode())
    assert privacy_guard.evaluate_read(str(binary), config()) is None
    clean = tmp_path / "clean.txt"
    clean.write_text("nothing here")
    assert privacy_guard.evaluate_read(str(clean), config()) is None
    assert privacy_guard.evaluate_read(str(secret_file), config())["action"] == "redact"
    decision = privacy_guard.evaluate_read(str(secret_file), config(read_action="ask"))
    assert decision["action"] == "ask" and decision["counts"] == {"aws_access_key": 1}
    reason, context = privacy_guard.read_ask_reason(str(secret_file), decision)
    assert ".env" in reason and AWS not in reason + context


def test_write_redacted_copy(tmp_path, secret_file, monkeypatch):
    decision = privacy_guard.evaluate_read(str(secret_file), config(read_action="redact"))
    path = privacy_guard.write_redacted_copy(str(secret_file), decision)
    text = open(path).read()
    assert AWS not in text and "[GOT_REDACTED:aws_access_key#1]" in text
    blocker = tmp_path / "blocker"
    blocker.write_text("")
    monkeypatch.setattr(privacy_guard, "REDACTED_DIR", blocker / "sub")
    assert privacy_guard.write_redacted_copy(str(secret_file), decision) is None


def test_redact_output():
    data = f"key {AWS}\n".encode()
    assert privacy_guard.redact_output(data, config(bash_action="off")) == (data, {})
    assert privacy_guard.redact_output(b"", config()) == (b"", {})
    assert privacy_guard.redact_output(b"clean\n", config()) == (b"clean\n", {})
    out, found = privacy_guard.redact_output(data, config(bash_action="log"))
    assert out is data and found == {"aws_access_key": 1}
    out, found = privacy_guard.redact_output(data, config())
    assert AWS.encode() not in out and found == {"aws_access_key": 1}


# ----- Claude PreToolUse Read -----


def read_payload(path, tmp_path, mode="default"):
    return {
        "tool_name": "Read",
        "tool_input": {"file_path": str(path)},
        "cwd": str(tmp_path),
        "permission_mode": mode,
    }


def test_read_with_secret_asks(tmp_path, secret_file, monkeypatch):
    set_privacy(tmp_path, monkeypatch, read_action="ask")
    code, out, _ = run_main(claude_guard, monkeypatch, read_payload(secret_file, tmp_path))
    decision = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and decision["permissionDecision"] == "ask"
    assert "aws_access_key" in decision["permissionDecisionReason"]
    assert AWS not in out
    event = events(tmp_path)[-1]
    assert (event["kind"], event["action"], event["findings"]) == ("privacy", "asked", {"aws_access_key": 1})


def test_read_with_secret_blocks_without_prompt(tmp_path, secret_file, monkeypatch):
    set_privacy(tmp_path, monkeypatch, read_action="ask")
    code, out, err = run_main(claude_guard, monkeypatch, read_payload(secret_file, tmp_path, "bypassPermissions"))
    assert code == 2 and out == ""
    assert "aws_access_key" in err and "touch " in err and AWS not in err
    assert events(tmp_path)[-1]["action"] == "blocked"


def test_read_redact_rewrites_path(tmp_path, secret_file, monkeypatch):
    # Redact is the default read_action.
    code, out, _ = run_main(claude_guard, monkeypatch, read_payload(secret_file, tmp_path))
    new_path = json.loads(out)["hookSpecificOutput"]["updatedInput"]["file_path"]
    assert new_path != str(secret_file) and AWS not in open(new_path).read()
    assert events(tmp_path)[-1]["action"] == "redacted"


def test_read_redact_falls_back_to_ask(tmp_path, secret_file, monkeypatch):
    set_privacy(tmp_path, monkeypatch, read_action="redact")
    monkeypatch.setattr(privacy_guard, "write_redacted_copy", lambda *a: None)
    code, out, _ = run_main(claude_guard, monkeypatch, read_payload(secret_file, tmp_path))
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "ask"


def test_read_log_only_and_clean_and_missing(tmp_path, secret_file, monkeypatch):
    set_privacy(tmp_path, monkeypatch, read_action="log")
    assert run_main(claude_guard, monkeypatch, read_payload(secret_file, tmp_path))[:2] == (0, "")
    assert events(tmp_path)[-1]["action"] == "logged"
    clean = tmp_path / "clean.txt"
    clean.write_text("fine")
    assert run_main(claude_guard, monkeypatch, read_payload(clean, tmp_path))[:2] == (0, "")
    assert run_main(claude_guard, monkeypatch, read_payload(tmp_path / "nope", tmp_path))[:2] == (0, "")


# ----- Claude UserPromptSubmit -----


def prompt_payload(prompt, tmp_path):
    return {"prompt": prompt, "transcript_path": "", "cwd": str(tmp_path)}


def test_prompt_with_secret_is_blocked(tmp_path, monkeypatch):
    code, out, _ = run_main(prompt_guard, monkeypatch, prompt_payload(f"deploy with {AWS} now please", tmp_path))
    result = json.loads(out)
    assert code == 0 and result["decision"] == "block"
    assert "aws_access_key" in result["reason"] and AWS not in result["reason"]
    privacy_events = [e for e in events(tmp_path) if e["kind"] == "privacy"]
    assert privacy_events[-1]["action"] == "blocked"
    assert AWS not in (tmp_path / ".got" / "events.jsonl").read_text()


def test_prompt_log_mode_continues(tmp_path, monkeypatch):
    set_privacy(tmp_path, monkeypatch, prompt_action="log")
    code, out, _ = run_main(prompt_guard, monkeypatch, prompt_payload(f"deploy with {AWS} now please", tmp_path))
    assert (code, out) == (0, "")
    assert [e["kind"] for e in events(tmp_path)] == ["privacy", "prompt"]


# ----- Bash output (cap_output) -----


def cap_main(monkeypatch, data: bytes):
    out = io.BytesIO()
    monkeypatch.setattr(cap_output.sys, "stdin", type("S", (), {"buffer": io.BytesIO(data)})())
    monkeypatch.setattr(cap_output.sys, "stdout", type("S", (), {"buffer": out})())
    with pytest.raises(SystemExit):
        cap_output.main()
    return out.getvalue()


def test_cap_output_redacts_small_and_large_output(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GUARDIANS_OUTPUT_DIR", str(tmp_path / "out"))
    small = cap_main(monkeypatch, f"AWS={AWS}\n".encode())
    assert AWS.encode() not in small and b"[GOT_REDACTED:aws_access_key#1]" in small
    large = cap_main(monkeypatch, f"error: leaked {GH}\n".encode() + b"line\n" * 5_000)
    assert GH.encode() not in large and b"Problems" in large
    assert {e["action"] for e in events(tmp_path) if e["kind"] == "privacy"} == {"redacted"}


def test_cap_output_log_mode_and_errors(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    set_privacy(tmp_path, monkeypatch, bash_action="log")
    data = f"AWS={AWS}\n".encode()
    assert cap_main(monkeypatch, data) == data
    assert events(tmp_path)[-1]["action"] == "logged"

    def boom(*a):
        raise RuntimeError("bad")

    monkeypatch.setattr(privacy_guard, "redact_output", boom)
    assert cap_output.redact_for_context(data, str(tmp_path)) == data


# ----- Codex -----


def codex_payload(command, tmp_path):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}


def test_codex_denies_cat_of_secret_file(tmp_path, secret_file, monkeypatch):
    code, out, _ = run_main(codex_guard, monkeypatch, codex_payload(f"cat {secret_file}", tmp_path))
    result = json.loads(out)
    assert result["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "aws_access_key" in result["hookSpecificOutput"]["permissionDecisionReason"]
    assert events(tmp_path)[-1]["action"] == "blocked"


def test_codex_log_mode_allows(tmp_path, secret_file, monkeypatch):
    set_privacy(tmp_path, monkeypatch, read_action="log")
    code, out, _ = run_main(codex_guard, monkeypatch, codex_payload(f"cat {secret_file}", tmp_path))
    assert out == ""
    assert events(tmp_path)[-1]["action"] == "logged"


# ----- CLI -----


def cli_run(monkeypatch, capsys, *args, stdin=""):
    monkeypatch.setattr(sys, "argv", ["guardians", "privacy", *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = exc.code or 0
    return code, capsys.readouterr().out


def test_cli_scan_files_dirs_and_stdin(tmp_path, monkeypatch, capsys, secret_file):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "x.txt").write_text(GH)
    (tmp_path / "bin.dat").write_bytes(b"\x00" + AWS.encode())
    code, out = cli_run(monkeypatch, capsys, "scan", str(tmp_path))
    assert code == 1 and "aws_access_key" in out and "github_token" not in out and "1 finding(s)." in out
    assert AWS not in out
    code, out = cli_run(monkeypatch, capsys, "scan", "-", "--json", stdin=f"x {GH}")
    assert code == 1 and json.loads(out)[0]["path"] == "<stdin>"
    code, out = cli_run(monkeypatch, capsys, "scan", str(secret_file), "--kinds", "ssn")
    assert code == 0 and "0 finding(s)." in out


def test_cli_scan_with_ner(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("guardians_of_the_token.embeddings.runtime_available", lambda: True)
    downloads = []
    monkeypatch.setattr(ner, "is_installed", lambda: bool(downloads))
    monkeypatch.setattr(ner, "ensure_ner_model", lambda: downloads.append(1))
    monkeypatch.setattr(ner, "detect", lambda text: [("person", 0, 5, 0.97)])
    code, out = cli_run(monkeypatch, capsys, "scan", "-", "--ner", stdin="Alice went home")
    assert code == 1 and "person" in out and "[ner 0.97]" in out
    code, out = cli_run(monkeypatch, capsys, "scan", "-", "--ner", stdin="Alice went home")
    assert downloads == [1]


def test_cli_scan_with_ner_without_onnxruntime(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("guardians_of_the_token.embeddings.runtime_available", lambda: False)
    monkeypatch.setattr(ner, "ensure_ner_model", lambda: pytest.fail("must not download"))
    monkeypatch.setattr(ner, "detect", lambda text: pytest.fail("must not run NER"))
    monkeypatch.setattr(sys, "argv", ["guardians", "privacy", "scan", "-", "--ner"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("Alice went home"))
    cli.main()
    captured = capsys.readouterr()
    assert "0 finding(s)." in captured.out and "--ner is skipped" in captured.err


def test_cli_privacy_without_action_prints_help(monkeypatch, capsys):
    code, out = cli_run(monkeypatch, capsys)
    assert code == 0 and "scan" in out


# ----- private-key bodies in long output (summary sampling) -----

BEGIN = "-----BEGIN " + "RSA PRIVATE KEY-----"
END = "-----END " + "RSA PRIVATE KEY-----"
BODY = ["Zq9vX2mK8pL4wR7tY6uI3oP1aS5dF7gH9jK2lZ4xC6vB8nM0qW3eR5tY7uI9oP" + f"{i:02d}" for i in range(20)]


def pem(body=BODY):
    return "\n".join([BEGIN, *body, END]) + "\n"


def test_long_output_never_shows_key_body(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GUARDIANS_OUTPUT_DIR", str(tmp_path / "out"))
    filler = "".join(f"filler line {i}: compiling module\n" for i in range(1_000))
    out = cap_main(monkeypatch, (filler + pem()).encode())
    assert b"output capped" in out  # took the summary path
    assert not any(line.encode() in out for line in BODY)
    assert b"[GOT_REDACTED:private_key]" in out
    saved = next((tmp_path / "out").iterdir()).read_text()
    assert BODY[0] in saved  # the local full log keeps the raw output


def test_short_output_collapses_masked_key(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = cap_main(monkeypatch, pem().encode())
    assert not any(line.encode() in out for line in BODY)
    assert out.count(b"GOT_REDACTED") == 1


def test_key_mask_states(tmp_path, monkeypatch):
    mask = cap_output.KeyMask(str(tmp_path))
    assert mask.feed(b"plain\n") == b"plain\n" and mask.enabled is None  # no config read
    one_line = f"{BEGIN} abc {END}\n".encode()
    assert mask.feed(one_line) == one_line and not mask.inside
    assert mask.feed(BEGIN.encode() + b"\n") == BEGIN.encode() + b"\n"
    assert mask.feed(BODY[0].encode() + b"\n") == cap_output.KEY_LINE
    assert mask.feed(END.encode() + b"\n") == END.encode() + b"\n"
    assert mask.feed(BODY[0].encode() + b"\n") == BODY[0].encode() + b"\n"
    # a second key in the same output reuses the cached config check
    mask.feed(BEGIN.encode() + b"\n")
    assert mask.feed(BODY[1].encode() + b"\n") == cap_output.KEY_LINE


def test_key_mask_respects_config_and_fails_closed(tmp_path, monkeypatch):
    set_privacy(tmp_path, monkeypatch, bash_action="off")
    mask = cap_output.KeyMask(str(tmp_path))
    mask.feed(BEGIN.encode() + b"\n")
    assert mask.feed(BODY[0].encode()) == BODY[0].encode()

    def boom(*a):
        raise RuntimeError("bad config")

    monkeypatch.setattr("guardians_of_the_token.config.load_config", boom)
    mask = cap_output.KeyMask(str(tmp_path))
    mask.feed(BEGIN.encode() + b"\n")
    assert mask.feed(BODY[0].encode()) == cap_output.KEY_LINE

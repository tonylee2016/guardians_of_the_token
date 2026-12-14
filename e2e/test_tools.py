"""CLI tools, the MCP server, the dashboard, and the proxy, run as installed."""

from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from e2e_support import SECRET, Got, free_port, run_hooks, wait_for_port


@pytest.fixture
def served(got: Got):
    """Start a long-running installed command on a free port; stop it afterwards."""
    procs = []

    def start(args: list[str], port: int, cwd: Path) -> str:
        proc = subprocess.Popen(args, cwd=str(cwd), env=got.env(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(proc)
        wait_for_port(port)
        return f"http://127.0.0.1:{port}"

    yield start
    for proc in procs:
        proc.terminate()
        proc.wait(timeout=10)


# --- privacy scan ------------------------------------------------------------


def test_privacy_scan_files_and_stdin(got: Got, project: Path):
    (project / ".env").write_text(f"GITHUB_TOKEN={SECRET}\n")
    (project / "clean.txt").write_text("nothing to see\n")

    found = got.cli("guardians", "privacy", "scan", ".env", "clean.txt", cwd=project)
    assert found.returncode == 1
    assert ".env:1  github_token" in found.stdout and "1 finding(s)." in found.stdout
    assert SECRET not in found.stdout

    clean = got.cli("guardians", "privacy", "scan", "clean.txt", cwd=project)
    assert (clean.returncode, clean.stdout.strip()) == (0, "0 finding(s).")

    piped = got.cli("guardians", "privacy", "scan", "-", "--json", stdin=f"token {SECRET}\n")
    assert piped.returncode == 1
    assert [f["kind"] for f in json.loads(piped.stdout)] == ["github_token"]


def test_privacy_scan_with_pii_model(got: Got, project: Path, needs_model):
    (project / "note.txt").write_text("Please send the contract to Margaret Thompson at her Boston office.\n")
    result = got.cli("guardians", "privacy", "scan", "--ner", "note.txt", cwd=project)
    assert result.returncode in (0, 1), result.stderr
    assert "finding(s)." in result.stdout


# --- preflight, project init -------------------------------------------------


def test_preflight_rates_files(got: Got, project: Path):
    (project / "big.log").write_text("x" * 2_000_000)
    (project / "small.txt").write_text("hi\n")

    big = got.cli("guardians", "preflight", "big.log", cwd=project)
    assert big.stdout.startswith("critical: ~")
    small = got.cli("guardians", "preflight", "small.txt", "--json", cwd=project)
    assert json.loads(small.stdout)["risk"] == "safe"


def test_project_init(got: Got, project: Path):
    result = got.cli("guardians-project-init", ".", cwd=project)
    assert result.returncode == 0, result.stderr
    assert (project / ".got" / "GUARDIANS_PROJECT_POLICY.md").is_file()
    assert "Guardians" in (project / "CLAUDE.md").read_text()


# --- reports -----------------------------------------------------------------


def _record_savings(got: Got, claude_settings: Path, project: Path) -> None:
    target = project / "big.log"
    target.write_text("line of a very long log file\n" * 60_000)
    run_hooks(got, claude_settings, "PreToolUse", {
        "tool_name": "Read", "tool_input": {"file_path": str(target)},
        "cwd": str(project), "transcript_path": "", "permission_mode": "bypassPermissions",
    })


def test_report_counts_saved_operations(got: Got, claude_settings: Path, project: Path):
    _record_savings(got, claude_settings, project)
    result = got.cli("guardians-report", str(project))
    assert result.returncode == 0, result.stderr
    assert "Saved operations (blocked, declined, shrunk): 1" in result.stdout
    assert "Estimated tokens saved:" in result.stdout


def test_dashboard_serves_report(got: Got, claude_settings: Path, project: Path, served):
    _record_savings(got, claude_settings, project)
    port = free_port()
    url = served([str(got.bin_dir / "guardians-dashboard"), "--port", str(port), "--project", str(project)], port, project)
    with urllib.request.urlopen(url, timeout=10) as response:
        page = response.read().decode()
    assert response.status == 200
    assert "Guardians" in page
    assert "big.log" in page


def test_feedback_prints_prefilled_issue_link(got: Got):
    result = got.cli("guardians", "feedback", "--print", "e2e works")
    assert result.returncode == 0, result.stderr
    assert "github.com/tonylee2016/guardians_of_the_token/issues/new?title=Feedback%3A+e2e+works" in result.stdout


# --- MCP server ----------------------------------------------------------------


def _mcp(got: Got, *requests: dict, cwd: Path) -> list[dict]:
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "method": "notifications/initialized"}]
    lines += [{"jsonrpc": "2.0", "id": i, **req} for i, req in enumerate(requests, start=2)]
    result = got.cli("guardians-mcp", cwd=cwd, stdin="".join(json.dumps(line) + "\n" for line in lines))
    assert result.returncode == 0, result.stderr
    return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]


def _call(name: str, **arguments) -> dict:
    return {"method": "tools/call", "params": {"name": name, "arguments": arguments}}


def _text(response: dict) -> str:
    assert "error" not in response, response
    return response["result"]["content"][0]["text"]


def test_mcp_server_session(got: Got, project: Path, fixture_server: str):
    log = project / "app.log"
    log.write_text("".join(f"line {i}{' ERROR timeout' if i == 500 else ''}\n" for i in range(1, 1001)))
    big = project / "big.log"
    big.write_text("x" * 2_000_000)

    init, tools, size, big_size, url, head, tail, search, chunk, policy, project_init = _mcp(
        got,
        {"method": "tools/list"},
        _call("got_file_size", path=str(log)),
        _call("got_file_size", path=str(big)),
        _call("got_url_size", url=f"{fixture_server}/compact", project_path=str(project)),
        _call("got_file_head", path=str(log), lines=3),
        _call("got_file_tail", path=str(log), lines=2),
        _call("got_file_search", path=str(log), query="ERROR"),
        _call("got_file_chunk_summary", path=str(log), start_line=499, line_count=3),
        _call("got_project_policy"),
        _call("got_project_init", path=str(project)),
        cwd=project,
    )
    assert init["result"]["serverInfo"]["name"] == "guardians-of-the-token"
    assert {t["name"] for t in tools["result"]["tools"]} == {
        "got_project_init", "got_project_policy", "got_file_size", "got_url_size",
        "got_file_head", "got_file_tail", "got_file_search", "got_file_chunk_summary",
    }
    assert json.loads(_text(size))["risk"] == "safe"
    assert json.loads(_text(big_size))["risk"] == "critical"
    assert json.loads(_text(url))["bytes"] == 800_000
    assert _text(head).splitlines()[:3] == ["line 1", "line 2", "line 3"] or "line 1" in _text(head)
    assert "line 1000" in _text(tail) and "line 1\n" not in _text(tail)
    assert "line 500 ERROR timeout" in _text(search)
    assert "line 500" in _text(chunk)
    assert _text(policy)
    assert (project / ".got" / "GUARDIANS_PROJECT_POLICY.md").is_file()
    assert "got_dir" in _text(project_init)


# --- API proxy -----------------------------------------------------------------


def _post(url: str, body: dict) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_proxy_holds_oversized_requests(got: Got, project: Path, served):
    port = free_port()
    base = served([got.python, "-m", "uvicorn", "guardians_of_the_token.proxy:app",
                   "--host", "127.0.0.1", "--port", str(port)], port, project)

    with urllib.request.urlopen(f"{base}/health", timeout=10) as response:
        assert json.loads(response.read())["status"] == "ok"

    word = "context "
    status, body = _post(f"{base}/anthropic/v1/messages",
                         {"messages": [{"role": "user", "content": word * 40_000}]})
    assert status == 202 and body["guardians_warning"] is True

    status, body = _post(f"{base}/openai/v1/chat/completions",
                         {"messages": [{"role": "user", "content": word * 150_000}]})
    assert status == 413
    assert body["detail"]["error"] == "Guardians of the Token: request blocked"

"""GOT's MCP server, driven by the official MCP Inspector (@modelcontextprotocol/inspector --cli).

A real MCP client instead of hand-written JSON-RPC, so protocol drift shows up.
Set GOT_E2E_MCP_INSPECTOR to the ``mcp-inspector`` binary (CI installs it from npm);
skips otherwise.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from e2e_support import Got

TOOLS = {
    "got_project_init", "got_project_policy", "got_file_size", "got_url_size",
    "got_file_head", "got_file_tail", "got_file_search", "got_file_chunk_summary",
}


@pytest.fixture(scope="session")
def inspector() -> str:
    path = os.environ.get("GOT_E2E_MCP_INSPECTOR")
    if not path or not Path(path).exists():
        pytest.skip("set GOT_E2E_MCP_INSPECTOR to mcp-inspector (npm i @modelcontextprotocol/inspector)")
    return path


@pytest.fixture
def mcp(got: Got, inspector: str, project: Path):
    def call(method: str, tool: str = "", **args: str) -> dict:
        argv = [inspector, "--cli", str(got.bin_dir / "guardians-mcp"), "--method", method]
        if tool:
            argv += ["--tool-name", tool]
        for key, value in args.items():
            argv += ["--tool-arg", f"{key}={value}"]
        env = got.env()
        env["PATH"] += os.pathsep + os.environ.get("PATH", "")  # the inspector needs node
        result = got.run(argv, cwd=project, env=env, label=f"MCP Inspector → {method} {tool}".strip())
        return json.loads(result.stdout)

    return call


def _text(reply: dict) -> str:
    assert "error" not in reply, reply
    assert reply.get("isError") is False, reply
    return reply["content"][0]["text"]


def test_lists_every_tool_with_a_schema(mcp):
    tools = mcp("tools/list")["tools"]
    assert {t["name"] for t in tools} == TOOLS
    for tool in tools:
        assert tool["description"] and tool["inputSchema"]["type"] == "object"


def test_size_tools(mcp, project: Path, fixture_server: str):
    (project / "big.log").write_text("x" * 2_000_000)
    (project / "small.txt").write_text("hello\n")
    assert json.loads(_text(mcp("tools/call", "got_file_size", path=str(project / "big.log"))))["risk"] == "critical"
    assert json.loads(_text(mcp("tools/call", "got_file_size", path=str(project / "small.txt"))))["risk"] == "safe"
    url = json.loads(_text(mcp("tools/call", "got_url_size", url=f"{fixture_server}/compact", project_path=str(project))))
    assert url["bytes"] == 800_000


def test_bounded_read_tools(mcp, project: Path):
    log = project / "app.log"
    log.write_text("".join(f"line {i}{' ERROR timeout' if i == 500 else ''}\n" for i in range(1, 1001)))
    assert _text(mcp("tools/call", "got_file_head", path=str(log), lines="3")).splitlines() == [
        "1\tline 1", "2\tline 2", "3\tline 3"]
    assert "line 1000" in _text(mcp("tools/call", "got_file_tail", path=str(log), lines="2"))
    assert "line 500 ERROR timeout" in _text(mcp("tools/call", "got_file_search", path=str(log), query="ERROR"))
    assert "line 500" in _text(mcp("tools/call", "got_file_chunk_summary", path=str(log), start_line="499", line_count="3"))


def test_project_tools(mcp, project: Path):
    assert "Guardians" in _text(mcp("tools/call", "got_project_policy"))
    _text(mcp("tools/call", "got_project_init", path=str(project)))
    assert (project / ".got" / "GUARDIANS_PROJECT_POLICY.md").is_file()


@pytest.mark.xfail(strict=True, reason=(
    "Known issue: tool failures come back as JSON-RPC errors; the MCP spec asks for a result "
    "with isError: true so the model can read the message and recover."))
def test_tool_failure_is_reported_in_the_result(mcp, project: Path):
    reply = mcp("tools/call", "got_file_size", path=str(project))  # a folder, not a file
    assert reply.get("isError") is True, reply

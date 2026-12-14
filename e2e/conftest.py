"""End-to-end fixtures: a real install, driven the way Claude Code and Codex drive it.

Unlike ``tests/``, nothing here imports or monkeypatches the package. Every
check runs an installed console script or a hook command, as a subprocess,
against a throwaway HOME:

1. ``got`` installs the package from this checkout into a fresh venv
   (non-editable, so missing package data shows up), or uses the interpreter in
   ``GOT_E2E_PYTHON`` when CI has already installed the built wheel.
2. ``installed`` runs ``guardians-install --yes`` into the throwaway HOME.
3. Hook tests read the hook commands the installer wrote to
   ``~/.claude/settings.json`` / ``~/.codex/hooks.json`` and run them with the
   JSON payload the client would send on stdin.

The prompt guard and PII tests need onnxruntime and the embedding model
(``guardians-download-models``); they skip when the runtime is missing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import e2e_report
from e2e_support import RECORDER, REPO, USER_HOOK, Got, _bin_dir, free_port, wait_for_port

# --- run report ---------------------------------------------------------------
# Each test's recorded steps and outcome, written out by pytest_sessionfinish.
_RESULTS: dict[str, dict] = {}
_GOT: list[Got] = []


@pytest.fixture(autouse=True)
def _record_steps():
    RECORDER.reset()
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    """Give the Allure report the same feature groups and titles as summary.md."""
    try:
        import allure
    except ImportError:
        pass
    else:
        module = Path(item.nodeid.split("::", 1)[0]).stem
        allure.dynamic.feature(e2e_report.FEATURES.get(module, module))
        allure.dynamic.title(e2e_report.title(item.nodeid))
    yield


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    entry = _RESULTS.setdefault(item.nodeid, {
        "nodeid": item.nodeid, "outcome": "passed", "duration": 0.0, "steps": [], "longrepr": "",
    })
    entry["duration"] += report.duration
    if report.when == "call" or report.outcome != "passed":
        entry["steps"] = list(RECORDER.steps)
    if hasattr(report, "wasxfail"):
        entry["outcome"] = "xfailed"
        entry["longrepr"] = report.wasxfail.removeprefix("reason: ")
    elif report.outcome != "passed" and entry["outcome"] == "passed":
        entry["outcome"] = report.outcome
        if report.skipped and isinstance(report.longrepr, tuple):
            entry["longrepr"] = str(report.longrepr[2])
        else:
            entry["longrepr"] = str(report.longrepr)


def pytest_sessionfinish(session):
    if not _RESULTS:
        return
    out_dir = Path(os.environ.get("GOT_E2E_REPORT_DIR") or REPO / "e2e-report")
    versions = {}
    if _GOT:
        got = _GOT[0]
        probe = subprocess.run(
            [got.python, "-c", "import guardians_of_the_token as g, platform; print(g.__version__, platform.python_version())"],
            capture_output=True, text=True, env=got.env(),
        )
        if probe.returncode == 0:
            got_version, python_version = probe.stdout.split()
            versions = {"GOT": got_version, "Python": python_version}
    versions.update({k: v for k, v in e2e_report.default_versions("").items() if k in ("OS", "Run")})
    e2e_report.write(list(_RESULTS.values()), out_dir, versions=versions)
    session.config.pluginmanager.get_plugin("terminalreporter").write_line(f"e2e report: {out_dir / 'index.html'}")





@pytest.fixture(scope="session")
def got(tmp_path_factory) -> Got:
    override = os.environ.get("GOT_E2E_PYTHON")
    if override:
        # Not resolved: a venv's python is a symlink to the base interpreter.
        bin_dir = Path(override).absolute().parent
    else:
        venv = tmp_path_factory.mktemp("venv")
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)
        bin_dir = _bin_dir(venv)
        subprocess.run(
            [str(bin_dir / "python"), "-m", "pip", "install", "--quiet", str(REPO)],
            check=True,
        )
    home = tmp_path_factory.mktemp("home")
    (home / ".claude").mkdir()
    (home / ".codex").mkdir()
    # So the installer also detects the Claude app (desktop MCP).
    if sys.platform == "darwin":
        (home / "Library" / "Application Support" / "Claude").mkdir(parents=True)
    elif os.name != "nt":
        (home / ".config" / "Claude").mkdir(parents=True)
    got = Got(bin_dir=bin_dir, home=home, output_dir=tmp_path_factory.mktemp("output"))
    _GOT.append(got)
    return got


@pytest.fixture(scope="session")
def installed(got: Got) -> subprocess.CompletedProcess:
    settings = got.home / ".claude" / "settings.json"
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [USER_HOOK]}, "theme": "dark"}))

    result = got.cli("guardians-install", "--yes")
    assert result.returncode == 0, result.stdout + result.stderr

    # --yes turns on auto-update; e2e runs must never reach PyPI.
    user_config = got.home / ".guardians.json"
    config = json.loads(user_config.read_text())
    config.update(auto_update_enabled=False, update_check_enabled=False)
    user_config.write_text(json.dumps(config, indent=2))
    return result


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A fresh project folder on branch e2e-branch (no git binary needed)."""
    root = tmp_path / "project"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("ref: refs/heads/e2e-branch\n")
    return root


@pytest.fixture
def claude_settings(got: Got, installed) -> Path:
    return got.home / ".claude" / "settings.json"


@pytest.fixture
def codex_hooks(got: Got, installed) -> Path:
    return got.home / ".codex" / "hooks.json"


@pytest.fixture
def needs_model(got: Got, installed):
    if not got.runtime_available():
        pytest.skip("onnxruntime is not available for this Python")


@pytest.fixture(scope="session")
def fixture_server(got: Got):
    """The package's own HTTP fixture server (``guardians-test-server``)."""
    port = free_port()
    proc = subprocess.Popen(
        [str(got.bin_dir / "guardians-test-server"), "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=got.env(),
    )
    try:
        wait_for_port(port)
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)

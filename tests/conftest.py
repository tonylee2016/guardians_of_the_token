"""Shared test fixtures.

The install path calls ``_ensure_prompt_guard_model()`` which can hit
HuggingFace to fetch the bundled MiniLM ONNX. We stub it out for all
tests so the suite stays offline-clean and fast regardless of whether
the local dev box has the model files already cached.
"""

import pytest


@pytest.fixture(autouse=True)
def _stub_prompt_guard_model_fetch(monkeypatch):
    monkeypatch.setattr(
        "guardians_of_the_token.cli._ensure_prompt_guard_model",
        lambda: None,
    )


@pytest.fixture(autouse=True)
def _isolate_user_state(monkeypatch, tmp_path_factory):
    """Keep every test away from the real home dir, pause file, and telemetry ID."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GUARDIANS_PAUSE_FILE", str(home / ".got" / "pause_until"))
    # Config-dir variables would point the installer at the real machine's folders.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr("guardians_of_the_token.config.USER_CONFIG", home / ".guardians.json")
    monkeypatch.setattr("guardians_of_the_token.telemetry.TELEMETRY_ID", home / ".guardians" / "telemetry_id")
    monkeypatch.setattr("guardians_of_the_token.telemetry.INSTALL_STATE", home / ".guardians" / "install_state.json")
    return home


@pytest.fixture(autouse=True)
def _no_real_telemetry(monkeypatch):
    """Tests that opt in to telemetry must never reach PostHog.

    An environment variable (not a monkeypatch) so hooks that tests run as
    subprocesses inherit it too. Port 9 (discard) on localhost refuses the
    connection, and telemetry swallows send errors.
    """
    monkeypatch.setenv("GUARDIANS_TELEMETRY_HOST", "http://127.0.0.1:9")


@pytest.fixture
def allow_telemetry_send(monkeypatch):
    """Lift the in-code pytest block for a test that fakes ``urlopen`` to check
    what would be sent."""
    monkeypatch.setattr("guardians_of_the_token.telemetry._under_test", lambda: False)


@pytest.fixture(autouse=True)
def _no_pypi_network(monkeypatch):
    """Update checks must never reach pypi.org from the test suite."""

    def offline(timeout: float = 1.5) -> str:
        raise OSError("network disabled in tests")

    monkeypatch.setattr("guardians_of_the_token.update.latest_pypi_version", offline)


@pytest.fixture(autouse=True)
def _no_claude_cli(monkeypatch):
    """Installer detection must not depend on whether this machine has the claude CLI."""
    monkeypatch.setattr("guardians_of_the_token.cli.claude_cli", lambda: None)


@pytest.fixture(autouse=True)
def _no_macos_menubar(monkeypatch):
    """Keep integration lists stable: the menu-bar app is only offered when a test opts in."""
    monkeypatch.setattr("guardians_of_the_token.macos_app.available", lambda: False)


@pytest.fixture(autouse=True)
def _no_model_upgrade_notice(monkeypatch):
    """Session-start output must not depend on which models this machine has downloaded."""
    monkeypatch.setattr("guardians_of_the_token.model_upgrade.startup_notice", lambda now=None: "")


@pytest.fixture(autouse=True)
def _no_opencode_cli(monkeypatch):
    """Installer detection must not depend on whether this machine has the opencode CLI."""
    monkeypatch.setattr("guardians_of_the_token.cli.opencode_cli", lambda: None)

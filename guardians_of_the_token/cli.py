import argparse
import copy
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

try:  # POSIX only; Windows falls back to the numbered text selector.
    import termios
    import tty
except ImportError:
    termios = None
    tty = None

from guardians_of_the_token.test_support import ensure_test_files
from guardians_of_the_token.config import DEFAULT_CONFIG


HOOKS_JSON = {
    "hooks": {
        "PreToolUse": [
            {
                "matcher": "^Bash$",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.codex.pre_tool_guard",
                        "timeout": 30,
                        "statusMessage": "Checking Bash command",
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "^Bash$",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.codex.post_tool_guard",
                        "timeout": 30,
                        "statusMessage": "Reviewing Bash output",
                    }
                ],
            }
        ],
    }
}


CLAUDE_HOOKS_JSON = {
    "hooks": {
        "SessionStart": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.claude.session_start",
                    }
                ],
            }
        ],
        "PreToolUse": [
            {
                "matcher": "Bash|Read|WebFetch|WebSearch|Edit|Write|MultiEdit|NotebookEdit|Glob|Grep",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.claude.pre_tool_guard",
                    }
                ],
            }
        ],
        "PostToolUse": [
            {
                "matcher": "Read|WebFetch|WebSearch",
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.claude.post_tool_guard",
                    }
                ],
            }
        ],
        "UserPromptSubmit": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.claude.prompt_guard",
                    }
                ],
            }
        ],
        "PreCompact": [
            {
                "hooks": [
                    {
                        "type": "command",
                        "command": "python3 -m guardians_of_the_token.claude.pre_compact",
                    }
                ],
            }
        ],
    }
}


CONFIG_TOML = """[features]
hooks = true
"""

# A [features] table header, allowing indentation and a trailing comment.
FEATURES_HEADER_RE = re.compile(r"^\s*\[features\]\s*(#.*)?$")
GOT_MODULE_RE = re.compile(r"guardians_of_the_token\.[A-Za-z0-9_.]+")
MCP_MODULE = "guardians_of_the_token.mcp_server"
STATUS_MODULE = "guardians_of_the_token.status"

PLUGIN_MARKETPLACE = "tonylee2016/guardians_of_the_token"
PLUGIN_ID = "guardians-of-the-token@guardians-of-the-token"


def python_command() -> str:
    """The Python that has GOT installed, quoted for a hook's shell command.

    Hooks used to call a bare ``python3``, which can't import GOT when it was
    installed with pipx or into any other virtualenv. The installing
    interpreter always can.
    """
    exe = sys.executable or "python3"
    if sys.platform == "win32":
        return f'"{exe}"' if " " in exe else exe
    return shlex.quote(exe)


def with_python(hooks: dict[str, Any]) -> dict[str, Any]:
    """Copy of a hooks template whose GOT commands run with this Python."""
    result = copy.deepcopy(hooks)
    prefix = "python3 -m "
    for entries in result.values():
        for entry in entries:
            for hook in entry.get("hooks", []):
                command = hook.get("command", "")
                if command.startswith(prefix):
                    hook["command"] = f"{python_command()} -m {command[len(prefix):]}"
    return result


def status_command() -> str:
    return f"{python_command()} -m {STATUS_MODULE}"


def codex_mcp_toml() -> str:
    return (
        "[mcp_servers.guardians]\n"
        f"command = {json.dumps(sys.executable or 'python3')}\n"
        f"args = {json.dumps(['-m', MCP_MODULE])}\n"
    )

FIRST_INSTALL_BANNER = r"""
   ____ ___ _____
  / ___/ _ \_   _|
 | |  | | | || |
 | |__| |_| || |
  \____\___/ |_|

Guardians of the Token is now watching the risky paths.
"""

COLORS = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "green": "\033[32m",
    "cyan": "\033[36m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
}


def color(text: str, *styles: str) -> str:
    if not sys.stdout.isatty():
        return text
    prefix = "".join(COLORS[style] for style in styles)
    return f"{prefix}{text}{COLORS['reset']}"


def merge_hooks(existing: dict[str, Any], additions: dict[str, Any]) -> dict[str, Any]:
    """Merge Guardians hook entries into an existing hooks dict.

    A GOT hook already present (matched by module, whatever Python it runs
    with) is updated in place: its command is refreshed and its matcher
    widened. User hooks are left alone.
    """
    result = copy.deepcopy(existing)
    for event, entries in additions.items():
        current = list(result.get(event, []))
        for entry in entries:
            modules = got_modules(entry)
            addition_cmds = hook_commands(entry)
            matching_entry = next(
                (
                    existing_entry
                    for existing_entry in current
                    if (got_modules(existing_entry) & modules)
                    or (hook_commands(existing_entry) & addition_cmds)
                ),
                None,
            )
            if matching_entry is None:
                current = [copy.deepcopy(entry)] + current
                continue
            fresh = {
                module: hook["command"]
                for hook in entry.get("hooks", [])
                for module in GOT_MODULE_RE.findall(hook.get("command", ""))
            }
            for hook in matching_entry.get("hooks", []):
                for module in GOT_MODULE_RE.findall(hook.get("command", "")):
                    if module in fresh:
                        hook["command"] = fresh[module]
            matching_entry["matcher"] = merge_matcher(
                str(matching_entry.get("matcher", "")),
                str(entry.get("matcher", "")),
            )
        result[event] = current
    return result


def got_modules(entry: dict[str, Any]) -> set[str]:
    return {module for command in hook_commands(entry) for module in GOT_MODULE_RE.findall(command)}


def remove_got_hooks(hooks: dict[str, Any]) -> dict[str, Any]:
    """Drop every GOT hook, keeping the user's own hooks."""
    result: dict[str, Any] = {}
    for event, entries in hooks.items():
        kept_entries = []
        for entry in entries:
            kept = [
                hook
                for hook in entry.get("hooks", [])
                if not GOT_MODULE_RE.search(hook.get("command", ""))
            ]
            if kept:
                kept_entries.append({**entry, "hooks": kept})
        if kept_entries:
            result[event] = kept_entries
    return result


def hook_commands(entry: dict[str, Any]) -> set[str]:
    return {
        hook["command"]
        for hook in entry.get("hooks", [])
        if "command" in hook
    }


def merge_matcher(existing: str, addition: str) -> str:
    values = []
    for matcher in (addition, existing):
        for value in matcher.split("|"):
            if value and value not in values:
                values.append(value)
    return "|".join(values)


def workspace_parser(
    description: str,
    *,
    include_global: bool = False,
    global_help: str = "Install into user-global settings.",
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument(
        "workspace",
        nargs="?",
        default=".",
        help="Workspace root where client settings should be written.",
    )
    if include_global:
        parser.add_argument(
            "--global",
            dest="install_global",
            action="store_true",
            help=global_help,
        )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing generated settings (workspace install only).",
    )
    return parser


def enable_codex_hooks_config(existing: str) -> str:
    migrated = migrate_codex_hooks_feature(existing)
    if has_feature_line(migrated, "hooks"):
        return ensure_codex_mcp_server(migrated)
    lines = existing.splitlines()
    header = next((i for i, line in enumerate(lines) if FEATURES_HEADER_RE.match(line)), None)
    if header is None:
        separator = "" if not existing or existing.endswith("\n") else "\n"
        return ensure_codex_mcp_server(f"{existing}{separator}{CONFIG_TOML}")

    lines.insert(header + 1, "hooks = true")
    result = "\n".join(lines)
    result = result + ("\n" if existing.endswith("\n") else "")
    return ensure_codex_mcp_server(result)


def has_feature_line(config: str, feature: str) -> bool:
    prefix = f"{feature} "
    return any(line.strip().startswith(prefix) for line in config.splitlines())


def migrate_codex_hooks_feature(existing: str) -> str:
    lines = []
    saw_hooks_feature = has_feature_line(existing, "hooks")
    replaced_codex_hooks = False
    for line in existing.splitlines():
        stripped = line.strip()
        if stripped.startswith("codex_hooks "):
            if not saw_hooks_feature:
                lines.append(line.replace("codex_hooks", "hooks", 1))
                saw_hooks_feature = True
            replaced_codex_hooks = True
            continue
        lines.append(line)
    result = "\n".join(lines)
    if existing.endswith("\n"):
        result += "\n"
    if replaced_codex_hooks:
        return result
    return existing


def ensure_codex_mcp_server(existing: str) -> str:
    """Add (or refresh) GOT's MCP server entry in a Codex config.toml."""
    lines = existing.splitlines()
    kept: list[str] = []
    skipping = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped == "[mcp_servers.guardians]"
        if not skipping:
            kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    body = "\n".join(kept)
    return f"{body}\n{codex_mcp_toml()}" if body else codex_mcp_toml()


def install_codex():
    parser = workspace_parser(
        "Install Guardians of the Token hooks into a Codex workspace.",
        include_global=True,
        global_help=(
            "Install into ~/.codex/hooks.json and ~/.codex/config.toml "
            "(merges with existing hooks)."
        ),
    )
    args = parser.parse_args()

    if args.install_global:
        codex_dir = install_codex_global()
        ensure_test_files()
        print(f"Installed Guardians of the Token Codex hooks globally in {codex_dir}")
        return

    workspace = Path(args.workspace).expanduser().resolve()
    codex_dir = workspace / ".codex"
    hooks_path = codex_dir / "hooks.json"
    config_path = codex_dir / "config.toml"

    codex_dir.mkdir(parents=True, exist_ok=True)

    if hooks_path.exists() and not args.force:
        raise SystemExit(
            f"{hooks_path} already exists. Re-run with --force to replace it."
        )
    hooks_path.write_text(json.dumps({"hooks": with_python(HOOKS_JSON["hooks"])}, indent=2) + "\n")

    if config_path.exists() and not args.force:
        existing = config_path.read_text()
        updated = enable_codex_hooks_config(existing)
        if not has_feature_line(updated, "hooks"):
            raise SystemExit(
                f"{config_path} already exists and does not mention hooks. "
                "Enable codex hooks manually or re-run with --force."
            )
        config_path.write_text(updated)
    else:
        config_path.write_text(CONFIG_TOML)

    ensure_test_files()
    print(f"Installed Guardians of the Token Codex hooks in {codex_dir}")


def install_codex_global() -> Path:
    codex_dir = Path("~/.codex").expanduser()
    hooks_path = codex_dir / "hooks.json"
    config_path = codex_dir / "config.toml"
    codex_dir.mkdir(parents=True, exist_ok=True)

    existing_hooks = json.loads(hooks_path.read_text()) if hooks_path.exists() else {}
    merged_hooks = merge_hooks(existing_hooks.get("hooks", {}), with_python(HOOKS_JSON["hooks"]))
    existing_hooks["hooks"] = merged_hooks
    hooks_path.write_text(json.dumps(existing_hooks, indent=2) + "\n")

    existing_config = config_path.read_text() if config_path.exists() else ""
    config_path.write_text(enable_codex_hooks_config(existing_config))
    return codex_dir


def install_codex_cli_hooks() -> Path:
    codex_dir = Path("~/.codex").expanduser()
    hooks_path = codex_dir / "hooks.json"
    codex_dir.mkdir(parents=True, exist_ok=True)
    existing_hooks = json.loads(hooks_path.read_text()) if hooks_path.exists() else {}
    merged_hooks = merge_hooks(existing_hooks.get("hooks", {}), with_python(HOOKS_JSON["hooks"]))
    existing_hooks["hooks"] = merged_hooks
    hooks_path.write_text(json.dumps(existing_hooks, indent=2) + "\n")
    config_path = codex_dir / "config.toml"
    existing_config = config_path.read_text() if config_path.exists() else ""
    config_path.write_text(enable_codex_hooks_config(existing_config))
    return hooks_path


def install_codex_app_mcp() -> Path:
    codex_dir = Path("~/.codex").expanduser()
    config_path = codex_dir / "config.toml"
    codex_dir.mkdir(parents=True, exist_ok=True)
    existing_config = config_path.read_text() if config_path.exists() else ""
    config_path.write_text(ensure_codex_mcp_server(existing_config))
    return config_path


def install_claude():
    parser = workspace_parser(
        "Install Guardians of the Token hooks into a Claude Code workspace.",
        include_global=True,
        global_help="Install into ~/.claude/settings.json (merges with existing settings).",
    )
    args = parser.parse_args()

    if args.install_global:
        settings_path = install_claude_global()
        ensure_test_files()
        print(f"Installed Guardians of the Token Claude Code hooks globally in {settings_path}")
        return

    workspace = Path(args.workspace).expanduser().resolve()
    claude_dir = workspace / ".claude"
    settings_path = claude_dir / "settings.json"

    claude_dir.mkdir(parents=True, exist_ok=True)

    if settings_path.exists() and not args.force:
        raise SystemExit(
            f"{settings_path} already exists. Re-run with --force to replace it."
        )
    settings_path.write_text(json.dumps({"hooks": with_python(CLAUDE_HOOKS_JSON["hooks"])}, indent=2) + "\n")

    ensure_test_files()
    print(f"Installed Guardians of the Token Claude Code hooks in {claude_dir}")


CCSTATUSLINE_CONFIG = Path("~/.config/ccstatusline/settings.json").expanduser()


def claude_settings_path() -> Path:
    return Path("~/.claude/settings.json").expanduser()


def _is_got_status(command: Any) -> bool:
    return STATUS_MODULE in str(command or "")


def _ccstatusline_has_guardians(config: dict) -> bool:
    return any(
        _is_got_status(widget.get("commandPath"))
        for line in config.get("lines", [])
        for widget in line
    )


def _ccstatusline_refresh_guardians(config: dict) -> dict:
    lines = [
        [
            {**widget, "commandPath": status_command()} if _is_got_status(widget.get("commandPath")) else widget
            for widget in line
        ]
        for line in config.get("lines", [])
    ]
    return {**config, "lines": lines}


def _ccstatusline_add_guardians(config: dict) -> dict:
    lines = config.get("lines", [[]])
    first_line = list(lines[0]) if lines else []
    used_ids = {str(w.get("id", "")) for line in lines for w in line}
    sep_id = str(max((int(i) for i in used_ids if i.isdigit()), default=0) + 1)
    widget_id = str(int(sep_id) + 1)
    first_line.extend([
        {"id": sep_id, "type": "separator"},
        {"id": widget_id, "type": "custom-command", "commandPath": status_command(), "color": "green"},
    ])
    return {**config, "lines": [first_line, *lines[1:]]}


def install_statusline() -> str:
    """Add guardians to ccstatusline if available, otherwise set standalone statusLine."""
    if CCSTATUSLINE_CONFIG.exists():
        config = json.loads(CCSTATUSLINE_CONFIG.read_text())
        if _ccstatusline_has_guardians(config):
            config = _ccstatusline_refresh_guardians(config)
        else:
            config = _ccstatusline_add_guardians(config)
        CCSTATUSLINE_CONFIG.write_text(json.dumps(config, indent=2) + "\n")
        return "ccstatusline"

    settings_path = claude_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    current = existing.get("statusLine")
    if current and not _is_got_status(current.get("command")):
        return "standalone-exists"
    existing["statusLine"] = {
        "type": "command",
        "command": status_command(),
        "refreshInterval": 10,
    }
    settings_path.write_text(json.dumps(existing, indent=2) + "\n")
    return "standalone"


_BUNDLED_SKILLS_DIR = Path(__file__).parent / "claude" / "skills"
CLAUDE_SKILLS_DIR: Optional[Path] = None


def claude_skills_dir() -> Path:
    return CLAUDE_SKILLS_DIR or Path.home() / ".claude" / "skills"


def install_claude_global() -> Path:
    settings_path = claude_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    merged_hooks = merge_hooks(existing.get("hooks", {}), with_python(CLAUDE_HOOKS_JSON["hooks"]))
    existing["hooks"] = merged_hooks
    settings_path.write_text(json.dumps(existing, indent=2) + "\n")
    install_statusline()
    install_claude_skills_global()
    _ensure_prompt_guard_model()
    return settings_path


def install_claude_skills_global() -> list[Path]:
    """Copy bundled Claude Code skills into ~/.claude/skills/."""
    if not _BUNDLED_SKILLS_DIR.exists():
        return []
    installed: list[Path] = []
    for skill_src in _BUNDLED_SKILLS_DIR.iterdir():
        if not skill_src.is_dir():
            continue
        skill_md = skill_src / "SKILL.md"
        if not skill_md.exists():
            continue
        dest_dir = claude_skills_dir() / skill_src.name
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_md = dest_dir / "SKILL.md"
        dest_md.write_text(skill_md.read_text())
        installed.append(dest_md)
    return installed


def _ensure_prompt_guard_model() -> None:
    """Pre-fetch the prompt-guard embedding model so first-prompt latency
    isn't dominated by a one-time download. Best-effort: surface a hint but
    don't fail the install if it can't reach HuggingFace."""
    try:
        from guardians_of_the_token.embeddings import configured_model, ensure_model, runtime_available

        if not runtime_available():
            print(
                color(
                    "NOTE  onnxruntime has no build for this Python yet, so the prompt guard "
                    "and the PII model are off. The other guards work. Use Python 3.10-3.14 "
                    "for all of them.",
                    "yellow",
                )
            )
            return
        model = configured_model()
        print(color(f"Fetching prompt-guard embedding model ({model})...", "blue", "bold"))
        path = ensure_model(model)
        print(color(f"OK Prompt-guard model ready in {path}", "green"))
    except Exception as exc:  # noqa: BLE001 — install must not hard-fail on network errors
        print(
            color(
                "WARN  Could not pre-fetch prompt-guard model: "
                f"{exc}\n      Run `guardians-download-models` manually before first use.",
                "yellow",
            )
        )


def claude_desktop_config_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "Claude" / "claude_desktop_config.json"


def install_claude_desktop_mcp() -> Path:
    config_path = claude_desktop_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    existing = json.loads(config_path.read_text()) if config_path.exists() else {}
    servers = existing.setdefault("mcpServers", {})
    servers["guardians"] = {
        "command": sys.executable or "python3",
        "args": ["-m", MCP_MODULE],
    }
    config_path.write_text(json.dumps(existing, indent=2) + "\n")
    return config_path


# --- OpenCode ----------------------------------------------------------------
# OpenCode (V2) loads plugins as package folders listed in its config. GOT's
# plugin ships inside this Python package and runs the guards with the Python
# that installed it, so `pip install -U` updates it in place.

OPENCODE_PLUGIN_DIR = Path(__file__).parent / "opencode" / "plugin"


def opencode_cli() -> Optional[str]:
    return shutil.which("opencode")


def opencode_config_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"


def opencode_config_path() -> Path:
    config_dir = opencode_config_dir()
    for name in ("opencode.jsonc", "opencode.json"):
        if (config_dir / name).exists():
            return config_dir / name
    return config_dir / "opencode.json"


def _jsonc_pass(text: str, drop_commas: bool) -> str:
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif not drop_commas and text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif not drop_commas and text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            if not (drop_commas and ch == "," and text[i + 1 :].lstrip()[:1] in {"]", "}"}):
                out.append(ch)
            i += 1
    return "".join(out)


def strip_jsonc(text: str) -> str:
    """JSON text from JSONC: drop comments, then trailing commas, outside strings."""
    return _jsonc_pass(_jsonc_pass(text, drop_commas=False), drop_commas=True)


def _is_got_opencode_plugin(entry: Any) -> bool:
    package = entry.get("package") if isinstance(entry, dict) else entry
    return isinstance(package, str) and package.replace("\\", "/").rstrip("/").endswith(
        "guardians_of_the_token/opencode/plugin"
    )


def install_opencode() -> Path:
    """Add GOT's plugin and MCP server to the global OpenCode config."""
    config_path = opencode_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    text = config_path.read_text() if config_path.exists() else ""
    plain = strip_jsonc(text) if text.strip() else "{}"
    config = json.loads(plain)
    if plain != text and text.strip():
        # Comments can't survive a JSON rewrite; keep the original next to it.
        config_path.with_name(config_path.name + ".bak").write_text(text)

    config.setdefault("$schema", "https://opencode.ai/config.json")
    plugins = [entry for entry in config.get("plugins", []) if not _is_got_opencode_plugin(entry)]
    plugins.append(
        {
            "package": str(OPENCODE_PLUGIN_DIR),
            "options": {"python": sys.executable or "python3"},
        }
    )
    config["plugins"] = plugins
    mcp = config.get("mcp") if isinstance(config.get("mcp"), dict) else {}
    servers = mcp.get("servers") if isinstance(mcp.get("servers"), dict) else {}
    servers["guardians"] = {"type": "local", "command": [sys.executable or "python3", "-m", MCP_MODULE]}
    mcp["servers"] = servers
    config["mcp"] = mcp
    config_path.write_text(json.dumps(config, indent=2) + "\n")
    return config_path


def install_opencode_cmd():
    parser = argparse.ArgumentParser(
        description="Add the Guardians plugin and MCP size tools to the global OpenCode config."
    )
    parser.parse_args()
    path = install_opencode()
    ensure_test_files()
    print(f"Installed Guardians of the Token for OpenCode in {path}")
    print("Restart OpenCode (or run 'opencode reload') to load it.")


# --- Claude Code plugin -----------------------------------------------------
# The plugin is the best Claude Code setup: hooks behind a fail-open launcher,
# the MCP size tools, and namespaced skills, in the CLI, IDE extensions and the
# Claude app's Code tab alike. guardians-install uses it when the `claude` CLI
# is available and falls back to settings.json hooks otherwise.


def claude_cli() -> Optional[str]:
    return shutil.which("claude")


def _run_claude(claude: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [claude, *args], capture_output=True, text=True, timeout=300, check=False
    )


def claude_plugin_installed(claude: str) -> bool:
    result = _run_claude(claude, "plugin", "list", "--json")
    if result.returncode != 0:
        return False
    try:
        plugins = json.loads(result.stdout or "[]")
    except ValueError:
        return False
    return any(isinstance(p, dict) and p.get("id") == PLUGIN_ID for p in plugins)


def install_claude_plugin() -> bool:
    """Install the GOT plugin with the claude CLI. Returns False if it can't."""
    claude = claude_cli()
    if not claude:
        return False
    try:
        if not claude_plugin_installed(claude):
            _run_claude(claude, "plugin", "marketplace", "add", PLUGIN_MARKETPLACE)
            result = _run_claude(claude, "plugin", "install", PLUGIN_ID, "--scope", "user")
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip().splitlines()
                print(color(f"WARN  claude plugin install failed: {detail[-1] if detail else 'unknown error'}", "yellow"))
                return False
    except (OSError, subprocess.SubprocessError) as exc:
        print(color(f"WARN  could not run the claude CLI: {exc}", "yellow"))
        return False
    remove_claude_settings_hooks()
    remove_claude_skill_copies()
    return True


def remove_claude_settings_hooks() -> bool:
    """Remove GOT hooks from ~/.claude/settings.json so the plugin's don't run twice."""
    settings_path = claude_settings_path()
    if not settings_path.exists():
        return False
    existing = json.loads(settings_path.read_text())
    hooks = existing.get("hooks")
    if not hooks:
        return False
    cleaned = remove_got_hooks(hooks)
    if cleaned == hooks:
        return False
    if cleaned:
        existing["hooks"] = cleaned
    else:
        existing.pop("hooks")
    settings_path.write_text(json.dumps(existing, indent=2) + "\n")
    return True


def remove_claude_skill_copies() -> list[Path]:
    """Remove the /got-* skills an earlier hooks install copied into ~/.claude/skills."""
    removed: list[Path] = []
    if not _BUNDLED_SKILLS_DIR.exists():
        return removed
    for skill_src in _BUNDLED_SKILLS_DIR.iterdir():
        dest_md = claude_skills_dir() / skill_src.name / "SKILL.md"
        if dest_md.exists() and "Guardians" in dest_md.read_text():
            dest_md.unlink()
            if not any(dest_md.parent.iterdir()):
                dest_md.parent.rmdir()
            removed.append(dest_md)
    return removed


def detect_available_integrations() -> list[str]:
    integrations = []
    home = Path.home()
    if (home / ".codex").exists():
        integrations.extend(["codex_hooks", "codex_mcp"])
    if (home / ".claude").exists() or claude_cli():
        integrations.append("claude_code_plugin" if claude_cli() else "claude_code_hooks")
    if claude_desktop_config_path().parent.exists():
        integrations.append("claude_desktop_mcp")
    if opencode_config_dir().exists() or opencode_cli():
        integrations.append("opencode_plugin")

    from guardians_of_the_token import macos_app

    if macos_app.available():
        integrations.append("macos_menubar")
    return integrations


def detect_available_clients() -> list[str]:
    clients = []
    home = Path.home()
    if (home / ".codex").exists():
        clients.append("codex")
    if (home / ".claude").exists():
        clients.append("claude")
    return clients


def show_install_banner() -> None:
    print(color(FIRST_INSTALL_BANNER.strip("\n"), "cyan", "bold"))
    print()


TELEMETRY_OPTION = "telemetry"
AUTO_UPDATE_OPTION = "auto_update"


def select_clients_interactive(integrations: list[str]) -> list[str]:
    options = [*integrations, TELEMETRY_OPTION, AUTO_UPDATE_OPTION]
    if termios is not None and sys.stdin.isatty() and sys.stdout.isatty():
        return select_clients_tty(options, integrations)
    return select_clients_text(options, integrations)


def client_labels() -> dict[str, str]:
    return {
        "codex_hooks": "Codex CLI hooks",
        "codex_mcp": "Codex app MCP",
        "claude_code_plugin": "Claude Code plugin",
        "claude_code_hooks": "Claude Code hooks",
        "claude_desktop_mcp": "Claude Desktop MCP",
        "opencode_plugin": "OpenCode plugin",
        "macos_menubar": "macOS menu-bar app",
        TELEMETRY_OPTION: "Anonymous telemetry",
        AUTO_UPDATE_OPTION: "Automatic updates",
    }


def client_descriptions() -> dict[str, str]:
    return {
        "codex_hooks": "Guards Codex shell file reads, URL fetches, and large Bash output.",
        "codex_mcp": "Registers got_file_size and safe bounded tools in the Codex app.",
        "claude_code_plugin": "Every Claude Code guard plus the MCP size tools and /got-* skills, in the CLI, IDE extensions, and the Claude app's Code tab. Replaces older GOT hooks in settings.json.",
        "claude_code_hooks": "Guards Claude Code Read, Bash, WebFetch, oversized output, and unrelated prompts in large sessions.",
        "claude_desktop_mcp": "Registers the GOT MCP size tools in the Claude app's chat.",
        "opencode_plugin": "Guards OpenCode read, webfetch, and shell calls and caps oversized tool output, plus the MCP size tools.",
        "macos_menubar": "Builds a small menu-bar app on this Mac (pause/resume, savings, dashboard) and starts it at login.",
        TELEMETRY_OPTION: "Sends anonymous install/upgrade events, a daily active ping (version, OS, client, settings) and hook crash types. No paths, URLs, prompts, content, commands, actions, risk, or token counts.",
        AUTO_UPDATE_OPTION: "Keeps Guardians updated from PyPI when Claude/Codex/OpenCode sessions start. Rate-limited and fail-open.",
    }


def select_clients_text(options: list[str], integrations: list[str]) -> list[str]:
    labels = client_labels()
    descriptions = client_descriptions()
    selected = list(options)

    while True:
        print("Choose integrations:")
        for index, option in enumerate(options, 1):
            checked = "x" if option in selected else " "
            print(f"  [{checked}] {index}) {labels[option]}")
            print(f"      {descriptions[option]}")
        print()
        raw_choice = input(
            "Toggle by number, comma-separated numbers, or press Enter to install selected: "
        ).strip().lower()

        if raw_choice == "":
            if selected:
                return selected
            print("Select at least one client before installing.")
            continue

        invalid = False
        for token in [part.strip() for part in raw_choice.split(",") if part.strip()]:
            if not token.isdigit():
                invalid = True
                break
            index = int(token) - 1
            if index < 0 or index >= len(options):
                invalid = True
                break
            option = options[index]
            if option in selected:
                selected.remove(option)
            else:
                selected.append(option)
        if not invalid:
            print()
            continue
        print("Invalid selection. Enter item numbers like 1 or 1,2.")


def read_terminal_key() -> str:
    ch = sys.stdin.read(1)
    if ch == "\x1b":
        sequence = sys.stdin.read(2)
        if sequence == "[A":
            return "up"
        if sequence == "[B":
            return "down"
        return "escape"
    if ch in {"\r", "\n"}:
        return "enter"
    if ch == " ":
        return "space"
    if ch == "\x03":
        raise KeyboardInterrupt
    return ch.lower()


def render_tty_selector(options: list[str], selected: list[str], cursor: int, message: str = "") -> None:
    labels = client_labels()
    descriptions = client_descriptions()
    print("\033[2J\033[H", end="")
    print(color(FIRST_INSTALL_BANNER.strip("\n"), "cyan", "bold"))
    print()
    print(color("Choose integrations", "bold"))
    print(color("Use Up/Down to move, Space to toggle, Enter to install.", "dim"))
    print()
    for index, option in enumerate(options):
        focused = index == cursor
        pointer = color(">", "yellow", "bold") if focused else " "
        checked = color("x", "green", "bold") if option in selected else " "
        label = color(labels[option], "bold") if focused else labels[option]
        print(f"{pointer} [{checked}] {label}")
        print(f"    {color(descriptions[option], 'dim')}")
    if message:
        print()
        print(color(message, "yellow"))


def select_clients_tty(options: list[str], integrations: list[str]) -> list[str]:
    selected = list(options)
    cursor = 0
    old_settings = termios.tcgetattr(sys.stdin.fileno())
    try:
        tty.setcbreak(sys.stdin.fileno())
        print("\033[?25l", end="")
        message = ""
        while True:
            render_tty_selector(options, selected, cursor, message)
            key = read_terminal_key()
            message = ""
            if key == "up":
                cursor = (cursor - 1) % len(options)
            elif key == "down":
                cursor = (cursor + 1) % len(options)
            elif key == "space":
                option = options[cursor]
                if option in selected:
                    selected.remove(option)
                else:
                    selected.append(option)
            elif key == "a":
                selected = list(options)
            elif key == "enter":
                if any(item in selected for item in integrations):
                    print("\033[2J\033[H", end="")
                    return selected
                message = "Select at least one integration before installing."
            elif key in {"q", "escape"}:
                raise SystemExit("Install cancelled.")
    finally:
        termios.tcsetattr(sys.stdin.fileno(), termios.TCSADRAIN, old_settings)
        print("\033[?25h", end="")


def configure_user_telemetry(enabled: bool) -> None:
    user_config = Path("~/.guardians.json").expanduser()
    from guardians_of_the_token.telemetry import capture_install, note_install

    kind, from_version = note_install(installed_before=user_config.exists())
    existing: dict[str, Any] = {}
    if user_config.exists():
        try:
            existing = json.loads(user_config.read_text())
        except Exception:
            existing = {}
    existing["telemetry_enabled"] = enabled
    existing["telemetry_host"] = DEFAULT_CONFIG["telemetry_host"]
    existing["telemetry_api_key"] = DEFAULT_CONFIG["telemetry_api_key"]
    user_config.parent.mkdir(parents=True, exist_ok=True)
    user_config.write_text(json.dumps(existing, indent=2, sort_keys=True) + "\n")
    if enabled:
        capture_install(kind=kind, from_version=from_version, config=existing)


def configure_user_auto_update(enabled: bool) -> None:
    from guardians_of_the_token.update import set_auto_update

    set_auto_update(enabled)


def install_auto():
    parser = argparse.ArgumentParser(
        description="Auto-install Guardians into the detected local LLM clients."
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="Install into all detected clients without prompting (telemetry stays off).",
    )
    args = parser.parse_args()

    integrations = detect_available_integrations()
    if not integrations:
        raise SystemExit(
            "No supported client home was detected. Expected ~/.codex, ~/.claude, and/or ~/.config/opencode."
        )
    show_install_banner()
    # --yes leaves out the menu-bar app: it adds a login item, so it should be a deliberate pick.
    selected = (
        [*(i for i in integrations if i != "macos_menubar"), AUTO_UPDATE_OPTION]
        if args.yes
        else select_clients_interactive(integrations)
    )
    configure_user_telemetry(TELEMETRY_OPTION in selected)
    configure_user_auto_update(AUTO_UPDATE_OPTION in selected)

    installed = []
    if "codex_hooks" in selected:
        print(color("Installing Codex CLI hooks...", "blue", "bold"))
        install_codex_cli_hooks()
        installed.append("OK Codex CLI hooks")
    if "codex_mcp" in selected:
        print(color("Installing Codex app MCP...", "blue", "bold"))
        install_codex_app_mcp()
        installed.append("OK Codex app MCP")
    if "claude_code_plugin" in selected:
        print(color("Installing the Claude Code plugin...", "blue", "bold"))
        if install_claude_plugin():
            install_statusline()
            _ensure_prompt_guard_model()
            installed.append("OK Claude Code plugin (restart Claude Code to load it)")
        else:
            print(color("Falling back to Claude Code hooks in ~/.claude/settings.json...", "blue", "bold"))
            install_claude_global()
            installed.append("OK Claude Code hooks")
    if "claude_code_hooks" in selected:
        print(color("Installing Claude Code hooks...", "blue", "bold"))
        install_claude_global()
        installed.append("OK Claude Code hooks")
    if "claude_desktop_mcp" in selected:
        print(color("Installing Claude Desktop MCP...", "blue", "bold"))
        install_claude_desktop_mcp()
        installed.append("OK Claude Desktop MCP")
    if "opencode_plugin" in selected:
        print(color("Installing the OpenCode plugin...", "blue", "bold"))
        install_opencode()
        installed.append("OK OpenCode plugin (restart OpenCode to load it)")
    if "macos_menubar" in selected:
        print(color("Building the macOS menu-bar app...", "blue", "bold"))
        from guardians_of_the_token import macos_app

        try:
            app = macos_app.install()
            installed.append(f"OK macOS menu-bar app ({app})")
        except (RuntimeError, subprocess.CalledProcessError) as exc:
            print(color(f"Skipped the menu-bar app: {exc}", "yellow"))

    ensure_test_files()
    print(color("Installed Guardians into:", "green", "bold"))
    for item in installed:
        print(f"- {item}")


def init_project():
    parser = argparse.ArgumentParser(
        description="Initialize Guardians project storage and Claude Project policy."
    )
    parser.add_argument(
        "project",
        nargs="?",
        default=".",
        help="Project folder where .got should be created.",
    )
    args = parser.parse_args()

    from guardians_of_the_token.mcp_server import got_project_init

    result = got_project_init({"path": args.project})
    print(f"Initialized Guardians project storage in {result['got_dir']}")
    print(f"Project policy written to {result['policy_path']}")
    print(f"Project policy appended to {result['claude_path']}")


def install_statusline_cmd():
    parser = argparse.ArgumentParser(
        description="Add Guardians status to ccstatusline (if installed) or set standalone statusLine."
    )
    parser.parse_args()
    mode = install_statusline()
    if mode == "ccstatusline":
        print(f"Added Guardians widget to ccstatusline ({CCSTATUSLINE_CONFIG})")
    elif mode == "standalone":
        print("Set Guardians standalone statusLine in ~/.claude/settings.json")
    else:
        print("statusLine already configured in ~/.claude/settings.json — skipped")


def status():
    parser = argparse.ArgumentParser(description="Print one-line Guardians status (for status bars).")
    parser.add_argument("project", nargs="?", default=None, help="Project folder (default: walk up from cwd).")
    args = parser.parse_args()

    from guardians_of_the_token.status import status_line

    print(status_line(args.project))


def preflight():
    parser = argparse.ArgumentParser(description="Preflight a local file and print its GOT risk.")
    parser.add_argument("path", help="File path to check.")
    parser.add_argument("--json", action="store_true", help="Print the full metadata as JSON.")
    parser.add_argument("--context-window", type=int, default=None, help="Override context window.")
    parser.add_argument("--warn-threshold-pct", type=int, default=None, help="Override warning threshold percent.")
    args = parser.parse_args()

    from guardians_of_the_token.mcp_server import got_file_size

    payload: dict[str, Any] = {"path": args.path}
    if args.context_window is not None:
        payload["context_window"] = args.context_window
    if args.warn_threshold_pct is not None:
        payload["warn_threshold_pct"] = args.warn_threshold_pct
    result = got_file_size(payload)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
        return
    print(f"{result['risk']}: ~{result['estimated_tokens']:,} tokens")
    if result["risk"] != "safe":
        print(result["warning"])


def _privacy_targets(paths: list[str]):
    """Yield (label, path) for files under the given paths; "-" means stdin."""
    for raw in paths:
        if raw == "-":
            yield "<stdin>", None
            continue
        root = Path(raw)
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if path.is_file() and not any(p.startswith(".") for p in path.relative_to(root).parts[:-1]):
                    yield str(path), path
        else:
            yield raw, root


def privacy_cmd():
    parser = argparse.ArgumentParser(
        prog="guardians privacy",
        description="Scan files locally for secrets and personal data, as the privacy guard does.",
    )
    sub = parser.add_subparsers(dest="action")
    scan_parser = sub.add_parser("scan", help="Scan files, folders, or stdin (-).")
    scan_parser.add_argument("paths", nargs="+", help="Files or folders to scan; - reads stdin.")
    scan_parser.add_argument("--ner", action="store_true", help="Also run the local PII model (downloads ~29 MB once).")
    scan_parser.add_argument("--kinds", default=None, help="Comma-separated kinds to report (default: the config's).")
    scan_parser.add_argument("--json", action="store_true", help="Print findings as JSON.")
    args = parser.parse_args()
    if args.action != "scan":
        parser.print_help()
        return

    from guardians_of_the_token import privacy
    from guardians_of_the_token.config import load_config

    config = load_config(os.getcwd())
    settings = dict(config.get("privacy_guard") or {})
    if args.kinds:
        settings["kinds"] = [k.strip() for k in args.kinds.split(",") if k.strip()]
    if args.ner:
        from guardians_of_the_token import ner
        from guardians_of_the_token.embeddings import runtime_available

        if not runtime_available():
            print(
                "onnxruntime has no build for this Python yet, so --ner is skipped. "
                "Scanning with the rules only.",
                file=sys.stderr,
            )
        else:
            if not ner.is_installed():
                print("Downloading the PII model (~29 MB, once)...", file=sys.stderr)
                ner.ensure_ner_model()
            settings["ner_enabled"] = True
    config = {**config, "privacy_guard": settings}
    max_bytes = int(settings.get("max_scan_bytes") or 2_000_000)

    results = []
    for label, path in _privacy_targets(args.paths):
        text = sys.stdin.read() if path is None else privacy.read_text_for_scan(str(path), max_bytes)
        if text is None:
            continue
        for f in privacy.scan(text, config):
            results.append(
                {
                    "path": label,
                    "line": f.line(text),
                    "kind": f.kind,
                    "category": f.category,
                    "source": f.source,
                    "score": round(f.score, 3),
                    "preview": privacy.mask(f.value(text)),
                }
            )

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        for r in results:
            source = "" if r["source"] == "rule" else f" [{r['source']} {r['score']:.2f}]"
            print(f"{r['path']}:{r['line']}  {r['kind']}  {r['preview']}{source}")
        print(f"{len(results)} finding(s).")
    if results:
        sys.exit(1)


def report():
    parser = argparse.ArgumentParser(description="Print local Guardians token savings report.")
    parser.add_argument(
        "project",
        nargs="?",
        default=".",
        help="Project folder containing .got/events.jsonl.",
    )
    args = parser.parse_args()

    from guardians_of_the_token.report import format_report, report_data

    print(format_report(report_data(Path(args.project).expanduser().resolve())))


def doctor():
    parser = argparse.ArgumentParser(description="Check Guardians installation status.")
    parser.add_argument(
        "project",
        nargs="?",
        default=".",
        help="Project folder to inspect for local Guardians state.",
    )
    args = parser.parse_args()
    home = Path.home()
    project = Path(args.project).expanduser().resolve()
    codex_hooks = home / ".codex" / "hooks.json"
    codex_config = home / ".codex" / "config.toml"
    claude_settings = home / ".claude" / "settings.json"
    project_config = project / ".guardians.toml"
    project_events = project / ".got" / "events.jsonl"

    print("Guardians doctor")
    print()
    print(f"Codex hooks: {'OK' if codex_hooks.exists() else 'missing'} ({codex_hooks})")
    if codex_config.exists():
        text = codex_config.read_text()
        hooks_status = "OK" if has_feature_line(text, "hooks") else "missing"
        deprecated = "yes" if "codex_hooks" in text else "no"
        mcp_status = "OK" if "[mcp_servers.guardians]" in text else "missing"
        print(f"Codex hooks feature: {hooks_status}")
        print(f"Codex deprecated codex_hooks: {deprecated}")
        print(f"Codex MCP: {mcp_status}")
    else:
        print(f"Codex config: missing ({codex_config})")
    print(f"Claude Code hooks: {'OK' if claude_settings.exists() else 'missing'} ({claude_settings})")
    opencode_config = opencode_config_path()
    try:
        opencode_plugins = json.loads(strip_jsonc(opencode_config.read_text())).get("plugins", [])
    except (OSError, ValueError, AttributeError):
        opencode_plugins = []
    opencode_ok = isinstance(opencode_plugins, list) and any(_is_got_opencode_plugin(p) for p in opencode_plugins)
    print(f"OpenCode plugin: {'OK' if opencode_ok else 'missing'} ({opencode_config})")
    print(f"Project config: {'OK' if project_config.exists() else 'missing'} ({project_config})")
    print(f"Project event log: {'OK' if project_events.exists() else 'missing'} ({project_events})")
    print(f"Bypass file: {'present' if os.path.exists('/tmp/guardians_bypass') else 'not present'}")
    from guardians_of_the_token.update import maybe_auto_update

    update_result = maybe_auto_update(notify_only=True)
    if update_result.message:
        print(f"Updates: {update_result.message}")


def update_cmd():
    parser = argparse.ArgumentParser(description="Check for and apply Guardians package updates.")
    parser.add_argument("--check", action="store_true", help="Only check for an update; do not install.")
    parser.add_argument(
        "--switch-model",
        action="store_true",
        help="Switch the prompt guard to the granite topic model (downloads ~121 MB) and update ~/.guardians.json.",
    )
    args = parser.parse_args()

    if args.switch_model:
        from guardians_of_the_token.model_upgrade import main as switch_model

        switch_model(["--yes"])
        return

    from guardians_of_the_token.update import maybe_auto_update

    result = maybe_auto_update(force=True, notify_only=args.check)
    print(result.message)
    if result.status == "error":
        raise SystemExit(1)
    _offer_model_upgrade(just_updated=result.status == "updated", interactive=False if args.check else None)


def _offer_model_upgrade(*, just_updated: bool, interactive: Optional[bool]) -> None:
    """Ask to move the prompt guard to the new topic model.

    After a pip upgrade this process still holds the old code, so the newly
    installed version runs the question in a child process."""
    try:
        if just_updated and interactive is not False:
            subprocess.run([sys.executable, "-m", "guardians_of_the_token.model_upgrade"], check=False)
            return
        from guardians_of_the_token.model_upgrade import offer

        offer(interactive=interactive)
    except Exception as exc:  # noqa: BLE001 -- the update itself already succeeded
        print(f"Could not check the prompt-guard model: {exc}")


def pause_cmd():
    parser = argparse.ArgumentParser(
        description="Pause all Guardians guards (Claude, Codex, OpenCode, and any other CLI) for a while."
    )
    parser.add_argument(
        "duration",
        nargs="?",
        default="1h",
        help="How long to pause, e.g. 1h, 30m, 1h30m, 90s. A bare number is minutes. "
        "Use 'off' to resume immediately. Default: 1h.",
    )
    args = parser.parse_args()

    from guardians_of_the_token.pause import clear_pause, format_duration, parse_duration, set_pause

    if args.duration.strip().lower() in {"off", "0", "resume", "stop"}:
        cleared = clear_pause()
        print("Guardians resumed." if cleared else "Guardians were not paused.")
        return

    try:
        seconds = parse_duration(args.duration)
    except ValueError:
        print(f"Could not understand duration {args.duration!r}. Try 1h, 30m, or 1h30m.")
        raise SystemExit(1)

    set_pause(seconds)
    print(
        f"Guardians paused for {format_duration(seconds)} — guards are silent until then. "
        "Run 'guardians resume' to re-enable now."
    )


def feedback_cmd():
    parser = argparse.ArgumentParser(
        description="Open a pre-filled GitHub issue with your feedback. You review and submit it on GitHub."
    )
    parser.add_argument("message", nargs="*", help="Your feedback. Leave empty to write it on GitHub.")
    parser.add_argument("--client", help="Where you use GOT, e.g. claude_code or codex.")
    parser.add_argument("--print", dest="print_only", action="store_true", help="Print the link instead of opening a browser.")
    args = parser.parse_args()

    from guardians_of_the_token.feedback import open_feedback

    url, opened = open_feedback(" ".join(args.message), client=args.client, open_browser=not args.print_only)
    if opened:
        print("Opened a pre-filled GitHub issue in your browser. Review it there and click Submit.")
        print(f"If it didn't open: {url}")
    else:
        print("Open this link to review and submit your feedback on GitHub:")
        print(url)


def resume_cmd():
    parser = argparse.ArgumentParser(description="Resume Guardians guards if paused.")
    parser.parse_args()

    from guardians_of_the_token.pause import clear_pause

    cleared = clear_pause()
    print("Guardians resumed." if cleared else "Guardians were not paused.")


def main():
    parser = argparse.ArgumentParser(
        prog="guardians",
        description="Guardians of the Token command line interface.",
    )
    subcommands = parser.add_subparsers(dest="command")
    subcommands.add_parser("install", help="Install detected integrations.")
    subcommands.add_parser("codex-install", help="Install Codex hooks.")
    subcommands.add_parser("claude-install", help="Install Claude Code hooks.")
    subcommands.add_parser("opencode-install", help="Install the OpenCode plugin.")
    subcommands.add_parser("project-init", help="Initialize project policy and .guardians.toml.")
    subcommands.add_parser("install-statusline", help="Add Guardians to ccstatusline or set standalone statusLine.")
    subcommands.add_parser("status", help="Print one-line status (for status bars).")
    subcommands.add_parser("preflight", help="Preflight a local file.")
    subcommands.add_parser("report", help="Print local token savings report.")
    subcommands.add_parser("dashboard", help="Run local dashboard.")
    subcommands.add_parser("doctor", help="Check installation status.")
    subcommands.add_parser("update", help="Update Guardians from PyPI.")
    subcommands.add_parser("pause", help="Pause all guards for a while (e.g. 1h, 30m).")
    subcommands.add_parser("resume", help="Resume guards if paused.")
    subcommands.add_parser("feedback", help="Open a pre-filled GitHub issue with your feedback.")
    subcommands.add_parser("privacy", help="Scan files locally for secrets and personal data.")
    subcommands.add_parser("menubar", help="Build, install, or query the macOS menu-bar app.")
    subcommands.add_parser("firewall", help="Control what agents may connect to and which files they touch.")
    args, remaining = parser.parse_known_args()

    if args.command is None:
        parser.print_help()
        return

    dispatch = {
        "install": install_auto,
        "codex-install": install_codex,
        "claude-install": install_claude,
        "opencode-install": install_opencode_cmd,
        "project-init": init_project,
        "install-statusline": install_statusline_cmd,
        "status": status,
        "preflight": preflight,
        "report": report,
        "doctor": doctor,
        "update": update_cmd,
        "pause": pause_cmd,
        "resume": resume_cmd,
        "feedback": feedback_cmd,
        "privacy": privacy_cmd,
    }
    if args.command == "dashboard":
        from guardians_of_the_token.dashboard import main as dashboard_main

        sys.argv = ["guardians dashboard", *remaining]
        dashboard_main()
        return
    if args.command == "firewall":
        from guardians_of_the_token.firewall_cli import main as firewall_main

        firewall_main(remaining)
        return
    if args.command == "menubar":
        from guardians_of_the_token.macos_app import main as menubar_main

        menubar_main(remaining)
        return
    sys.argv = [f"guardians {args.command}", *remaining]
    dispatch[args.command]()


if __name__ == "__main__":
    main()

# Advanced

Install details, reports, the menu-bar app, updates, and other entry points.

## What `guardians-install` sets up

`guardians-install` finds your clients and sets each one up the best way it
can. Pick from the checkbox list, or add `--yes` to take everything detected
(telemetry stays off unless you tick it):

| Client | What `guardians-install` sets up |
| --- | --- |
| Claude Code: CLI, VS Code, JetBrains, the Claude app's Code tab | The Claude Code plugin, via the `claude` CLI: hooks, MCP size tools, and `/got-*` skills. Without the `claude` CLI on your `PATH`, it writes the hooks into `~/.claude/settings.json` instead. |
| Codex CLI | Hooks in `~/.codex/hooks.json` |
| Codex app | MCP size tools in `~/.codex/config.toml` |
| Claude app chat (Claude Desktop) | MCP size tools in `claude_desktop_config.json` |
| OpenCode (V2) | The GOT plugin and MCP size tools in `~/.config/opencode/opencode.jsonc` (or `opencode.json`). A config with comments is backed up to `.bak` first, since the rewrite drops them. |
| macOS (optional) | A menu-bar app built on your Mac, started at login. `--yes` skips it. See [macOS menu-bar app](#macos-menu-bar-app). |

Every hook and MCP entry runs GOT with the full path of the Python it was
installed into, so pipx and virtualenv installs work. Running `guardians-install`
again is safe: it refreshes GOT's own entries, leaves yours alone, and when it
switches Claude Code to the plugin it removes GOT's older `settings.json` hooks
and `/got-*` skill copies so nothing runs twice. Restart Claude Code afterwards,
and OpenCode (or run `opencode reload`). To set up only OpenCode, run
`guardians opencode-install`.

## Install the Claude Code plugin by hand

If you only use Claude Code, you can skip the Python step and run this in
Claude Code instead:

```text
/plugin marketplace add tonylee2016/guardians_of_the_token
/plugin install guardians-of-the-token@guardians-of-the-token
```

The plugin bundles the hooks, MCP server, and skills. It needs Python 3.10+ as
`python3`. If the `guardians-of-the-token` package isn't already installed, the
first session shows a notice and installs it in the background into a private
venv at `~/.guardians/plugin-venv`, pinned to the plugin's version. It never
touches your system Python. The guards switch on by themselves when the install
finishes, usually within a minute. If it fails, the next session tells you and
points to `~/.guardians/plugin-install.log`.

Plugin skills are namespaced under the plugin name (a hooks-only install
names them `/got-unblock`, `/got-resume`, `/got-pause`, and `/got-feedback`):

- `/guardians-of-the-token:got-unblock <prompt>` — bypass the prompt guard for
  one prompt.
- `/guardians-of-the-token:got-resume` — resume from the saved project-state
  snapshot.
- `/guardians-of-the-token:got-pause <duration>` — pause all guards for a while.
- `/guardians-of-the-token:got-feedback <text>` — open a pre-filled GitHub issue
  with your feedback; you review and submit it on GitHub.

## Reports

GOT logs every block, trim, and snapshot locally to `.got/events.jsonl`,
plus your answer to each Yes/No prompt (a large read you approved is logged
as `loaded`; one you declined counts as tokens saved) and how much Bash output
each cap kept out of context.

```bash
guardians-report      # text summary of tokens and dollars saved
guardians-dashboard   # local web dashboard at 127.0.0.1:8766
```

## macOS menu-bar app

On a Mac with the Xcode Command Line Tools (`xcode-select --install`),
`guardians-install` offers a small menu-bar app: it shows whether the guards
are on, tokens and dollars saved and private values kept from the model
across all tracked projects. Open **Projects** to see each folder’s savings,
select a single project, or switch back to **All Projects**. The dashboard
follows your selection. You can also pause and resume the guards.

Guardians keeps a local index of event log locations in `~/.got/projects`.
It also checks your home folder and Claude Code and Codex project lists for
existing logs. Use **Projects → Choose Folder…** for an older unlisted folder.

The app is compiled on your Mac and ad-hoc signed,
so Gatekeeper opens it without a download warning. `--yes` skips it because it
adds a login item. To manage it directly:

```bash
guardians menubar install      # build into ~/Applications and start at login
guardians menubar uninstall    # stop it and remove the app and login item
```

## Updates

GOT updates itself by default: when a Claude or Codex session starts, it
checks PyPI at most once a day and upgrades within the same major version.
Turn that off with `"auto_update_enabled": false` in `~/.guardians.json`.
Update by hand:

```bash
guardians update          # update from PyPI
guardians update --check  # check only
```

## Telemetry

Telemetry is **off by default**. If you opt in, GOT sends an anonymous
install event (install ID, version, Python version, OS, CI flag, and whether it is a new
install, an upgrade or a reinstall), plus an upgrade
event (old and new version) after each upgrade, however it was installed, a once-a-day "active"
ping (version, OS, which client, guard on/off settings) and a hook crash report
(hook name and error type, never the message) — never paths, prompts,
content, commands, or token counts. Toggle with `GUARDIANS_TELEMETRY=0|1`.

## Feedback

```bash
guardians feedback "the prompt guard blocked a short follow-up"
```

This opens GitHub's new-issue form with your text, GOT version, OS and Python
version filled in. Nothing is sent until you submit it there. In Claude Code,
use `/got-feedback <text>`.

## Other entry points

These surfaces are optional and aimed at non-hook workflows:

- **`guardians-mcp`** — MCP server giving Claude Desktop projects bounded file
  tools (`got_file_size`, `got_file_head`, `got_file_search`, …) and a preflight
  policy. Initialize a project with `guardians-project-init /path/to/project`.
  [![guardians-of-the-token MCP server](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token/badge)](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token)
- **`guardians-proxy`** — minimal FastAPI proxy that estimates request size for
  Anthropic/OpenAI-style payloads before forwarding (experimental).
- **`guardians-test-server`** — local fixture server for testing URL guards
  without downloading large payloads.

Manual / scoped installs are also available, e.g.
`guardians-claude-install /path/to/workspace` or `--global`, and the same for
`guardians-codex-install`.

[← Back to the README](../README.md)

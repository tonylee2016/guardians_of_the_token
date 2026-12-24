# Changelog

## 1.7.0

### Added

- **All Projects** in the macOS menu combines savings and privacy counts across tracked folders. Select a folder in **Projects** to filter the menu and dashboard together.
- **Firewall** for Claude Code (#39): LuLu-style allow and block rules for the hosts an agent connects to and the files it reads and writes.
  - **What it checks:** a new check in PreToolUse looks at `Bash`, `WebFetch`, `Read`, `Edit`, `Write`, `NotebookEdit`, `Glob` and `Grep`. The PreToolUse matcher now covers those tools too.
  - **When it acts:** block rules apply even with permissions bypassed. Pause and the bypass file don't turn it off.
  - **Modes for targets with no rule:** `passthrough` (default, "Pass through": the coding app's own permissions decide, GOT logs it), `ask` (the menu-bar app prompts Block / Allow, once, for this project or always) and `block`.
  - **Starting rules:** allow the project, temp folders and common registries; block credentials and browser profiles.
  - **Tamper protection:** agents can't edit the firewall's own rules or config.
  - **CLI:** `guardians firewall status|list|allow|deny|rm|enable|disable|mode|sync|activity`.
  - **Kill switches**, in the menu and the CLI: turn web access off (`WebSearch`, `WebFetch` and every network command; localhost still works), or lock file access to the project. Each lasts for a set time or until you switch it back.
  - **Menu-bar app:** a Firewall section with both switches, a prompt, and an "Access Rules" window. It has the switches at the top, and Allowed and Blocked lists side by side for Network and for Files. You can drag in Finder files and folders or browser links, or drag a rule to the other list.
  - **Sandbox sync** (opt-in, `guardians firewall sync --on`): mirrors rules into Claude Code's sandbox settings, so every process is covered. GOT only adds and removes its own entries.

### Fixed

- **`tokenizers` 1.x is supported again** (#41). The prompt guard and the privacy guard's NER model load their tokenizer through a small compatibility layer that works with both 0.x and 1.x, so 1.6.3's `tokenizers<1` pin is gone (the range is now `<2`). On 1.x, which no longer reports token offsets, NER rebuilds each token's character span from the text; it matches what 0.x reports, unknown tokens included.

## 1.6.3

### Added

- **OpenCode support** (#36). A plugin runs GOT's guards before and after each OpenCode tool call: a big `read`, `webfetch` or shell dump stops with an estimate and bounded options, and tool output over `max_output_tokens` is replaced by a summary with the full text saved to a file. `guardians-install` detects OpenCode and adds the plugin and MCP size tools to its config (backing up a commented config to `.bak` first). Adds `guardians opencode-install` and an OpenCode line in `guardians doctor`. The privacy guard doesn't run on OpenCode `read` and `shell` yet.

### Changed

- **Automatic updates are on by default** (#37). Installs that never ran `guardians-install` (plugin or MCP only) now update too. The session-start hook checks PyPI at most once a day and stays within the major version. A `"auto_update_enabled": false` already in `~/.guardians.json` is kept.
- **Upgrades are counted however they happen** (#37, opt-in telemetry only). The first time a newer version runs, it sends `got_upgrade` with `trigger: detected` and the earlier version, so `pip install -U` and `uv` upgrades show up too. Installs from before 1.6.1 have no recorded version, so their first upgrade is only recorded, not sent.
- **Every MCP tool input is described** (#35). Each input states its default, limit and units, `got_project_init` lists everything it writes (including the `CLAUDE.md` policy block), and `got_project_policy` is marked read-only. The schemas now carry `minimum`/`maximum`, so clients that validate inputs reject out-of-range values; the server still clamps as before.

### Fixed

- **The prompt guard works again on new installs.** `tokenizers` 1.0 (released Dec 15) removed `Tokenizer.token_to_id`, so every prompt check failed with `embedding-error` and let the prompt through. GOT now requires `tokenizers<1`.
- **Tests can no longer send telemetry from any branch that carries this code.** `_capture` sends nothing while `PYTEST_CURRENT_TEST` is set, which hook subprocesses inherit too. The earlier fix (#30) relied on the test setup, so test runs on older branches still sent real events.
- **The install worker's PID is written to the bootstrap lock** (#37), so the lock names the running process, and the parent closes its log handle.

## 1.6.2

### Added

- **Official MCP Registry listing** (#33). `server.json` describes the MCP size tools for the registry, and the README carries the `mcp-name` line the registry uses to confirm the PyPI package. A `guardians-of-the-token` command (same as `guardians-mcp`) lets `uvx guardians-of-the-token` start the MCP server.

## 1.6.1

### Changed

- **Shorter README** (#28). What GOT does, install, the four guards and everyday commands; reference detail moved unchanged to `docs/` (guards, configuration, what GOT sends, advanced). Links and images use full URLs, so they work on PyPI and Glama too. Adds a redaction demo GIF (#26) and the MCP server's Glama badge (#25).
- **Telemetry tells installs, upgrades and reinstalls apart** (#31, opt-in only). `got_install` now carries `install_kind` (`new`, `upgrade` or `reinstall`) and, for upgrades, `from_version`. GOT keeps the last installed version in `~/.guardians/install_state.json`; `guardians update` updates it so the next installer run isn't counted twice. Count distinct installs with `install_kind = new`.

### Fixed

- **The test suite no longer sends real telemetry** (#30). Two installer tests posted a real `got_install` event on every run.
- **Installs on Python 3.15** (#29). `onnxruntime` has no build for 3.15 yet, so it is now only required on 3.14 and earlier. On 3.15 the context, privacy (rules), resume and output guards work; the prompt guard lets prompts through and `guardians privacy scan --ner` falls back to the rules. The installer says so instead of downloading a model it cannot run.

## 1.6.0

### Added

- **Local privacy guard** (#20). Scans what is about to reach the remote model, on your machine:
  - Prompts with secrets are blocked; `GOT_UNBLOCK` sends them anyway.
  - Files Claude reads are redacted by default: Claude gets a copy with values replaced by `[GOT_REDACTED:<kind>#n]` (configurable: ask, block, log, off).
  - Secrets in Bash output are replaced with `[GOT_REDACTED:<kind>#n]`.
  - Codex shell commands that dump secret files are denied.
  - Detects cloud/API keys, private keys, JWTs, bearer tokens, URL passwords, high-entropy secrets, card numbers, SSNs and dates of birth.
  - Optional local PII model (`gravitee-io/bert-small-pii-detection`, 29 MB) for names, addresses and IDs.
  - New `guardians privacy scan <paths|->` command; exits 1 on findings.
  - Events record kinds and counts only, never values.
- **macOS menu-bar app** (#21). Built on your own Mac with `swiftc`: pause/resume, savings and the dashboard. Offered by the installer (not with `--yes`, since it adds a login item); also `guardians menubar`.
- **Feedback command** (#22). `guardians feedback "..."` and the `/got-feedback` skill open a pre-filled GitHub issue. Nothing is sent until you submit it.
- **Opt-in telemetry events** (#22), still off by default: `got_upgrade`, `got_active` (at most once a day per client) and `got_hook_error` (hook name and exception type only).
- **Plugin icon** for the plugin directory (#18).

### Changed

- **Prompt guard now defaults to `granite-embedding-30m-english`** (#23). On the off-topic benchmark it wrongly blocks 6% of on-topic prompts (MiniLM: 27%) while still catching 78% of off-topic ones. Existing installs keep MiniLM until they choose: `guardians update` asks once (`--switch-model` switches directly), and the session-start hook leaves a once-a-day note until then. `embedding_model` in the config now actually selects the model. Granite downloads from a pinned revision with a SHA-256 check.
- Faster hook start-up through lazy imports; full branch coverage is now required in CI (#19).

### Security

- Private-key bodies are masked while output streams, so a summary cannot sample key lines that lack their `BEGIN` header.

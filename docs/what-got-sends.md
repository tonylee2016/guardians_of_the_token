# What GOT runs and sends

Everything below is local unless it names a host.

- **Hooks** (Claude Code plugin or `guardians-install`): Python scripts that run
  before `Read`, `Bash`, and `WebFetch`, after `WebFetch`/`WebSearch`, on each
  prompt, on session start, and before compaction. They read the session
  transcript and file sizes on your machine, and write events to
  `.got/events.jsonl` and snapshots to `.got/project_state.*` in your project.
- **OpenCode plugin**: a TypeScript plugin shipped inside the Python package.
  OpenCode loads it from there, and it runs
  `python -m guardians_of_the_token.opencode.guard` before and after each tool
  call, with the tool's name, input, and output on stdin. Nothing leaves your
  machine except the `HEAD` request below.
- **WebFetch guard**: sends a `HEAD` request to the URL Claude was about to
  fetch, to read its size. No other data is sent.
- **`guardians-install`**: to set up the Claude Code plugin, runs
  `claude plugin marketplace add` and `claude plugin install`, which fetch the
  plugin from GitHub (`github.com/tonylee2016/guardians_of_the_token`).
- **Plugin install** (plugin only): on first run, downloads
  `guardians-of-the-token` and its dependencies from PyPI (`pypi.org`) into
  `~/.guardians/plugin-venv`.
- **Privacy guard**: scans prompts, files, and command output with local rules
  and, if you turn it on, a local NER model. It sends nothing. The NER model
  (`gravitee-io/bert-small-pii-detection`, ~29 MB) is downloaded from Hugging Face only when
  you run `guardians privacy scan --ner` or
  `python -m guardians_of_the_token.ner`. Redacted copies of files go to
  `~/.guardians/redacted/` (mode 0600).
- **Prompt-guard model**: downloads a ~121 MB embedding model
  (`ibm-granite/granite-embedding-30m-english`, or `Xenova/all-MiniLM-L6-v2` if
  you choose it) from Hugging Face (`huggingface.co`) once, during install, and
  runs it locally.
- **Updates**: on by default. The session-start hook checks `pypi.org` at
  most once a day and upgrades within the same major version. Turn it off with
  `"auto_update_enabled": false` in `~/.guardians.json` (or untick "Automatic
  updates" in the installer); `guardians update` still checks when you run it.
- **Telemetry**: off by default. If you opt in, it sends one anonymous install
  event (install ID, version, Python version, OS, CI flag, and whether it is
  a new install, an upgrade or a reinstall), plus an upgrade
  event (old and new version) after each successful update, or the first
  time a newer version runs after you upgraded it some other way (`pip`, `uv`), a once-a-day
  "active" ping (version, OS, which client, guard on/off settings) and a hook
  crash report (hook name and error type only), to PostHog
  (`us.i.posthog.com`). It never sends paths, prompts, content, commands, or
  token counts. To tell a new install from an upgrade or reinstall, GOT
  keeps the version it last installed in `~/.guardians/install_state.json`, whether or not telemetry is on.
- **macOS menu-bar app** (only if you pick it): compiled on your Mac with
  `swiftc`, ad-hoc signed, installed to `~/Applications`, and added as a login
  item. It reads GOT's local status and sends nothing.
- **Feedback**: `guardians feedback` and `/got-feedback` open a pre-filled
  GitHub issue in your browser. Nothing is sent until you submit it there.
- **MCP server** (`guardians_of_the_token.mcp_server`, also `guardians-mcp`):
  local stdio server, no network listener.

[← Back to the README](../README.md)

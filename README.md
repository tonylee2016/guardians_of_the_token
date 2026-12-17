# GOT

<!-- mcp-name: io.github.tonylee2016/guardians-of-the-token -->

[![PyPI package](https://img.shields.io/pypi/v/guardians-of-the-token?label=pypi%20package)](https://pypi.org/project/guardians-of-the-token/)
[![PyPI downloads](https://img.shields.io/pypi/dm/guardians-of-the-token?label=pypi%20downloads)](https://pypistats.org/packages/guardians-of-the-token)
[![Supported Python version](https://img.shields.io/badge/python-%3E%3D3.10-blue?label=supported%20python%20version)](https://pypi.org/project/guardians-of-the-token/)
[![License](https://img.shields.io/pypi/l/guardians-of-the-token?label=license)](https://github.com/tonylee2016/guardians_of_the_token/blob/main/LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/tonylee2016/guardians_of_the_token?style=social)](https://github.com/tonylee2016/guardians_of_the_token/stargazers)
[![CI](https://img.shields.io/github/actions/workflow/status/tonylee2016/guardians_of_the_token/ci.yml?branch=main&label=ci)](https://github.com/tonylee2016/guardians_of_the_token/actions/workflows/ci.yml)

![Guardians of the Token — Save tokens. Protect secrets. Control access.](https://raw.githubusercontent.com/tonylee2016/guardians_of_the_token/main/assets/got-hero-cartoon.jpg)

**Guardians of the Token** keeps large files and noisy command output from
filling the context window in Claude Code, Codex and OpenCode. In Claude
Code, it also redacts secrets and lets you control which sites and files
the agent can access. Checks run locally.

![Prompt guard demo](https://raw.githubusercontent.com/tonylee2016/guardians_of_the_token/main/assets/prompt-guard-demo.gif)

## Install

```bash
pipx install guardians-of-the-token   # or: pip install guardians-of-the-token
guardians-install
```

`guardians-install` finds Claude Code, the Codex CLI and app, the Claude
app, and OpenCode, and sets each one up. Running it again is safe. Restart
Claude Code (and OpenCode) afterwards.

Only use Claude Code? Install the plugin from inside it instead:

```text
/plugin marketplace add tonylee2016/guardians_of_the_token
/plugin install guardians-of-the-token@guardians-of-the-token
```

The plugin needs Python 3.10+ and sets itself up in the background on first
run. Details: [install options](https://github.com/tonylee2016/guardians_of_the_token/blob/main/docs/advanced.md#install-the-claude-code-plugin-by-hand).

## What it does

**Context guard.** Before a big `Read` or `WebFetch`, GOT estimates the token
cost. Over 20% of the window, Claude Code asks first, in its own Yes/No prompt:

```text
🛡️ Guardians of the Token: large file (~300,000 tokens, 30% of the window, ~$0.90).
Context 20% → 50%.
Yes loads it in full. No lets Claude suggest a smaller read.
```

Long command output is summarized with failures first; the full output is
saved to a file Claude can search. In Codex, shell commands that would dump a
big file or URL are denied with smaller options. OpenCode gets the same
checks on `read`, `webfetch` and shell commands.

**Prompt guard.** Past 30% of the window, a prompt that looks unrelated to the
session is held before Claude reads it. Start fresh with `/clear`, or resend it
starting with `GOT_UNBLOCK`. A small local model makes the call.

**Cold-start resume.** Before a session compacts, GOT saves your goal, the
files you touched, and recent commands. Your next session offers to resume
with `/got-resume`. Nothing loads unless you ask.

**Privacy guard.** API keys, private keys, tokens, passwords in URLs, card
numbers and similar values in files and command output are replaced with
placeholders before Claude sees them. A prompt that contains one is blocked.

![Privacy guard demo: cat .env output reaches Claude with each secret replaced by a GOT_REDACTED placeholder](https://raw.githubusercontent.com/tonylee2016/guardians_of_the_token/main/assets/redaction-demo.gif)

**Firewall for Claude Code.** GOT checks recognized network and file targets
before a tool runs. Built-in rules block access to sensitive paths such as
`~/.aws/credentials`. Unknown targets follow Claude Code’s permissions by
default. Run `guardians firewall mode ask` to review new targets. The hook
cannot see every operation inside a script. Optional sandbox sync mirrors
supported rules into Claude Code’s sandbox.

**macOS menu bar.** Run `guardians menubar install` to start the app at login.
**All Projects** combines estimated savings and privacy counts across tracked
folders. Open **Projects** for each folder’s token savings and select one to
filter the menu and dashboard. In **Access Rules**, drag in a file, folder,
or link to allow or block it.

| Client | What GOT guards |
| --- | --- |
| Claude Code | `Read`, `Bash`, `WebFetch`, oversized output, off-topic prompts, resume before compaction, secrets in prompts, files, and command output, and a network/file firewall |
| Codex CLI | `Bash` commands that dump large files, URLs, or files with secrets; oversized output |
| OpenCode | `read`, `webfetch`, shell file and URL dumps; oversized tool output |
| Codex app, Claude app chat | MCP size tools: size a file or URL, then read the head, tail, a search, or a summary |

More on each guard and how to tune it: [docs/guards.md](https://github.com/tonylee2016/guardians_of_the_token/blob/main/docs/guards.md).

## Everyday commands

| Command | What it does |
| --- | --- |
| `/got-pause 1h` or `guardians pause 1h` | Pause context and privacy guards. The firewall stays active. Resume with `guardians resume` |
| `/got-unblock <prompt>` | Send one prompt past the prompt guard |
| `/got-resume` | Pick up from the snapshot saved before compaction |
| `guardians privacy scan .env src/` | Check files for secrets; exits 1 on findings |
| `guardians-report` / `guardians-dashboard` | Tokens and dollars saved, as text or a local web page |
| `guardians firewall status` | Show the firewall mode and rule counts |
| `guardians firewall web off 15m` | Block recognized internet access for 15 minutes in Claude Code |
| `guardians-dashboard --all-projects` | Serve a local report covering every tracked folder |
| `guardians feedback "..."` or `/got-feedback` | Open a pre-filled GitHub issue; nothing is sent until you submit it |
| `guardians update` | Update from PyPI |

In the Claude Code plugin, skills are namespaced, for example
`/guardians-of-the-token:got-pause`.

## Privacy

Guarding runs on your machine. Your files, prompts, and commands are never
sent anywhere by GOT. It contacts PyPI and Hugging Face to install and to fetch
its local models, and sends a `HEAD` request to size a URL Claude was about to
fetch. Telemetry is off unless you opt in. The full list:
[what GOT runs and sends](https://github.com/tonylee2016/guardians_of_the_token/blob/main/docs/what-got-sends.md).

## More

- [Configuration](https://github.com/tonylee2016/guardians_of_the_token/blob/main/docs/configuration.md): thresholds, per-project rules, and every setting
- [Advanced](https://github.com/tonylee2016/guardians_of_the_token/blob/main/docs/advanced.md): plugin install details, reports, the macOS menu-bar app, updates, telemetry, and other entry points
- [Changelog](https://github.com/tonylee2016/guardians_of_the_token/blob/main/CHANGELOG.md)
- MCP server on Glama: [![guardians-of-the-token MCP server](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token/badge)](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token)

MIT licensed.

# GOT

[![PyPI package](https://img.shields.io/pypi/v/guardians-of-the-token?label=pypi%20package)](https://pypi.org/project/guardians-of-the-token/)
[![PyPI downloads](https://img.shields.io/pypi/dm/guardians-of-the-token?label=pypi%20downloads)](https://pypistats.org/packages/guardians-of-the-token)
[![Supported Python version](https://img.shields.io/badge/python-%3E%3D3.10-blue?label=supported%20python%20version)](https://pypi.org/project/guardians-of-the-token/)
[![License](https://img.shields.io/pypi/l/guardians-of-the-token?label=license)](LICENSE)
[![GitHub stars](https://img.shields.io/github/stars/tonylee2016/guardians_of_the_token?style=social)](https://github.com/tonylee2016/guardians_of_the_token/stargazers)
[![CI](https://img.shields.io/github/actions/workflow/status/tonylee2016/guardians_of_the_token/ci.yml?branch=main&label=ci)](https://github.com/tonylee2016/guardians_of_the_token/actions/workflows/ci.yml)

![GOT hero image](assets/got-hero-cartoon.jpg)

**Guardians of the Token** keeps agentic coding sessions from wasting context.
It runs locally and watches the moves that quietly blow up your context window —
reading a huge file, fetching a big page, dumping noisy command output, or
drifting off-topic in a long session — and pauses them before they cost you.
It also keeps API keys, passwords, and other secrets in your prompts, files, and
command output from reaching the model.

![Prompt guard demo](assets/prompt-guard-demo.gif)

## Why GOT

One bad move can burn your whole context window:

- reading a giant log or transcript into chat
- dumping command output that should have gone to a file
- fetching a large page directly into the model
- sending an off-topic prompt into an already-huge session

GOT turns those into a clear choice instead of a silent loss. In Claude Code,
a big read or fetch waits in Claude Code's own Yes/No permission prompt, with
GOT's estimate as the reason:

```text
🛡️ Guardians of the Token: large file (~300,000 tokens, 30% of the window, ~$0.90).
Context 20% → 50%.
Yes loads it in full. No lets Claude suggest a smaller read.
```

Pick **Yes** to load it once. Pick **No** and Claude offers a smaller move: the
beginning, the end, a search, or a bounded summary.

Guarding runs locally with lightweight token estimates. Your files, prompts,
and commands never leave your machine (see
[What GOT runs and sends](#what-got-runs-and-sends)).

## Install

One install for every client:

```bash
pipx install guardians-of-the-token   # or: pip install guardians-of-the-token
guardians-install
```

`guardians-install` finds your clients and sets each one up the best way it
can. Pick from the checkbox list, or add `--yes` to take everything detected
(telemetry stays off unless you tick it):

| Client | What `guardians-install` sets up |
| --- | --- |
| Claude Code: CLI, VS Code, JetBrains, the Claude app's Code tab | The Claude Code plugin, via the `claude` CLI: hooks, MCP size tools, and `/got-*` skills. Without the `claude` CLI on your `PATH`, it writes the hooks into `~/.claude/settings.json` instead. |
| Codex CLI | Hooks in `~/.codex/hooks.json` |
| Codex app | MCP size tools in `~/.codex/config.toml` |
| Claude app chat (Claude Desktop) | MCP size tools in `claude_desktop_config.json` |
| macOS (optional) | A menu-bar app built on your Mac, started at login. `--yes` skips it. See [macOS menu-bar app](#macos-menu-bar-app). |

Every hook and MCP entry runs GOT with the full path of the Python it was
installed into, so pipx and virtualenv installs work. Running `guardians-install`
again is safe: it refreshes GOT's own entries, leaves yours alone, and when it
switches Claude Code to the plugin it removes GOT's older `settings.json` hooks
and `/got-*` skill copies so nothing runs twice. Restart Claude Code afterwards.

That's it — the guards are now active. The rest of this README is what they do
and how to tune them.

### Install the Claude Code plugin by hand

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

## What you get

| Client | What GOT guards |
| --- | --- |
| Claude Code | `Read`, `Bash`, `WebFetch`, oversized output, off-topic prompts, cold-start continuity, and secrets in prompts, files, and command output |
| Codex CLI | risky `Bash` file dumps (including files with secrets), URL fetches, oversized output |
| Codex app, Claude app chat | MCP size tools: size a file or URL, then read the head, tail, a search, or a summary |

### 1. Context guard

Before a big `Read` or `WebFetch` runs, GOT estimates its token cost from the
file size or the URL's `HEAD` metadata. Over `warn_threshold_pct` of the window
(default 20%):

- **Claude Code** shows its Yes/No permission prompt with GOT's estimate. Yes
  loads it once; No has Claude offer a bounded alternative instead. With
  permissions bypassed, or `"confirm_with_prompt": false`, GOT blocks the call
  and lists numbered options instead.
- **Codex CLI** has no prompt to hand off to, so GOT denies shell commands that
  would dump a big file or URL (`cat`, `less`, `curl`, …) and lists numbered
  options. Reply with a number and Codex carries it out.

Oversized output is caught too: Claude Code flags large `WebFetch`/`WebSearch`
results, and Codex suppresses large `Bash` output.

Wherever GOT lists numbered options, the last one is "Bypass once". You can
also do it yourself:

```bash
touch /tmp/guardians_bypass
```

### 2. Prompt guard (Claude Code)

Once a session passes ~30% of the context window, GOT checks each new prompt for
topic drift. If a prompt looks unrelated to what you've been doing, it's blocked
*before* Claude reads it — saving a full round-trip of input tokens.

"What you've been doing" is the average topic of the session: the latest recap
and compact summary, your first prompt, your last 30 prompts of four words or
more, and Claude's last few replies. Prompts of three words or fewer ("yes",
"maybe commit first") are never blocked.

```text
🛡️ Guardians blocked this prompt before Claude processed it.

Reason: this looks unrelated to the current large Claude session.
Similarity: 0.41 (block threshold 0.60)
Context: 412.6k / 1.0M tokens (41%)
Estimated cost if sent: $1.2378

What you can do:
- New topic → run /clear, then send it again.
- Keep it here → send it again starting with GOT_UNBLOCK
```

Prompt hooks can only show text, so there are no buttons here. In the Claude
app, **Edit prompt** puts your text back so you can add the prefix. You can
also run `/got-unblock <your prompt>`.
The topic check uses IBM's `granite-embedding-30m-english` (ONNX, ~121 MB),
fetched on install; fetch it anytime with `guardians-download-models`. Until it's
downloaded, GOT falls back to the older MiniLM model if that's on disk. To keep
the smaller MiniLM (~23 MB, about three times as many wrong blocks), set
`"embedding_model": "all-MiniLM-L6-v2"` under `prompt_guard`. The default
threshold follows the model (granite 0.60, MiniLM 0.12), so if you set
`very_low_similarity` yourself, set it for the model you use.

If you installed before granite, `guardians update` asks once whether to
switch. Yes downloads it and updates `~/.guardians.json`, and also removes a
`very_low_similarity` set for MiniLM's scale. No keeps MiniLM. Switch anytime
with `guardians update --switch-model`. With auto-update on, Claude is
reminded once a day to tell you about it until you decide.

### 3. Cold-start resume (Claude Code)

Long sessions eventually compact, and the next session starts cold. As a session
approaches its limit, GOT saves a snapshot of what you were doing to
`.got/project_state.md` — the latest summary, your recent goals, files touched,
and recent commands — built entirely from the local transcript.

On your next cold start in that project, GOT tells you a snapshot exists and asks
if you want to resume. To load it:

```text
/got-resume
```

Claude reads the snapshot and picks up where you left off. Nothing is injected
unless you ask.

### 4. Privacy guard

GOT checks what is about to go to the remote model for secrets and personal
data, on your machine, before it is sent:

![Privacy guard demo: cat .env output reaches Claude with each secret replaced by a GOT_REDACTED placeholder](assets/redaction-demo.gif)

| Where | Default | Other options |
| --- | --- | --- |
| Your prompt (Claude Code) | block; resend with `GOT_UNBLOCK` to send as is | `log`, `off` |
| `Read` of a file (Claude Code) | Claude reads a copy with values replaced by `[GOT_REDACTED:<kind>#n]` | `ask` (Yes/No prompt listing what it found), `block`, `log`, `off` |
| `Bash` output (Claude Code) | values replaced with `[GOT_REDACTED:<kind>#n]` | `log`, `off` |
| Shell file dumps (Codex CLI) | denied | `log`, `off` |

It finds cloud and API keys (AWS, GitHub, Slack, Stripe, OpenAI, Anthropic,
Google), private keys, JWTs, bearer tokens, passwords in URLs, high-entropy
values assigned to `*_SECRET`/`*_TOKEN`/`*_PASSWORD`/`*_API_KEY`-style names,
card numbers (Luhn-checked), US SSNs, and dates next to "DOB", "date of birth"
or "born" (bare dates are left alone; they fill every log). References such as `${API_KEY}`,
`os.environ["PW"]`, and documented example keys are ignored. Emails and phone
numbers are opt-in (add `"email"`, `"phone"` to `kinds`), since they fill
normal git and package output.

For names, places, and ID or account numbers, turn on the optional local PII
model (`"ner_enabled": true`): `gravitee-io/bert-small-pii-detection`, 29 MB,
Apache-2.0, run with onnxruntime like the prompt guard. It adds about 8 ms per
1,000 characters and checks the first 20,000 characters of each prompt, file,
or output (`ner_max_chars`). It catches names inside code, JSON, CSV and logs
as well as in prose. Without it, GOT uses the rules alone. The model was picked
against five others with `bench/pii_model_eval.py`.

A redacted read points Claude at a copy in `~/.guardians/redacted/` (mode
0600), so Claude sees the file's shape but not the values. If you want Claude
to edit a file like `.env` itself, set `"read_action": "ask"` or add the path
to `ignore_paths`.

Hooks cannot rewrite a prompt, only block it, so prompts are blocked rather
than redacted. Events record only the kind and count of what was found, never
the value.

Check a file or folder yourself (exits 1 if it finds anything, so it also works
as a pre-commit check):

```bash
guardians privacy scan .env src/
guardians privacy scan --ner notes.md   # also look for names, places, and IDs
```

## Pause the guards

About to do something the guards would flag — read a big file, paste a large
log, run a noisy command — and don't want to be interrupted each time? Pause
every guard (Claude, Codex, any CLI) for a while:

```bash
guardians pause 1h     # pause for an hour
guardians resume       # re-enable now
```

Durations accept seconds, minutes, hours, and days, plus combinations — `45s`,
`30m`, `1h`, `1h30m`, `2d`. A bare number means minutes (`guardians pause 90`).
In Claude Code you can do the same with `/got-pause 1h` (and `/got-pause off`).

The pause is global and auto-expires (capped at 7 days), so a forgotten pause
re-enables itself. While it's active every guard exits silently — no context
blocks, no prompt guard, no output trimming, no snapshots.

### Feedback

```bash
guardians feedback "the prompt guard blocked a short follow-up"
```

This opens GitHub's new-issue form with your text, GOT version, OS and Python
version filled in. Nothing is sent until you submit it there. In Claude Code,
use `/got-feedback <text>`.

## Configuration

User config lives at `~/.guardians.json`; per-project overrides go in
`.guardians.toml`. Common knobs:

```json
{
  "warn_threshold_pct": 20,
  "confirm_with_prompt": true,
  "max_output_tokens": 8000,
  "telemetry_enabled": false,
  "prompt_guard": {
    "enabled": true,
    "block_context_pct": 0.30,
    "very_low_similarity": 0.60,
    "unblock_prefix": "GOT_UNBLOCK"
  },
  "project_state": {
    "enabled": true,
    "save_context_pct": 0.70,
    "max_age_hours": 168
  },
  "privacy_guard": {
    "enabled": true,
    "prompt_action": "block",
    "read_action": "redact",
    "bash_action": "redact",
    "ner_enabled": false,
    "allow_patterns": ["^sk_test_"],
    "ignore_paths": ["tests/fixtures/**"]
  }
}
```

Thresholds are percentages of the model's context window, which GOT reads from
the session transcript: current Claude models (Opus 4.6+, Sonnet 4.6+, the 5.x
family, Haiku 5.5, Fable) count as 1M tokens; older ones such as Haiku 4.5,
Sonnet/Opus 4.5 and earlier, and Claude 3.x count as 200K. On an unusual setup
(a proxy, a custom model id, a smaller deployment) pin it yourself:

```json
{ "context_window": 200000 }
```

Set any feature's `"enabled": false` to turn it off. In `.guardians.toml` you can
also whitelist known-safe paths so agents never get blocked on them:

```toml
whitelist = ["README.md", "docs/**"]
ignore = ["node_modules/**", ".git/**"]
```

## Reports

GOT logs every block, trim, and snapshot locally to `.got/events.jsonl`,
plus your answer to each Yes/No prompt (a large read you approved is logged
as `loaded`; one you declined counts as tokens saved) and how much Bash output
each cap kept out of context.

```bash
guardians-report      # text summary of tokens and dollars saved
guardians-dashboard   # local web dashboard at 127.0.0.1:8766
```

### macOS menu-bar app

On a Mac with the Xcode Command Line Tools (`xcode-select --install`),
`guardians-install` offers a small menu-bar app: it shows whether the guards
are on, tokens and dollars saved and private values kept from the model
for a project you pick, and lets you pause,
resume, or open the dashboard. It is compiled on your Mac and ad-hoc signed,
so Gatekeeper opens it without a download warning. `--yes` skips it because it
adds a login item. To manage it directly:

```bash
guardians menubar install      # build into ~/Applications and start at login
guardians menubar uninstall    # stop it and remove the app and login item
```

Telemetry is **off by default**. If you opt in, GOT sends an anonymous
install event (install ID, version, Python version, OS, CI flag), plus an upgrade
event (old and new version) after each successful update, a once-a-day "active"
ping (version, OS, which client, guard on/off settings) and a hook crash report
(hook name and error type, never the message) — never paths, prompts,
content, commands, or token counts. Toggle with `GUARDIANS_TELEMETRY=0|1`.

Keep GOT current:

```bash
guardians update          # update from PyPI
guardians update --check  # check only
```

## What GOT runs and sends

Everything below is local unless it names a host.

- **Hooks** (Claude Code plugin or `guardians-install`): Python scripts that run
  before `Read`, `Bash`, and `WebFetch`, after `WebFetch`/`WebSearch`, on each
  prompt, on session start, and before compaction. They read the session
  transcript and file sizes on your machine, and write events to
  `.got/events.jsonl` and snapshots to `.got/project_state.*` in your project.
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
- **Updates**: off by default. `guardians update` checks `pypi.org` when you
  run it. If you set `"auto_update_enabled": true`, the session-start hook
  checks `pypi.org` at most once a day and upgrades within the same major
  version.
- **Telemetry**: off by default. If you opt in, it sends one anonymous install
  event (install ID, version, Python version, OS, CI flag), plus an upgrade
  event (old and new version) after each successful update, a once-a-day
  "active" ping (version, OS, which client, guard on/off settings) and a hook
  crash report (hook name and error type only), to PostHog
  (`us.i.posthog.com`). It never sends paths, prompts, content, commands, or
  token counts.
- **macOS menu-bar app** (only if you pick it): compiled on your Mac with
  `swiftc`, ad-hoc signed, installed to `~/Applications`, and added as a login
  item. It reads GOT's local status and sends nothing.
- **Feedback**: `guardians feedback` and `/got-feedback` open a pre-filled
  GitHub issue in your browser. Nothing is sent until you submit it there.
- **MCP server** (`guardians_of_the_token.mcp_server`, also `guardians-mcp`):
  local stdio server, no network listener.

## Advanced

These surfaces are optional and aimed at non-hook workflows:

- **`guardians-mcp`** — MCP server giving Claude Desktop projects bounded file
  tools (`got_file_size`, `got_file_head`, `got_file_search`, …) and a preflight
  policy. Initialize a project with `guardians-project-init /path/to/project`.
  It is listed on Glama, where you can browse its tools and quality score, and
  try it in the browser with MCP Inspector before installing:

  [![guardians-of-the-token MCP server](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token/badge)](https://glama.ai/mcp/servers/@tonylee2016/guardians_of_the_token)
- **`guardians-proxy`** — minimal FastAPI proxy that estimates request size for
  Anthropic/OpenAI-style payloads before forwarding (experimental).
- **`guardians-test-server`** — local fixture server for testing URL guards
  without downloading large payloads.

Manual / scoped installs are also available, e.g.
`guardians-claude-install /path/to/workspace` or `--global`, and the same for
`guardians-codex-install`.

---

GOT is early, practical infrastructure for local LLM workflows, focused on
preventing accidental context loss in Claude Code and Codex.

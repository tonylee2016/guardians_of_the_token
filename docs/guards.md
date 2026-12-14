# The guards

What each guard does, what it shows you, and how to tune it.

## 1. Context guard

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
- **OpenCode** fails a big `read` (one without a line `limit`), `webfetch`, or
  shell dump with GOT's estimate and numbered options as the error, so the model
  relays them and offers a bounded read instead.

Oversized output is caught too: Claude Code flags large `WebFetch`/`WebSearch`
results, Codex suppresses large `Bash` output, and OpenCode swaps any tool
output over `max_output_tokens` for a summary (problems, first and last lines)
with the full text saved to a file the agent can grep.

Wherever GOT lists numbered options, the last one is "Bypass once". You can
also do it yourself:

```bash
touch /tmp/guardians_bypass
```

## 2. Prompt guard (Claude Code)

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

## 3. Cold-start resume (Claude Code)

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

## 4. Privacy guard

GOT checks what is about to go to the remote model for secrets and personal
data, on your machine, before it is sent:

![Privacy guard demo: cat .env output reaches Claude with each secret replaced by a GOT_REDACTED placeholder](../assets/redaction-demo.gif)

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
every guard (Claude, Codex, OpenCode, any CLI) for a while:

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

[← Back to the README](../README.md)

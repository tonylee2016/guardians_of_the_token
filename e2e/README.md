# End-to-end tests

`tests/` checks the code module by module, with 100% coverage. `e2e/` checks
the product as a user gets it: a wheel built from this checkout, installed into
a clean venv, set up with `guardians-install --yes` in a throwaway HOME. Each
hook then runs through the exact command the installer wrote, with the JSON
Claude Code or Codex would send.

| File | Covers |
| --- | --- |
| `test_install.py` | wheel contents, console scripts, `guardians-install`, keeping user hooks, reinstalling, workspace installers, `doctor` |
| `test_claude_code.py` | Read/WebFetch context guard, Bash output capping, secret redaction (files, output, prompts), prompt guard on the real model, PreCompact snapshot → SessionStart resume offer, pause/resume, status line |
| `test_codex.py` | Codex Bash pre/post guards |
| `test_plugin.py` | the plugin's `hooks/hooks.json` through `scripts/run.py`, bootstrap, fail-open before install |
| `test_tools.py` | `privacy scan`, `preflight`, `project-init`, report, dashboard, feedback, MCP server over stdio, API proxy |
| `test_builtin_fixtures.py` | the shipped try-it fixtures (`/tmp/guardians_test_*`, `https://guardians-test/...`) |
| `test_real_claude_code.py` | the **real Claude Code CLI** (`claude -p`) with GOT installed: large Read held, secrets redacted before the model sees them, Bash output capped, prompt guard and resume across sessions |
| `test_mcp_inspector.py` | the MCP server through the official **MCP Inspector** CLI |

### Real Claude Code without an API key

`fake_anthropic.py` is a small stand-in for the Anthropic Messages API. Claude
Code is pointed at it with `ANTHROPIC_BASE_URL`, and a marker in the prompt
(`[[got-e2e:read_big]]`, `bash_secret`, ...) picks which tool calls the "model"
asks for. Claude Code then runs GOT's hooks exactly as it does for users, and
the fake logs every request, so the tests check what the model actually
received. Free and deterministic.

### Known issues

Tests marked `xfail(strict=True)` document bugs these runs found; they show as
"known issue" in the reports and turn red once fixed, so the mark can go:

- Reading a secret file redirects to `~/.guardians/redacted/`, outside the
  project, so Claude Code asks for (headless: denies) access to it.
- GOT's Bash wrapper trips Claude Code's "expansion obfuscation" check, so allow
  rules like `Bash(cat:*)` stop matching.
- MCP tool failures come back as JSON-RPC errors instead of `isError: true` results.

## Run locally

```bash
pytest e2e                                  # builds and installs into a temp venv first
GOT_E2E_PYTHON=/path/to/venv/bin/python pytest e2e   # or reuse a venv that already has GOT
```

Optional tools (their tests skip without them):

```bash
npm install --prefix /tmp/e2e-tools @anthropic-ai/claude-code @modelcontextprotocol/inspector allure
export GOT_E2E_CLAUDE=/tmp/e2e-tools/node_modules/.bin/claude
export GOT_E2E_MCP_INSPECTOR=/tmp/e2e-tools/node_modules/.bin/mcp-inspector
pip install allure-pytest && pytest e2e --alluredir allure-results
/tmp/e2e-tools/node_modules/.bin/allure generate --config e2e/allurerc.mjs -o allure-report allure-results
```

Prompt-guard and PII tests need onnxruntime and the model
(`guardians-download-models`); they skip without them.

## What you can check without reading code

Each run writes `e2e-report/` (set `GOT_E2E_REPORT_DIR` to move it):

- `summary.md`: pass/fail per feature, and for every test the payload sent and
  GOT's reply. CI appends it to the job summary on the Actions run page.
- `index.html`: the same report as a page (CI artifact `e2e-report-*`).
- An [Allure](https://allurereport.org) report (free, open source) grouped by
  feature, with every step's input and output attached (CI artifact
  `allure-report-*`). With GitHub Pages enabled (Source: GitHub Actions) and the
  repository variable `PUBLISH_E2E_REPORT=true`, each push to main publishes it.

`e2e/demo.sh` is a narrated run through the guards. CI records it with
[VHS](https://github.com/charmbracelet/vhs) (`e2e/demo.tape`) and uploads
`demo.gif` and `demo.mp4` as the `demo-video` artifact. To record locally:
`vhs e2e/demo.tape` with GOT on PATH.

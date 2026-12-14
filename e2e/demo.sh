#!/usr/bin/env bash
# A narrated walk through GOT's guards, recorded to video by e2e/demo.tape.
#
# Runs the installed package (guardians-install must be on PATH) in a throwaway
# HOME and project, and sends each hook the same JSON Claude Code would send.
# Nothing touches the real home folder; nothing is sent over the network.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SHOW="python $HERE/demo_show.py"
DEMO=$(mktemp -d /tmp/got-demo.XXXX)
export HOME="$DEMO/home" GUARDIANS_TELEMETRY_HOST=http://127.0.0.1:9 GUARDIANS_OUTPUT_DIR="$DEMO/output"
mkdir -p "$HOME/.claude" "$DEMO/project/.git"
echo "ref: refs/heads/main" > "$DEMO/project/.git/HEAD"
cd "$DEMO/project"
TOKEN="ghp_a1B2c3D4e5a1B2c3D4e5a1B2c3D4e5f6G7h8I9j0"  # fake, GitHub-token shaped

bold=$'\e[1m' dim=$'\e[2m' cyan=$'\e[36m' reset=$'\e[0m'
step() { printf '\n%s━━ %s%s\n' "$bold$cyan" "$1" "$reset"; sleep "${DEMO_PAUSE:-1}"; }
say() { printf '%s%s%s\n' "$dim" "$1" "$reset"; }

# Send EVENT's installed GOT hook the JSON payload, as Claude Code does, and show the reply.
hook() {
  local event=$1 payload=$2 code=0
  say "Claude Code → $event hook: $payload"
  echo "$payload" | bash -c "$($SHOW hook-command "$event")" > "$DEMO/out" 2> "$DEMO/err" || code=$?
  $SHOW show "$DEMO/out" "$DEMO/err" "$code"
  sleep "${DEMO_PAUSE:-1}"
}

# Run a Bash tool call the way Claude Code does with GOT installed: PreToolUse
# rewrites the command, then the rewritten command runs.
guarded_bash() {
  say "Claude runs: $1"
  local payload rewritten
  payload=$(python -c 'import json,sys;print(json.dumps({"tool_name":"Bash","tool_input":{"command":sys.argv[1]},"cwd":sys.argv[2]}))' "$1" "$PWD")
  rewritten=$(echo "$payload" | bash -c "$($SHOW hook-command PreToolUse pre_tool_guard)" | $SHOW rewritten)
  say "What Claude sees:"
  bash -c "$rewritten" || true
  sleep "${DEMO_PAUSE:-1}"
}

step "1. Install into Claude Code"
guardians-install --yes | tail -4
python - <<'PY'
import json, os
p = os.path.expanduser("~/.guardians.json"); c = json.load(open(p))
c.update(auto_update_enabled=False, update_check_enabled=False); json.dump(c, open(p, "w"))
PY

step "2. Context guard: Claude tries to Read a 1.7 MB log"
python -c "open('server.log','w').write('GET /health 200 OK\n' * 90000)"
hook PreToolUse "{\"tool_name\":\"Read\",\"tool_input\":{\"file_path\":\"$PWD/server.log\"},\"cwd\":\"$PWD\",\"permission_mode\":\"default\"}"

step "3. Bash output: 200,000 lines become a short summary, failures first"
guarded_bash "seq 1 200000; echo 'FAILED tests/test_pool.py::test_retry'" 2>&1 | head -14

step "4. Privacy guard: secrets in command output are replaced"
printf 'DEBUG=true\nGITHUB_TOKEN=%s\n' "$TOKEN" > .env
say "The .env file on disk:"; cat .env
guarded_bash "cat .env"

step "5. Privacy guard: a prompt containing a token is held on this machine"
hook UserPromptSubmit "{\"prompt\":\"deploy with $TOKEN\",\"cwd\":\"$PWD\"}"

step "6. Prompt guard: a session at 75% of its window, about a Postgres pool"
$SHOW transcript "$DEMO/transcript.jsonl" "$PWD"
hook UserPromptSubmit "{\"prompt\":\"What is a good recipe for banana bread with walnuts?\",\"cwd\":\"$PWD\",\"transcript_path\":\"$DEMO/transcript.jsonl\"}"
say "An on-topic prompt goes straight through:"
hook UserPromptSubmit "{\"prompt\":\"Also cap the pool retry backoff at thirty seconds\",\"cwd\":\"$PWD\",\"transcript_path\":\"$DEMO/transcript.jsonl\"}"

step "7. Cold-start resume: snapshot before compaction, offer on next start"
hook PreCompact "{\"transcript_path\":\"$DEMO/transcript.jsonl\",\"cwd\":\"$PWD\",\"trigger\":\"auto\"}"
say "Saved to .got/project_state.md:"
sed -n '/^## Summary/,/^$/p' .got/project_state.md
hook SessionStart "{\"source\":\"startup\",\"cwd\":\"$PWD\"}"

step "8. What GOT saved"
guardians-report .

printf '\n%sAll guards checked.%s\n' "$bold" "$reset"
sleep "${DEMO_PAUSE:-1}"

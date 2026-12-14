# Configuration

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
  },
  "firewall": {
    "enabled": true,
    "kinds": ["net", "file"],
    "prompt_timeout_s": 30,
    "sync_sandbox": false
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

[← Back to the README](../README.md)

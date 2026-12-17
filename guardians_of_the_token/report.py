from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from guardians_of_the_token.events import project_dirs, read_events


def report_data(base_dir: str | Path = ".") -> dict[str, Any]:
    return summarize([read_events(base_dir)])


def project_logs() -> dict[Path, list[dict[str, Any]]]:
    logs = {}
    for path in project_dirs():
        try:
            logs[path] = read_events(path)
        except (OSError, UnicodeError):
            continue
    return logs


def summarize(logs: list[list[dict[str, Any]]]) -> dict[str, Any]:
    # Tool IDs are local to a project. Match approvals before combining logs.
    events = []
    asked = []
    loaded = 0
    declined = []
    for log in logs:
        events.extend(log)
        prompts = [e for e in log if e.get("action") == "asked"]
        asked.extend(prompts)
        loaded_ids = {e.get("tool_use_id") for e in log if e.get("action") == "loaded"}
        loaded += sum(1 for e in prompts if e.get("tool_use_id") in loaded_ids)
        declined.extend(e for e in prompts if e.get("tool_use_id") and e["tool_use_id"] not in loaded_ids)
    saved_events = [
        event for event in events if event.get("action") in {"blocked", "suppressed", "compacted"}
    ] + declined
    tokens_saved = sum(int(event.get("estimated_tokens") or 0) for event in saved_events)
    cost_saved = sum(float(event.get("estimated_cost") or 0) for event in saved_events)
    by_client = Counter(str(event.get("client") or "unknown") for event in saved_events)
    by_kind = Counter(str(event.get("kind") or "unknown") for event in saved_events)
    top_targets = Counter()
    for event in saved_events:
        target = str(event.get("target") or "(unknown)")
        top_targets[target] += int(event.get("estimated_tokens") or 0)
    return {
        "events": events,
        "blocked_operations": len(saved_events),
        "tokens_saved": tokens_saved,
        "cost_saved": round(cost_saved, 4),
        "by_client": dict(by_client),
        "by_kind": dict(by_kind),
        "top_targets": top_targets.most_common(10),
        "prompts": {
            "asked": len(asked),
            "loaded": loaded,
            "declined": len(declined),
        },
        "bash_compacted": sum(
            int(event.get("estimated_tokens") or 0) for event in events if event.get("action") == "compacted"
        ),
    }


def format_report(data: dict[str, Any]) -> str:
    lines = [
        "Guardians report",
        "",
        f"Saved operations (blocked, declined, shrunk): {data['blocked_operations']:,}",
        f"Estimated tokens saved: {data['tokens_saved']:,}",
        f"Estimated cost avoided: ${data['cost_saved']:.4f}",
        "",
        "By client:",
    ]
    if data["by_client"]:
        lines.extend(f"- {name}: {count:,}" for name, count in sorted(data["by_client"].items()))
    else:
        lines.append("- none")
    prompts = data.get("prompts") or {}
    lines.append("")
    lines.append(
        f"Prompts: {prompts.get('asked', 0):,} asked · {prompts.get('loaded', 0):,} loaded"
        f" · {prompts.get('declined', 0):,} declined"
    )
    lines.append(f"Bash output kept out of context: ~{data.get('bash_compacted', 0):,} tokens")
    lines.append("")
    lines.append("Top risky targets:")
    if data["top_targets"]:
        lines.extend(f"- {target}: ~{tokens:,} tokens" for target, tokens in data["top_targets"])
    else:
        lines.append("- none")
    return "\n".join(lines)

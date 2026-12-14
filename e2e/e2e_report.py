"""Turn the recorded e2e steps into a report a person can check at a glance.

Writes three files to the report folder:

- ``summary.md``  GitHub-flavoured Markdown, appended to the Actions job summary
- ``index.html``  the same report as a standalone page (uploaded as an artifact)
- ``results.json`` the raw data
"""

from __future__ import annotations

import html
import json
import platform
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path

# Test module → the feature it proves, in the order the report shows them.
FEATURES = OrderedDict([
    ("test_install", "Install (wheel, guardians-install, workspace installers)"),
    ("test_claude_code", "Claude Code guards (context, Bash output, privacy, prompt guard, resume, pause)"),
    ("test_codex", "Codex CLI guards"),
    ("test_plugin", "Claude Code plugin (hooks.json via scripts/run.py)"),
    ("test_tools", "CLI tools, MCP server, dashboard, proxy"),
    ("test_real_claude_code", "Real Claude Code CLI with GOT installed (scripted fake model, no API key)"),
    ("test_mcp_inspector", "MCP server checked with the official MCP Inspector"),
    ("test_builtin_fixtures", "Built-in try-it fixtures (/tmp/guardians_test_*, guardians-test URLs)"),
])
ICONS = {"passed": "✅", "failed": "❌", "xfailed": "⚠️", "skipped": "⏭️"}
NAMES = {"xfailed": "known issue"}


def title(nodeid: str) -> str:
    name = nodeid.split("::", 1)[1]
    base, _, param = name.partition("[")
    text = base.removeprefix("test_").replace("_", " ")
    text = text[0].upper() + text[1:]
    return f"{text} [{param}" if param else text


def write(results: list[dict], out_dir: Path, *, versions: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps({"versions": versions, "results": results}, indent=1, ensure_ascii=False))
    (out_dir / "summary.md").write_text(markdown(results, versions))
    (out_dir / "index.html").write_text(page(results, versions))


def _grouped(results: list[dict]) -> "OrderedDict[str, list[dict]]":
    groups: OrderedDict[str, list[dict]] = OrderedDict((label, []) for label in FEATURES.values())
    for result in results:
        module = Path(result["nodeid"].split("::", 1)[0]).stem
        groups.setdefault(FEATURES.get(module, module), []).append(result)
    return OrderedDict((k, v) for k, v in groups.items() if v)


def _counts(results: list[dict]) -> str:
    counts = {o: sum(r["outcome"] == o for r in results) for o in ICONS}
    return " · ".join(f"{ICONS[o]} {n} {NAMES.get(o, o)}" for o, n in counts.items() if n)


def _versions_line(versions: dict) -> str:
    return " · ".join(f"{k}: `{v}`" for k, v in versions.items())


def _fence(text: str) -> str:
    return "```text\n" + text.replace("```", "ʼʼʼ") + "\n```"


def _md_step(step: dict) -> str:
    lines = [f"**{step['label'] or 'run'}**  ", f"`$ {step['command']}`"]
    if step["stdin"]:
        lines += ["", "Sent on stdin:", _fence(step["stdin"])]
    reply = []
    if step["stdout"]:
        reply.append(step["stdout"])
    if step["stderr"]:
        reply.append("[stderr]\n" + step["stderr"])
    lines += ["", f"GOT replied (exit {step['exit']}):", _fence("\n".join(reply) or "(nothing: allowed silently)")]
    return "\n".join(lines)


def markdown(results: list[dict], versions: dict) -> str:
    out = [
        "# GOT end-to-end run",
        "",
        f"{_counts(results)}  ",
        _versions_line(versions),
        "",
        "Every check below runs the **installed** package the way Claude Code or Codex would: the "
        "hook commands `guardians-install` wrote, fed the JSON the client sends. Open a row to see "
        "exactly what went in and what GOT sent back.",
        "",
        "| Feature | Result |",
        "| --- | --- |",
    ]
    groups = _grouped(results)
    for feature, items in groups.items():
        out.append(f"| {feature} | {_counts(items)} |")
    for feature, items in groups.items():
        out += ["", f"## {feature}", ""]
        for r in items:
            head = f"{ICONS[r['outcome']]} {title(r['nodeid'])} <sub>{r['duration']:.1f}s</sub>"
            body = [_md_step(s) for s in r["steps"]]
            if r["outcome"] == "failed":
                body.append("**Failure:**\n" + _fence(r["longrepr"][-3000:]))
            if r["outcome"] == "skipped":
                body.append(f"Skipped: {r['longrepr']}")
            if r["outcome"] == "xfailed":
                body.insert(0, f"**Known issue** (expected to fail until fixed): {r['longrepr']}")
            out += [f"<details><summary>{head}</summary>", "", "\n\n".join(body) or "_no steps recorded_", "", "</details>"]
    return "\n".join(out) + "\n"


CSS = """
body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1f2328}
h1{margin-bottom:.2rem} .meta{color:#59636e} table{border-collapse:collapse;margin:1rem 0}
td,th{border:1px solid #d1d9e0;padding:.35rem .7rem;text-align:left}
details{border:1px solid #d1d9e0;border-radius:6px;margin:.4rem 0;padding:.4rem .8rem}
details.failed{border-color:#d1242f;background:#fff5f5} summary{cursor:pointer}
.step{border-left:3px solid #d1d9e0;margin:.8rem 0;padding-left:.8rem}
.label{font-weight:600} code{background:#f6f8fa;padding:.1rem .3rem;border-radius:4px}
pre{background:#f6f8fa;padding:.6rem;border-radius:6px;overflow-x:auto;white-space:pre-wrap;font-size:13px}
.dur{color:#59636e;font-size:12px}
@media (prefers-color-scheme:dark){body{background:#0d1117;color:#e6edf3}pre,code{background:#161b22}
td,th,details,.step{border-color:#30363d}details.failed{background:#2d1214}.meta,.dur{color:#9198a1}}
"""


def page(results: list[dict], versions: dict) -> str:
    e = html.escape
    parts = [f"<!doctype html><meta charset=utf-8><title>GOT e2e report</title><style>{CSS}</style>",
             "<h1>GOT end-to-end run</h1>",
             f"<p class=meta>{e(_counts(results))}<br>{e(' · '.join(f'{k}: {v}' for k, v in versions.items()))}</p>",
             "<p>Every check runs the installed package the way Claude Code or Codex would. "
             "Open a row to see what went in and what GOT sent back.</p>",
             "<table><tr><th>Feature</th><th>Result</th></tr>"]
    groups = _grouped(results)
    parts += [f"<tr><td>{e(f)}</td><td>{e(_counts(items))}</td></tr>" for f, items in groups.items()]
    parts.append("</table>")
    for feature, items in groups.items():
        parts.append(f"<h2>{e(feature)}</h2>")
        for r in items:
            parts.append(f"<details class={r['outcome']}><summary>{ICONS[r['outcome']]} {e(title(r['nodeid']))} "
                         f"<span class=dur>{r['duration']:.1f}s</span></summary>")
            for s in r["steps"]:
                reply = "\n".join(x for x in (s["stdout"], s["stderr"] and "[stderr]\n" + s["stderr"]) if x)
                parts.append(
                    f"<div class=step><div class=label>{e(s['label'] or 'run')}</div><code>$ {e(s['command'])}</code>"
                    + (f"<div>Sent on stdin:</div><pre>{e(s['stdin'])}</pre>" if s["stdin"] else "")
                    + f"<div>GOT replied (exit {s['exit']}):</div><pre>{e(reply or '(nothing: allowed silently)')}</pre></div>"
                )
            if r["outcome"] != "passed" and r["longrepr"]:
                parts.append(f"<pre>{e(r['longrepr'][-3000:])}</pre>")
            parts.append("</details>")
    return "\n".join(parts) + "\n"


def default_versions(got_version: str) -> dict:
    return {
        "GOT": got_version,
        "Python": platform.python_version(),
        "OS": f"{platform.system()} {platform.release()}",
        "Run": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "pytest Python": sys.version.split()[0],
    }

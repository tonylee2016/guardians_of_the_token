"""Move existing installs from MiniLM to the granite prompt-guard model.

``guardians update`` asks once (on a terminal), then downloads granite and
rewrites ``~/.guardians.json``: it sets ``prompt_guard.embedding_model`` and
drops a ``very_low_similarity`` that was tuned for MiniLM's scale, since
granite scores sit around 0.5-0.8 and a MiniLM-era 0.12 would never block.
Saying no pins MiniLM so the new default doesn't change anything, and the
question isn't asked again. Hooks can't prompt, so the session-start hook
leaves a short note (at most once a day) until the user decides.
"""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from guardians_of_the_token.embeddings import _DEFAULT_MODEL as NEW_MODEL
from guardians_of_the_token.embeddings import LEGACY_MODEL, ensure_model, is_available
from guardians_of_the_token.update import _read_user_config, _write_user_config

DECIDED_KEY = "embedding_model_decided"
NOTICE_KEY = "embedding_model_notice_at"
# Thresholds below this were set for MiniLM; granite's on-topic prompts score ~0.6-0.9.
_MINILM_SCALE_MAX = 0.30
SWITCH_HINT = "guardians update --switch-model"


def _section(config: dict[str, Any]) -> dict[str, Any]:
    section = config.get("prompt_guard")
    if not isinstance(section, dict):
        section = {}
        config["prompt_guard"] = section
    return section


def needs_decision(config: Optional[dict[str, Any]] = None) -> bool:
    """True when this install still runs (or would fall back to) MiniLM and the user hasn't chosen."""
    section = (config if config is not None else _read_user_config()).get("prompt_guard")
    section = section if isinstance(section, dict) else {}
    if section.get(DECIDED_KEY) == NEW_MODEL:
        return False
    configured = section.get("embedding_model") or NEW_MODEL
    if configured not in (NEW_MODEL, LEGACY_MODEL):
        return False  # some other explicit choice: leave it alone
    return configured == LEGACY_MODEL or not is_available(NEW_MODEL)


def switch(download: Callable[[str], Any] = ensure_model) -> list[str]:
    """Download granite and point the user config at it. Returns what changed."""
    download(NEW_MODEL)
    config = _read_user_config()
    section = _section(config)
    changes = [f"prompt guard now uses {NEW_MODEL}"]
    section["embedding_model"] = NEW_MODEL
    threshold = section.get("very_low_similarity")
    try:
        minilm_scale = threshold is not None and float(threshold) < _MINILM_SCALE_MAX
    except (TypeError, ValueError):
        minilm_scale = True
    if minilm_scale:
        section.pop("very_low_similarity")
        changes.append(f"removed very_low_similarity {threshold} (tuned for MiniLM); default is now 0.60")
    section[DECIDED_KEY] = NEW_MODEL
    section.pop(NOTICE_KEY, None)
    _write_user_config(config)
    return changes


def keep_legacy() -> None:
    config = _read_user_config()
    section = _section(config)
    section["embedding_model"] = LEGACY_MODEL
    section[DECIDED_KEY] = NEW_MODEL
    section.pop(NOTICE_KEY, None)
    _write_user_config(config)


def offer(
    *,
    interactive: Optional[bool] = None,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
) -> Optional[str]:
    """Ask whether to switch, and apply the answer. Returns "switched", "kept", "failed", "hint" or None."""
    if not needs_decision():
        return None
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        out(f"Prompt guard: a more accurate topic model is available. Run `{SWITCH_HINT}` to switch.")
        return "hint"
    out(
        "\nThe prompt guard has a new topic model, granite-embedding-30m-english.\n"
        "On our benchmark it wrongly blocks 6% of on-topic prompts, against 27% for\n"
        "the current MiniLM model. It is a one-time ~121 MB download and adds ~70 ms per prompt."
    )
    try:
        answer = ask("Switch now? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    if answer not in ("", "y", "yes"):
        keep_legacy()
        out(f"Keeping MiniLM. To switch later, run `{SWITCH_HINT}`.")
        return "kept"
    try:
        changes = switch()
    except Exception as exc:  # noqa: BLE001 -- a failed download must not break the update
        out(f"Could not switch the prompt-guard model: {exc}. Try again with `{SWITCH_HINT}`.")
        return "failed"
    for change in changes:
        out(f"OK {change}")
    return "switched"


def startup_notice(now: Optional[datetime] = None) -> str:
    """One line for the session-start hook, at most once a day, until the user decides."""
    try:
        config = _read_user_config()
        if not needs_decision(config):
            return ""
        now = now or datetime.now(timezone.utc)
        section = _section(config)
        try:
            last = datetime.fromisoformat(str(section.get(NOTICE_KEY)))
        except ValueError:
            last = None
        if last is not None and now - last < timedelta(hours=24):
            return ""
        section[NOTICE_KEY] = now.isoformat()
        _write_user_config(config)
    except Exception:
        return ""
    return (
        "Guardians: the prompt guard has a more accurate topic model (fewer wrong blocks). "
        f"Tell the user they can switch by running `{SWITCH_HINT}` in a terminal."
    )


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Switch the prompt guard to the granite topic model.")
    parser.add_argument("--yes", action="store_true", help="Switch without asking.")
    args = parser.parse_args(argv)
    if args.yes:
        for change in switch():
            print(f"OK {change}")
        return
    offer()


if __name__ == "__main__":
    main()

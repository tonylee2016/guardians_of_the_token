#!/usr/bin/env python3
"""UserPromptSubmit hook — blocks prompts that look unrelated to a large session.

Conservative by design:
  - allow when context pressure is below threshold
  - allow when no topic anchor (recap, compact summary, or prior user prompts) exists
  - allow control commands, short continuations, and prompts of three
    words or fewer (too short to carry a topic)
  - allow when the prompt is prefixed with the configured unblock prefix
  - block only when similarity to the anchor's centroid is below the threshold AND
    context pressure is above the threshold

Config lives under ``[prompt_guard]`` in the user/project Guardians config.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Optional


from guardians_of_the_token.claude.privacy_guard import evaluate_prompt as evaluate_privacy
from guardians_of_the_token.claude.privacy_guard import prompt_block_reason as privacy_block_reason
from guardians_of_the_token.config import estimate_cost, load_config
from guardians_of_the_token.embeddings import (
    LEGACY_MODEL,
    EmbeddingUnavailable,
    default_similarity_threshold,
    embed_cached,
    is_available,
)
from guardians_of_the_token.embeddings import _DEFAULT_MODEL as _EMBEDDING_DEFAULT
from guardians_of_the_token.events import event_base_dir, log_event
from guardians_of_the_token.pause import is_paused
from guardians_of_the_token.state import maybe_capture_on_pressure
from guardians_of_the_token.context_window import resolve_context_window
from guardians_of_the_token.transcript import effective_context_window, read_signals

# Prompts this short ("F11", "maybe commit first") point back at the
# conversation rather than naming a topic, so similarity says nothing useful.
SHORT_PROMPT_WORDS = 3

GOT_SKILLS = ("got-unblock", "got-resume", "got-pause", "got-feedback")
# When installed as a Claude Code plugin, skills are namespaced by plugin name.
PLUGIN_NAMESPACE = "guardians-of-the-token"
CONTROL_PREFIXES = (
    "/clear",
    "/compact",
    "/exit",
    "/help",
    *(f"/{name}" for name in GOT_SKILLS),
    *(f"/{PLUGIN_NAMESPACE}:{name}" for name in GOT_SKILLS),
)

SHORT_CONTINUATIONS = {
    # affirmation / continuation
    "yes",
    "y",
    "no",
    "n",
    "ok",
    "okay",
    "do it",
    "continue",
    "resume",
    "same topic",
    "that",
    "fix it",
    "go ahead",
    "go",
    "next",
    "proceed",
    # short positive feedback
    "good",
    "great",
    "perfect",
    "nice",
    "cool",
    "works",
    "it works",
    "good seems working",
    "seems working",
    "seems to work",
    "looks good",
    "lgtm",
    "thanks",
    "thank you",
    "ty",
    # short corrections / direction
    "stop",
    "wait",
    "undo",
    "revert",
    "retry",
    "again",
    "more",
    "less",
    "shorter",
    "longer",
    # numbered replies to a Guardians block ("Next options (reply with a number)")
    *(str(n) for n in range(1, 10)),
}


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    return dict(config.get("prompt_guard") or {})


def _setting(settings: dict[str, Any], key: str, default):
    value = settings.get(key)
    return default if value is None else value


def _is_allowlisted(prompt: str) -> bool:
    stripped = prompt.strip()
    if not stripped:
        return True
    lower = stripped.lower()
    if any(lower.startswith(p) for p in CONTROL_PREFIXES):
        return True
    if lower in SHORT_CONTINUATIONS:
        return True
    return False


def _is_unblocked(prompt: str, prefix: str) -> bool:
    return bool(prefix) and prompt.lstrip().startswith(prefix)


def _block(reason: str) -> None:
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason}))
    sys.exit(0)


def _format_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _block_reason(
    prefix: str,
    *,
    live_tokens: int,
    window: int,
    similarity: float,
    threshold: float,
    estimated_cost: float,
) -> str:
    ctx_pct = (live_tokens / window) * 100 if window else 0
    return (
        "🛡️ Guardians blocked this prompt before Claude processed it.\n\n"
        "Reason: this looks unrelated to the current large Claude session and "
        "would send a lot of unrelated context.\n"
        f"Similarity: {similarity:.2f} (block threshold {threshold:.2f})\n"
        f"Context: {_format_tokens(live_tokens)} / {_format_tokens(window)} "
        f"tokens ({ctx_pct:.0f}%)\n"
        f"Estimated cost if sent: ${estimated_cost:.4f}\n\n"
        "What you can do:\n"
        "- New topic → run /clear, then send it again.\n"
        f"- Keep it here → send it again starting with {prefix}"
    )


def _allow(reason: str, **extra: Any) -> dict[str, Any]:
    return {"action": "allowed", "reason": reason, **extra}


def evaluate(
    prompt: str,
    transcript_path: str,
    config: dict[str, Any],
) -> dict[str, Any]:
    """Return a structured decision for the prompt.

    Always returns a dict with at least ``action`` ("allowed" | "blocked")
    and ``reason``. Separated from main() so tests can drive the decision
    logic without spawning a subprocess.
    """
    settings = _settings(config)
    if not settings.get("enabled", True):
        return _allow("disabled")

    prefix = str(_setting(settings, "unblock_prefix", "GOT_UNBLOCK"))
    if _is_unblocked(prompt, prefix):
        return _allow("unblock-prefix")
    if _is_allowlisted(prompt):
        return _allow("allowlisted")
    if len(prompt.split()) <= SHORT_PROMPT_WORDS:
        return _allow("short-prompt")

    block_pct = float(_setting(settings, "block_context_pct", 0.30))
    fallback_n = int(_setting(settings, "fallback_user_prompts", 3))

    signals = read_signals(transcript_path, fallback_user_prompts=fallback_n)
    if signals.live_tokens is None:
        return _allow("no-usage", anchor_source=signals.anchor_source)

    configured_window = resolve_context_window(signals.model, config, section="prompt_guard")
    window = effective_context_window(configured_window, signals.live_tokens)
    context_pct = signals.live_tokens / window
    base_extras = {
        "anchor_source": signals.anchor_source,
        "live_tokens": signals.live_tokens,
        "context_pct": context_pct,
    }

    if context_pct < block_pct:
        return _allow("low-pressure", **base_extras)
    if not signals.anchor or signals.anchor_source == "none":
        return _allow("no-anchor", **base_extras)

    model_name = settings.get("embedding_model") or _EMBEDDING_DEFAULT
    # Installs from before granite became the default only have MiniLM on
    # disk until `guardians-download-models` runs; keep guarding with it.
    if not is_available(model_name) and is_available(LEGACY_MODEL):
        model_name = LEGACY_MODEL
    threshold = settings.get("very_low_similarity")
    if threshold is None:
        threshold = default_similarity_threshold(model_name)
    threshold = float(threshold)
    base_extras["embedding_model"] = model_name

    try:
        similarity = _centroid_similarity(
            signals.anchor_chunks or [signals.anchor],
            prompt,
            model_name=model_name,
        )
    except EmbeddingUnavailable:
        return _allow("embedding-unavailable", **base_extras)
    except Exception:
        return _allow("embedding-error", **base_extras)

    base_extras["similarity"] = similarity
    base_extras["threshold"] = threshold

    if similarity >= threshold:
        return _allow("high-similarity", **base_extras)

    estimated_cost = estimate_cost(signals.live_tokens, config)
    return {
        "action": "blocked",
        "reason": "low-similarity",
        "unblock_prefix": prefix,
        "context_window": window,
        "estimated_tokens": signals.live_tokens,
        "estimated_cost": estimated_cost,
        **base_extras,
    }


def _round(value: Optional[float], digits: int = 4) -> Optional[float]:
    return round(value, digits) if isinstance(value, (int, float)) else None


def _centroid_similarity(chunks: list, prompt: str, *, model_name: str) -> float:
    """Cosine similarity between the prompt and the centroid of the anchor chunks.

    The centroid is the session's average topic. Taking the max over many
    chunks lets an off-topic prompt pass on one lucky overlap; the centroid
    does not. Replaying real sessions, it caught 76% of off-topic prompts
    (the old max-over-chunks: 59%) with slightly fewer false blocks.
    """
    chunks = [c for c in chunks if c]
    if not chunks:
        return 0.0
    import numpy as np

    vectors = embed_cached([*chunks, prompt], model_name=model_name)
    centroid = vectors[:-1].mean(axis=0)
    norm = float(np.linalg.norm(centroid))
    if norm == 0.0:
        return 0.0
    return float(centroid @ vectors[-1]) / norm


def main() -> None:
    if is_paused():
        sys.exit(0)

    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        sys.exit(0)

    prompt = str(payload.get("prompt") or "")
    if not prompt:
        sys.exit(0)

    transcript_path = str(payload.get("transcript_path") or "")
    cwd = payload.get("cwd") or os.getcwd()
    config = load_config(cwd)

    # Privacy first: a prompt with secrets is blocked whatever its topic.
    privacy_decision = evaluate_privacy(prompt, config)
    if privacy_decision.get("counts"):
        log_event(
            {
                "client": "claude",
                "kind": "privacy",
                "target": "prompt",
                "action": privacy_decision["action"],
                "reason": privacy_decision["reason"],
                "findings": privacy_decision["counts"],
                "risk": "privacy",
            },
            config=config,
            base_dir=cwd,
        )
    if privacy_decision["action"] == "blocked":
        _block(privacy_block_reason(privacy_decision))

    decision = evaluate(prompt, transcript_path, config)
    log_event(
        {
            "client": "claude",
            "kind": "prompt",
            "action": decision["action"],
            "reason": decision["reason"],
            "anchor_source": decision.get("anchor_source", "none"),
            "similarity": _round(decision.get("similarity")),
            "threshold": _round(decision.get("threshold")),
            "context_pct": _round(decision.get("context_pct")),
            "live_tokens": decision.get("live_tokens"),
            "estimated_tokens": decision.get("estimated_tokens"),
            "estimated_cost": decision.get("estimated_cost"),
            "risk": "prompt-drift" if decision["action"] == "blocked" else "ok",
        },
        config=config,
        base_dir=cwd,
    )

    # Opportunistically refresh the project-state snapshot once the session is
    # under context pressure, so a usable snapshot exists even if the session
    # ends without ever triggering a compaction (which is what fires PreCompact).
    maybe_capture_on_pressure(
        transcript_path,
        base_dir=event_base_dir(config, cwd),
        live_tokens=decision.get("live_tokens"),
        context_pct=decision.get("context_pct"),
        config=config,
    )

    if decision["action"] == "blocked":
        _block(
            _block_reason(
                decision["unblock_prefix"],
                live_tokens=int(decision["live_tokens"]),
                window=int(decision["context_window"]),
                similarity=float(decision["similarity"]),
                threshold=float(decision["threshold"]),
                estimated_cost=float(decision["estimated_cost"]),
            )
        )
    sys.exit(0)


if __name__ == "__main__":
    from guardians_of_the_token.telemetry import run_hook

    run_hook("claude_prompt_guard", main)

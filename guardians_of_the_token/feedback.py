"""Open a pre-filled GitHub issue for feedback.

Nothing is sent from here: the browser opens GitHub's "new issue" form with the
text filled in, and the user reviews and submits it themselves.
"""

from __future__ import annotations

import platform
from typing import Optional
from urllib.parse import urlencode

from guardians_of_the_token import __version__

ISSUES_NEW_URL = "https://github.com/tonylee2016/guardians_of_the_token/issues/new"
MAX_MESSAGE_CHARS = 4000  # keeps the URL well under browser and GitHub limits
TITLE_CHARS = 80


def _title(message: str) -> str:
    first_line = message.strip().splitlines()[0] if message.strip() else ""
    if not first_line:
        return "Feedback: "
    if len(first_line) > TITLE_CHARS:
        first_line = first_line[: TITLE_CHARS - 1].rstrip() + "…"
    return f"Feedback: {first_line}"


def issue_body(message: str, *, client: Optional[str] = None) -> str:
    text = message.strip()
    if len(text) > MAX_MESSAGE_CHARS:
        text = text[:MAX_MESSAGE_CHARS].rstrip() + "\n\n(trimmed)"
    lines = [
        text or "<!-- What happened, what you expected, or what you'd like GOT to do. -->",
        "",
        "---",
        f"- GOT version: {__version__}",
        f"- OS: {platform.system()} {platform.release()}",
        f"- Python: {platform.python_version()}",
    ]
    if client:
        lines.append(f"- Client: {client}")
    return "\n".join(lines) + "\n"


def feedback_url(message: str = "", *, client: Optional[str] = None) -> str:
    query = urlencode(
        {"title": _title(message), "body": issue_body(message, client=client), "labels": "feedback"}
    )
    return f"{ISSUES_NEW_URL}?{query}"


def open_feedback(message: str = "", *, client: Optional[str] = None, open_browser: bool = True) -> tuple[str, bool]:
    """Return the issue URL and whether a browser was opened."""
    url = feedback_url(message, client=client)
    opened = False
    if open_browser:
        try:
            import webbrowser

            opened = bool(webbrowser.open(url))
        except Exception:
            opened = False
    return url, opened

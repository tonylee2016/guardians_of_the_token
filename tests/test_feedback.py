from urllib.parse import parse_qs, urlparse

from guardians_of_the_token import feedback
from guardians_of_the_token.claude import prompt_guard


def _query(url):
    parsed = urlparse(url)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == feedback.ISSUES_NEW_URL
    return {k: v[0] for k, v in parse_qs(parsed.query).items()}


def test_feedback_url_prefills_title_body_and_environment():
    query = _query(feedback.feedback_url("Prompt guard blocked 'yes please'\nmore detail", client="claude_code"))

    assert query["title"] == "Feedback: Prompt guard blocked 'yes please'"
    assert query["labels"] == "feedback"
    assert query["body"].startswith("Prompt guard blocked 'yes please'\nmore detail")
    assert "GOT version:" in query["body"]
    assert "OS:" in query["body"]
    assert "Python:" in query["body"]
    assert "Client: claude_code" in query["body"]


def test_feedback_url_trims_long_messages_and_titles():
    query = _query(feedback.feedback_url("x" * 10_000))

    assert len(query["title"]) <= len("Feedback: ") + feedback.TITLE_CHARS
    assert "(trimmed)" in query["body"]
    assert len(query["body"]) < feedback.MAX_MESSAGE_CHARS + 500


def test_empty_feedback_leaves_a_placeholder():
    query = _query(feedback.feedback_url(""))

    assert query["title"] == "Feedback: "
    assert "<!--" in query["body"]


def test_open_feedback_print_only_does_not_open_browser(monkeypatch):
    import webbrowser

    monkeypatch.setattr(webbrowser, "open", lambda url: (_ for _ in ()).throw(AssertionError("opened")))

    url, opened = feedback.open_feedback("hi", open_browser=False)

    assert opened is False
    assert url.startswith(feedback.ISSUES_NEW_URL)


def test_feedback_cmd_prints_link(monkeypatch, capsys):
    from guardians_of_the_token import cli

    monkeypatch.setattr("sys.argv", ["guardians", "feedback", "--print", "great", "tool"])
    cli.main()

    out = capsys.readouterr().out
    assert feedback.ISSUES_NEW_URL in out
    assert "great+tool" in out


def test_got_feedback_skill_is_a_prompt_guard_control_command():
    assert "got-feedback" in prompt_guard.GOT_SKILLS


def test_open_feedback_opens_browser_and_handles_failure(monkeypatch):
    import webbrowser

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)
    url, ok = feedback.open_feedback("hi")
    assert ok is True and opened == [url]

    monkeypatch.setattr(webbrowser, "open", lambda url: (_ for _ in ()).throw(RuntimeError("no browser")))
    url, ok = feedback.open_feedback("hi")
    assert ok is False


def test_feedback_cmd_reports_opened_browser(monkeypatch, capsys):
    from guardians_of_the_token import cli

    monkeypatch.setattr(feedback, "open_feedback", lambda message, client=None, open_browser=True: ("https://x", True))
    monkeypatch.setattr("sys.argv", ["guardians", "feedback", "hi"])
    cli.main()

    out = capsys.readouterr().out
    assert "Opened a pre-filled GitHub issue" in out
    assert "https://x" in out

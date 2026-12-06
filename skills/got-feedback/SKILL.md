---
name: got-feedback
description: Send feedback about Guardians of the Token by opening a pre-filled GitHub issue.
---

# /got-feedback

Invoked when the user wants to report a problem with Guardians of the Token
(GOT), suggest an improvement, or say what worked. It opens GitHub's "new
issue" form with their feedback filled in. Nothing is sent until the user
reviews the issue on GitHub and clicks Submit.

## What you should do

1. Take the feedback from what the user typed after `/got-feedback`. If it is
   empty, ask them in one line what they'd like to report.
2. You may tidy it into a short, clear issue (what happened, what they
   expected), but keep it to what the user said. Do **not** add file paths,
   prompts, code, command output or anything else from this session unless the
   user asks you to include it.
3. Show the user the text, then run:

   ```bash
   guardians feedback --client claude_code "<the feedback text>"
   ```

   If `guardians` is not on PATH (for example when the Claude Code plugin
   installed the package into its private venv), use
   `~/.guardians/plugin-venv/bin/guardians feedback ...` instead.

4. Tell the user the issue form is open in their browser (or give them the
   printed link if no browser opened) and that they submit it on GitHub. The
   form already lists their GOT version, OS and Python version.

## Notes

- `/got-feedback` is recognized by the prompt guard as a control command, so it
  is never blocked even in a large session.
- Submitting needs a GitHub account. The issue is public.

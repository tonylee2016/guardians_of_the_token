"""A scripted stand-in for the Anthropic Messages API, so real Claude Code runs in CI for free.

Claude Code talks to it through ``ANTHROPIC_BASE_URL``. The first user message
names a scenario with a marker such as ``[[got-e2e:read_big]]``; the "model"
then asks for that scenario's tool calls one by one, and once they are done
answers with text quoting the last tool result, so the test can see exactly
what reached the model.

Every request body is appended to ``--log`` (JSON lines). Other requests Claude
Code makes on the side (titles, summaries, token counts) get a short text reply.

Run: python fake_anthropic.py --port 8123 --log requests.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

MARKER = re.compile(r"\[\[got-e2e:([a-z_]+)\]\]")

# Scenario -> tool calls the model makes, in order. Paths are relative to the project.
SCENARIOS: dict[str, list[tuple[str, dict[str, Any]]]] = {
    "read_big": [("Read", {"file_path": "{cwd}/big.log"})],
    "read_secret": [("Read", {"file_path": "{cwd}/.env"})],
    "bash_secret": [("Bash", {"command": "cat .env", "description": "Show env file"})],
    "bash_flood": [("Bash", {"command": "seq 1 200000; echo 'FAILED tests/test_pool.py::test_retry'",
                             "description": "Run the noisy job"})],
    # A long session about one topic: no tools, but reports a large context.
    "big_session": [],
}
BIG_SESSION_TOKENS = 760_000  # 76% of the 1M window Claude Code reports

_lock = threading.Lock()


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for block in content or []:
        if block.get("type") == "text":
            parts.append(block.get("text", ""))
        elif block.get("type") == "tool_result":
            parts.append(_text_of(block.get("content")))
    return "\n".join(parts)


def _scenario(messages: list[dict]) -> str | None:
    for message in messages:
        if message.get("role") == "user":
            match = MARKER.search(_text_of(message.get("content")))
            if match:
                return match.group(1)
    return None


def _cwd(body: dict) -> str:
    system = body.get("system")
    text = system if isinstance(system, str) else " ".join(b.get("text", "") for b in system or [])
    match = re.search(r"Primary working directory: (\S+)", text) or re.search(r"Working directory: (\S+)", text)
    return match.group(1) if match else "."


def plan_reply(body: dict) -> dict:
    """The content blocks, stop reason and usage of the next assistant turn."""
    messages = body.get("messages", [])
    scenario = _scenario(messages)
    usage = {"input_tokens": 50, "output_tokens": 10}
    if scenario is None or not body.get("tools"):
        return {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn", "usage": usage}

    if scenario == "big_session":
        usage = {"input_tokens": 100, "cache_read_input_tokens": BIG_SESSION_TOKENS, "output_tokens": 40}
        text = ("I refactored the Postgres connection pool retry logic in the billing service to use "
                "exponential backoff with jitter, and updated tests/test_pool.py.")
        return {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": usage}

    calls_done = sum(
        1 for m in messages if m.get("role") == "assistant"
        for b in (m.get("content") if isinstance(m.get("content"), list) else [])
        if b.get("type") == "tool_use"
    )
    steps = SCENARIOS.get(scenario, [])
    if calls_done < len(steps):
        name, tool_input = steps[calls_done]
        cwd = _cwd(body)
        tool_input = {k: v.replace("{cwd}", cwd) if isinstance(v, str) else v for k, v in tool_input.items()}
        block = {"type": "tool_use", "id": f"toolu_e2e_{scenario}_{calls_done}", "name": name, "input": tool_input}
        return {"content": [block], "stop_reason": "tool_use", "usage": usage}

    last = messages[-1] if messages else {}
    seen = _text_of(last.get("content"))[:4000]
    return {"content": [{"type": "text", "text": f"TOOL RESULT SEEN BY MODEL:\n{seen}"}],
            "stop_reason": "end_turn", "usage": usage}


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    log_path = "requests.jsonl"

    def log_message(self, format: str, *args) -> None:
        return

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._json(200, {"data": [], "has_more": False})

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        path = self.path.split("?")[0]
        with _lock, open(self.log_path, "a") as log:
            log.write(json.dumps({"path": path, "body": body}) + "\n")

        if path.endswith("/count_tokens"):
            self._json(200, {"input_tokens": 100})
            return
        if not path.endswith("/messages"):
            self._json(200, {})
            return

        reply = plan_reply(body)
        message = {
            "id": "msg_e2e", "type": "message", "role": "assistant",
            "model": body.get("model", "claude-sonnet-4-5"), "stop_sequence": None,
        }
        if not body.get("stream"):
            self._json(200, {**message, "content": reply["content"],
                             "stop_reason": reply["stop_reason"], "usage": reply["usage"]})
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        out = [_sse("message_start", {"type": "message_start", "message": {
            **message, "content": [], "stop_reason": None,
            "usage": {**reply["usage"], "output_tokens": 1}}})]
        for index, block in enumerate(reply["content"]):
            if block["type"] == "text":
                out.append(_sse("content_block_start", {"type": "content_block_start", "index": index,
                                                        "content_block": {"type": "text", "text": ""}}))
                out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": index,
                                                        "delta": {"type": "text_delta", "text": block["text"]}}))
            else:
                out.append(_sse("content_block_start", {"type": "content_block_start", "index": index,
                                                        "content_block": {**block, "input": {}}}))
                out.append(_sse("content_block_delta", {"type": "content_block_delta", "index": index, "delta": {
                    "type": "input_json_delta", "partial_json": json.dumps(block["input"])}}))
            out.append(_sse("content_block_stop", {"type": "content_block_stop", "index": index}))
        out.append(_sse("message_delta", {"type": "message_delta",
                                          "delta": {"stop_reason": reply["stop_reason"], "stop_sequence": None},
                                          "usage": {"output_tokens": reply["usage"]["output_tokens"]}}))
        out.append(_sse("message_stop", {"type": "message_stop"}))
        self.wfile.write(b"".join(out))
        self.wfile.flush()
        self.close_connection = True


def make_server(port: int, log_path: str) -> ThreadingHTTPServer:
    handler = type("LoggingHandler", (Handler,), {"log_path": log_path})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--log", default="requests.jsonl")
    args = parser.parse_args()
    make_server(args.port, args.log).serve_forever()


if __name__ == "__main__":
    main()

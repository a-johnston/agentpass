"""Loopback-only Chat Completions fixture for a real Pi scratch instance. Standard library only."""

import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

MODEL = "mock-1"
ACTIONS = {
    "read": ("read", {"path": "/devbox/inbox/note.txt"}),
    "write": ("write", {"path": "/devbox/outbox/report.txt", "content": "Hello from Agentpass!\n"}),
    "bash": ("bash", {"command": "pwd"}),
}


def text(content):
    if isinstance(content, str):
        return content
    return "".join(item.get("text", "") for item in content or [] if item.get("type") == "text")


def script(messages):
    index = max(i for i, message in enumerate(messages) if message["role"] == "user")
    prompt = text(messages[index].get("content")).strip()
    results = [text(m.get("content")) for m in messages[index + 1 :] if m["role"] == "tool"]
    actions = ["read", "write"] if prompt == "multi" else [prompt] if prompt in ACTIONS else []
    if len(results) < len(actions):
        name, args = ACTIONS[actions[len(results)]]
        if prompt == "multi" and name == "write":
            args = {**args, "content": "Inbox read result:\n" + results[0][:4096]}
        return "", (name, args)
    if results:
        return "The tool returned:\n\n```\n" + results[-1][:4096] + "\n```", None
    return prompt, None


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        if self.path != "/v1/models":
            return self.send_error(404)
        self.reply(
            200, {"object": "list", "data": [{"id": MODEL, "object": "model", "context_length": 32768}]}
        )

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.send_error(404)
        try:
            length = int(self.headers.get("Content-Length", 0))
            if not 0 < length <= 4 * 1024 * 1024:
                return self.send_error(400)
            request = json.loads(self.rfile.read(length))
            prompt, tool = script(request["messages"])
        except (KeyError, TypeError, ValueError):
            return self.send_error(400)
        if prompt == "error":
            return self.reply(
                400, {"error": {"message": "Simulated model error", "type": "invalid_request_error"}}
            )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        reply_id = uuid4().hex

        def emit(delta, finish=None):
            choice = {"index": 0, "delta": delta, "finish_reason": finish}
            chunk = {
                "id": reply_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": MODEL,
                "choices": [choice],
            }
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())

        try:
            emit({"role": "assistant"})
            if tool:
                name, args = tool
                fn = {"name": name, "arguments": json.dumps(args)}
                emit(
                    {
                        "tool_calls": [
                            {"id": f"call_{reply_id}", "type": "function", "index": 0, "function": fn}
                        ]
                    }
                )
                emit({}, "tool_calls")
            else:
                if prompt in ("slow", "think"):
                    for word in "Considering the next step…".split():
                        emit({"reasoning_content": word + " "})
                        time.sleep(0.15)
                emit({"content": "**Mock response**\n\n"})
                if prompt in ("slow", "long"):
                    for n in range(60):
                        emit({"content": f"Line {n + 1}\n\n"})
                        time.sleep(0.2 if prompt == "slow" else 0.03)
                else:
                    emit({"content": prompt})
                emit({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        except ConnectionError:
            pass  # Deliberate cancellation.


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        print("Ready", flush=True)
        server.serve_forever()

"""Scripted, authenticated Chat Completions upstream on the launcher's loopback."""

import asyncio
import json
import secrets
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from aiohttp import web

from .gateway import Grant

MODEL = "fixture-preset"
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


class ScriptedModel:
    label = "Dummy (mock-1)"

    def __init__(self):
        self.requests = 0
        self.cancelled = asyncio.Event()

    @asynccontextmanager
    async def serve(self):
        key = secrets.token_urlsafe(32)

        async def complete(request):
            if request.headers.get("Authorization") != f"Bearer {key}":
                raise web.HTTPUnauthorized()
            body = await request.json()
            if body["model"] != MODEL:
                raise web.HTTPNotFound()
            self.requests += 1
            try:
                prompt, tool = script(body["messages"])
            except ValueError as exc:
                raise web.HTTPBadRequest() from exc
            if prompt == "error":
                raise web.HTTPBadRequest(text="Simulated private upstream error")
            try:
                return await stream(request, prompt, tool)
            except (asyncio.CancelledError, ConnectionError):
                self.cancelled.set()
                raise

        app = web.Application(client_max_size=5 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", complete)
        runner = web.AppRunner(app, handler_cancellation=True, access_log=None, shutdown_timeout=2)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            origin = f"http://127.0.0.1:{runner.addresses[0][1]}"
            yield Grant(origin=origin, alias="mock-1", preset=MODEL, key=key)
        finally:
            await runner.cleanup()


async def stream(request, prompt, tool):
    reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await reply.prepare(request)
    reply_id = uuid4().hex

    async def emit(delta, finish=None):
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        chunk = {
            "id": reply_id,
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": MODEL,
            "choices": [choice],
        }
        await reply.write(f"data: {json.dumps(chunk)}\n\n".encode())

    await emit({"role": "assistant"})
    if tool:
        name, args = tool
        fn = {"name": name, "arguments": json.dumps(args)}
        await emit(
            {"tool_calls": [{"id": f"call_{reply_id}", "type": "function", "index": 0, "function": fn}]}
        )
        await emit({}, "tool_calls")
    else:
        if prompt in ("slow", "think"):
            for word in "Considering the next step…".split():
                await emit({"reasoning_content": word + " "})
                await asyncio.sleep(0.15)
        await emit({"content": "**Mock response**\n\n"})
        if prompt in ("slow", "long"):
            for n in range(60):
                await emit({"content": f"Line {n + 1}\n\n"})
                await asyncio.sleep(0.2 if prompt == "slow" else 0.03)
        else:
            await emit({"content": prompt})
        await emit({}, "stop")
    await reply.write(b"data: [DONE]\n\n")
    return reply

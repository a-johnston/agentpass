"""A single live Devbox exec stream grants access to one inference preset."""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import acp
import aiohttp

from . import adapter
from .adapter import MAX_REQUEST, frame
from .completions import completion
from .links import web_url

MAX_RESPONSE = 16 * 1024 * 1024
ERRORS = {
    400: "Unsupported completion request",
    409: "Model busy",
    502: "Inference failed",
    503: "Model unavailable",
    504: "Inference timed out",
}


@dataclass(frozen=True)
class Grant:
    origin: str
    alias: str
    preset: str
    key: str = field(repr=False)

    @property
    def endpoint(self):
        return web_url(self.origin, origin_only=True) + "/v1/chat/completions"


async def events(response, alias):
    """Relay Chat Completions data, not upstream diagnostics or preset names."""
    total = 0
    async for line in response.content:
        total += len(line)
        if total > MAX_RESPONSE:
            raise ValueError("Excessive inference response")
        line = line.strip()
        if not line or line.startswith(b":"):
            continue
        if not line.startswith(b"data:"):
            raise ValueError("Unexpected inference event")
        data = line[5:].strip()
        if data == b"[DONE]":
            yield b"data: [DONE]\n\n"
            return
        event = json.loads(data)
        if not isinstance(event, dict) or "error" in event or not isinstance(event.get("choices"), list):
            raise ValueError("Invalid completion chunk")
        chunk = {key: event[key] for key in ("id", "created", "object", "choices", "usage") if key in event}
        chunk["model"] = alias
        yield b"data: " + json.dumps(chunk, allow_nan=False, ensure_ascii=False).encode() + b"\n\n"
    raise ValueError("Incomplete inference response")


async def complete(client, grant, raw, writer):
    started = False
    try:
        payload = completion(raw, grant.alias, grant.preset)
    except (ValueError, RecursionError):
        error = 400
    else:
        try:
            async with client.post(grant.endpoint, data=payload, allow_redirects=False) as response:
                if response.status != 200:
                    error = response.status if response.status in ERRORS else 502
                elif response.content_type != "text/event-stream":
                    error = 502
                else:
                    async for chunk in events(response, grant.alias):
                        if not started:
                            writer.write(frame(b"200"))
                            started = True
                        writer.write(frame(chunk))
                        await writer.drain()
                    error = None
        except TimeoutError:
            error = 504
        except (aiohttp.ClientError, ValueError, RecursionError):
            error = 502
    if error:
        body = json.dumps({"error": {"message": ERRORS[error]}}).encode()
        if started:
            writer.write(frame(b"data: " + body + b"\n\n"))
        else:
            writer.write(frame(str(error).encode()) + frame(body))
        await writer.drain()
    writer.write(frame(b""))


async def relay(reader, writer, grant):
    # Only the request body crosses from guest to host. No client-selected URL,
    # HTTP headers, cookies, environment proxy, redirects or other bridge routes.
    headers = {
        "Authorization": f"Bearer {grant.key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Accept-Encoding": "identity",
    }
    async with (
        aiohttp.ClientSession(
            headers=headers,
            trust_env=False,
            auto_decompress=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=600, connect=10, sock_read=330),
        ) as client,
        asyncio.TaskGroup() as tasks,
    ):
        active = None
        while True:
            size = int.from_bytes(await reader.readexactly(4))
            if not size:
                # A late cancel after the last SSE chunk is harmless. Never
                # write a second end marker that could poison the next turn.
                if active and active.cancel():
                    await asyncio.gather(active, return_exceptions=True)
                    if active.cancelled():
                        writer.write(frame(b""))
                        await writer.drain()
                continue
            if size > MAX_REQUEST or (active and not active.done()):
                raise ValueError("Invalid inference frame")
            raw = await reader.readexactly(size)
            active = tasks.create_task(complete(client, grant, raw, writer))


async def discard(reader):
    # asyncio can pause a subprocess pipe once its reader fills. Keep draining
    # without retaining bytes while the transport closes stdin and reaps exec.
    while await reader.read(65536):
        pass


@asynccontextmanager
async def gateway(python, grant, *, port=8099):
    """Start before ACP. Lost pipes close the session, never restart the grant."""
    source = Path(adapter.__file__).read_text(encoding="utf-8")
    command = (*python, "-I", "-c", source, str(port), grant.alias)
    async with (
        asyncio.TaskGroup() as cleanup,
        acp.spawn_stdio_transport(*command, env=os.environ, stderr=asyncio.subprocess.DEVNULL) as (
            reader,
            writer,
            _,
        ),
    ):
        try:
            async with asyncio.timeout(20):
                bound = int.from_bytes(await reader.readexactly(2))
                if not bound or (port and port != bound):
                    raise RuntimeError("Inference adapter did not bind the expected port")
            async with asyncio.TaskGroup() as tasks:
                pipe = tasks.create_task(relay(reader, writer, grant))
                try:
                    yield bound
                finally:
                    pipe.cancel()
        finally:
            cleanup.create_task(discard(reader))

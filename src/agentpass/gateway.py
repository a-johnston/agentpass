"""A single live Devbox exec stream grants access to one inference preset."""

import asyncio
import json
from dataclasses import dataclass, field

import aiohttp

from . import adapter
from .adapter import MAX_REQUEST, frame
from .completions import DEFAULT_MAX_TOKENS, completion
from .links import web_url
from .pipe import adapter_pipe

MAX_RESPONSE = 16 * 1024 * 1024
MAX_ERROR = 8192
OVERFLOW = {"code": "context_length_exceeded", "message": "Request exceeds the context window."}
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
    max_tokens: int = DEFAULT_MAX_TOKENS

    @property
    def endpoint(self):
        return web_url(self.origin, origin_only=True) + "/v1/chat/completions"


class ContextOverflow(ValueError):
    pass


def is_context_overflow(body):
    error = body.get("error") if isinstance(body, dict) else None
    if not isinstance(error, dict):
        return False
    message = error.get("message")
    # Basalt Chat Completions reports this wording without a code.
    return error.get("code") == OVERFLOW["code"] or (
        isinstance(message, str) and message.startswith("request exceeds the context window:")
    )


async def context_overflow(response):
    if response.status not in (400, 413) or response.content_type != "application/json":
        return False
    try:
        await response.content.readexactly(MAX_ERROR + 1)
    except asyncio.IncompleteReadError as exc:
        try:
            return is_context_overflow(json.loads(exc.partial))
        except (ValueError, RecursionError):
            pass
    return False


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
        if is_context_overflow(event):
            raise ContextOverflow
        if not isinstance(event, dict) or "error" in event or not isinstance(event.get("choices"), list):
            raise ValueError("Invalid completion chunk")
        chunk = {key: event[key] for key in ("id", "created", "object", "choices", "usage") if key in event}
        chunk["model"] = alias
        yield b"data: " + json.dumps(chunk, allow_nan=False, ensure_ascii=False).encode() + b"\n\n"
    raise ValueError("Incomplete inference response")


async def complete(client, grant, raw, writer):
    started = overflow = False
    try:
        payload = completion(raw, grant.alias, grant.preset, max_tokens=grant.max_tokens)
    except (ValueError, RecursionError):
        error = 400
    else:
        try:
            async with client.post(grant.endpoint, data=payload, allow_redirects=False) as response:
                if response.status != 200:
                    overflow = await context_overflow(response)
                    error = response.status if response.status in ERRORS else 502
                    if overflow:
                        error = 400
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
        except ContextOverflow:
            overflow, error = True, 400
        except TimeoutError:
            error = 504
        except (aiohttp.ClientError, ValueError, RecursionError):
            error = 502
    if error:
        body = json.dumps({"error": OVERFLOW if overflow else {"message": ERRORS[error]}}).encode()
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


def gateway(python, grant, *, port=8099):
    return adapter_pipe(python, adapter, port, relay, grant, grant.alias)

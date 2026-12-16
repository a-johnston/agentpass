import asyncio
import json
import sys
from contextlib import asynccontextmanager

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from agentpass.adapter import MAX_REQUEST, frame
from agentpass.completions import DEFAULT_MAX_TOKENS, completion
from agentpass.gateway import MAX_ERROR, Grant, gateway, relay

REQUEST = {"model": "local", "stream": True, "messages": [{"role": "user", "content": "hello"}]}
CHAT = "/v1/chat/completions"
PYTHON = (sys.executable,)
SSE = {"Content-Type": "text/event-stream"}
FIRST = b'data: {"choices":[{"delta":{"content":"hi"}}],"model":"private","diagnostic":"secret"}\n\n'
DONE = b"data: [DONE]\n\n"


@asynccontextmanager
async def upstream(handler):
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handler)
    async with TestServer(app, handler_cancellation=True) as server:
        yield Grant(str(server.make_url("/").origin()), "local", "private", "host-secret")


def url(port):
    return f"http://127.0.0.1:{port}"


async def test_real_adapter_streams_with_fixed_endpoint_identity_and_headers():
    received = []
    resume = asyncio.Event()

    async def handle(request):
        received.append((request.method, request.path_qs, request.headers, await request.json()))
        reply = web.StreamResponse(headers={**SSE, "X-Private": "secret"})
        await reply.prepare(request)
        await reply.write(FIRST)
        await resume.wait()
        await reply.write(DONE)
        return reply

    async with asyncio.timeout(8), upstream(handle) as grant, gateway(PYTHON, grant, port=0) as port:
        assert grant.key not in repr(grant)
        headers = {"Authorization": "Bearer dummy", "X-Forwarded-For": "somewhere", "Cookie": "guest=cookie"}
        async with aiohttp.ClientSession(url(port), headers=headers) as guest:
            assert (await (await guest.get("/v1/models")).json())["data"] == [
                {"id": "local", "object": "model"}
            ]
            assert (await guest.get("/v1/status")).status == 404
            assert (await guest.post(CHAT + "?other", json=REQUEST)).status == 404
            assert (await guest.post(CHAT, json={**REQUEST, "model": "private"})).status == 400
            assert not received
            async with guest.post(CHAT, json=REQUEST) as response:
                assert response.status == 200 and "X-Private" not in response.headers
                part = await response.content.readuntil(b"\n\n")
                assert b"secret" not in part and b"private" not in part
                event = json.loads(part.removeprefix(b"data: "))
                assert event["model"] == "local" and event["choices"][0]["delta"]["content"] == "hi"
                resume.set()
                assert await response.read() == DONE
        [(method, path, headers, body)] = received
        assert (method, path) == ("POST", CHAT)
        assert headers["Authorization"] == "Bearer host-secret"
        assert "Cookie" not in headers and "X-Forwarded-For" not in headers
        assert body == {
            **REQUEST,
            "model": "private",
            "max_completion_tokens": DEFAULT_MAX_TOKENS,
            "store": False,
        }


@pytest.mark.parametrize(
    "change",
    [
        {"model": "other"},
        {"stream": 1},
        {"store": True},
        {"url": "https://other.invalid/"},
        {"backend_options": {}},
        {"max_completion_tokens": True},
        {"max_completion_tokens": DEFAULT_MAX_TOKENS + 1},
        {"max_tokens": 1},
        {"stream_options": {"include_usage": True, "other": 1}},
        {"messages": []},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]},
        {"messages": [{"role": "user", "content": "ok", "audio": {}}]},
        {"messages": [{"role": "tool", "content": "no call ID"}]},
        {"messages": [{"role": "assistant", "content": None, "tool_calls": [{}]}]},
        {"tools": [{"type": "web_search"}]},
        {
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "f", "parameters": {"items": {"$ref": "https://other.invalid/"}}},
                }
            ]
        },
    ],
)
def test_trusted_side_rejects_unsupported_request_even_without_adapter(change):
    with pytest.raises(ValueError):
        completion(json.dumps(REQUEST | change).encode(), "local", "private")


def test_duplicate_selector_and_invalid_utf8():
    for raw in (b'{"model":"other",' + json.dumps(REQUEST).encode()[1:], b"\xff", b"null"):
        with pytest.raises(ValueError):
            completion(raw, "local", "private")


def test_pi_text_and_function_turn():
    body = {
        **REQUEST,
        "max_completion_tokens": 32,
        "stream_options": {"include_usage": True},
        "tools": [
            {
                "type": "function",
                "function": {"name": "read", "description": "read a file", "parameters": {"type": "object"}},
            }
        ],
        "messages": [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": [{"type": "text", "text": "please read"}]},
            {
                "role": "assistant",
                "content": None,
                "reasoning_content": "checking",
                "tool_calls": [
                    {"type": "function", "id": "call", "function": {"name": "read", "arguments": "{}"}}
                ],
            },
            {"role": "tool", "tool_call_id": "call", "content": "ok"},
        ],
    }
    assert json.loads(completion(json.dumps(body).encode(), "local", "private")) == {
        **body,
        "model": "private",
        "store": False,
    }


async def test_errors_are_local_no_redirect_or_diagnostic_passthrough():
    paths = []
    replies = iter(
        [
            web.Response(status=307, headers={"Location": "/private"}),
            web.Response(status=409, text="secret"),
            web.Response(status=503, text="secret"),
            web.Response(text="secret"),
            web.Response(headers=SSE, body=b'data: {"error":"secret"}\n\n'),
            web.Response(headers=SSE, body=FIRST + b'data: {"error":"secret"}\n\n'),
        ]
    )

    async def handle(request):
        paths.append(request.path)
        return next(replies)

    async with (
        asyncio.timeout(8),
        upstream(handle) as grant,
        gateway(PYTHON, grant, port=0) as port,
        aiohttp.ClientSession(url(port)) as guest,
    ):
        for status in (502, 409, 503, 502, 502, 200):
            async with guest.post(CHAT, json=REQUEST) as response:
                assert response.status == status
                body = await response.read()
                assert b"secret" not in body and b"error" in body and DONE not in body
        assert paths == [CHAT] * 6


async def test_context_overflow_is_recognisable_without_exposing_backend_details():
    basalt = {
        "error": {"type": "invalid_request_error", "message": "request exceeds the context window: secret"}
    }
    coded = {"error": {"code": "context_length_exceeded", "message": "secret", "param": "private"}}
    event = b"data: " + json.dumps(coded).encode() + b"\n\n"
    cases = [
        (web.json_response(basalt, status=400), 400, True),
        (web.json_response(coded, status=413), 400, True),
        (web.Response(headers=SSE, body=event), 400, True),
        (web.Response(headers=SSE, body=FIRST + event), 200, True),
        (web.json_response({"error": {"message": "secret"}}, status=400), 400, False),
        (web.json_response(coded, status=503), 503, False),
        (web.json_response(coded | {"extra": "x" * MAX_ERROR}, status=400), 400, False),
    ]
    replies = iter(reply for reply, _, _ in cases)

    async def handle(request):
        return next(replies)

    async with (
        asyncio.timeout(8),
        upstream(handle) as grant,
        gateway(PYTHON, grant, port=0) as port,
        aiohttp.ClientSession(url(port)) as guest,
    ):
        for _, status, overflow in cases:
            async with guest.post(CHAT, json=REQUEST) as response:
                assert response.status == status
                body = await response.read()
                assert b"secret" not in body and b"private" not in body and DONE not in body
                data = body.strip().split(b"\n\ndata: ")[-1] if status == 200 else body
                error = json.loads(data)["error"]
                if overflow:
                    assert error == {
                        "code": "context_length_exceeded",
                        "message": "Request exceeds the context window.",
                    }
                else:
                    assert "code" not in error and "context window" not in error["message"]


async def test_client_abort_during_startup_frees_slot_and_shutdown_revokes_live_stream():
    started = asyncio.Event()
    aborted = asyncio.Event()
    revoked = asyncio.Event()

    async def handle(request):
        if not started.is_set():
            started.set()
            try:
                await asyncio.Future()
            finally:
                aborted.set()
        reply = web.StreamResponse(headers=SSE)
        await reply.prepare(request)
        await reply.write(FIRST)
        try:
            await asyncio.Future()
        finally:
            revoked.set()

    async with asyncio.timeout(8), upstream(handle) as grant, aiohttp.ClientSession() as guest:
        async with gateway(PYTHON, grant, port=0) as port:
            target = url(port) + CHAT
            pending = asyncio.create_task(guest.post(target, json=REQUEST))
            await started.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            await aborted.wait()
            response = await guest.post(target, json=REQUEST)
            assert b"hi" in await response.content.readline()
        await revoked.wait()
        response.close()
        with pytest.raises(aiohttp.ClientConnectorError):
            await guest.post(target, json=REQUEST)


@pytest.mark.parametrize("bad_header", [(MAX_REQUEST + 1).to_bytes(4), frame(b"{}") + frame(b"{}")])
async def test_oversized_or_overlapping_request_closes_channel(bad_header):
    reader = asyncio.StreamReader()
    reader.feed_data(bad_header)
    grant = Grant("http://127.0.0.1:1", "local", "private", "secret")
    with pytest.raises(ExceptionGroup) as error:
        await asyncio.wait_for(relay(reader, None, grant), 1)
    assert error.value.subgroup(ValueError) is not None


@pytest.mark.parametrize("extra, failure", [(0, asyncio.IncompleteReadError), (1024 * 1024, ValueError)])
async def test_broken_or_flooded_adapter_pipe_ends_session_context(extra, failure):
    grant = Grant("http://127.0.0.1:1", "local", "private", "secret")
    script = f"import sys; sys.stdout.buffer.write((8099).to_bytes(2) + b'x' * {extra})"
    exits = (sys.executable, "-I", "-c", script)
    async with asyncio.timeout(5):
        with pytest.raises(ExceptionGroup) as error:
            async with gateway(exits, grant):
                await asyncio.Future()
    assert error.value.subgroup(failure) is not None

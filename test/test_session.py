import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from agentpass.registry import Registry
from agentpass.server import application
from agentpass.session import History
from dev.demo import Demo

ORIGIN = "https://page.example"
KEY = "a" * 64
OTHER_KEY = "b" * 64


def bearer(token):
    return {"Authorization": f"Bearer {token}", "Origin": ORIGIN}


AUTH = bearer(KEY)
OTHER = bearer(OTHER_KEY)


@pytest.fixture
async def setup():
    registry = Registry()
    token = registry.issue(Demo())
    async with TestClient(TestServer(application(registry, ORIGIN), handler_cancellation=True)) as client:
        yield client, registry, token


async def until(response, state):
    events = []
    async with asyncio.timeout(4):
        while True:
            event = json.loads(await response.content.readline())
            events.append(event)
            if event.get("state") == state:
                return events


async def test_invitation(setup):
    http, registry, token = setup
    invite = bearer(token)
    assert (await http.get("/api/invite")).status == 401
    assert (await http.get("/api/files", headers=invite)).status == 401
    assert (await http.get("/api/events", headers=AUTH)).status == 401
    assert (await http.options("/api/start", headers={"Origin": "https://wrong.example"})).status == 403
    assert (await http.options("/api/start", headers={"Origin": ORIGIN})).status == 204
    info = await http.get("/api/invite", headers=invite)
    assert info.headers["Access-Control-Allow-Origin"] == ORIGIN
    details = await info.json()
    assert not details["claimed"]
    assert details["details"]["Model"] == "Dummy"
    assert registry.invitation(token).session is None
    assert (await http.post("/api/start", headers=invite, data="bad")).status == 400
    replies = await asyncio.gather(
        *[http.post("/api/start", headers=invite, data=k) for k in (KEY, OTHER_KEY)]
    )
    assert sorted(r.status for r in replies) == [204, 409]
    winner = KEY if replies[0].status == 204 else OTHER_KEY
    original = registry.session(winner).agent
    assert (await http.post("/api/start", headers=invite, data=winner)).status == 204
    assert registry.session(winner).agent is original


async def test_one_browser_key_cannot_claim_two_invitations(setup):
    http, registry, token = setup
    second = Demo()
    second.details["Model"] = "Other"
    tokens = [token, registry.issue(second)]
    replies = await asyncio.gather(*(http.post("/api/start", headers=bearer(t), data=KEY) for t in tokens))
    assert sorted(r.status for r in replies) == [204, 409]
    for t, reply, model in zip(tokens, replies, ("Dummy", "Other"), strict=True):
        info = await (await http.get("/api/invite", headers=bearer(t))).json()
        assert info["details"]["Model"] == model
        assert info["claimed"] == (reply.status == 204)
        if not info["claimed"]:
            assert registry.invitation(t).session is None
            assert (await http.post("/api/start", headers=bearer(t), data=OTHER_KEY)).status == 204
        assert (await http.post("/api/start", headers=bearer(t), data=KEY)).status == reply.status
    assert (await http.get("/api/invite", headers=AUTH)).status == 401
    assert (await http.post("/api/start", headers=OTHER, data=KEY)).status == 401
    assert (await http.get("/api/events", headers=bearer(token))).status == 401


async def test_shutdown_rejects_previously_authenticated_start(setup):
    http, registry, token = setup
    pending = registry.invitation(token)
    active = registry.issue(Demo())
    assert (await http.post("/api/start", headers=bearer(active), data=KEY)).status == 204
    session = registry.session(KEY)
    await registry.close()
    assert session.state == "closed"
    assert not registry.claim(pending, OTHER_KEY)
    assert (await http.get("/api/invite", headers=bearer(token))).status == 401
    assert (await http.get("/api/events", headers=AUTH)).status == 401
    with pytest.raises(RuntimeError, match="closed"):
        registry.issue(Demo())


@pytest.mark.parametrize("wildcard", [False, True])
async def test_cross_origin_verification_never_redeems_or_bypasses_auth(wildcard):
    registry = Registry()
    token = registry.issue(Demo())
    origins = {"*"} if wildcard else {ORIGIN, "https://second.example"}
    async with TestClient(TestServer(application(registry, origins))) as http:
        for origin in (ORIGIN, "https://second.example", "https://wrong.example"):
            headers = {"Origin": origin}
            preflight = await http.options("/api/invite", headers=headers)
            if not wildcard and origin not in origins:
                assert preflight.status == 403 and "Access-Control-Allow-Origin" not in preflight.headers
                assert (await http.get("/api/invite", headers=bearer(token) | headers)).status == 403
                continue
            expected = "*" if wildcard else origin
            assert preflight.status == 204 and preflight.headers["Access-Control-Allow-Origin"] == expected
            assert "Authorization" in preflight.headers["Access-Control-Allow-Headers"]
            assert "Access-Control-Allow-Credentials" not in preflight.headers
            denied = await http.get("/api/invite", headers=headers)
            assert denied.status == 401 and denied.headers["Access-Control-Allow-Origin"] == expected
            reply = await http.get("/api/invite", headers=bearer(token) | headers)
            assert reply.headers["Vary"] == "Origin" and not (await reply.json())["claimed"]
            assert (await http.post("/api/start", headers=headers, data=KEY)).status == 401
        assert registry.invitation(token).session is None


async def test_prompt_disconnect_cancel_replay_and_files(setup):
    http, registry, token = setup
    assert (await http.post("/api/start", headers=bearer(token), data=KEY)).status == 204
    session = registry.session(KEY)
    async with http.get("/api/events", headers=AUTH) as stream:
        events = await until(stream, "ready")
        assert events[-1]["agent"] == "Demo"
        assert (await http.post("/api/prompt", headers=AUTH, data="slow")).status == 202
        cursor = (await until(stream, "busy"))[-1]["seq"]
        assert (await http.post("/api/prompt", headers=AUTH, data="oops")).status == 409
        assert json.loads(await stream.content.readline())["update"]["sessionUpdate"] == "agent_thought_chunk"
    assert session.state == "busy"
    assert (await http.post("/api/cancel", headers=AUTH)).status == 204
    async with http.get(f"/api/events?after={cursor}", headers=AUTH) as stream:
        replay = await until(stream, "ready")
        assert replay[0]["seq"] == cursor + 1
        assert replay[-1]["reason"] == "cancelled"
        for text in ("error", "hello"):
            assert (await http.post("/api/prompt", headers=AUTH, data=text)).status == 202
            events = await until(stream, "ready")
            assert events[-1]["reason"] == ("error" if text == "error" else "end_turn")
        updates = [e["update"] for e in events if e["kind"] == "update"]
        assert updates[2]["sessionUpdate"] == "tool_call_update"
        assert updates[-1]["content"]["text"] == "hello"
    assert (await http.post("/api/inbox?name=../bad", headers=AUTH)).status == 400
    assert (await http.post("/api/inbox?name=test", data=b"\x00\xff", headers=AUTH)).status == 201
    assert (await (await http.get("/api/files", headers=AUTH)).json())["inbox"] == [
        {"name": "test", "size": 2}
    ]
    download = await http.get("/api/outbox?name=test", headers=AUTH)
    assert download.headers["Content-Disposition"] == "attachment"
    assert await download.read() == b"\x00\xff"


@pytest.fixture
async def pair(setup):
    http, registry, token = setup
    replies = await asyncio.gather(
        http.post("/api/start", headers=bearer(token), data=KEY),
        http.post("/api/start", headers=bearer(registry.issue(Demo())), data=OTHER_KEY),
    )
    assert all(reply.status == 204 for reply in replies)
    for headers in (AUTH, OTHER):
        async with http.get("/api/events", headers=headers) as stream:
            await until(stream, "ready")
    return http, registry


async def test_independent_turns_replay_cancellation_and_close(pair):
    http, registry = pair
    replies = await asyncio.gather(
        http.post("/api/prompt", headers=AUTH, data="slow"),
        http.post("/api/prompt", headers=OTHER, data="private"),
    )
    assert all(reply.status == 202 for reply in replies)
    async with (
        asyncio.timeout(5),
        http.get("/api/events", headers=AUTH) as first,
        http.get("/api/events", headers=OTHER) as second,
    ):
        for stream, text in ((first, "slow"), (second, "private")):
            await until(stream, "ready")
            events = await until(stream, "busy")
            assert [e["text"] for e in events if e["kind"] == "user"] == [text]
            assert (
                json.loads(await stream.content.readline())["update"]["sessionUpdate"]
                == "agent_thought_chunk"
            )
        assert (await http.post("/api/cancel", headers=AUTH)).status == 204
        assert (await until(first, "ready"))[-1]["reason"] == "cancelled"
        await registry.session(KEY).close()
        await until(first, "closed")
        assert (await until(second, "ready"))[-1]["reason"] == "end_turn"
    assert (await http.post("/api/prompt", headers=AUTH, data="again")).status == 409
    assert (await http.post("/api/prompt", headers=OTHER, data="again")).status == 202


async def test_blocked_transfer_does_not_block_or_expose_another_workspace(pair, monkeypatch):
    http, registry = pair
    box = registry.session(KEY).box
    files = box.files
    started, release = asyncio.Event(), asyncio.Event()

    async def blocked(action, *args):
        if action == "put":
            started.set()
            await release.wait()
        return await files(action, *args)

    monkeypatch.setattr(box, "files", blocked)
    path = "/api/inbox?name=same"
    async with asyncio.timeout(4):
        upload = asyncio.create_task(http.post(path, headers=AUTH, data=b"left"))
        try:
            await started.wait()
            # A listing for this session queues behind its upload, not the other session's upload.
            queued = asyncio.create_task(http.get("/api/files", headers=AUTH))
            assert (await http.post(path, headers=OTHER, data=b"right")).status == 201
        finally:
            release.set()
        assert (await upload).status == 201
        assert (await (await queued).json())["inbox"] == [{"name": "same", "size": 4}]
    for headers, data in ((AUTH, b"left"), (OTHER, b"right")):
        assert await (await http.get("/api/outbox?name=same", headers=headers)).read() == data


async def test_bounded_replay():
    log = History(limit=100)
    for n in range(500):
        log.emit("user", text=str(n))
    assert log.size <= 100
    events = (await anext(log.stream(0))).splitlines()
    assert json.loads(events[0])["seq"] > 1
    assert json.loads(events[-1])["seq"] == 500

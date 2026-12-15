import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from agentpass.server import application
from agentpass.session import History, Session
from dev.demo import Demo

ORIGIN = "https://page.example"
INVITE = {"Authorization": "Bearer invitation", "Origin": ORIGIN}
KEY = "a" * 64
AUTH = {"Authorization": "Bearer " + KEY, "Origin": ORIGIN}


@pytest.fixture
async def setup():
    session = Session(Demo())
    async with TestClient(
        TestServer(application(session, "invitation", ORIGIN), handler_cancellation=True)
    ) as client:
        yield client, session


async def until(response, state):
    events = []
    async with asyncio.timeout(4):
        while True:
            event = json.loads(await response.content.readline())
            events.append(event)
            if event.get("state") == state:
                return events


async def test_invitation(setup):
    http, session = setup
    assert (await http.get("/api/invite")).status == 401
    assert (await http.get("/api/files", headers=INVITE)).status == 401
    assert (await http.get("/api/events", headers=AUTH)).status == 401
    assert (await http.options("/api/start", headers={"Origin": "https://wrong.example"})).status == 403
    assert (await http.options("/api/start", headers={"Origin": ORIGIN})).status == 204
    info = await http.get("/api/invite", headers=INVITE)
    assert info.headers["Access-Control-Allow-Origin"] == ORIGIN
    details = await info.json()
    assert not details["claimed"]
    assert details["details"]["Model"] == "Dummy"
    assert session.agent is None
    assert (await http.post("/api/start", headers=INVITE, data="bad")).status == 400
    replies = await asyncio.gather(
        *[http.post("/api/start", headers=INVITE, data=k) for k in (KEY, "b" * 64)]
    )
    assert sorted(r.status for r in replies) == [204, 409]
    original = session.agent
    winner = KEY if replies[0].status == 204 else "b" * 64
    assert (await http.post("/api/start", headers=INVITE, data=winner)).status == 204
    assert session.agent is original


@pytest.mark.parametrize("wildcard", [False, True])
async def test_cross_origin_verification_never_redeems_or_bypasses_auth(wildcard):
    session = Session(Demo())
    origins = {"*"} if wildcard else {ORIGIN, "https://second.example"}
    async with TestClient(TestServer(application(session, "invitation", origins))) as http:
        for origin in (ORIGIN, "https://second.example", "https://wrong.example"):
            headers = {"Origin": origin}
            preflight = await http.options("/api/invite", headers=headers)
            if not wildcard and origin not in origins:
                assert preflight.status == 403 and "Access-Control-Allow-Origin" not in preflight.headers
                assert (await http.get("/api/invite", headers=INVITE | headers)).status == 403
                continue
            expected = "*" if wildcard else origin
            assert preflight.status == 204 and preflight.headers["Access-Control-Allow-Origin"] == expected
            assert "Authorization" in preflight.headers["Access-Control-Allow-Headers"]
            assert "Access-Control-Allow-Credentials" not in preflight.headers
            denied = await http.get("/api/invite", headers=headers)
            assert denied.status == 401 and denied.headers["Access-Control-Allow-Origin"] == expected
            reply = await http.get("/api/invite", headers=INVITE | headers)
            assert reply.headers["Vary"] == "Origin" and not (await reply.json())["claimed"]
            assert (await http.post("/api/start", headers=headers, data=KEY)).status == 401
        assert session.agent is None


async def test_prompt_disconnect_cancel_replay_and_files(setup):
    http, session = setup
    assert (await http.post("/api/start", headers=INVITE, data=KEY)).status == 204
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


async def test_bounded_replay():
    log = History(limit=100)
    for n in range(500):
        log.emit("user", text=str(n))
    assert log.size <= 100
    events = (await anext(log.stream(0))).splitlines()
    assert json.loads(events[0])["seq"] > 1
    assert json.loads(events[-1])["seq"] == 500

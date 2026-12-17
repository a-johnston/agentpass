import asyncio
from contextlib import asynccontextmanager

import pytest
from aiohttp.test_utils import TestClient, TestServer

from agentpass import presets
from agentpass.manager import Manager
from agentpass.registry import Registry
from agentpass.server import application
from dev.demo import Demo


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def test_full_service_preserves_claims_and_waits_for_real_cleanup(tmp_path, monkeypatch):
    path = tmp_path / "presets.toml"
    path.write_text('[lab]\nharness="pi"\nnetwork="none"\ninference="scripted"\n')
    provisioned, removing, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def scratch(*args, **kwargs):
        await provisioned.wait()
        try:
            yield Demo()
        finally:
            removing.set()
            await finish.wait()

    @asynccontextmanager
    async def gateway(*args):
        yield

    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry(max_sessions=2, max_provisioning=1)
    manager = Manager(registry, path)
    invitations = [manager.issue("lab"), manager.issue("lab")]
    keys = ["a" * 64, "b" * 64]

    async with asyncio.timeout(5), TestClient(TestServer(application(registry, set()))) as http:

        async def start(i):
            return await http.post("/api/start", headers=bearer(invitations[i].token), data=keys[i])

        try:
            results = await asyncio.gather(start(0), start(1))
            codes = [r.status for r in results]
            assert sorted(codes) == [204, 503]
            first, waiting = codes.index(204), codes.index(503)
            assert int(results[waiting].headers["Retry-After"]) > 0
            assert manager.capacity().active == manager.capacity().provisioning == 1
            assert (await start(first)).status == 204  # Retry after losing the successful response.
            assert (
                await http.post("/api/start", headers=bearer(invitations[waiting].token), data=keys[first])
            ).status == 409
            # An existing guest needs a session slot but no provisioning slot.
            attached = registry.issue(Demo())
            assert (await http.post("/api/start", headers=bearer(attached), data="c" * 64)).status == 204
            provisioned.set()
            while manager.capacity().provisioning:
                await asyncio.sleep(0)
            assert manager.capacity().active == 2
            assert (await start(waiting)).status == 503
            stopping = asyncio.create_task(manager.terminate(invitations[first].id))
            await removing.wait()
            assert manager.capacity().active == 2
            assert (await start(waiting)).status == 503
            public = await http.get("/api/invite", headers=bearer(invitations[waiting].token))
            assert not (await public.json())["claimed"] and registry.session(keys[waiting]) is None
        finally:
            provisioned.set()
            finish.set()
        await stopping
        assert manager.capacity().active == 1
        assert (await start(waiting)).status == 204
        assert manager.capacity().active == 2


async def test_startup_failure_releases_capacity_but_keeps_replay(monkeypatch):
    async def fail(self):
        raise OSError("failed to attach")

    monkeypatch.setattr(Demo, "workdir", fail)
    registry = Registry(max_sessions=1)
    first, second = [registry.invitation(registry.issue(Demo())) for _ in range(2)]
    assert registry.claim(first, "a" * 64)
    await first.session.agent
    assert registry.capacity().active == 0
    assert registry.claim(second, "b" * 64)
    assert registry.session("a" * 64).state == "closed"
    await registry.close()


@pytest.mark.parametrize("setting", ["max_sessions", "max_provisioning"])
def test_invalid_limits(setting):
    with pytest.raises(ValueError):
        Registry(**{setting: 0})

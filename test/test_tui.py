import asyncio
import json
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from textual.widgets import DataTable, Static

from agentpass import presets
from agentpass.control import Client
from agentpass.manager import Manager
from agentpass.operator import listen
from agentpass.registry import Registry
from agentpass.server import application
from agentpass.tui import Console
from dev.demo import Demo

CONFIG = '[lab]\nharness="pi"\nnetwork="none"\ninference="scripted"\n'


@pytest.fixture
async def service(tmp_path, monkeypatch):
    @asynccontextmanager
    async def scratch(*args, **kwargs):
        yield Demo()

    @asynccontextmanager
    async def gateway(*args):
        yield

    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "gateway", gateway)
    config = tmp_path / "presets.toml"
    config.write_text(CONFIG)
    registry = Registry(max_sessions=2, max_provisioning=1)
    with TemporaryDirectory() as runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
        async with (
            listen(Manager(registry, config)),
            TestClient(TestServer(application(registry, set()))) as http,
        ):
            yield config, http


async def test_issue_inspect_reload_and_revoke(service):
    config, _ = service
    app, client = Console(), Client()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await pilot.click("#issue")  # From the empty sessions screen, choose a preset.
        await pilot.pause()
        assert app.query_one(DataTable).row_count == 1
        await pilot.click("#issue")
        await pilot.pause()
        key = str(app.screen.query_one("#token", Static).content)
        assert len(key) == 22 and not app.clipboard
        await pilot.click("#copy")
        assert app.clipboard == key
        await pilot.press("escape")
        await pilot.pause()
        [pending] = await client.list_invitations()
        assert key not in repr(app.query_one(DataTable).get_row_at(0))
        config.write_text(CONFIG + "allow_root=true\n")
        await pilot.click("#reload")
        await pilot.click("#confirm")
        await pilot.pause()
        table = app.query_one(DataTable)
        assert str(table.get_row_at(0)[-1]) == "Changed"
        await pilot.click("#inspect")
        await pilot.pause()
        details = str(app.screen.query_one("#detail", Static).content)
        assert "allow_root: no → yes" in details and pending.id in details and key not in details
        await pilot.press("escape")
        await pilot.click("#retire")
        await pilot.press("escape")
        assert (await client.inspect(pending.id)).state == "pending"
        await pilot.click("#retire")
        await pilot.click("#confirm")
        await pilot.pause()
        assert (await client.inspect(pending.id)).state == "revoked"
        assert not table.row_count


async def test_check_only_contacts_accepted_bridge_on_request(service):
    config, _ = service
    client = Client()
    secret = "private-diagnostic-test-key"
    key = config.with_name("bridge.key")
    key.touch(mode=0o600)
    key.write_text(secret)
    seen = []

    async def models(request):
        seen.append((request.path, request.headers.get("Authorization")))
        return web.json_response({"data": [{"id": "chosen"}, {"id": "not-for-display"}]})

    upstream = web.Application()
    upstream.router.add_get("/v1/models", models)
    async with TestServer(upstream) as bridge:
        origin = bridge.make_url("/").origin()
        config.write_text(
            CONFIG.replace('"scripted"', '"bridge"')
            + f'''[lab.bridge]
origin = "{origin}"
preset = "chosen"
key_file = "bridge.key"
'''
        )
        await client.reload()
        key.unlink()
        app = Console()
        async with app.run_test() as pilot:
            await pilot.press("3")
            await pilot.pause()
            assert not seen
            await pilot.click("#check")
            await pilot.pause()
            details = str(app.screen.query_one("#detail", Static).content)
            assert "Model listed" in details and "chosen" in details
            assert secret not in details and "not-for-display" not in details
            assert seen == [("/v1/models", f"Bearer {secret}")]
    assert (await client.check_bridge("lab")).status == "unreachable"


async def test_quit_leaves_session_running_and_reopen_terminates(service):
    _, http = service
    client = Client()
    issued = await client.issue("lab")
    invite = {"Authorization": f"Bearer {issued.token}"}
    key = "a" * 64
    auth = {"Authorization": f"Bearer {key}"}
    assert (await http.post("/api/start", headers=invite, data=key)).status == 204
    async with asyncio.timeout(5), http.get("/api/events", headers=auth) as stream:
        while json.loads(await stream.content.readline()).get("state") != "ready":
            pass
    app = Console()
    async with app.run_test() as pilot:
        await pilot.pause()
        assert app.query_one(DataTable).row_count == 1
        await pilot.press("q")
    assert (await http.post("/api/prompt", headers=auth, data="hello")).status == 202
    async with Console().run_test() as pilot:
        await pilot.pause()
        await pilot.click("#retire")
        await pilot.click("#confirm")
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        assert (await client.inspect(issued.id)).state == "terminated"
        assert (await http.get("/api/files", headers=auth)).status == 401

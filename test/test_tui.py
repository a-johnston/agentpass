import asyncio
import json
from contextlib import asynccontextmanager
from tempfile import TemporaryDirectory

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from textual.widgets import DataTable, Input, Select, Static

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


async def test_guided_setup_through_socket(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    app, client = Console(), Client()
    with TemporaryDirectory() as runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
        async with listen(Manager(Registry())), app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await pilot.click("#new-bridge")
            await pilot.pause()
            await pilot.press("p", "c", "tab")
            app.screen.query_one("#origin", Input).value = "https://pc.example"
            key = app.screen.query_one("#key", Input)
            assert key.password
            key.focus()
            secret = "private-setup-1q2"
            key.value = secret
            await pilot.press("ctrl+shift+a", "ctrl+c")
            assert key.selected_text == secret
            assert not app.clipboard and secret not in app.export_screenshot()
            await pilot.click("#save")
            await pilot.pause()
            assert secret not in app.export_screenshot()
            await pilot.click("#new-preset")
            await pilot.pause()
            assert app.screen.query_one("#inference", Select).value == "named:pc"
            app.screen.query_one("#name", Input).value = "lab"
            app.screen.query_one("#model", Input).value = "my-model"
            app.screen.query_one("#hosts", Input).value = "docs.example.com, github.com"
            app.screen.query_one("#deny", Input).value = "192.0.2.0/24"
            await pilot.click("#retain")
            await pilot.press("down", "enter")
            await pilot.click("#save")
            await pilot.pause()
            assert app.view == "presets" and app.selection().source == "lab"
            [preset] = await client.presets()
            assert preset.bridge == "pc" and preset.model == "my-model"
            assert preset.retain_files and not preset.allow_root
            assert preset.hosts == ("docs.example.com", "github.com")
            assert preset.deny_ipv4 == ("192.0.2.0/24",)
            assert presets.load("lab").model.grant.key == secret
            await pilot.click("#setup")
            await pilot.pause()
            await pilot.click("#entry")
            await pilot.press("down", "enter")
            await pilot.click("#edit")
            await pilot.pause()
            assert app.screen.query_one("#key", Input).value == ""
            app.screen.query_one("#origin", Input).value = "https://other.example"
            await pilot.click("#save")
            await pilot.pause()
            assert "new key" in str(app.screen.query_one("#feedback", Static).content)
            assert await client.presets() == (preset,)


async def test_edit_existing_preset_and_reject_stale_forms(service):
    app, client = Console(), Client()
    issued = await client.issue("lab")
    async with app.run_test(size=(80, 24)) as pilot:
        for stale in (True, False):
            await pilot.pause()
            await pilot.click("#setup")
            await pilot.pause()
            await pilot.click("#edit")
            await pilot.pause()
            assert app.screen.query_one("#name", Input).disabled
            assert not app.screen.query_one("#model-settings").display
            await pilot.click("#root")
            await pilot.press("down", "enter")
            if stale:
                await client.reload()
            await pilot.click("#save")
            await pilot.pause()
            if stale:
                assert "changed" in str(app.screen.query_one("#feedback", Static).content)
                assert not (await client.presets())[0].allow_root
                await pilot.press("escape", "escape")
        assert (await client.presets())[0].allow_root
        record = await client.inspect(issued.id)
        assert not record.settings.allow_root and record.changes[0].field == "allow_root"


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

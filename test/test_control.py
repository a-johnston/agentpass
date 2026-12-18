import asyncio
import json
import signal
import socket
import stat
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer, unused_port

from agentpass import control, presets
from agentpass.manager import Change, Drift, Manager
from agentpass.operator import listen
from agentpass.registry import Registry
from agentpass.server import application
from dev.demo import Demo

CONFIG = '[lab]\nharness = "pi"\nnetwork = "none"\ninference = "scripted"\n'


@pytest.fixture
def runtime(monkeypatch):
    # Socket names have a small platform-specific length limit.
    with TemporaryDirectory() as directory:
        monkeypatch.setenv("XDG_RUNTIME_DIR", directory)
        yield Path(directory)


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "presets.toml"
    path.write_text(CONFIG)
    return path


async def test_socket_lifetime_and_exclusive_ownership(runtime, config):
    manager = Manager(Registry(), config)
    client = control.Client()
    async with listen(manager):
        path = control.socket_path()
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        with pytest.raises(control.ControlError, match="already running"):
            async with listen(manager):
                pytest.fail("replaced a running daemon")
        assert await client.capacity() == manager.capacity()
    assert not path.exists()
    with pytest.raises(control.ControlError):
        await client.capacity()

    # Reject an unrelated file or listener, but recover a socket left by abrupt exit.
    path.write_text("keep")
    with pytest.raises(control.ControlError, match="already in use"):
        async with listen(manager):
            pytest.fail("replaced a file")
    assert path.read_text() == "keep"
    path.unlink()
    with socket.socket(socket.AF_UNIX) as other:
        other.bind(str(path))
        other.listen()
        with pytest.raises(control.ControlError, match="already in use"):
            async with listen(manager):
                pytest.fail("replaced another server")
    async with listen(manager):
        assert await client.presets() == manager.presets()


async def test_no_public_runtime_fallback(runtime, config, monkeypatch):
    directory = runtime / "agentpass"
    directory.mkdir(mode=0o700)
    directory.chmod(0o755)
    with pytest.raises(control.ControlError, match="private runtime directory"):
        async with listen(Manager(Registry(), config)):
            pytest.fail("accepted a shared runtime")
    directory.rmdir()
    directory.symlink_to(runtime)
    with pytest.raises(control.ControlError, match="private runtime directory"):
        await control.Client().capacity()
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    with pytest.raises(control.ControlError, match="XDG_RUNTIME_DIR"):
        await control.Client().capacity()


async def test_only_explicit_operations_and_strict_parameters(runtime, config):
    manager = Manager(Registry(), config)
    async with listen(manager):
        connector = aiohttp.UnixConnector(path=str(control.socket_path()))
        async with aiohttp.ClientSession(connector=connector) as http:
            url = "http://localhost/v1/issue"
            assert (await http.get(url)).status == 405
            assert (await http.post("http://localhost/v1/_issue", json={})).status == 404
            assert (await http.get("http://localhost/api/invite")).status == 404
            headers = {"Origin": "https://example.test"}
            assert (await http.post(url, headers=headers, json={"name": "lab"})).status == 403
            for params in ({}, [], {"name": 1}, {"name": "lab", "allow_root": True}, {"_issue": "x"}):
                assert (await http.post(url, json=params)).status == 400
            assert not manager.list_invitations()


async def test_operator_and_recipient_are_separate_clients(runtime, config, monkeypatch, caplog):
    @asynccontextmanager
    async def scratch(*args, **kwargs):
        yield Demo()

    @asynccontextmanager
    async def gateway(*args):
        yield

    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry(max_sessions=2, max_provisioning=1)
    manager = Manager(registry, config)
    client = control.Client()
    async with listen(manager), TestClient(TestServer(application(registry, set()))) as web:
        issued = await client.issue("lab")
        invite = {"Authorization": f"Bearer {issued.token}"}
        for path in ("/v1/status", "/v1/issue", "/api/v1/issue"):
            assert (await web.post(path, headers=invite, json={"name": "lab"})).status in (404, 405)
        with pytest.raises(control.ControlError, match="Unknown"):
            await client.inspect(issued.token)
        config.write_text(CONFIG + 'network = "private-key"\n')
        for operation in (client.validate, client.reload):
            with pytest.raises(control.ControlError, match="configuration") as error:
                await operation()
            assert "private-key" not in str(error.value)
        config.write_text(CONFIG + "allow_root=true\n")
        assert (await client.validate())[0].allow_root and not (await client.presets())[0].allow_root
        await client.reload()
        [pending] = await client.list_invitations()
        assert pending.changes == (Change("allow_root", False, True),)
        key = "a" * 64
        assert (await web.post("/api/start", headers=invite, data=key)).status == 204
        assert (await client.capacity()).active == 1
        [record] = await client.list_sessions()
        assert record.id == issued.id and record.drift == Drift.CHANGED
        assert issued.token not in repr(record) and key not in repr(record)
        with pytest.raises(control.ControlError, match="record state"):
            await client.revoke(issued.id)
        auth = {"Authorization": f"Bearer {key}"}
        async with asyncio.timeout(5), web.get("/api/events", headers=auth) as stream:
            while json.loads(await stream.content.readline()).get("state") != "ready":
                pass
            assert (await web.post("/api/prompt", headers=auth, data="slow")).status == 202
            while json.loads(await stream.content.readline()).get("state") != "busy":
                pass
            await client.terminate(issued.id)
            events = [json.loads(line) async for line in stream.content if line.strip()]
            assert [e["state"] for e in events if e["kind"] == "state"] == ["closed"]
            assert "Prompt failed" not in caplog.text
        assert (await client.inspect(issued.id)).state == "terminated"
        assert (await web.get("/api/invite", headers=invite)).status == 401
        instance = await client.issue_instance("blue", labels={"System": "host"})
        assert (await client.inspect(instance.id)).settings.labels == (("System", "host"),)
        await client.revoke(instance.id)
        assert not await client.list_invitations()


def command(name):
    return str(Path(sys.executable).parent / name)


@asynccontextmanager
async def daemon(config, port, *, stale=False):
    proc = await asyncio.create_subprocess_exec(
        command("agentpassd"),
        "--port",
        str(port),
        "--config",
        str(config),
        "--max-sessions",
        "2",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(15):
            if stale:
                assert b"stale management socket" in await proc.stderr.readline()
            assert b"listening" in await proc.stderr.readline()
            yield proc
    finally:
        if proc.returncode is None:
            proc.terminate()
        async with asyncio.timeout(10):
            output, errors = await proc.communicate()
    assert not output and not errors


async def test_daemon_and_cli_lifecycle(runtime, config):
    async def cli(*args, success=True):
        proc = await asyncio.create_subprocess_exec(
            command("agentpassctl"), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        output, errors = await proc.communicate()
        assert proc.returncode == (0 if success else 1), errors
        if success:
            assert not errors
            return json.loads(output) if output else None
        assert not output and b"Traceback" not in errors
        return errors

    port = unused_port()
    async with daemon(config, port) as proc:
        assert (await cli("status"))["max_sessions"] == 2
        assert (await cli("configuration"))["presets"][0]["source"] == "lab"
        issued = await cli("issue", "lab")
        token = issued["token"]
        assert token not in repr(await cli("inspect", issued["id"]))
        async with aiohttp.ClientSession() as http:
            response = await http.get(
                f"http://127.0.0.1:{port}/api/invite", headers={"Authorization": f"Bearer {token}"}
            )
            assert (await response.json())["instance"] == "lab"
        assert await cli("revoke", issued["id"]) is None
    assert proc.returncode == 0
    assert not control.socket_path().exists()
    assert b"Cannot reach" in await cli("status", success=False)


async def test_restart_after_crash_recovers_socket_not_old_credentials(runtime, config):
    client = control.Client()
    port = unused_port()
    async with daemon(config, port) as proc:
        old = await client.issue("lab")
        proc.kill()
        assert await proc.wait() == -signal.SIGKILL
    async with daemon(config, port, stale=True), aiohttp.ClientSession() as http:
        assert not await client.list_invitations()
        new = await client.issue("lab")
        for token, status in [(old.token, 401), (new.token, 200)]:
            response = await http.get(
                f"http://127.0.0.1:{port}/api/invite", headers={"Authorization": f"Bearer {token}"}
            )
            assert response.status == status

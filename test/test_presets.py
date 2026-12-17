import asyncio
import json
import sys
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp.test_utils import TestClient, TestServer

from agentpass import cli, devbox, presets
from agentpass.registry import Registry
from agentpass.server import application
from agentpass.session import Session
from dev.demo import Demo
from dev.pi_fixture import PRESETS

CONFIG = '[lab]\nharness = "pi"\nnetwork = "none"\ninference = "scripted"\n'
CREATED = {"id": "devbox-blue", "network": "none", "harness": "pi", "workdir": "/workspace"}
KEY = "a" * 64
AUTH = {"Authorization": "Bearer " + KEY}


def test_preset_cli_reads_local_policy_only(tmp_path, monkeypatch, capsys):
    directory = tmp_path / "agentpass"
    directory.mkdir()
    (directory / "presets.toml").write_text(CONFIG + 'title = "Lab"\nretain_files = true\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr(cli, "describe", AsyncMock(side_effect=AssertionError))
    serve = Mock()
    monkeypatch.setattr(cli, "serve", serve)
    monkeypatch.setattr(sys, "stdin", None)
    cli.main(["--preset", "lab", "--detail", "Host=Example"])
    preset, port, origins = serve.call_args.args
    assert (port, origins) == (8092, set())
    assert preset.title == "Lab" and preset.retain_files and not preset.allow_root
    assert preset.details["Host"] == "Example" and preset.details["Internet access"] == "Disabled"
    assert capsys.readouterr().out == ""
    for args in (
        [],
        ["--instance", "blue", "--preset", "lab"],
        ["--instance", "blue", "--config", str(PRESETS)],
        ["--preset", "missing"],
        ["--preset", "lab", "--detail", "internet access=Allowed"],
    ):
        with pytest.raises(SystemExit, match="2"):
            cli.main(args)
    serve.assert_called_once()


@pytest.mark.parametrize(
    "config",
    [
        CONFIG.replace('"none"', '"default"'),
        CONFIG.replace('"pi"', '"other"'),
        CONFIG.replace('"scripted"', '"unknown"'),
        CONFIG.replace('network = "none"', ""),
        CONFIG + 'repo = "owner/project"',
        CONFIG + 'private_config = "/tmp"',
        CONFIG + 'title = ""',
        CONFIG + "retain_files = 1",
        CONFIG + 'allow_root = "false"',
    ],
)
def test_unsupported_options_do_not_fall_back(tmp_path, config):
    path = tmp_path / "presets.toml"
    path.write_text(config)
    with pytest.raises(ValueError):
        presets.load("lab", path)


@pytest.mark.parametrize("policy", [{}, {"network": "default"}, {"network": "none", "harness": "other"}])
async def test_unconfirmed_policy_removes_only_returned_instance(monkeypatch, policy):
    raw = json.dumps({"id": "devbox-blue", **policy}).encode()
    call = AsyncMock(side_effect=[raw, b""])
    monkeypatch.setattr(devbox, "capture", call)
    with pytest.raises(RuntimeError, match="did not confirm"):
        async with presets.load("playground", PRESETS).open():
            pytest.fail("Unconfirmed guest must not be shared")
    new, remove = call.await_args_list
    assert new.args == (
        "devbox",
        "new",
        "pi",
        "--acp",
        "--json",
        "--no-project",
        "--network",
        "none",
        "--private-config",
        str(presets.PI_CONFIG),
    )
    assert new.kwargs["start_new_session"] and new.kwargs["timeout"] is None
    assert remove.args == ("devbox", "rm", "devbox-blue")


async def test_shutdown_during_creation_collects_late_id_and_skips_inference(monkeypatch):
    started, finish = asyncio.Event(), asyncio.Event()
    commands = []

    async def run(*argv, **kwargs):
        commands.append(argv)
        if argv[1] == "new":
            started.set()
            await finish.wait()
            return json.dumps(CREATED).encode()
        return b""

    monkeypatch.setattr(devbox, "capture", run)
    gateway = Mock(side_effect=AssertionError)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry()
    token = registry.issue(presets.Preset("Lab", retain_files=True, allow_root=True))
    other = registry.issue(Demo())
    assert registry.claim(registry.invitation(token), KEY)
    assert registry.claim(registry.invitation(other), "b" * 64)
    session = registry.session(KEY)
    existing = registry.session("b" * 64)
    async with asyncio.timeout(3):
        await started.wait()
        shutdown = asyncio.create_task(registry.close())
        try:
            # Cleanup of an operator-owned session must not wait for a slow guest build.
            while existing.state != "closed" or not session.agent.cancelling():
                await asyncio.sleep(0)
            assert not shutdown.done()
        finally:
            finish.set()
        await shutdown
        await registry.close()
    new, remove = commands
    assert "--retain-files" in new and "--allow-root" in new
    assert remove == ("devbox", "rm", "devbox-blue")
    assert session.state == "closed" and session.box is None
    gateway.assert_not_called()


@pytest.mark.parametrize(
    "result", [OSError("private details"), b"invalid", b'{"id":"blue"}', b'{"id":"--all"}']
)
async def test_startup_failure_is_terminal_and_does_not_guess_ownership(monkeypatch, result):
    run = AsyncMock(side_effect=[result])
    monkeypatch.setattr(devbox, "capture", run)
    registry = Registry()
    token = registry.issue(presets.load("playground", PRESETS))
    invite = {"Authorization": f"Bearer {token}"}
    async with TestClient(TestServer(application(registry, "https://app.example"))) as http:
        for _ in range(2):
            assert (await http.post("/api/start", headers=invite, data=KEY)).status == 204
            await registry.session(KEY).agent
        response = await http.get("/api/events", headers=AUTH)
        body = await response.read()
        events = [json.loads(line) for line in body.splitlines()]
        assert [e["state"] for e in events] == ["provisioning", "closed"]
        assert events[-1]["reason"] == "startup_failed" and b"private details" not in body
        assert (await http.get("/api/files", headers=AUTH)).status == 409
        assert (await http.post("/api/start", headers=invite, data="b" * 64)).status == 409
    run.assert_awaited_once()


@pytest.mark.parametrize("managed", [True, False])
async def test_failed_attach_removes_only_managed_guests(monkeypatch, managed):
    steps = []

    async def run(*argv, **kwargs):
        steps.append(argv[1])
        if argv[1] == "new":
            return json.dumps(CREATED).encode()
        if argv[1] == "exec":
            raise OSError("working directory unavailable")
        assert argv == ("devbox", "rm", CREATED["id"])
        return b""

    @asynccontextmanager
    async def gateway(python, grant):
        steps.append("grant")
        try:
            yield
        finally:
            steps.append("revoke")

    monkeypatch.setattr(devbox, "capture", run)
    monkeypatch.setattr(presets, "gateway", gateway)
    session = Session(presets.load("reports", PRESETS) if managed else devbox.Devbox("blue"))
    session.start()
    await session.agent
    await session.close()
    assert session.state == "closed" and session.box is None
    assert steps == (["new", "grant", "exec", "revoke", "rm"] if managed else ["exec"])


async def test_inspection_retries_and_orderly_shutdown(monkeypatch):
    steps = []
    release = asyncio.Event()

    async def run(*argv, **kwargs):
        steps.append(argv[1])
        if argv[1] == "new":
            await release.wait()
            return json.dumps(CREATED).encode()
        assert argv[2] == CREATED["id"]
        if argv[1] == "exec":
            return b"/workspace\n"
        assert argv[1] == "rm"
        return b""

    @asynccontextmanager
    async def gateway(python, grant):
        assert python == ("devbox", "exec", CREATED["id"], "python3")
        steps.append("grant")
        try:
            yield
        finally:
            steps.append("revoke")

    monkeypatch.setattr(devbox, "capture", run)
    monkeypatch.setattr(devbox.Devbox, "command", Demo.command)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry()
    token = registry.issue(presets.load("reports", PRESETS))
    invite = {"Authorization": f"Bearer {token}"}
    app = application(registry, "https://app.example")
    async with asyncio.timeout(6), TestClient(TestServer(app, handler_cancellation=True)) as http:
        for _ in range(2):
            info = await (await http.get("/api/invite", headers=invite)).json()
            assert info["instance"] == "Pi reports" and not info["claimed"]
            assert "Retained" in info["details"]["Inbox and Outbox"]
        assert not steps and registry.invitation(token).session is None
        assert (await http.post("/api/start", headers=invite, data="bad")).status == 400
        assert registry.invitation(token).session is None
        try:
            replies = await asyncio.gather(
                *[http.post("/api/start", headers=invite, data=KEY) for _ in range(3)]
            )
            assert [r.status for r in replies] == [204] * 3
            assert (await http.post("/api/start", headers=invite, data="b" * 64)).status == 409
            assert (await http.get("/api/files", headers=AUTH)).status == 409
            assert (await http.post("/api/prompt", headers=AUTH, data="early")).status == 409
            assert steps == ["new"]
        finally:
            release.set()
        async with http.get("/api/events", headers=AUTH) as response:
            for state in ("provisioning", "starting", "ready"):
                assert json.loads(await response.content.readline())["state"] == state
        session = registry.session(KEY)
        assert session.box.instance == CREATED["id"]
        assert (await (await http.get("/api/invite", headers=invite)).json())["instance"] == "Pi reports"
    assert session.state == "closed" and session.box is None
    assert steps == ["new", "grant", "exec", "revoke", "rm"]

import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager
from ipaddress import IPv4Address
from unittest.mock import AsyncMock, Mock

import pytest

from agentpass import egress, presets
from agentpass.adapter import frame
from agentpass.devbox import Devbox
from dev.pi_fixture import PRESETS

HOST = "packages.example.com"
IP = IPv4Address("93.184.216.34")  # Numeric test input only; all dials below are intercepted.


@pytest.mark.parametrize(
    "hosts",
    [
        [],
        ["localhost"],
        ["internal.lan"],
        ["Example.com"],
        ["*.example.com"],
        ["127.0.0.1"],
        ["[::1]"],
        ["example.com:443"],
        ["http://example.com"],
        ["foo@bar.com"],
        [HOST] * 33,
        HOST,
        [42],
    ],
)
def test_exact_names_only(hosts):
    with pytest.raises(ValueError):
        egress.Policy.load({"hosts": hosts})


@pytest.mark.parametrize(
    "settings",
    [
        'network="none"\nproxy.hosts=["github.com"]',
        'network="proxy"',
        'network="proxy"\nproxy.hosts=[]',
        'network="proxy"\nproxy.hosts=["github.com"]\nproxy.port=8080',
        'network="proxy"\nproxy.hosts=["github.com"]\nproxy.deny_ipv4=["::/0"]',
    ],
)
def test_no_proxy_fallback_or_weaker_policy(tmp_path, settings):
    path = tmp_path / "preset.toml"
    path.write_text('[bad]\nharness="pi"\ninference="scripted"\n' + settings)
    with pytest.raises(ValueError):
        presets.load("bad", path)


@pytest.mark.parametrize(
    "bad",
    [
        "0.0.0.0",
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.10.1",
        "169.254.169.254",
        "100.64.0.1",
        "168.63.129.16",
        "192.0.0.9",
        "192.88.99.1",
        "198.18.0.1",
        "203.0.113.5",
        "224.0.0.1",
        "255.255.255.255",
        "8.8.8.8",
    ],
)
async def test_even_one_excluded_answer_rejects_entire_policy(monkeypatch, bad):
    policy = egress.Policy.load({"hosts": [HOST], "deny_ipv4": ["8.8.8.0/24"]})
    monkeypatch.setattr(egress, "local", lambda ip: False)
    monkeypatch.setattr(egress, "addresses", AsyncMock(return_value=(IP, IPv4Address(bad))))
    with pytest.raises(ValueError, match="excluded"):
        await policy.pin()


async def test_host_address_and_bridge_alias_block_before_creation(monkeypatch):
    lookup = AsyncMock(return_value=(IP,))
    launch = Mock(side_effect=AssertionError)
    monkeypatch.setattr(egress, "addresses", lookup)
    monkeypatch.setattr(egress, "local", lambda ip: True)
    monkeypatch.setattr(presets, "scratch_pi", launch)
    target = presets.load("github", PRESETS)
    lookup.assert_not_called()
    assert target.details["Proxy hosts"] == "github.com"
    with pytest.raises(ValueError, match="excluded"):
        async with target.open():
            pytest.fail("Unsafe destination")
    launch.assert_not_called()
    monkeypatch.setattr(egress, "local", lambda ip: False)
    with pytest.raises(ValueError, match="excluded"):
        await target.web.pin("https://pc.example.com")


async def test_policy_failure_leaves_no_seed_or_guest(monkeypatch):
    steps = []
    config = None

    @asynccontextmanager
    async def scratch(directory, **kwargs):
        nonlocal config
        config = directory
        assert directory != presets.PI_CONFIG and (directory / "models.json").is_file()
        assert "github.com" in (directory / "AGENTS.md").read_text()
        assert json.loads((directory / "settings.json").read_bytes())["defaultModel"] == "mock-1"
        steps.append("create")
        try:
            yield Devbox("devbox-red")
        finally:
            steps.append("remove")

    @asynccontextmanager
    async def broken_proxy(python, policy):
        assert policy == {b"github.com:443": IP}
        steps.append("proxy")
        raise RuntimeError("relay failed")
        yield

    monkeypatch.setattr(egress, "addresses", AsyncMock(return_value=(IP,)))
    monkeypatch.setattr(egress, "local", lambda ip: False)
    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "proxy", broken_proxy)
    with pytest.raises(RuntimeError, match="relay failed"):
        async with presets.load("github", PRESETS).open():
            pytest.fail("Unfiltered session")
    assert steps == ["create", "proxy", "remove"] and not config.exists()


async def test_real_adapter_pins_numeric_destination_and_rechecks_each_connect(monkeypatch):
    calls = []
    lookup = AsyncMock(side_effect=[(IP,), (IPv4Address("127.0.0.1"),)])
    monkeypatch.setattr(egress, "addresses", lookup)
    monkeypatch.setattr(egress, "local", lambda ip: False)
    table = await egress.Policy.load({"hosts": [HOST]}).pin()
    dial = asyncio.open_connection

    async def echo(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)

    async def capture(host, port, **kwargs):
        calls.append((host, port, kwargs))
        assert (
            host == str(IP)
            and port == 443
            and kwargs == {"family": socket.AF_INET, "flags": socket.AI_NUMERICHOST}
        )
        return await dial(*server.sockets[0].getsockname())

    monkeypatch.setattr(egress.asyncio, "open_connection", capture)
    async with asyncio.timeout(10), server, egress.proxy((sys.executable,), table, port=0) as port:

        async def connect(authority, code):
            reader, writer = await dial("127.0.0.1", port)
            writer.write(f"CONNECT {authority} HTTP/1.1\r\nHost: {HOST}:443\r\n\r\n".encode())
            response = await reader.readuntil(b"\r\n\r\n")
            assert int(response.split()[1]) == code
            if code == 200:
                blob = bytes(range(256)) * 800
                writer.write(blob)
                assert await reader.readexactly(len(blob)) == blob
            writer.close()
            await writer.wait_closed()

        await connect(f"{HOST}:443", 200)
        await connect("localhost:443", 403)
        await connect(f"{HOST}:80", 403)
        await connect(f"{HOST}@other.example.com:443", 403)
        await connect(f"{HOST.upper()}:443", 200)
        monkeypatch.setattr(egress, "local", lambda ip: True)
        await connect(f"{HOST}:443", 403)
        assert len(calls) == 2
        lookup.assert_awaited_once_with(HOST)


async def test_guest_bypassing_adapter_cannot_request_arbitrary_dials(monkeypatch):
    dial = AsyncMock(side_effect=AssertionError)
    monkeypatch.setattr(egress.asyncio, "open_connection", dial)
    reader = asyncio.StreamReader()
    reader.feed_data(frame(b"127.0.0.1:443") + frame(b"not-approved.com:443") + (4096).to_bytes(4))
    writer = Mock(drain=AsyncMock())
    with pytest.raises(ValueError, match="Oversized"):
        await egress.relay(reader, writer, {b"github.com:443": IP})
    assert [call.args for call in writer.write.call_args_list] == [(b"N",), (b"N",)]
    dial.assert_not_awaited()

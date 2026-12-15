import base64
import json
import sys
from io import StringIO
from unittest.mock import AsyncMock

import pytest

from agentpass import cli, devbox, guest_files
from agentpass.devbox import capture
from agentpass.links import invitation, web_url
from agentpass.scripted import script


def test_stdio(monkeypatch):
    monkeypatch.setattr(sys, "stdin", StringIO("https://AGENT.example:443/\n"))
    out = []
    monkeypatch.setattr(cli, "serve", lambda *args: out.append(args))
    monkeypatch.setattr(cli, "describe", AsyncMock(return_value={"Harness": "Pi"}))
    cli.main(["--instance", "blue", "--frontend", "https://pages.example/app/", "--detail", "Model=Mock"])
    box, port, frontend, backend = out[0]
    assert (box.instance, port, backend) == ("blue", 8092, "https://agent.example")
    assert box.details == {"Harness": "Pi", "Model": "Mock"}
    token = "-" * 22
    url = invitation(frontend, backend, token)
    page, fragment = url.split("#")
    assert page == "https://pages.example/app/"
    prefix, value, host = fragment.split(".")
    assert (prefix, value) == ("i", token)
    assert base64.urlsafe_b64decode(host + "==") == b"agent.example"
    assert invitation(backend + "/app/", backend, token) == backend + "/app/#i." + token


async def test_public_details(monkeypatch):
    release = b'NAME=Ubuntu\nPRETTY_NAME="Ubuntu 24.04 LTS"\n'
    rows = [
        {"id": "devbox-blue", "harness": "pi", "project": "/private"},
        {"id": "devbox-red", "harness": "other"},
    ]
    monkeypatch.setattr(devbox, "capture", AsyncMock(side_effect=[release, json.dumps(rows).encode()]))
    assert await devbox.describe("blue") == {"System": "Ubuntu 24.04 LTS", "Harness": "Pi"}


@pytest.mark.parametrize(
    "value", ["http://host", "https://host/a", "https://x@host", "file:///x", "https://host?q"]
)
def test_origin_validation(value):
    with pytest.raises(ValueError):
        web_url(value, origin_only=True)


async def test_live_file_commands(monkeypatch):
    box = devbox.Devbox("devbox-blue")
    listing = {"inbox": [], "outbox": [{"name": "--saved", "size": 2}]}
    run = AsyncMock(side_effect=[json.dumps(listing).encode(), b"", b"\x00\xff", OSError("duplicate")])
    monkeypatch.setattr(devbox, "capture", run)
    command = ("devbox", "files", box.instance)
    assert await box.files("list") == listing
    run.assert_awaited_with(*command, limit=guest_files.MAX_LISTING)
    await box.files("put", "-a b*.txt", b"\x00\xff")
    run.assert_awaited_with(*command, "--put=-a b*.txt", data=b"\x00\xff", limit=0)
    assert await box.files("get", "--saved") == b"\x00\xff"
    run.assert_awaited_with(*command, "--get=--saved", limit=guest_files.MAX_BYTES)
    with pytest.raises(OSError):
        await box.files("put", "-a b*.txt", b"replacement")
    for name in ["", "..", "./out", "/etc/passwd", "a\\b", "bad\n"]:
        with pytest.raises(ValueError):
            await box.files("get", name)
    with pytest.raises(ValueError):
        await box.files("saved", "out")
    assert run.await_count == 4


@pytest.mark.parametrize(
    "item", [{"name": "../x", "size": 1}, {"name": "x", "size": -1}, {"name": "x", "size": True}]
)
def test_reject_invalid_file_listings(item):
    with pytest.raises(ValueError):
        guest_files.listing(json.dumps({"inbox": [], "outbox": [item]}).encode())


async def test_capture_is_bounded():
    with pytest.raises(ValueError):
        await capture(sys.executable, "-c", "print('a' * 100000)", limit=10)


def test_mock_uses_fixed_tools_and_stops():
    messages = [{"role": "user", "content": [{"type": "text", "text": "multi"}]}]
    assert script(messages)[1] == ("read", {"path": "/devbox/inbox/note.txt"})
    messages.append({"role": "tool", "content": "hello"})
    name, args = script(messages)[1]
    assert name == "write" and "hello" in args["content"]
    messages.append({"role": "tool", "content": "ok"})
    assert script(messages)[1] is None

import base64
import json
import sys
from io import StringIO
from unittest.mock import AsyncMock

import pytest

from agentpass import cli, devbox, guest_files
from agentpass.devbox import capture
from agentpass.links import invitation, web_url
from dev.mock_server import script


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


async def test_file_helper(tmp_path):
    inbox = tmp_path / "inbox"
    outbox = tmp_path / "outbox"
    inbox.mkdir()
    outbox.mkdir()
    code = "from agentpass.guest_files import transfer; import sys; transfer(*sys.argv[1:])"

    async def run(action, name="", data=b""):
        return await capture(sys.executable, "-c", code, action, name, str(inbox), str(outbox), data=data)

    await run("put", "hello world", b"\x00\xff")
    assert (inbox / "hello world").read_bytes() == b"\x00\xff"
    with pytest.raises(OSError):
        await run("put", "hello world", b"replace")
    (outbox / "link").symlink_to(inbox / "hello world")
    (outbox / "out").write_bytes(b"\x00test")
    assert json.loads(await run("list"))["outbox"] == [{"name": "out", "size": 5}]
    assert await run("get", "out") == b"\x00test"
    with pytest.raises(OSError):
        await run("get", "link")
    for name in ["", "..", "./out", "/etc/passwd", "a\\b", "bad\n"]:
        assert not guest_files.valid(name)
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

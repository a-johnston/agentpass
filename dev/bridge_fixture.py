"""Run the actual llm-launcher bridge with an on-demand scripted backend, no GPU."""

import argparse
import asyncio
import json
import os
import secrets
import socket
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from aiohttp import web

from agentpass.presets import load
from agentpass.scripted import MODEL, script, stream


async def models(request):
    return web.json_response({"data": [{"id": MODEL}]})


async def complete(request):
    body = await request.json()
    # The gateway translates session-model -> desktop-test. The real bridge
    # translates desktop-test -> fixture-preset and strips its own credential.
    if body["model"] != MODEL or "Authorization" in request.headers or "CHAT_BRIDGE_API_KEY" in os.environ:
        raise web.HTTPForbidden()
    print("fixture:request", flush=True)
    prompt, tool = script(body["messages"])
    if prompt == "github":
        system = next(m["content"] for m in body["messages"] if m["role"] == "system")
        if "https_proxy=http://127.0.0.1:8100" not in system:
            raise web.HTTPBadRequest(text="Missing proxy instructions")
        command = (
            "https_proxy=http://127.0.0.1:8100 git ls-remote https://github.com/octocat/Hello-World.git HEAD"
        )
        tool = ("bash", {"command": command})
    try:
        return await stream(request, prompt, tool)
    except (asyncio.CancelledError, ConnectionError):
        print("fixture:cancelled", flush=True)
        raise


class Monitor:
    def __init__(self):
        self.ready = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.requests = 0

    async def watch(self, output):
        async for line in output:
            if b"Uvicorn running on" in line:
                self.ready.set()
            elif line.strip() == b"fixture:request":
                self.requests += 1
            elif line.strip() == b"fixture:cancelled":
                self.cancelled.set()
            else:
                print(line.decode(errors="replace").rstrip(), file=sys.stderr)
        self.ready.set()


@asynccontextmanager
async def bridge_preset(launcher, *, proxy=False):
    with TemporaryDirectory(prefix="agentpass-test-") as tmp:
        root = Path(tmp)
        key = secrets.token_urlsafe(32)
        keyfile = root / "key"
        keyfile.touch(mode=0o600)
        keyfile.write_text(key)
        with socket.socket() as a, socket.socket() as b:
            a.bind(("127.0.0.1", 0))
            b.bind(("127.0.0.1", 0))
            port, backend = a.getsockname()[1], b.getsockname()[1]
        config = root / "launcher.toml"
        config.write_text(f"""[backends.fixture]
cwd = {json.dumps(str(Path(__file__).resolve().parents[1]))}
argv = [{json.dumps(sys.executable)}, "-m", "dev.bridge_fixture"]
[backends.fixture.network]
host-flag = "--host"
port-flag = "--port"
port = {backend}
[presets.desktop-test]
backend = "fixture"
context-length = 32768
""")
        presets = root / "agentpass.toml"
        network = 'network = "proxy"\nproxy.hosts = ["github.com"]' if proxy else 'network = "none"'
        presets.write_text(f"""[reports]
title = "Pi reports"
harness = "pi"
{network}
retain_files = true
inference = "bridge"
[reports.bridge]
origin = "http://127.0.0.1:{port}"
preset = "desktop-test"
label = "Test desktop"
key_file = "key"
""")
        target = load("reports", presets)
        env = dict(os.environ, CHAT_BRIDGE_API_KEY=key)
        env.pop("CHAT_BRIDGE_KEYSTORE", None)
        proc = await asyncio.create_subprocess_exec(
            launcher,
            "--bridge",
            "--config",
            str(config),
            "--port",
            str(port),
            "desktop-test",
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        monitor = Monitor()
        watcher = asyncio.create_task(monitor.watch(proc.stdout))
        try:
            await asyncio.wait_for(monitor.ready.wait(), 15)
            if watcher.done():
                raise RuntimeError("Test bridge exited before listening")
            yield target, monitor
        finally:
            if proc.returncode is None:
                proc.terminate()
            await proc.wait()
            await watcher


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=["127.0.0.1"], required=True)
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    app = web.Application()
    app.router.add_get("/v1/models", models)
    app.router.add_post("/v1/chat/completions", complete)
    web.run_app(app, host=args.host, port=args.port, handler_cancellation=True, access_log=None)

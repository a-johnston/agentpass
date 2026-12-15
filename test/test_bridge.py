import json
import sys

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from agentpass.gateway import gateway
from agentpass.presets import load
from agentpass.server import application
from agentpass.session import Session

KEY = "upstream-only-key"
CONFIG = """[work]
title = "Pi workbench"
harness = "pi"
network = "none"
inference = "bridge"
[work.bridge]
origin = "https://pc.example"
preset = "private-preset"
key_file = "secret"
label = "My local model"
context_window = 65536
"""


@pytest.fixture
def config(tmp_path):
    secret = tmp_path / "secret"
    secret.touch(mode=0o600)
    secret.write_text(KEY + "\n")
    path = tmp_path / "presets.toml"
    path.write_text(CONFIG)
    return path


async def test_private_settings_not_in_invite_or_seed(config):
    target = load("work", config)
    session = Session(target)
    async with TestClient(TestServer(application(session, "i", "https://app.example"))) as client:
        reply = await client.get("/api/invite", headers={"Authorization": "Bearer i"})
        info = await reply.json()
        assert info["details"]["Model"] == "My local model" and session.agent is None
    with target.model.seed() as seed:
        models = json.loads((seed / "models.json").read_bytes())
        settings = json.loads((seed / "settings.json").read_bytes())
        provider = models["providers"][settings["defaultProvider"]]
        assert provider["baseUrl"] == "http://127.0.0.1:8099/v1" and provider["apiKey"] == "dummy"
        [model] = provider["models"]
        assert model["id"] == settings["defaultModel"] == "session-model"
        assert model["contextWindow"] == 65536
        public = repr((target, target.model, info, models, settings))
        for hidden in (KEY, "private-preset", "pc.example", "secret"):
            assert hidden not in public
    assert not seed.exists()


@pytest.mark.parametrize(
    "old,new",
    [
        ("https://pc.example", "http://pc.example"),
        ("pc.example", "user@pc.example"),
        ("pc.example", "pc.example/v1"),
        ("private-preset", ""),
        ("65536", "false"),
        ("65536", "4096"),
        ("key_file", "api_key"),
        ('inference = "bridge"', 'inference = "scripted"'),
        ("[work.bridge]", "[other.bridge]"),
    ],
)
def test_bad_configuration_fails_before_invitation(config, old, new):
    config.write_text(CONFIG.replace(old, new))
    with pytest.raises(ValueError):
        load("work", config)


def test_key_permissions_and_invalid_contents_are_not_logged(config):
    key = config.with_name("secret")
    key.chmod(0o644)
    with pytest.raises(ValueError, match="chmod 600"):
        load("work", config)
    key.chmod(0o600)
    for text in ("", KEY + "\nother", KEY + " ", KEY * 300):
        key.write_text(text)
        with pytest.raises(ValueError) as exc:
            load("work", config)
        assert KEY not in str(exc.value)
    key.unlink()
    with pytest.raises(FileNotFoundError):
        load("work", config)
    key.symlink_to(config)
    with pytest.raises(OSError):
        load("work", config)


async def test_configured_bridge_only_connects_for_valid_inference(config):
    seen = []

    async def complete(request):
        seen.append((request.path, request.headers.get("Authorization"), (await request.json())["model"]))
        raise web.HTTPServiceUnavailable(text="sensitive upstream diagnostics")

    app = web.Application()
    app.router.add_route("*", "/{rest:.*}", complete)
    async with TestServer(app) as upstream:
        origin = str(upstream.make_url("/").origin())
        config.write_text(CONFIG.replace("https://pc.example", origin))
        target = load("work", config)
        async with target.model.serve() as grant, gateway((sys.executable,), grant, port=0) as port:
            async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as client:
                assert (await client.get("/v1/models")).status == 200
                data = {
                    "stream": True,
                    "model": "private-preset",
                    "messages": [{"role": "user", "content": "hi"}],
                }
                assert (await client.post("/v1/chat/completions", json=data)).status == 400
                assert not seen
                data["model"] = "session-model"
                reply = await client.post("/v1/chat/completions", json=data)
                assert reply.status == 503 and "sensitive" not in await reply.text()
                assert seen == [("/v1/chat/completions", f"Bearer {KEY}", "private-preset")]

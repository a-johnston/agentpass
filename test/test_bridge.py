import json
import sys

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from agentpass.completions import DEFAULT_MAX_TOKENS
from agentpass.gateway import gateway
from agentpass.presets import load
from agentpass.registry import Registry
from agentpass.server import application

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


@pytest.mark.parametrize("limit", [None, 32768])
async def test_private_settings_not_in_invite_or_seed(config, limit):
    if limit is not None:
        with config.open("a") as source:
            source.write(f"max_tokens = {limit}\n")
    target = load("work", config)
    registry = Registry()
    token = registry.issue(target)
    async with TestClient(TestServer(application(registry, "https://app.example"))) as client:
        reply = await client.get("/api/invite", headers={"Authorization": f"Bearer {token}"})
        info = await reply.json()
        assert info["details"]["Model"] == "My local model" and registry.invitation(token).session is None
    with target.model.seed() as seed:
        models = json.loads((seed / "models.json").read_bytes())
        settings = json.loads((seed / "settings.json").read_bytes())
        provider = models["providers"][settings["defaultProvider"]]
        assert provider["baseUrl"] == "http://127.0.0.1:8099/v1" and provider["apiKey"] == "dummy"
        [model] = provider["models"]
        assert model["id"] == settings["defaultModel"] == "session-model"
        assert model["contextWindow"] == 65536
        assert model["maxTokens"] == target.model.grant.max_tokens == (limit or DEFAULT_MAX_TOKENS)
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
        ("65536", '65536\nmax_tokens = "32768"'),
        ("65536", "65536\nmax_tokens = true"),
        ("65536", "65536\nmax_tokens = 0"),
        ("65536", "65536\nmax_tokens = 32769"),
        ("65536", "32768\nmax_tokens = 32768"),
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


@pytest.mark.parametrize(
    "status,body,expected",
    [
        (401, b"private reason", "denied"),
        (403, b"private reason", "denied"),
        (302, b"", "unavailable"),
        (503, b"", "unavailable"),
        (200, b'{"data":[{"id":"private-preset-other"}]}', "missing"),
        (200, b'{"data":[{}]}', "invalid"),
        (200, b"not JSON", "invalid"),
        (200, b'{"data":[]}' + b" " * (1024 * 1024), "invalid"),
    ],
)
async def test_bridge_diagnostic_does_not_follow_redirects_or_expose_errors(config, status, body, expected):
    paths = []

    async def respond(request):
        paths.append(request.path)
        return web.Response(status=status, body=body, headers={"Location": "/elsewhere"})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", respond)
    async with TestServer(app) as server:
        origin = str(server.make_url("/").origin())
        config.write_text(CONFIG.replace("https://pc.example", origin))
        report = await load("work", config).model.check()
        assert report.status == expected and paths == ["/v1/models"]
        assert "private reason" not in repr(report) and KEY not in repr(report)


async def test_configured_bridge_only_connects_for_valid_inference(config):
    seen = []

    async def complete(request):
        body = await request.json()
        seen.append((request.path, request.headers.get("Authorization"), body))
        raise web.HTTPServiceUnavailable(text="sensitive upstream diagnostics")

    app = web.Application()
    app.router.add_route("*", "/{rest:.*}", complete)
    async with TestServer(app) as upstream:
        origin = str(upstream.make_url("/").origin())
        config.write_text(CONFIG.replace("https://pc.example", origin) + "max_tokens = 32768\n")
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
                too_large = data | {"max_completion_tokens": 32769}
                assert (await client.post("/v1/chat/completions", json=too_large)).status == 400
                assert not seen
                for request in (data, data | {"max_completion_tokens": 32768}):
                    reply = await client.post("/v1/chat/completions", json=request)
                    assert reply.status == 503 and "sensitive" not in await reply.text()
                forwarded = data | {"model": "private-preset", "max_completion_tokens": 32768, "store": False}
                assert seen == [("/v1/chat/completions", f"Bearer {KEY}", forwarded)] * 2

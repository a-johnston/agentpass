import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError, asdict

import pytest
from aiohttp.test_utils import TestClient, TestServer

from agentpass import devbox, presets
from agentpass.manager import Change, Drift, Manager
from agentpass.registry import Registry
from agentpass.server import application
from agentpass.settings import InstanceSettings
from dev.demo import Demo

SECRET = "private-upstream-token"
BRIDGE = '[gpu]\norigin = "https://PC.example:443/"\nkey_file = "gpu.key"\n'
WORK = """[work]
title = "Workspace"
harness = "pi"
network = "proxy"
proxy.hosts = ["github.com", "example.com"]
proxy.deny_ipv4 = ["203.0.113.1/32"]
allow_root = true
retain_files = true
inference = "bridge"
bridge = "gpu"
model = "private-model"
context_window = 65536
"""
OTHER = """[other]
harness = "pi"
network = "none"
inference = "bridge"
bridge = "gpu"
model = "another-model"
"""
OFFLINE = '[offline]\nharness = "pi"\nnetwork = "none"\ninference = "scripted"\n'
KEY = "a" * 64


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


@pytest.fixture
def config(tmp_path):
    key = tmp_path / "gpu.key"
    key.touch(mode=0o600)
    key.write_text(SECRET)
    (tmp_path / "bridges.toml").write_text(BRIDGE)
    path = tmp_path / "presets.toml"
    path.write_text(WORK + OTHER + OFFLINE)
    return path


def test_validation_is_a_preview_and_drift_compares_effective_settings(config):
    manager = Manager(Registry(), config)
    work, other, offline = (manager.issue(name) for name in ("work", "other", "offline"))
    original = manager.inspect(work.id)
    assert original.state == "pending" and original.drift == Drift.CURRENT
    assert original.settings == manager.presets()[0]
    assert original.settings.source == "work" and original.settings.bridge == "gpu"
    assert original.settings.origin == "https://pc.example" and original.settings.model == "private-model"
    assert original.settings.max_tokens == 4096 and original.settings.context_window == 65536
    assert original.settings.hosts == ("example.com", "github.com")
    assert original.settings.deny_ipv4 == ("203.0.113.1/32",)
    with pytest.raises(FrozenInstanceError):
        original.settings.allow_root = False

    config.write_text(
        WORK.replace('"github.com", "example.com"', '"example.com", "github.com"')
        + "max_tokens = 4096\n"
        + OTHER
        + OFFLINE
        + "retain_files = false\n"
    )
    bridges = config.with_name("bridges.toml")
    bridges.write_text(BRIDGE.replace("PC.example", "new.example"))
    assert manager.validate()[0].origin == "https://new.example"
    assert manager.inspect(work.id) == original
    assert manager.presets()[0] == original.settings
    manager.reload()
    for issued in (work, other):
        info = manager.inspect(issued.id)
        assert info.drift == Drift.CHANGED
        assert info.changes == (Change("origin", "https://pc.example", "https://new.example"),)
    assert manager.inspect(offline.id).drift == Drift.CURRENT
    assert manager.inspect(manager.issue("work").id).settings.origin == "https://new.example"
    bridges.write_text(BRIDGE)
    manager.reload()
    assert manager.inspect(work.id) == original


@pytest.mark.parametrize(
    "bad",
    [
        "invalid toml",
        OTHER.replace('"gpu"', '"missing"'),
        OTHER + 'key_file = "bypass"\n',
        OTHER + "max_tokens = 65536\n",
        OTHER.replace('model = "another-model"', "model = false"),
        OFFLINE + 'model = "unused"\n',
    ],
)
def test_invalid_preset_rejects_entire_reload_but_not_an_unrelated_standalone_launch(config, bad):
    manager = Manager(Registry(), config)
    issued = manager.issue("work")
    previous = manager.presets()
    config.write_text(WORK.replace("allow_root = true", "allow_root = false") + bad)
    for operation in (manager.validate, manager.reload):
        with pytest.raises(ValueError):
            operation()
    assert manager.presets() == previous
    assert manager.inspect(issued.id).drift == Drift.CURRENT
    assert manager.inspect(manager.issue("work").id).settings.allow_root
    if bad != "invalid toml":
        assert not presets.load("work", config).allow_root


def test_broken_bridge_or_key_cannot_partially_publish(config):
    manager = Manager(Registry(), config)
    previous = manager.presets()
    bridges = config.with_name("bridges.toml")
    config.write_text(OTHER)
    for invalid in ("", BRIDGE.replace("https:", "http:"), BRIDGE + f'api_key = "{SECRET}"\n'):
        bridges.write_text(invalid)
        with pytest.raises(ValueError) as exc:
            manager.reload()
        assert SECRET not in str(exc.value)
        assert manager.presets() == previous
    bridges.write_text(BRIDGE)
    config.with_name("gpu.key").chmod(0o644)
    with pytest.raises(ValueError, match="chmod 600"):
        manager.reload()
    assert manager.presets() == previous


def test_equivalent_inline_bridge_and_key_rotation_are_not_settings_drift(config):
    manager = Manager(Registry(), config)
    issued = manager.issue("other")
    config.write_text(
        OTHER.split('bridge = "gpu"')[0]
        + """[other.bridge]
origin = "https://pc.example"
preset = "another-model"
key_file = "gpu.key"
"""
    )
    config.with_name("bridges.toml").unlink()
    config.with_name("gpu.key").write_text("rotated-key")
    manager.reload()
    assert manager.inspect(issued.id).drift == Drift.CURRENT
    assert manager.inspect(issued.id).settings.bridge == "gpu"
    assert manager.presets()[0].bridge is None
    assert "rotated-key" not in repr(manager.presets())


async def ready(http, key):
    async with asyncio.timeout(5), http.get("/api/events", headers=bearer(key)) as response:
        assert response.status == 200
        while True:
            event = json.loads(await response.content.readline())
            assert event.get("state") != "closed"
            if event.get("state") == "ready":
                return


async def test_reload_before_redemption_keeps_original_guest_and_grant(config, monkeypatch):
    launches, grants = [], []

    @asynccontextmanager
    async def scratch(seed, *, allow_root, retain_files):
        launches.append((allow_root, retain_files))
        yield Demo()

    @asynccontextmanager
    async def gateway(python, grant):
        grants.append(grant)
        yield

    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry()
    manager = Manager(registry, config)
    issued = manager.issue("other")
    initial = manager.inspect(issued.id)
    config.write_text(
        OTHER.replace("another-model", "replacement") + "allow_root = true\nretain_files = true\n"
    )
    config.with_name("bridges.toml").write_text(BRIDGE.replace("PC.example", "new.example"))
    config.with_name("gpu.key").write_text("replacement-secret")
    manager.reload()
    fresh = manager.issue("other")
    assert [i.drift for i in manager.list_invitations()] == [Drift.CHANGED, Drift.CURRENT]
    assert not launches and not grants

    async with TestClient(TestServer(application(registry, set()))) as http:
        public = await (await http.get("/api/invite", headers=bearer(issued.token))).json()
        assert public["details"]["Root access"] == "Disabled" and not public["claimed"]
        for invitation, key in ((issued, KEY), (fresh, "b" * 64)):
            assert (await http.post("/api/start", headers=bearer(invitation.token), data=key)).status == 204
            await ready(http, key)
        assert launches == [(False, False), (True, True)]
        assert [(g.origin, g.preset, g.key) for g in grants] == [
            ("https://pc.example", "another-model", SECRET),
            ("https://new.example", "replacement", "replacement-secret"),
        ]
        assert not manager.list_invitations()
        assert [s.drift for s in manager.list_sessions()] == [Drift.CHANGED, Drift.CURRENT]
        info = manager.inspect(issued.id)
        assert info.settings == initial.settings and info.state == "ready"
        assert Change("allow_root", False, True) in info.changes
        assert Change("model", "another-model", "replacement") in info.changes
        operator = json.dumps([asdict(s) for s in manager.list_sessions()])
        for secret in (issued.token, fresh.token, KEY, SECRET, "replacement-secret"):
            assert secret not in operator + repr(issued) + repr(public)
        for private in ("pc.example", "another-model", "gpu.key", issued.id, "changes", "drift"):
            assert private not in repr(public)
        assert (await http.get("/api/invite", headers=bearer(issued.id))).status == 401
        assert (await http.get("/api/events", headers=bearer(issued.id))).status == 401
        with pytest.raises(LookupError):
            manager.inspect(issued.token)

        config.write_text(OFFLINE)
        config.with_name("bridges.toml").unlink()
        config.with_name("gpu.key").unlink()
        manager.reload()
        with pytest.raises(LookupError):
            manager.issue("other")
        info = manager.inspect(issued.id)
        assert info.drift == Drift.SOURCE_MISSING and not info.changes
        assert info.settings == initial.settings
        with pytest.raises(ValueError):
            manager.revoke(issued.id)
        await manager.terminate(issued.id)
        assert manager.inspect(issued.id).state == "terminated"
        assert manager.inspect(issued.id).settings == initial.settings
        assert (await http.get("/api/events", headers=bearer(KEY))).status == 401
        assert (await http.get("/api/invite", headers=bearer(issued.token))).status == 401
        assert (await http.post("/api/prompt", headers=bearer("b" * 64), data="hello")).status == 202
        pending = manager.issue("offline")
        assert (await http.post("/api/start", headers=bearer(pending.token), data=KEY)).status == 409


async def test_unmanaged_labels_and_revocation_during_redemption(config):
    registry = Registry()
    manager = Manager(registry, config)
    labels = {"Root access": "Operator says yes"}
    issued = manager.issue_instance("blue", labels=labels)
    labels.clear()
    info = manager.inspect(issued.id)
    assert info.settings == InstanceSettings("blue", (("Root access", "Operator says yes"),))
    assert info.drift == Drift.UNMANAGED and not info.changes
    authorized = registry.invitation(issued.token)
    with pytest.raises(ValueError):
        await manager.terminate(issued.id)
    manager.revoke(issued.id)
    assert not registry.claim(authorized, KEY)
    assert registry.invitation(issued.token) is None and registry.session(KEY) is None
    assert not manager.list_invitations() and not manager.list_sessions()
    assert manager.inspect(issued.id).state == "revoked"


async def test_scripted_snapshot_matches_grant_after_preset_deletion(config, monkeypatch):
    grants = []

    @asynccontextmanager
    async def scratch(seed, **kwargs):
        providers = json.loads((seed / "models.json").read_text())["providers"]
        [provider] = providers.values()
        [model] = provider["models"]
        assert model["contextWindow"] == settings.context_window
        assert model["maxTokens"] == settings.max_tokens
        yield Demo()

    @asynccontextmanager
    async def gateway(python, grant):
        grants.append(grant)
        yield

    monkeypatch.setattr(presets, "scratch_pi", scratch)
    monkeypatch.setattr(presets, "gateway", gateway)
    registry = Registry()
    manager = Manager(registry, config)
    issued = manager.issue("offline")
    settings = manager.inspect(issued.id).settings
    config.write_text("")
    manager.reload()
    assert manager.inspect(issued.id).drift == Drift.SOURCE_MISSING
    async with TestClient(TestServer(application(registry, set()))) as http:
        assert (await http.post("/api/start", headers=bearer(issued.token), data=KEY)).status == 204
        await ready(http, KEY)
        [grant] = grants
        assert settings.model == grant.preset and settings.max_tokens == grant.max_tokens
        assert manager.inspect(issued.id).settings == settings


async def test_interrupted_termination_still_collects_late_guest_id(config, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    removed = []

    async def create(*args):
        started.set()
        await release.wait()
        return {"id": "devbox-late"}

    async def remove(instance):
        removed.append(instance)

    monkeypatch.setattr(devbox, "_create_pi", create)
    monkeypatch.setattr(devbox, "_remove", remove)
    registry = Registry()
    manager = Manager(registry, config)
    issued = manager.issue("offline")
    assert registry.claim(registry.invitation(issued.token), KEY)
    session = registry.session(KEY)
    async with asyncio.timeout(4):
        await started.wait()
        stopping = asyncio.create_task(manager.terminate(issued.id))
        while not session.agent.cancelling():
            await asyncio.sleep(0)
        await asyncio.sleep(0)  # The guest build is now finishing under cancellation.
        assert registry.session(KEY) is None
        assert manager.inspect(issued.id).state == "terminating"
        stopping.cancel()
        await asyncio.sleep(0)
        stopping.cancel()  # Another cancellation while waiting for the same cleanup.
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await stopping
    assert removed == ["devbox-late"]
    assert manager.inspect(issued.id).state == "terminated"
    await registry.close()

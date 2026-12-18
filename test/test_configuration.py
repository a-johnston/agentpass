import json
import stat
import tomllib
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp
import pytest
from pydantic import SecretStr

from agentpass import configuration, control, presets
from agentpass.configuration import BridgeEdit, EditError, PresetEdit
from agentpass.manager import Drift, Manager
from agentpass.operator import listen
from agentpass.registry import Registry

KEY = "upstream-private-token"
ORIGIN = "https://pc.example"
SCRIPT = '[lab]\nharness = "pi"\nnetwork = "none"\ninference = "scripted"\n'


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    with TemporaryDirectory() as runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
        yield tmp_path


def test_only_blank_default_can_bootstrap(home):
    path = presets.config_path()
    manager = Manager(Registry())
    assert manager.validate() == manager.presets() == () and not path.exists()
    with pytest.raises(FileNotFoundError):
        Manager(Registry(), path)
    edit = PresetEdit(revision=manager.configuration().revision, name="lab", create=True)
    manager.save(edit)
    assert presets.load("lab").title == "lab"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert Manager(Registry()).presets() == manager.presets()
    path.unlink()
    with pytest.raises(FileNotFoundError):
        manager.reload()
    path.symlink_to(home / "missing")
    with pytest.raises(FileNotFoundError):
        Manager(Registry())
    path.unlink()
    path.write_text("bad toml")
    with pytest.raises(ValueError):
        Manager(Registry())


async def test_write_only_key_and_original_grant_across_socket_edits(home, caplog):
    registry = Registry()
    manager = Manager(registry)
    client = control.Client()
    async with listen(manager):
        blank = await client.configuration()
        edit = BridgeEdit(revision=blank.revision, name="gpu", create=True, origin=ORIGIN, key=SecretStr(KEY))
        assert KEY not in repr(edit) + edit.model_dump_json()
        await client.save(edit)
        config = await client.configuration()
        assert config.bridges[0].origin == ORIGIN and not config.presets
        assert Manager(Registry()).configuration().bridges == config.bridges
        await client.save(
            PresetEdit(
                revision=config.revision,
                name="work",
                create=True,
                inference="bridge",
                bridge="gpu",
                model="private-model",
            )
        )
        issued = await client.issue("work")
        current = await client.configuration()
        original = await client.inspect(issued.id)
        key_path = Path(original.settings.key_file)
        assert key_path.parent == home / "data/agentpass/keys"
        assert stat.S_IMODE(key_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(key_path.stat().st_mode) == 0o600
        assert key_path.read_text() == KEY
        assert presets.load("work").model.grant.key == KEY
        for entry in (current, original):
            assert KEY not in json.dumps(asdict(entry))
        with pytest.raises(control.ControlError, match="changed origin"):
            await client.save(
                BridgeEdit(
                    revision=current.revision, name="gpu", create=False, origin="https://other.example"
                )
            )
        assert await client.configuration() == current
        await client.save(
            BridgeEdit(
                revision=current.revision,
                name="gpu",
                create=False,
                origin="https://other.example",
                key=SecretStr("replacement-key"),
            )
        )
        assert presets.load("work").model.grant.key == "replacement-key"
        assert registry.invitation(issued.token).target.model.grant.key == KEY
        assert (await client.inspect(issued.id)).drift == Drift.CHANGED
        assert (await client.inspect(issued.id)).settings == original.settings
        for file in (home / "config/agentpass").glob("*.toml"):
            assert KEY not in file.read_text() and "replacement-key" not in file.read_text()
        assert KEY not in caplog.text and "replacement-key" not in caplog.text


async def test_wire_rejects_paths_and_never_echoes_rejected_key(home, caplog):
    manager = Manager(Registry())
    async with listen(manager):
        connector = aiohttp.UnixConnector(path=str(control.socket_path()))
        edit = dict(revision=manager.configuration().revision, name="pc", create=True, origin=ORIGIN, key=KEY)
        async with aiohttp.ClientSession(connector=connector) as http:
            for params in (
                edit | {"key_file": "/some/path"},
                edit | {"key": KEY + "\n"},
                edit | {"origin": "http://remote.example"},
            ):
                response = await http.post("http://localhost/v1/save-bridge", json={"edit": params})
                assert response.status in (400, 409) and KEY not in await response.text()
        assert not manager.configuration().bridges and KEY not in caplog.text
        assert not list(home.rglob("*.key"))


def test_edit_preserves_unrelated_entries_comments_and_inline_credentials(home):
    path = home / "presets.toml"
    key = home / "my-key"
    key.touch(mode=0o600)
    key.write_text(KEY)
    path.write_text(
        """# workspace defaults
[work]
harness = "pi"
network = "proxy"
proxy.hosts = ["example.com"] # docs
inference = "bridge"
[work.bridge]
origin = "https://pc.example"
key_file = "my-key" # external
preset = "first" # binding

"""
        + SCRIPT
    )
    manager = Manager(Registry(), path)
    manager.save(
        PresetEdit(
            revision=manager.configuration().revision,
            name="work",
            create=False,
            inference="bridge",
            model="second",
            hosts=("github.com",),
            deny_ipv4=("192.0.2.0/24",),
            retain_files=True,
        )
    )
    text = path.read_text()
    assert all(note in text for note in ("# workspace defaults", "# docs", "# external", "# binding", SCRIPT))
    assert tomllib.loads(text)["work"]["bridge"]["key_file"] == "my-key"
    work = presets.load("work", path)
    assert work.model.grant.key == KEY and work.model.grant.preset == "second"
    assert work.web.hosts == ("github.com",) and work.retain_files
    manager.save(PresetEdit(revision=manager.configuration().revision, name="work", create=False))
    assert "bridge" not in tomllib.loads(path.read_text())["work"]
    assert not presets.load("work", path).web and key.read_text() == KEY


def test_stale_or_invalid_edits_leave_both_sources_alone(home):
    path = home / "presets.toml"
    path.write_text(SCRIPT)
    manager = Manager(Registry(), path)
    first = manager.configuration()
    change = PresetEdit(revision=first.revision, name="lab", create=False, allow_root=True)
    with pytest.raises(ValueError):
        manager.save(change.model_copy(update={"hosts": ("*.bad",)}))
    with pytest.raises(EditError, match="already exists"):
        manager.save(change.model_copy(update={"create": True}))
    assert path.read_text() == SCRIPT and manager.configuration() == first
    manager.save(change)
    accepted = path.read_text()
    with pytest.raises(EditError, match="Configuration changed"):
        manager.save(change)
    changed = manager.configuration()
    other = home / "bridges.toml"
    other.write_text("# another editor\n")
    with pytest.raises(EditError, match="on disk"):
        manager.save(PresetEdit(revision=changed.revision, name="lab", create=False))
    assert path.read_text() == accepted and other.read_text() == "# another editor\n"
    assert manager.configuration() == changed


def test_revalidate_unrelated_manual_binding_before_publishing_a_new_key(home):
    path = home / "presets.toml"
    path.write_text(SCRIPT)
    manual = home / "manual.key"
    manual.touch(mode=0o600)
    manual.write_text(KEY)
    connections = home / "bridges.toml"
    original = '[pc]\norigin="https://pc.example"\nkey_file="manual.key"\n'
    connections.write_text(original)
    manager = Manager(Registry(), path)
    manager.save(
        BridgeEdit(revision=manager.configuration().revision, name="pc", create=False, origin=ORIGIN + "/")
    )
    accepted = manager.configuration()
    manual.chmod(0o644)
    with pytest.raises(ValueError, match="private regular file"):
        manager.save(
            BridgeEdit(
                revision=accepted.revision,
                name="second",
                create=True,
                origin=ORIGIN,
                key=SecretStr("new-key"),
            )
        )
    assert connections.read_text() == original and manager.configuration() == accepted
    assert list(home.rglob("*.key")) == [manual] and manual.read_text() == KEY


def test_failed_publication_cleans_staged_files(home, monkeypatch):
    manager = Manager(Registry())
    original = manager.configuration()

    def fail(source, target):
        raise OSError("no space")

    monkeypatch.setattr(configuration.os, "replace", fail)
    with pytest.raises(OSError):
        manager.save(
            BridgeEdit(revision=original.revision, name="pc", create=True, origin=ORIGIN, key=SecretStr(KEY))
        )
    assert not any(p.is_file() for p in home.rglob("*"))
    assert manager.configuration() == original


def test_no_writes_through_symlinks_or_shared_key_directory(home):
    path = home / "presets.toml"
    real = home / "original.toml"
    real.write_text(SCRIPT)
    path.symlink_to(real)
    manager = Manager(Registry(), path)
    revision = manager.configuration().revision
    with pytest.raises(EditError):
        manager.save(PresetEdit(revision=revision, name="lab", create=False))
    assert path.is_symlink() and real.read_text() == SCRIPT
    directory = home / "data/agentpass/keys"
    directory.mkdir(parents=True)
    directory.chmod(0o755)
    with pytest.raises(EditError):
        manager.save(BridgeEdit(revision=revision, name="pc", create=True, origin=ORIGIN, key=SecretStr(KEY)))
    assert not list(directory.iterdir())

"""Accepted catalogs and single-file edits. Only the manager writes configuration."""

import fcntl
import os
import stat
import tomllib
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import uuid4

import tomlkit
from pydantic import BaseModel, ConfigDict, SecretStr

from .bridge import Endpoint, validate_key
from .links import web_url
from .presets import Preset, resolve_all
from .settings import PresetSettings


class EditError(ValueError):
    """Safe feedback for the operator. Never include supplied values."""


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    revision: str
    name: str
    create: bool


class BridgeEdit(Edit):
    origin: str
    key: SecretStr | None = None

    def entry(self, rollback: ExitStack, previous: dict, endpoint: Endpoint | None) -> dict:
        try:
            origin = web_url(self.origin, origin_only=True)
        except ValueError:
            raise EditError("Enter an HTTPS origin or loopback HTTP origin, without a path.") from None
        if self.key is not None:
            key_file = _new_key(rollback, self.key)
        elif endpoint and origin == endpoint.origin:
            key_file = previous["key_file"]
        else:
            raise EditError("A new bridge or changed origin requires a new key.")
        return {"origin": origin, "key_file": key_file}


class PresetEdit(Edit):
    title: str | None = None
    allow_root: bool = False
    retain_files: bool = False
    hosts: tuple[str, ...] = ()
    deny_ipv4: tuple[str, ...] = ()
    inference: Literal["scripted", "bridge"] = "scripted"
    bridge: str | None = None
    model: str | None = None
    label: str | None = None
    context_window: int | None = None
    max_tokens: int | None = None

    def entry(self, previous: dict) -> dict:
        entry = {
            "harness": "pi",
            "network": "proxy" if self.hosts else "none",
            "inference": self.inference,
        }
        if self.title is not None:
            entry["title"] = self.title
        for name in ("allow_root", "retain_files"):
            if getattr(self, name) or name in previous:
                entry[name] = getattr(self, name)
        if self.hosts:
            entry["proxy"] = {"hosts": list(self.hosts)}
            if self.deny_ipv4:
                entry["proxy"]["deny_ipv4"] = list(self.deny_ipv4)
        elif self.deny_ipv4:
            raise EditError("Specify allowed hosts before adding denied IPv4 ranges.")
        options = self.model_dump(include={"label", "context_window", "max_tokens"}, exclude_none=True)
        if self.inference == "scripted":
            if self.bridge is not None or self.model is not None or options:
                raise EditError("Scripted inference doesn't accept bridge settings.")
        elif not self.model:
            raise EditError("Enter the exact model ID from the launcher.")
        elif self.bridge is not None:
            entry.update(bridge=self.bridge, model=self.model, **options)
        else:
            # An inline connection belongs only to its original preset. Never accept a path
            # or an alternate destination from the editor for its existing credential.
            inline = previous.get("bridge")
            if not isinstance(inline, dict):
                raise EditError("Select a named bridge.")
            entry["bridge"] = {
                "origin": inline["origin"],
                "key_file": inline["key_file"],
                "preset": self.model,
                **options,
            }
        return entry


@dataclass(frozen=True)
class Connection:
    name: str
    origin: str


@dataclass(frozen=True)
class Configuration:
    revision: str
    presets: tuple[PresetSettings, ...]
    bridges: tuple[Connection, ...]


def _read(path: Path) -> str | None:
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return None


@dataclass(frozen=True, repr=False)
class Sources:
    presets: str | None
    bridges: str | None

    @classmethod
    def read(cls, path: Path):
        return cls(_read(path), _read(path.with_name("bridges.toml")))


def _sync(table, values):
    # Keep comments and formatting on unchanged fields, including dotted proxy tables.
    for name in set(table) - values.keys():
        del table[name]
    for name, value in values.items():
        if isinstance(value, dict) and isinstance(table.get(name), dict):
            _sync(table[name], value)
        elif table.get(name) != value:
            table[name] = value


def _update(text: str | None, name: str, entry: dict) -> str:
    text = text or ""
    expected = tomllib.loads(text)
    expected[name] = entry
    try:
        document = tomlkit.parse(text)
        if name in document:
            _sync(document[name], entry)
        else:
            document[name] = entry
        result = document.as_string()
    except tomlkit.exceptions.TOMLKitError:
        raise EditError("Couldn't edit this TOML layout. Edit the file locally and reload.") from None
    # Validate the actual serialization with the same parser used by standalone launches.
    if tomllib.loads(result) != expected:
        raise EditError("Couldn't preserve this TOML layout. Edit the file locally and reload.")
    return result


def _check_directory(path: Path, *, private: bool):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & (0o077 if private else 0o022)
    ):
        raise EditError("Use an owned directory with safe permissions, not a symlink.")


def _stage(rollback: ExitStack, directory: Path, data: bytes, suffix: str = "") -> Path:
    with NamedTemporaryFile(dir=directory, suffix=suffix, delete=False) as stream:
        path = Path(stream.name)
        rollback.callback(path.unlink, missing_ok=True)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return path


def _new_key(rollback: ExitStack, secret: SecretStr) -> str:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    if not data.is_absolute():
        raise EditError("XDG_DATA_HOME must be an absolute path.")
    directory = data / "agentpass" / "keys"
    _check_directory(directory.parent, private=False)
    _check_directory(directory, private=True)
    # Publish a new reference, never overwrite or remove an operator-supplied key file.
    key = secret.get_secret_value().encode("utf-8")
    try:
        validate_key(key)
    except ValueError:
        raise EditError("Enter one ASCII token of at most 4096 characters without spaces.") from None
    return str(_stage(rollback, directory, key, ".key"))


@dataclass(frozen=True, repr=False)
class Catalog:
    sources: Sources
    presets: dict[str, Preset]
    endpoints: dict[str, Endpoint]
    revision: str = field(default_factory=lambda: uuid4().hex)

    @classmethod
    def load(cls, path: Path, *, allow_empty: bool = False):
        sources = Sources.read(path)
        if sources.presets is None and not allow_empty:
            raise FileNotFoundError(path)
        return cls.resolve(path, sources)

    @classmethod
    def resolve(cls, path: Path, sources: Sources):
        targets, endpoints = resolve_all(
            path.parent, tomllib.loads(sources.presets or ""), tomllib.loads(sources.bridges or "")
        )
        return cls(sources, targets, endpoints)

    def settings(self) -> tuple[PresetSettings, ...]:
        return tuple(PresetSettings.resolve(name, target) for name, target in self.presets.items())

    def configuration(self) -> Configuration:
        bridges = tuple(Connection(name, endpoint.origin) for name, endpoint in self.endpoints.items())
        return Configuration(self.revision, self.settings(), bridges)

    def save(self, path: Path, edit: BridgeEdit | PresetEdit) -> "Catalog":
        if edit.revision != self.revision:
            raise EditError("Configuration changed. Reopen setup before saving.")
        if not edit.name.strip() or not edit.name.isprintable():
            raise EditError("Enter a printable name.")
        bridge = isinstance(edit, BridgeEdit)
        target = path.with_name("bridges.toml") if bridge else path
        text = self.sources.bridges if bridge else self.sources.presets
        previous = tomllib.loads(text or "").get(edit.name)
        if edit.create != (previous is None):
            raise EditError("That name already exists." if edit.create else "That entry no longer exists.")
        _check_directory(path.parent, private=False)
        with ExitStack() as stack, ExitStack() as rollback:
            lock = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, lock)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if target.is_symlink() or path.name == "bridges.toml":
                raise EditError("Edit this file locally and reload instead.")
            if bridge:
                entry = edit.entry(rollback, previous or {}, self.endpoints.get(edit.name))
            else:
                entry = edit.entry(previous or {})
            result = _update(text, edit.name, entry)
            candidate = (
                replace(self.sources, bridges=result) if bridge else replace(self.sources, presets=result)
            )
            catalog = Catalog.resolve(path, candidate)
            temporary = _stage(rollback, path.parent, result.encode("utf-8"))
            if Sources.read(path) != self.sources:
                raise EditError("Files changed on disk. Reload and reopen setup before saving.")
            os.replace(temporary, target)
            rollback.pop_all()  # The published TOML now owns any newly staged key.
            return catalog

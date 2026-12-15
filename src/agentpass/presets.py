"""Local, operator-selected launch policy. Reading one never contacts Devbox."""

import os
import tomllib
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .devbox import scratch_pi
from .gateway import gateway
from .scripted import ScriptedModel

PI_CONFIG = Path(__file__).with_name("pi-config")
SUPPORTED = {"harness": "pi", "inference": "scripted", "network": "none"}


@dataclass(frozen=True)
class Preset:
    title: str
    retain_files: bool = False
    allow_root: bool = False
    extra: dict[str, str] = field(default_factory=dict)
    model: ScriptedModel = field(default_factory=ScriptedModel, repr=False)

    def __post_init__(self):
        reserved = {key.casefold() for key in self._environment()}
        if any(label.casefold() in reserved for label in self.extra):
            raise ValueError("--detail cannot replace a preset's environment labels")

    @property
    def details(self):
        return self._environment() | self.extra

    def _environment(self):
        return {
            "System": "Ubuntu 24.04",
            "Harness": "Pi",
            "Model": "Dummy (mock-1)",
            "Workspace": "Empty",
            "Root access": "Enabled" if self.allow_root else "Disabled",
            "Internet access": "Disabled",
            "Inbox and Outbox": "Retained after removal" if self.retain_files else "Removed with guest",
        }

    @asynccontextmanager
    async def open(self):
        async with scratch_pi(PI_CONFIG, retain_files=self.retain_files, allow_root=self.allow_root) as box:
            python = ("devbox", "exec", box.instance, "python3")
            async with self.model.serve() as grant, gateway(python, grant):
                yield box


def load(name, path=None, *, extra=None):
    if path is None:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        path = config / "agentpass" / "presets.toml"
    with Path(path).expanduser().open("rb") as source:
        entry = tomllib.load(source).get(name)
    if not isinstance(entry, dict):
        raise ValueError(f"No preset [{name}] in {path}")
    unknown = entry.keys() - SUPPORTED.keys() - {"title", "retain_files", "allow_root"}
    if unknown:
        raise ValueError(f"Unknown preset fields: {', '.join(sorted(unknown))}")
    for key, value in SUPPORTED.items():
        if entry.get(key) != value:
            raise ValueError(f'Preset [{name}] requires {key} = "{value}"')
    title = entry.get("title", name)
    if not isinstance(title, str) or not title.strip() or not title.isprintable() or len(title) > 100:
        raise ValueError("Expected a short, printable preset title")
    for key in ("retain_files", "allow_root"):
        if not isinstance(entry.get(key, False), bool):
            raise ValueError(f"Preset {key} must be true or false")
    return Preset(
        title=title.strip(),
        retain_files=entry.get("retain_files", False),
        allow_root=entry.get("allow_root", False),
        extra=dict(extra or {}),
    )

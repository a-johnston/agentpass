"""Local, operator-selected launch policy. Reading one never contacts Devbox."""

import os
import shutil
import tomllib
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory

from .bridge import Bridge
from .devbox import scratch_pi
from .egress import Policy, proxy
from .gateway import gateway
from .scripted import ScriptedModel

PI_CONFIG = Path(__file__).with_name("pi-config")
SUPPORTED = {"harness": "pi"}


@dataclass(frozen=True)
class Preset:
    title: str
    retain_files: bool = False
    allow_root: bool = False
    extra: dict[str, str] = field(default_factory=dict)
    model: ScriptedModel | Bridge = field(default_factory=ScriptedModel, repr=False)
    web: Policy | None = None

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
            "Model": self.model.label,
            "Workspace": "Empty",
            "Root access": "Enabled" if self.allow_root else "Disabled",
            "Internet access": "Restricted (TCP 443)" if self.web else "Disabled",
            **({"Proxy hosts": ", ".join(self.web.hosts)} if self.web else {}),
            "Inbox and Outbox": "Retained after removal" if self.retain_files else "Removed with guest",
        }

    @asynccontextmanager
    async def open(self):
        # Resolve policy before creating anything. The engine always receives
        # --network none, including when a session gets a separate proxy pipe.
        bridge = self.model if isinstance(self.model, Bridge) else None
        pinned = await self.web.pin(bridge.grant.origin if bridge else None) if self.web else None
        async with AsyncExitStack() as stack:
            config = stack.enter_context(bridge.seed() if bridge else nullcontext(PI_CONFIG))
            if self.web:
                if not bridge:
                    directory = stack.enter_context(TemporaryDirectory(prefix="agentpass-pi-"))
                    config = Path(shutil.copytree(PI_CONFIG, directory, dirs_exist_ok=True))
                (config / "AGENTS.md").write_text(self.web.instructions(), encoding="utf-8")
            box = await stack.enter_async_context(
                scratch_pi(config, retain_files=self.retain_files, allow_root=self.allow_root)
            )
            python = ("devbox", "exec", box.instance, "python3")
            if pinned is not None:
                await stack.enter_async_context(proxy(python, pinned))
            grant = await stack.enter_async_context(self.model.serve())
            await stack.enter_async_context(gateway(python, grant))
            yield box


def load(name, path=None, *, extra=None):
    if path is None:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        path = config / "agentpass" / "presets.toml"
    path = Path(path).expanduser()
    with path.open("rb") as source:
        entry = tomllib.load(source).get(name)
    if not isinstance(entry, dict):
        raise ValueError(f"No preset [{name}] in {path}")
    unknown = (
        entry.keys()
        - SUPPORTED.keys()
        - {"title", "retain_files", "allow_root", "inference", "bridge", "network", "proxy"}
    )
    if unknown:
        raise ValueError(f"Unknown preset fields: {', '.join(sorted(unknown))}")
    for key, value in SUPPORTED.items():
        if entry.get(key) != value:
            raise ValueError(f'Preset [{name}] requires {key} = "{value}"')
    if entry.get("network") == "proxy":
        web = Policy.load(entry.get("proxy"))
    elif entry.get("network") == "none" and "proxy" not in entry:
        web = None
    else:
        raise ValueError('Expected network = "none" or network = "proxy" with an explicit host list')
    title = entry.get("title", name)
    if not isinstance(title, str) or not title.strip() or not title.isprintable() or len(title) > 100:
        raise ValueError("Expected a short, printable preset title")
    for key in ("retain_files", "allow_root"):
        if not isinstance(entry.get(key, False), bool):
            raise ValueError(f"Preset {key} must be true or false")
    if entry.get("inference") == "bridge":
        model = Bridge.load(entry.get("bridge"), path.parent)
    elif entry.get("inference") == "scripted" and "bridge" not in entry:
        model = ScriptedModel()
    else:
        raise ValueError('Expected inference = "scripted" or inference = "bridge" with bridge settings')
    return Preset(
        title=title.strip(),
        model=model,
        web=web,
        retain_files=entry.get("retain_files", False),
        allow_root=entry.get("allow_root", False),
        extra=dict(extra or {}),
    )

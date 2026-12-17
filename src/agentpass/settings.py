"""Immutable operator views. Never serialize a runtime target or inference grant."""

from dataclasses import dataclass, field

from .bridge import DEFAULT_CONTEXT_WINDOW, Bridge
from .completions import DEFAULT_MAX_TOKENS
from .devbox import Devbox
from .presets import SUPPORTED, Preset
from .scripted import MODEL as SCRIPTED_MODEL


@dataclass(frozen=True)
class InstanceSettings:
    instance: str
    labels: tuple[tuple[str, str], ...]  # Display only; no managed policy for an existing guest.


@dataclass(frozen=True)
class PresetSettings:
    source: str | None
    title: str
    harness: str
    allow_root: bool
    retain_files: bool
    network: str
    hosts: tuple[str, ...]
    deny_ipv4: tuple[str, ...]
    inference: str
    label: str
    bridge: str | None = field(compare=False)  # Provenance, not policy if the binding is identical.
    origin: str | None
    key_file: str | None
    model: str
    context_window: int
    max_tokens: int
    labels: tuple[tuple[str, str], ...]

    @classmethod
    def resolve(cls, source: str | None, target: Preset) -> "PresetSettings":
        bridge = target.model if isinstance(target.model, Bridge) else None
        policy = target.web
        return cls(
            source=source,
            title=target.title,
            harness=SUPPORTED["harness"],
            allow_root=target.allow_root,
            retain_files=target.retain_files,
            network="proxy" if policy else "none",
            hosts=tuple(sorted(policy.hosts)) if policy else (),
            deny_ipv4=tuple(map(str, sorted(set(policy.deny)))) if policy else (),
            inference="bridge" if bridge else "scripted",
            label=target.model.label,
            bridge=bridge.name if bridge else None,
            origin=bridge.grant.origin if bridge else None,
            key_file=bridge.key_file if bridge else None,
            model=bridge.grant.preset if bridge else SCRIPTED_MODEL,
            context_window=bridge.context_window if bridge else DEFAULT_CONTEXT_WINDOW,
            max_tokens=bridge.grant.max_tokens if bridge else DEFAULT_MAX_TOKENS,
            labels=tuple(sorted(target.extra.items())),
        )


def snapshot(source: str | None, target: Devbox | Preset) -> InstanceSettings | PresetSettings:
    if isinstance(target, Devbox):
        return InstanceSettings(target.instance, tuple(sorted(target.details.items())))
    return PresetSettings.resolve(source, target)

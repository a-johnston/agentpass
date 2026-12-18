"""In-process operator operations. The recipient listener only receives the registry."""

from dataclasses import dataclass, field, fields
from enum import StrEnum
from pathlib import Path

from .bridge import Bridge, BridgeCheck
from .devbox import Devbox
from .presets import Preset, config_path, load_all
from .registry import Capacity, Invitation, Registry
from .settings import InstanceSettings, PresetSettings


class Drift(StrEnum):
    CURRENT = "current"
    CHANGED = "changed"
    SOURCE_MISSING = "source_missing"
    UNMANAGED = "unmanaged"


@dataclass(frozen=True)
class Issued:
    id: str
    token: str = field(repr=False)  # Returned only to the issuer, never by inspection.


type SettingValue = str | bool | int | tuple[str, ...] | tuple[tuple[str, str], ...] | None


@dataclass(frozen=True)
class Change:
    field: str
    issued: SettingValue
    current: SettingValue


@dataclass(frozen=True)
class Inspection:
    id: str
    state: str
    settings: PresetSettings | InstanceSettings
    drift: Drift
    changes: tuple[Change, ...] = ()


def _settings(catalog: dict[str, Preset]) -> tuple[PresetSettings, ...]:
    return tuple(PresetSettings.resolve(name, target) for name, target in catalog.items())


class Manager:
    def __init__(self, registry: Registry, path: str | Path | None = None):
        self._registry = registry
        self._path = config_path(path)
        self.reload()

    def validate(self) -> tuple[PresetSettings, ...]:
        """Preview the complete on-disk candidate without changing the active configuration."""
        return _settings(load_all(self._path))

    def reload(self) -> None:
        self._catalog = load_all(self._path)

    def capacity(self) -> Capacity:
        return self._registry.capacity()

    def presets(self) -> tuple[PresetSettings, ...]:
        return _settings(self._catalog)

    def _preset(self, name: str) -> Preset:
        target = self._catalog.get(name)
        if target is None:
            raise LookupError("Unknown preset")
        return target

    async def check_bridge(self, name: str) -> BridgeCheck:
        model = self._preset(name).model
        if not isinstance(model, Bridge):
            raise ValueError("Preset doesn't use a bridge")
        return await model.check()

    def issue(self, name: str) -> Issued:
        return self._issue(self._preset(name).for_invitation(), name)

    def issue_instance(self, instance: str, *, labels: dict[str, str] | None = None) -> Issued:
        if not isinstance(instance, str) or not instance or instance.startswith("-"):
            raise ValueError("Invalid instance")
        details = dict(labels or {})
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in details.items()):
            raise ValueError("Expected text labels")
        return self._issue(Devbox(instance, details), None)

    def _issue(self, target: Devbox | Preset, source: str | None) -> Issued:
        token = self._registry.issue(target, source=source)
        record = self._registry.invitation(token)
        assert record is not None
        return Issued(record.id, token)

    def _inspect(self, record: Invitation) -> Inspection:
        issued = record.settings
        changes = ()
        if isinstance(issued, InstanceSettings) or issued.source is None:
            drift = Drift.UNMANAGED
        elif issued.source not in self._catalog:
            drift = Drift.SOURCE_MISSING
        else:
            current = PresetSettings.resolve(issued.source, self._catalog[issued.source])
            changes = tuple(
                Change(f.name, getattr(issued, f.name), getattr(current, f.name))
                for f in fields(issued)
                if f.compare and getattr(issued, f.name) != getattr(current, f.name)
            )
            drift = Drift.CHANGED if changes else Drift.CURRENT
        return Inspection(record.id, record.state, issued, drift, changes)

    def inspect(self, record_id: str) -> Inspection:
        return self._inspect(self._registry.record(record_id))

    def list_invitations(self) -> tuple[Inspection, ...]:
        return tuple(self._inspect(r) for r in self._registry.records() if r.state == "pending")

    def list_sessions(self) -> tuple[Inspection, ...]:
        return tuple(self._inspect(r) for r in self._registry.records() if r.claimed)

    def revoke(self, record_id: str) -> None:
        self._registry.revoke(record_id)

    async def terminate(self, record_id: str) -> None:
        await self._registry.terminate(record_id)

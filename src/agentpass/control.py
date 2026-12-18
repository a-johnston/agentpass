"""Versioned local operator protocol and async client. No recipient credentials authenticate here."""

import os
import stat
from dataclasses import dataclass
from pathlib import Path

import aiohttp
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from .configuration import BridgeEdit, Configuration, PresetEdit
from .manager import BridgeCheck, Capacity, Inspection, Issued, PresetSettings


class ControlError(Exception):
    """An operator-facing error, safe to display without a traceback."""


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class FromPreset(Parameters):
    name: str


class FromInstance(Parameters):
    instance: str
    labels: dict[str, str] | None = None


class SaveBridge(Parameters):
    edit: BridgeEdit


class SavePreset(Parameters):
    edit: PresetEdit


class Record(Parameters):
    record_id: str


@dataclass(frozen=True)
class Operation[T]:
    path: str
    params: type[Parameters]
    reply: TypeAdapter[T]


# Paths and wire types are shared; the listener binds only explicit manager operations.
STATUS = Operation("/v1/status", Parameters, TypeAdapter(Capacity))
PRESETS = Operation("/v1/presets", Parameters, TypeAdapter(tuple[PresetSettings, ...]))
VALIDATE = Operation("/v1/validate", Parameters, PRESETS.reply)
RELOAD = Operation("/v1/reload", Parameters, TypeAdapter(type(None)))
CONFIGURATION = Operation("/v1/configuration", Parameters, TypeAdapter(Configuration))
SAVE_BRIDGE = Operation("/v1/save-bridge", SaveBridge, TypeAdapter(type(None)))
SAVE_PRESET = Operation("/v1/save-preset", SavePreset, TypeAdapter(type(None)))
CHECK = Operation("/v1/check-bridge", FromPreset, TypeAdapter(BridgeCheck))
ISSUE = Operation("/v1/issue", FromPreset, TypeAdapter(Issued))
ISSUE_INSTANCE = Operation("/v1/issue-instance", FromInstance, ISSUE.reply)
INVITATIONS = Operation("/v1/invitations", Parameters, TypeAdapter(tuple[Inspection, ...]))
SESSIONS = Operation("/v1/sessions", Parameters, INVITATIONS.reply)
INSPECT = Operation("/v1/inspect", Record, TypeAdapter(Inspection))
REVOKE = Operation("/v1/revoke", Record, TypeAdapter(type(None)))
TERMINATE = Operation("/v1/terminate", Record, TypeAdapter(type(None)))


def _private(directory: Path) -> None:
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ControlError(f"Expected a private runtime directory owned by you: {directory}")


def socket_path(*, create: bool = False) -> Path:
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    if not runtime.is_absolute():
        raise ControlError("Set XDG_RUNTIME_DIR or log in as the service user")
    _private(runtime)
    directory = runtime / "agentpass"
    if create:
        directory.mkdir(mode=0o700, exist_ok=True)
    _private(directory)
    return directory / "control.sock"


class Client:
    async def _call[T](self, operation: Operation[T], **params) -> T:
        # Short-lived connections let a terminal stay open across service restarts.
        try:
            connector = aiohttp.UnixConnector(path=str(socket_path()))
            async with aiohttp.ClientSession(connector=connector) as http:
                async with http.post(
                    "http://localhost" + operation.path, json=params, allow_redirects=False
                ) as response:
                    body = await response.read()
                    if response.status != 200:
                        raise ControlError((await response.json())["error"])
                    return operation.reply.validate_json(body, strict=True)
        except (OSError, aiohttp.ClientConnectionError, TimeoutError):
            raise ControlError("Cannot reach Agentpass. Check the agentpassd service and user.") from None
        except (aiohttp.ClientError, ValidationError, ValueError, KeyError, TypeError):
            raise ControlError("Invalid response from the Agentpass management socket") from None

    async def capacity(self) -> Capacity:
        return await self._call(STATUS)

    async def presets(self) -> tuple[PresetSettings, ...]:
        return await self._call(PRESETS)

    async def validate(self) -> tuple[PresetSettings, ...]:
        return await self._call(VALIDATE)

    async def reload(self) -> None:
        await self._call(RELOAD)

    async def configuration(self) -> Configuration:
        return await self._call(CONFIGURATION)

    async def save(self, edit: BridgeEdit | PresetEdit) -> None:
        if isinstance(edit, BridgeEdit):
            # SecretStr stays masked everywhere except this one outgoing request.
            payload = edit.model_dump(exclude={"key"})
            if edit.key is not None:
                payload["key"] = edit.key.get_secret_value()
            await self._call(SAVE_BRIDGE, edit=payload)
        else:
            await self._call(SAVE_PRESET, edit=edit.model_dump())

    async def check_bridge(self, name: str) -> BridgeCheck:
        return await self._call(CHECK, name=name)

    async def issue(self, name: str) -> Issued:
        return await self._call(ISSUE, name=name)

    async def issue_instance(self, instance: str, *, labels: dict[str, str] | None = None) -> Issued:
        return await self._call(ISSUE_INSTANCE, instance=instance, labels=labels)

    async def list_invitations(self) -> tuple[Inspection, ...]:
        return await self._call(INVITATIONS)

    async def list_sessions(self) -> tuple[Inspection, ...]:
        return await self._call(SESSIONS)

    async def inspect(self, record_id: str) -> Inspection:
        return await self._call(INSPECT, record_id=record_id)

    async def revoke(self, record_id: str) -> None:
        await self._call(REVOKE, record_id=record_id)

    async def terminate(self, record_id: str) -> None:
        await self._call(TERMINATE, record_id=record_id)

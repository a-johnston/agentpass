"""Invitation claims and session lifetimes for one recipient listener."""

import asyncio
import secrets
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Literal
from uuid import uuid4

from .devbox import Devbox
from .presets import Preset
from .session import Session
from .settings import InstanceSettings, PresetSettings, snapshot


def _digest(token: str) -> bytes:
    # Index high-entropy bearer credentials without retaining the secrets.
    return sha256(token.encode()).digest()


@dataclass
class Invitation:
    id: str
    settings: InstanceSettings | PresetSettings = field(repr=False)
    target: Devbox | Preset | None = field(repr=False)
    session: Session | None = None
    ended: Literal["revoked", "terminated"] | None = None

    @property
    def state(self) -> str:
        if self.ended == "terminated" and self.session is not None:
            return "terminating"
        return self.ended or (self.session.state if self.session else "pending")

    @property
    def claimed(self) -> bool:
        return self.session is not None or self.ended == "terminated"


class AtCapacity(Exception):
    """The invitation is still valid and can be retried."""


@dataclass(frozen=True)
class Capacity:
    active: int
    max_sessions: int | None
    provisioning: int
    max_provisioning: int | None


class Registry:
    def __init__(self, *, max_sessions: int | None = None, max_provisioning: int | None = None):
        for limit in (max_sessions, max_provisioning):
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError("Session and provisioning limits must be positive integers")
        self._max_sessions = max_sessions
        self._max_provisioning = max_provisioning
        self._records: dict[str, Invitation] = {}
        self._invitations: dict[bytes, Invitation] = {}
        self._sessions: dict[bytes, Invitation] = {}
        self._closed = False

    def issue(self, target: Devbox | Preset, *, source: str | None = None) -> str:
        if self._closed:
            raise RuntimeError("Registry is closed")
        token = secrets.token_urlsafe(16)  # 128 random bits, 22 URL-safe characters
        digest = _digest(token)
        if digest in self._invitations:
            raise RuntimeError("Duplicate invitation")
        invitation = Invitation(uuid4().hex, snapshot(source, target), target)
        self._records[invitation.id] = invitation
        self._invitations[digest] = invitation
        return token

    def records(self) -> tuple[Invitation, ...]:
        return tuple(self._records.values())

    def record(self, record_id: str) -> Invitation:
        try:
            return self._records[record_id]
        except KeyError:
            raise LookupError("Unknown invitation or session ID") from None

    def invitation(self, token: str) -> Invitation | None:
        record = self._invitations.get(_digest(token))
        return record if record and not record.ended else None

    def session(self, key: str) -> Session | None:
        record = self._sessions.get(_digest(key))
        return record.session if record and not record.ended else None

    def capacity(self) -> Capacity:
        active = provisioning = 0
        for record in self._sessions.values():
            session = record.session
            # Terminal history can outlive the guest, and cleanup can outlive the closed event.
            if session is not None and not session.agent.done():
                active += 1
                if session.state == "provisioning":
                    provisioning += 1
        return Capacity(active, self._max_sessions, provisioning, self._max_provisioning)

    def claim(self, invitation: Invitation, key: str) -> bool:
        # No await between checking both sides and binding them on the server's event loop.
        # Revocation or shutdown can race an authenticated request still reading its body.
        if (
            self._records.get(invitation.id) is not invitation
            or invitation.target is None
            or invitation.ended
        ):
            return False
        digest = _digest(key)
        existing = self._sessions.get(digest)
        if existing is not None:
            return existing is invitation  # Retry after a lost response.
        if invitation.session is not None:
            return False
        # Only a new binding consumes capacity. Reject rather than queueing an unbounded
        # number of starts or spending an invitation on a transient overload.
        capacity = self.capacity()
        if capacity.max_sessions is not None and capacity.active >= capacity.max_sessions:
            raise AtCapacity
        if (
            isinstance(invitation.target, Preset)
            and capacity.max_provisioning is not None
            and capacity.provisioning >= capacity.max_provisioning
        ):
            raise AtCapacity
        session = Session(invitation.target)
        invitation.session = session
        self._sessions[digest] = invitation
        session.start()
        return True

    def revoke(self, record_id: str) -> None:
        record = self.record(record_id)
        if record.state != "pending":
            raise ValueError("Only pending invitations can be revoked")
        record.ended = "revoked"
        record.target = None

    async def terminate(self, record_id: str) -> None:
        record = self.record(record_id)
        if record.session is None or record.ended:
            raise ValueError("Expected a claimed session")
        # Deny both credentials immediately and reserve their digests against reuse.
        record.ended = "terminated"
        try:
            await record.session.close()
        finally:
            record.session = None
            record.target = None

    async def close(self):
        self._closed = True
        self._records.clear()
        self._invitations.clear()
        sessions = [record.session for record in self._sessions.values() if record.session]
        self._sessions.clear()
        await asyncio.gather(*(session.close() for session in sessions))

"""Invitation claims and session lifetimes for one recipient listener."""

import asyncio
import secrets
from dataclasses import dataclass
from hashlib import sha256

from .devbox import Devbox
from .presets import Preset
from .session import Session


def _digest(token: str) -> bytes:
    # Index high-entropy bearer credentials without retaining the secrets.
    return sha256(token.encode()).digest()


@dataclass
class Invitation:
    target: Devbox | Preset
    session: Session | None = None


class Registry:
    def __init__(self):
        self._invitations: dict[bytes, Invitation] = {}
        self._sessions: dict[bytes, Session] = {}
        self._closed = False

    def issue(self, target: Devbox | Preset) -> str:
        if self._closed:
            raise RuntimeError("Registry is closed")
        token = secrets.token_urlsafe(16)  # 128 random bits, 22 URL-safe characters
        digest = _digest(token)
        if digest in self._invitations:
            raise RuntimeError("Duplicate invitation")
        self._invitations[digest] = Invitation(target)
        return token

    def invitation(self, token: str) -> Invitation | None:
        return self._invitations.get(_digest(token))

    def session(self, key: str) -> Session | None:
        return self._sessions.get(_digest(key))

    def claim(self, invitation: Invitation, key: str) -> bool:
        # No await between checking both sides and binding them on the server's event loop.
        # Shutdown can start while an already authenticated request is reading its body.
        if self._closed:
            return False
        digest = _digest(key)
        existing = self._sessions.get(digest)
        if existing is not None:
            return existing is invitation.session  # Retry after a lost response.
        if invitation.session is not None:
            return False
        session = Session(invitation.target)
        invitation.session = session
        self._sessions[digest] = session
        session.start()
        return True

    async def close(self):
        self._closed = True
        self._invitations.clear()
        sessions = list(self._sessions.values())
        self._sessions.clear()
        await asyncio.gather(*(session.close() for session in sessions))

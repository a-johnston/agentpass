"""One ACP process and one replayable conversation, independent of HTTP connections."""

import asyncio
import json
import logging
import os
from collections import deque
from itertools import islice

import acp
from acp.schema import DeniedOutcome, RequestPermissionResponse, TextContentBlock

from .devbox import Devbox
from .presets import Preset

log = logging.getLogger(__name__)


class History:
    def __init__(self, limit=8 * 1024 * 1024):
        self.limit = limit
        self.lines = deque()
        self.size = self.seq = 0
        self.changed = asyncio.Event()

    def emit(self, kind, **fields):
        self.seq += 1
        line = json.dumps({"seq": self.seq, "kind": kind, **fields}, separators=(",", ":")).encode() + b"\n"
        if len(line) > self.limit:
            line = json.dumps({"seq": self.seq, "kind": "omitted"}).encode() + b"\n"
        self.lines.append(line)
        self.size += len(line)
        while self.size > self.limit and len(self.lines) > 1:
            self.size -= len(self.lines.popleft())
        self.changed.set()

    async def stream(self, after):
        while True:
            # Snapshot before yielding: another turn can append while a client is slow.
            count = min(self.seq - after, len(self.lines))
            if count > 0:
                batch = list(islice(reversed(self.lines), count))
                after = self.seq
                yield b"".join(reversed(batch))
            else:
                self.changed.clear()
                try:
                    await asyncio.wait_for(self.changed.wait(), timeout=15)
                except TimeoutError:
                    yield b"\n"


class Session:
    def __init__(self, target: Devbox | Preset):
        self.target = target
        self.box = None
        self.history = History()
        self.transfer_lock = asyncio.Lock()
        self.agent = self.turn = None
        self.conn = self.session_id = None
        self.state = "waiting"

    def status(self, state, **fields):
        self.state = state
        self.history.emit("state", state=state, **fields)

    def start(self):
        if self.agent is not None:
            return
        self.status("provisioning" if isinstance(self.target, Preset) else "starting")
        self.agent = asyncio.create_task(self._run())

    async def _run(self):
        try:
            async with self.target.open() as box:
                self.box = box
                if self.state == "provisioning":
                    self.status("starting")
                try:
                    await self._attach(box)
                finally:
                    # Stop serving the box before its gateway and guest go away.
                    self.box = None
                    self._closed()
        except Exception:
            log.exception("Agent connection failed")
        finally:
            self._closed()

    def _closed(self):
        if self.state != "closed":
            fields = {"reason": "startup_failed"} if self.state in ("provisioning", "starting") else {}
            self.status("closed", **fields)

    async def _attach(self, box):
        cwd = await box.workdir()
        async with acp.spawn_agent_process(
            self,
            *box.command,
            env=os.environ,
            transport_kwargs={"stderr": None, "limit": 4 * 1024 * 1024},
        ) as (conn, proc):
            async with asyncio.timeout(90):
                info = await conn.initialize(protocol_version=acp.PROTOCOL_VERSION)
                if info.protocol_version != acp.PROTOCOL_VERSION:
                    raise ValueError("Unsupported ACP version")
                session = await conn.new_session(cwd=cwd, mcp_servers=[])
            self.conn, self.session_id = conn, session.session_id
            self.status("ready", agent=info.agent_info.name if info.agent_info else "Agent")
            try:
                await proc.wait()
            finally:
                # End the turn before closing ACP. Otherwise the disconnect looks like a
                # failed prompt and can publish another ready event during shutdown.
                if self.turn:
                    self.turn.cancel()
                    await asyncio.gather(self.turn, return_exceptions=True)

    async def request_permission(self, **kwargs):
        return RequestPermissionResponse(outcome=DeniedOutcome())

    async def session_update(self, session_id, update, **kwargs):
        if session_id == self.session_id:
            self.history.emit(
                "update", update=update.model_dump(mode="json", by_alias=True, exclude_none=True)
            )

    def prompt(self, text):
        if self.state != "ready" or self.box is None:
            return False
        self.history.emit("user", text=text)
        self.status("busy")
        self.turn = asyncio.create_task(self._prompt(text))
        return True

    async def _prompt(self, text):
        try:
            result = await self.conn.prompt(session_id=self.session_id, prompt=[TextContentBlock(text=text)])
            reason = result.stop_reason
        except Exception:
            log.exception("Prompt failed")
            reason = "error"
        if self.state != "closed":
            self.status("ready", reason=reason)

    async def cancel(self):
        if self.state == "busy":
            await self.conn.cancel(session_id=self.session_id)

    async def close(self):
        if self.agent:
            # A prompt or upload may have authenticated but not yet finished reading its body.
            self.box = None
            if not self.agent.cancelling() and self.state != "closed":
                self.agent.cancel()
            # A cancelled operator request must not cancel the agent a second time
            # while it waits for the guest ID or removes the guest.
            cleanup = asyncio.gather(self.agent, return_exceptions=True)
            cancelled = None
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError as exc:
                    cancelled = exc
            self._closed()
            if cancelled is not None:
                raise cancelled

"""The instance is selected by the operator, never by an HTTP request."""

import asyncio
import json
from contextlib import nullcontext
from dataclasses import dataclass, field

from . import guest_files


async def capture(*command: str, data: bytes = b"", limit: int = 4096) -> bytes:
    pipe = asyncio.subprocess.PIPE
    proc = await asyncio.create_subprocess_exec(*command, stdin=pipe, stdout=pipe)
    try:
        async with asyncio.timeout(30):
            proc.stdin.write(data)
            await proc.stdin.drain()
            proc.stdin.close()
            result = bytearray()
            while chunk := await proc.stdout.read(65536):
                result.extend(chunk)
                if len(result) > limit:
                    raise ValueError("Excessive Devbox output")
            if await proc.wait() != 0:
                raise OSError("Devbox command failed")
            return bytes(result)
    finally:
        if proc.returncode is None:
            proc.kill()
            # Drain pending output so the subprocess transport can close.
            await proc.communicate()


async def describe(instance: str) -> dict[str, str]:
    """Read public labels once at launcher startup, never in response to a link preview."""
    details = {"System": "Linux"}
    try:
        release = await capture("devbox", "exec", instance, "cat", "/etc/os-release", limit=8192)
        for line in release.decode().splitlines():
            if line.startswith("PRETTY_NAME="):
                details["System"] = line.split("=", 1)[1].strip("\"'")
                break
        rows = json.loads(await capture("devbox", "ls", "--json", limit=1024 * 1024))
        matches = [
            r for r in rows if r["id"] == instance or r["id"].removeprefix("devbox-").startswith(instance)
        ]
        if len(matches) == 1 and (name := matches[0].get("harness")) not in (None, "?", "shell"):
            details["Harness"] = {"pi": "Pi", "claude": "Claude"}.get(name, name)
    except (OSError, ValueError, KeyError, TypeError):
        pass  # Optional labels; don't make sharing dependent on discovery.
    return details


@dataclass(frozen=True)
class Devbox:
    instance: str
    details: dict[str, str] = field(default_factory=dict)

    @property
    def command(self):
        return ("devbox", "attach", "--acp", self.instance)

    def inference(self):
        """Existing instances already have a provider. No gateway or guest changes."""
        return nullcontext()

    async def workdir(self):
        value = await capture("devbox", "exec", self.instance, "pwd")
        path = value.decode().removesuffix("\n")
        if not path.startswith("/") or not path.isprintable():
            raise ValueError("Invalid guest working directory")
        return path

    async def files(self, action: str, name: str = "", data: bytes = b""):
        # Always address the live instance. Saved-state recovery is operator-only.
        command = ("devbox", "files", self.instance)
        if action == "list":
            return guest_files.listing(await capture(*command, limit=guest_files.MAX_LISTING))
        if not guest_files.valid(name):
            raise ValueError("Invalid filename")
        # Bind even option-looking filenames to a single literal argument.
        if action == "get":
            return await capture(*command, f"--get={name}", limit=guest_files.MAX_BYTES)
        if action == "put" and len(data) <= guest_files.MAX_BYTES:
            return await capture(*command, f"--put={name}", data=data, limit=0)
        raise ValueError("Invalid file operation or size")
